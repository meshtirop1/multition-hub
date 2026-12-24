"""Steps 1 and 2: a client asks for work, and Multition finds out what is needed."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import timedelta

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone

from accounts.email import send_invitation_email
from accounts.models import Role, User
from accounts.portals import WORKSPACE
from accounts.role_services import grant_role
from reminders.engine import absolute_url
from research.models import PartnerOrganization
from services.access_rules import (
    CLIENT_OWNER,
    DECIDE,
    HANDLE_REQUEST,
    ids_with,
    need,
    step,
)
from services.models import Quote, ServiceOffering, ServiceRequest
from services.notifications import record, tell_client, tell_requester, tell_staff
from services.states import StepRefused, move

Status = ServiceRequest.Status
PARTNER_ROLE = 'clinical-validation-partner'


def lock(service_request) -> ServiceRequest:
    """The request as it is now, locked until the end of the transaction. Steps on one request wait for each other."""
    return ServiceRequest.objects.select_for_update(of=('self',)).select_related('division', 'offering').get(
        pk=service_request.pk
    )


@step
def send_request(offering: ServiceOffering, *, submission_key, details: dict, user=None, organization=None, request=None):
    """Step 1. ``organization`` is set when somebody of a client is signed in. Returns ``(request, is_new)``."""
    same_form = ServiceRequest.objects.filter(submission_key=submission_key)
    if earlier := same_form.first():
        return earlier, False
    if not ServiceOffering.objects.public().filter(pk=offering.pk).exists():
        raise StepRefused('This service cannot be requested at the moment.')
    if organization is not None:
        need(user, DECIDE, organization, request=request)
    now = timezone.now()
    try:
        with transaction.atomic():
            service_request = ServiceRequest.objects.create(
                submission_key=submission_key,
                division=offering.division,
                offering=offering,
                service_name=offering.name,
                organization=organization,
                requester=user,
                reply_due_at=now + timedelta(days=offering.reply_days) if offering.reply_days else None,
                created_at=now,
                **details,
            )
    except IntegrityError:
        # The same form arrived twice at the same moment, and the other one was first.
        return same_form.get(), False
    record('request_sent', service_request, by=user, request=request, service=str(offering.pk))
    tell_staff(service_request, HANDLE_REQUEST, 'New service request', 'A new request for a service has arrived.')
    if organization is not None:
        tell_client(service_request, 'We received your request', 'Your request has arrived.')
    else:
        tell_requester(
            service_request,
            'We received your request',
            'Your request has arrived. We will answer by email. Please keep the reference in the subject of this '
            'message. If you did not send a request, you can ignore this message.',
        )
    return service_request, True


@step
def take(service_request, *, by, request=None) -> ServiceRequest:
    """Step 2 starts: somebody at Multition looks after the request."""
    need(by, HANDLE_REQUEST, service_request, request=request)
    service_request = lock(service_request)
    if service_request.status != Status.NEW:
        raise StepRefused('Somebody has already taken this request.')
    move(service_request, Status.SCOPING, taken_by=by, taken_at=timezone.now())
    record('request_taken', service_request, by=by, request=request)
    return service_request


@step
def save_scope(service_request, *, personal_data: bool | None, legal_note: str, by, request=None) -> ServiceRequest:
    """What Multition found out about the legal needs. Quotes that were already sent keep what they said."""
    need(by, HANDLE_REQUEST, service_request, request=request)
    service_request = lock(service_request)
    if service_request.status != Status.SCOPING:
        raise StepRefused('This can only be changed while the request is being discussed.')
    if service_request.quotes.filter(status=Quote.Status.REVIEW).exists():
        raise StepRefused('A quote is waiting for approval. Take it back first.')
    service_request.personal_data = personal_data
    service_request.legal_note = legal_note
    service_request.save(update_fields=['personal_data', 'legal_note', 'updated_at'])
    record('scope_saved', service_request, by=by, request=request, personal_data=personal_data)
    return service_request


def _close(service_request, status, *, by, reason: str, request) -> None:
    now = timezone.now()
    move(service_request, status, closed_at=now, close_reason=reason)
    for quote in service_request.quotes.filter(status__in=[*Quote.IN_PREPARATION, Quote.Status.SENT]):
        move(quote, Quote.Status.WITHDRAWN, closed_at=now, note='The request was closed.')
    record(f'request_{status}', service_request, by=by, request=request)


@step
def decline(service_request, *, reason: str, by, request=None) -> ServiceRequest:
    """Multition cannot or will not do this work. The client reads the reason only in the client space."""
    need(by, HANDLE_REQUEST, service_request, request=request)
    service_request = lock(service_request)
    _close(service_request, Status.DECLINED, by=by, reason=reason, request=request)
    text = 'We are sorry, we cannot do the work you asked for.'
    if service_request.organization_id:
        tell_client(service_request, 'About your request', text)
    else:
        tell_requester(service_request, 'About your request', text)
    return service_request


@step
def withdraw(service_request, *, reason: str = '', by, request=None) -> ServiceRequest:
    """The client no longer wants the work."""
    need(by, DECIDE, service_request, request=request)
    service_request = lock(service_request)
    _close(service_request, Status.WITHDRAWN, by=by, reason=reason, request=request)
    tell_staff(service_request, HANDLE_REQUEST, 'Request withdrawn', 'The client withdrew this request.')
    return service_request


# ------------------------------------------------------------------------------ opening the client space


@contextmanager
def _nobody_was_faster():
    """Names and email addresses are unique in the database, so of two people who add the same one, one is told."""
    try:
        with transaction.atomic():
            yield
    except IntegrityError:
        raise StepRefused('A colleague added this client at the same moment. Open the page again.') from None


def _client_account(service_request) -> tuple[User, bool]:
    """The account of the person who asked, made if there is none. Returns ``(user, is_new)``."""
    user = User.objects.filter(email__iexact=service_request.contact_email).first()
    if user is None:
        with _nobody_was_faster():
            return User.objects.create_user(
                email=service_request.contact_email, full_name=service_request.contact_name, portal=WORKSPACE,
                email_verified=False,  # The person confirms it.
            ), True
    if not user.is_active or user.portal != WORKSPACE:
        raise StepRefused(
            'This email address belongs to an account that cannot use the client space. '
            'Ask the client for another email address.'
        )
    if not (user.is_partner_only or ids_with(user, DECIDE, 'client')):
        raise StepRefused(
            'This email address already has another kind of account at Multition. Ask the client for another email '
            'address.'
        )
    return user, False


@step
def open_client_space(service_request, *, organization_name: str = '', organization=None, by, request=None):
    """
    Connect a request that came from the public form to a client organization, and invite the person who asked.

    Either a new organization is made under ``organization_name``, or ``organization`` is one the person
    already acts for. Anything else would show the work of one client to another, so it needs a superuser.
    """
    need(by, HANDLE_REQUEST, service_request, request=request)
    service_request = lock(service_request)
    if service_request.organization_id:
        raise StepRefused('The client space of this request is already open.')
    if service_request.status != Status.SCOPING:
        raise StepRefused('Take the request first. A closed request cannot be opened to a client.')
    user, is_new = _client_account(service_request)

    if organization is None:
        name = organization_name.strip()
        if PartnerOrganization.objects.filter(name__iexact=name).exists():
            raise StepRefused(
                'There is already an organization with this name. Choose another name, or ask a group administrator '
                'to connect the request to it.'
            )
        with _nobody_was_faster():
            organization = PartnerOrganization.objects.create(
                name=name, country=service_request.country, institution_type=PartnerOrganization.InstitutionType.OTHER
            )
    elif not organization.is_active:
        raise StepRefused('This organization is switched off.')
    elif str(organization.pk) not in ids_with(user, DECIDE, 'client') and not by.is_superuser:
        raise StepRefused(
            'The person who sent the request does not act for this organization. Ask a group administrator.'
        )

    note = f'Client space for {service_request.reference}, opened by {by}.'
    if str(organization.pk) not in ids_with(user, DECIDE, 'client'):
        _grant(user, CLIENT_OWNER, organization, note, request)
    keep_to_client_pages(user, note=note, request=request)

    service_request.organization = organization
    service_request.requester = user
    service_request.save(update_fields=['organization', 'requester', 'updated_at'])
    record(
        'client_space_opened', service_request, by=by, request=request, organization=str(organization.pk),
        person=str(user.pk), new_account=is_new,
    )
    if is_new or not (user.has_usable_password() or user.invitation_accepted_at):
        link = absolute_url(reverse('accounts:accept_invitation', kwargs={'token': user.generate_invitation()}))
        transaction.on_commit(lambda: send_invitation_email(
            recipient_email=user.email, full_name=user.full_name, role_name='Client owner', invitation_link=link
        ), robust=True)
    else:
        tell_client(service_request, 'Your client space is open', 'You can now follow your request online.')
    return service_request


def keep_to_client_pages(user, *, note: str, request=None) -> None:
    """An older role keeps people of a client out of the workspace pages."""
    if user.is_partner_only:
        return
    Role.objects.get_or_create(
        slug=PARTNER_ROLE, defaults={'name': 'Clinical Validation Partner', 'can_access_partner_portal': True}
    )
    if not user.active_roles.exists():
        _grant(user, PARTNER_ROLE, None, note, request)


def _grant(user, role, place, note, request) -> None:
    try:
        grant_role(user, role, place, by=None, note=note, request=request)
    except ValidationError as error:
        raise StepRefused(' '.join(error.messages)) from None


def organizations_of_requester(service_request) -> list[PartnerOrganization]:
    """The organizations the person who asked can already decide for."""
    user = User.objects.filter(email__iexact=service_request.contact_email, is_active=True).first()
    ids = ids_with(user, DECIDE, 'client') if user else []
    return list(PartnerOrganization.objects.filter(pk__in=ids, is_active=True)) if ids else []
