"""Steps 5 and 6: Multition delivers a milestone, and the client accepts it or asks for changes."""

from __future__ import annotations

from django.core.exceptions import ValidationError
from django.db.models import F, Max
from django.utils import timezone

from accounts.models import User, UserRoleAssignment
from accounts.portals import WORKSPACE
from accounts.role_services import end_grant, grant_role, open_grants_inside
from services.access_rules import (
    DECIDE,
    OPEN_WORK,
    PROJECT_MEMBER,
    RUN_PROJECT,
    WORK_ON_PROJECT,
    is_client,
    need,
    step,
)
from services.files import add_files
from services.invoicing import raise_invoice
from services.models import DataAgreement, Deliverable, Engagement, Milestone, ServiceInvoice
from services.notifications import record, tell_client, tell_staff
from services.requests import lock
from services.states import StepRefused, move

Status = Milestone.Status


def _locked(engagement):
    """The request and the project as they are now. A closed project takes no more steps."""
    service_request = lock(engagement.request)
    fresh = Engagement.objects.get(pk=engagement.pk)
    fresh.request = service_request
    if fresh.status != Engagement.Status.ACTIVE:
        raise StepRefused('This project is closed.')
    return service_request, fresh


@step
def deliver(milestone: Milestone, *, note: str, uploads=(), by, request=None) -> Deliverable:
    """Step 5. Hand a milestone to the client, with files if there are any."""
    need(by, WORK_ON_PROJECT, milestone.engagement.request, request=request)
    service_request, engagement = _locked(milestone.engagement)
    milestone = Milestone.objects.get(pk=milestone.pk)
    move(milestone, Status.DELIVERED)
    latest = milestone.deliverables.aggregate(latest=Max('number'))['latest'] or 0
    deliverable = Deliverable.objects.create(milestone=milestone, number=latest + 1, note=note, delivered_by=by)
    if uploads:
        add_files(service_request, uploads, by=by, from_client=False, deliverable=deliverable, request=request)
    record(
        'milestone_delivered', service_request, by=by, request=request, milestone=milestone.position,
        delivery=deliverable.number,
    )
    tell_client(service_request, 'A delivery is ready', 'Please accept it, or tell us what to change.')
    return deliverable


def _open_delivery(deliverable):
    service_request, engagement = _locked(deliverable.milestone.engagement)
    deliverable = Deliverable.objects.select_related('milestone').get(pk=deliverable.pk)
    milestone = deliverable.milestone
    milestone.engagement = engagement
    return service_request, engagement, milestone, deliverable


@step
def accept_delivery(deliverable: Deliverable, *, by, request=None) -> ServiceInvoice | None:
    """Step 6 ends well, and step 7 follows: the accepted milestone is billed at once."""
    need(by, DECIDE, deliverable.milestone.engagement.request, request=request)
    service_request, engagement, milestone, deliverable = _open_delivery(deliverable)
    now = timezone.now()
    move(deliverable, Deliverable.Answer.ACCEPTED, answered_by=by, answered_at=now)
    move(milestone, Status.ACCEPTED, accepted_at=now)
    record('milestone_accepted', service_request, by=by, request=request, milestone=milestone.position)
    tell_staff(service_request, OPEN_WORK, 'Milestone accepted', 'The client accepted a milestone.')
    invoice = raise_invoice(milestone, by=by, request=request)
    if not engagement.milestones.exclude(status__in=(Status.ACCEPTED, Status.CANCELLED)).exists():
        move(engagement, Engagement.Status.COMPLETED, closed_at=now)
        record('project_completed', service_request, by=by, request=request, team_roles_ended=_end_team(engagement))
        tell_client(service_request, 'Your project is complete', 'All parts of the project are accepted. Thank you.')
    return invoice


@step
def ask_for_changes(deliverable: Deliverable, *, note: str, by, request=None) -> Deliverable:
    """The client uses one of the agreed rounds of changes."""
    need(by, DECIDE, deliverable.milestone.engagement.request, request=request)
    service_request, _engagement, milestone, deliverable = _open_delivery(deliverable)
    if milestone.status == Status.DELIVERED and not milestone.rounds_left:
        raise StepRefused(
            'All agreed rounds of changes are used. Send us a message, and we will look for a solution together.'
        )
    move(deliverable, Deliverable.Answer.CHANGES, answer_note=note, answered_by=by, answered_at=timezone.now())
    move(milestone, Status.CHANGES, rounds_used=milestone.rounds_used + 1)
    record(
        'changes_asked', service_request, by=by, request=request, milestone=milestone.position,
        round=milestone.rounds_used,
    )
    tell_staff(service_request, OPEN_WORK, 'Changes asked for', 'The client asks for changes to a delivery.')
    return deliverable


@step
def add_change_round(milestone: Milestone, *, by, request=None) -> Milestone:
    """One more round than agreed, as a courtesy. The price stays the same."""
    need(by, RUN_PROJECT, milestone.engagement.request, request=request)
    service_request, _engagement = _locked(milestone.engagement)
    changed = Milestone.objects.filter(
        pk=milestone.pk, status__in=(Status.PLANNED, Status.DELIVERED, Status.CHANGES), change_rounds__lt=99
    ).update(change_rounds=F('change_rounds') + 1)
    if not changed:
        raise StepRefused('This milestone is closed.')
    milestone.refresh_from_db()
    record(
        'change_round_added', service_request, by=by, request=request, milestone=milestone.position,
        rounds=milestone.change_rounds,
    )
    return milestone


@step
def cancel_project(engagement: Engagement, *, reason: str, by, request=None) -> Engagement:
    """Stop the work. Accepted milestones stay billed, the others are cancelled and never billed."""
    need(by, RUN_PROJECT, engagement.request, request=request)
    service_request, engagement = _locked(engagement)
    for milestone in engagement.milestones.exclude(status__in=(Status.ACCEPTED, Status.CANCELLED)):
        move(milestone, Status.CANCELLED)
    move(engagement, Engagement.Status.CANCELLED, closed_at=timezone.now(), close_reason=reason)
    record('project_cancelled', service_request, by=by, request=request, team_roles_ended=_end_team(engagement))
    tell_client(service_request, 'Project stopped', 'We stopped this project. You can read why in the client space.')
    return engagement


@step
def mark_personal_data(engagement: Engagement, *, by, request=None) -> Engagement:
    """The project turns out to hold personal data. This can be switched on, never off."""
    need(by, RUN_PROJECT, engagement.request, request=request)
    service_request, engagement = _locked(engagement)
    engagement.personal_data = True
    engagement.save(update_fields=['personal_data'])
    record('personal_data_marked', service_request, by=by, request=request)
    return engagement


def _end_team(engagement: Engagement) -> int:
    """
    A closed project has no team. Every ended role gets its own audit entry. The system ends them, and not the
    client who accepted the last milestone: that person controls no team roles. The roles of the client belong to the
    organization, so the client still reads deliveries and invoices.

    Roles for smaller places inside the project, which other apps add, end with it.
    """
    # Locked, so that somebody who gives up their role at the same moment does not stop the closing.
    grants = list(
        open_grants_inside(engagement).select_for_update(of=('self',))
    )
    for grant in grants:
        end_grant(grant, note=f'The project is {engagement.get_status_display().lower()}.')
    return len(grants)


@step
def add_member(engagement: Engagement, email: str, *, by, request=None) -> User:
    """Put somebody of Multition on the team of this project."""
    _service_request, engagement = _locked(engagement)  # So nobody joins while the project closes.
    person = User.objects.select_for_update().filter(email__iexact=email, is_active=True, portal=WORKSPACE).first()
    if person is None:
        raise StepRefused('There is no active workspace account with this email address.')
    if person.is_partner_only or is_client(person):
        raise StepRefused('This account belongs to a client, so it cannot join a team.')
    try:
        grant_role(person, PROJECT_MEMBER, engagement, by=by, request=request)
    except ValidationError as error:
        raise StepRefused(' '.join(error.messages)) from None
    return person


def team(engagement: Engagement):
    """The people with a role for this project itself. The coordinators and the manager of the division come on top."""
    grants = UserRoleAssignment.objects.live().filter(scope_type='project', scope_id=str(engagement.pk))
    return User.objects.filter(is_active=True, pk__in=grants.values('user')).order_by('full_name', 'email')


def remove_member(engagement: Engagement, person_id: str, *, by, request=None) -> None:
    grants = UserRoleAssignment.objects.not_ended().filter(
        scope_type='project', scope_id=str(engagement.pk), role__slug=PROJECT_MEMBER
    )
    try:
        grant = grants.filter(user_id=person_id).first()
    except (ValueError, ValidationError):
        grant = None
    if grant is None:
        raise StepRefused('This person is not on the team.')
    try:
        end_grant(grant, by=by, request=request)
    except ValidationError as error:
        raise StepRefused(' '.join(error.messages)) from None


@step
def record_data_agreement(engagement: Engagement, *, details: dict, by, request=None) -> DataAgreement:
    """Write down that both sides signed a data agreement. This opens uploads of personal data."""
    need(by, RUN_PROJECT, engagement.request, request=request)
    service_request, engagement = _locked(engagement)
    agreement = DataAgreement.objects.create(engagement=engagement, recorded_by=by, **details)
    record('data_agreement_recorded', service_request, by=by, request=request, agreement=agreement.pk)
    tell_client(service_request, 'Data agreement recorded', 'The signed data agreement is recorded.')
    return agreement


@step
def end_data_agreement(agreement: DataAgreement, *, by, request=None) -> DataAgreement:
    """The agreement no longer counts. Uploads of personal data close at once."""
    need(by, RUN_PROJECT, agreement.engagement.request, request=request)
    service_request = lock(agreement.engagement.request)
    if not DataAgreement.objects.filter(pk=agreement.pk, ended_at__isnull=True).update(
        ended_at=timezone.now(), ended_by=by
    ):
        raise StepRefused('This agreement has already ended.')
    agreement.refresh_from_db()
    record('data_agreement_ended', service_request, by=by, request=request, agreement=agreement.pk)
    return agreement
