"""
The people of a client: an owner adds and removes the reviewers of their own organization.

Owners are appointed by a superuser only, because an owner can give roles to others. Every change goes through
``accounts.role_services``, which checks the rights again and writes the audit entry.
"""

from __future__ import annotations

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone

from accounts.audit import log_audit_event
from accounts.models import AuditEvent, User, UserRoleAssignment
from accounts.portals import WORKSPACE
from accounts.role_services import end_grant, grant_role
from reminders.engine import absolute_url
from research.models import PartnerOrganization
from services import tasks
from services.access_rules import CLIENT_OWNER, CLIENT_REVIEWER, CLIENT_ROLES, GRANT_REVIEWER, need, step
from services.limits import too_many_invitations
from services.requests import PARTNER_ROLE, keep_to_client_pages
from services.states import StepRefused

MAX_PEOPLE = 25
NOT_POSSIBLE = (
    'This email address cannot be added. Ask your colleague for another address, or write to Multition.'
)

WELCOME = (
    'You were added to a client space',
    'A client of Multition added you to their client space. If you did not expect this, please tell us.',
)


class _NotPossible(Exception):
    """This account may not join. The reason is nobody's business outside Multition, so it is not kept."""


def people(organization_ids):
    """The open client roles of these organizations, owners first."""
    return UserRoleAssignment.objects.not_ended().filter(
        scope_type='client', scope_id__in=[str(pk) for pk in organization_ids], role__slug__in=CLIENT_ROLES
    ).select_related('user', 'role').order_by('role__slug', 'user__email')


def _lock(organization_id) -> PartnerOrganization:
    """Changes to the people of one client wait for each other."""
    organization = PartnerOrganization.objects.select_for_update().get(pk=organization_id)
    if not organization.is_active:
        raise StepRefused('This organization is switched off.')
    return organization


def invite(organization, *, email: str, full_name: str, by, request=None) -> None:
    """
    Make somebody a reviewer of this client, with a new account if the address has none.

    The owner reads the same words whatever the reason of a refusal is, and the same words whether the account
    is new or not. The link to choose a password is only in the mail.
    """
    try:
        _invite(organization, email=email, full_name=full_name, by=by, request=request)
    except _NotPossible:
        log_audit_event(
            action='services.colleague_refused', resource_type='partnerorganization', resource_id=str(organization.pk),
            outcome=AuditEvent.Outcome.DENIED, actor=by, request=request,
        )
        raise StepRefused(NOT_POSSIBLE) from None


@step
def _invite(organization, *, email, full_name, by, request) -> None:
    need(by, GRANT_REVIEWER, organization, request=request)
    organization = _lock(organization.pk)
    if too_many_invitations(organization.pk, email):
        raise StepRefused('That were many invitations in a short time. Please try again later.')
    present = {grant.user_id: grant.user.email.lower() for grant in people([organization.pk])}
    if email.lower() in present.values():
        raise StepRefused('This person is already on the list.')
    if len(present) >= MAX_PEOPLE:
        raise StepRefused(f'A client can have {MAX_PEOPLE} people. Remove somebody first, or write to Multition.')

    user = _account(email, full_name)
    note = 'Added in the client space.'
    # Without the request, so the activity of the owner does not show that the account is new.
    keep_to_client_pages(user, note=note)
    try:
        grant_role(user, CLIENT_REVIEWER, organization, by=by, note=note, request=request)
    except ValidationError:
        raise _NotPossible from None
    if user.has_usable_password() or user.invitation_accepted_at:
        link = absolute_url(reverse('partner_portal:service_requests'))
        transaction.on_commit(lambda: tasks.send_email.delay(user.email, *WELCOME, link), robust=True)
    else:
        if not user.invitation_token:  # A link that was already sent keeps working.
            user.generate_invitation()
        transaction.on_commit(lambda: tasks.send_invitation.delay(str(user.pk), 'Client reviewer'), robust=True)


def _account(email: str, full_name: str) -> User:
    user = User.objects.select_for_update().filter(email__iexact=email).first()
    if user is None:
        try:
            with transaction.atomic():
                return User.objects.create_user(
                    email=email, full_name=full_name, portal=WORKSPACE, email_verified=False  # The person confirms it.
                )
        except IntegrityError:
            raise StepRefused('Somebody added this address at the same moment. Please try again.') from None
    # Always the same query, whatever is wrong, so the time of the answer tells nothing.
    roles = set(UserRoleAssignment.objects.not_ended().filter(user=user).values_list('role__slug', flat=True))
    only_a_client = bool(roles) and roles <= {*CLIENT_ROLES, PARTNER_ROLE}
    if not (only_a_client and user.is_active and user.portal == WORKSPACE) or user.is_staff or user.is_superuser:
        raise _NotPossible
    return user


@step
def remove(grant: UserRoleAssignment, *, by, request=None) -> None:
    """Take a reviewer off the client. It counts at once, also where the person is signed in."""
    if grant.role.slug != CLIENT_REVIEWER:
        raise StepRefused('Only Multition can appoint or remove owners.')
    organization = PartnerOrganization.objects.get(pk=grant.scope_id)
    need(by, GRANT_REVIEWER, organization, request=request)
    _lock(organization.pk)
    _end(grant, by=by, request=request)


@step
def leave(organization, *, by, request=None) -> None:
    """An owner gives up the role, unless nobody would be left to decide for the client."""
    need(by, GRANT_REVIEWER, organization, request=request)
    organization = _lock(organization.pk)
    owners = people([organization.pk]).filter(role__slug=CLIENT_OWNER)
    own = owners.filter(user=by).first()
    if own is None:
        raise StepRefused('You are not an owner of this client.')
    others = owners.filter(user__is_active=True).exclude(user=by).exclude(starts_at__gt=timezone.now())
    if not others.exists():
        raise StepRefused('You are the only owner. Ask Multition to appoint another owner first.')
    _end(own, by=by, request=request)


def _end(grant, *, by, request) -> None:
    try:
        end_grant(grant, by=by, note='Ended in the client space.', request=request)
    except ValidationError as error:
        raise StepRefused(' '.join(error.messages)) from None
