"""Setting up an annotation project and its team."""

from __future__ import annotations

from django.core.exceptions import ValidationError
from django.utils import timezone

from accounts.access import can, forget_grants, role_holders
from accounts.models import User, UserRoleAssignment
from accounts.portals import INTERNSHIPS, WORKSPACE
from accounts.role_services import end_grant, grant_role
from annotation.access_rules import (
    ANNOTATOR,
    CLINICIAN,
    GRANT_TEAM,
    LABEL,
    RUN,
    TEAM_ROLES,
    intern_state,
    need,
    step,
)
from annotation.models import AnnotationProject, Annotator, ClinicianConfirmation
from annotation.neutral import refuse_client_names
from annotation.notifications import record, tell_annotators
from annotation.states import StepRefused
from services.access_rules import is_client
from services.files import lacks_agreement
from services.models import Engagement
from services.requests import lock

Safeguard = AnnotationProject.Safeguard
CLINICIAN_STATEMENT = (
    'I checked that this person is a clinician who is qualified to decide about this data. The system cannot check a '
    'licence. I am responsible for this confirmation.'
)
_BY_DIVISION = {
    'health': Safeguard.DEIDENTIFIED,
    'agriculture': Safeguard.LOCATION_HIDDEN,
    'transport': Safeguard.FACES_BLURRED,
    'tourism': Safeguard.NOBODY_NAMED,
}


def safeguard_for(division) -> str:
    """The control each division needs. A new regulated division gets the strictest one."""
    fallback = Safeguard.DEIDENTIFIED if division.is_regulated else Safeguard.NOBODY_NAMED
    return _BY_DIVISION.get(division.slug, fallback)


def locked(project: AnnotationProject) -> AnnotationProject:
    """
    The project as it is now. Setup steps on one client project wait for each other, as in the services app.

    A closed client project takes no more steps.
    """
    service_request = lock(project.engagement.request)
    fresh = AnnotationProject.objects.select_related('engagement').get(pk=project.pk)
    fresh.engagement.request = service_request
    if fresh.engagement.status != Engagement.Status.ACTIVE:
        raise StepRefused('This client project is closed.')
    return fresh


def is_stopped(project: AnnotationProject) -> bool:
    """
    Whether nobody may work with the data now: we stopped the work, the client project is closed, or its data
    agreement ended.
    """
    return (
        project.stopped_at is not None
        or project.engagement.status != Engagement.Status.ACTIVE
        or lacks_agreement(project.engagement)
    )


def _check(engagement, *, name: str, double_share: int, pass_mark: int, open_to_interns: bool) -> dict:
    refuse_client_names(engagement, name)
    if open_to_interns and engagement.personal_data:
        raise StepRefused('This client project holds personal data, so interns cannot work on it.')
    return {
        'name': name, 'double_share': double_share, 'pass_mark': pass_mark, 'open_to_interns': open_to_interns,
    }


def _save(project: AnnotationProject) -> None:
    try:
        project.full_clean(exclude=['engagement', 'created_by'])
    except ValidationError as error:
        raise StepRefused(' '.join(error.messages)) from None
    project.save()


@step
def create_project(
    engagement: Engagement, *, name: str, kind: str, double_share: int = 100, pass_mark: int = 80,
    open_to_interns: bool = False, by, request=None,
) -> AnnotationProject:
    need(by, RUN, engagement.request, request=request)
    service_request = lock(engagement.request)
    engagement = Engagement.objects.get(pk=engagement.pk)
    engagement.request = service_request
    if engagement.status != Engagement.Status.ACTIVE:
        raise StepRefused('This client project is closed.')
    settings = _check(
        engagement, name=name, double_share=double_share, pass_mark=pass_mark, open_to_interns=open_to_interns
    )
    project = AnnotationProject(
        engagement=engagement, kind=kind, safeguard=safeguard_for(service_request.division), created_by=by, **settings
    )
    _save(project)
    record('project_created', project, by=by, request=request, kind=kind, safeguard=project.safeguard)
    return project


@step
def change_project(
    project: AnnotationProject, *, name: str, double_share: int, pass_mark: int, open_to_interns: bool, by,
    request=None,
) -> AnnotationProject:
    """The kind and the safeguard never change. A new share counts for batches that open later."""
    need(by, RUN, project, request=request)
    project = locked(project)
    settings = _check(
        project.engagement, name=name, double_share=double_share, pass_mark=pass_mark,
        open_to_interns=open_to_interns,
    )
    for field, value in settings.items():
        setattr(project, field, value)
    _save(project)
    record(
        'project_changed', project, by=by, request=request, double_share=double_share, pass_mark=pass_mark,
        open_to_interns=open_to_interns,
    )
    return project


@step
def stop(project: AnnotationProject, *, reason: str, by, request=None) -> AnnotationProject:
    """Nobody labels or decides from this moment, and nobody gets a picture. Everything that was saved stays."""
    need(by, RUN, project, request=request)
    project = locked(project)
    reason = ' '.join(reason.split())
    if not reason or len(reason) > 300:
        raise StepRefused('Write why the work stops, with 300 letters at most.')
    if project.stopped_at:
        raise StepRefused('This work is already stopped.')
    project.stopped_at, project.stopped_by, project.stop_reason = timezone.now(), by, reason
    project.save(update_fields=['stopped_at', 'stopped_by', 'stop_reason'])
    record('project_stopped', project, by=by, request=request)
    return project


@step
def go_on(project: AnnotationProject, *, by, request=None) -> AnnotationProject:
    need(by, RUN, project, request=request)
    project = locked(project)
    if not project.stopped_at:
        raise StepRefused('This work is not stopped.')
    project.stopped_at, project.stopped_by, project.stop_reason = None, None, ''
    project.save(update_fields=['stopped_at', 'stopped_by', 'stop_reason'])
    record('project_continued', project, by=by, request=request)
    working = Annotator.objects.filter(project=project, status=Annotator.Status.WORKING).values('person')
    tell_annotators(
        project, role_holders(LABEL, project).filter(pk__in=working), 'The work goes on', 'You can label again.'
    )
    return project


# ------------------------------------------------------------------------------ the team


def team(project: AnnotationProject):
    """The open roles of this project, for managers and coordinators."""
    return UserRoleAssignment.objects.not_ended().filter(
        scope_type='annotation', scope_id=str(project.pk), role__slug__in=TEAM_ROLES
    ).select_related('user', 'role').order_by('role__slug', 'user__full_name', 'user__email')


@step
def add_member(
    project: AnnotationProject, email: str, role: str, *, confirmed_name: str = '', by, request=None
) -> User:
    """
    Give somebody a role in this project, and refuse a role that the rules would not let them use.

    For a clinician ``confirmed_name`` is the full name of who confirms ``CLINICIAN_STATEMENT``.
    """
    need(by, GRANT_TEAM, project, request=request)
    project = locked(project)
    if role not in TEAM_ROLES:
        raise StepRefused('Choose one of the roles of this project.')
    confirmed_name = ' '.join(confirmed_name.split())
    if role == CLINICIAN and not 1 <= len(confirmed_name) <= 150:
        raise StepRefused('Confirm with your full name that this person is a clinician.')
    portals = [WORKSPACE]
    if role == ANNOTATOR and project.open_to_interns:
        portals.append(INTERNSHIPS)
    person = User.objects.filter(email__iexact=email, is_active=True, portal__in=portals).first()
    if person is None:
        raise StepRefused('There is no active account with this email address that can take this role.')
    if person.is_partner_only or is_client(person):
        raise StepRefused('This account belongs to a client, so it cannot join a team.')
    if role != ANNOTATOR and intern_state(person):
        raise StepRefused('An intern cannot check the work of others.')
    if team(project).filter(user=person).exists():
        raise StepRefused('This person already has a role in this project. End it first.')
    try:
        grant_role(person, role, project, by=by, request=request)
    except ValidationError as error:
        raise StepRefused(' '.join(error.messages)) from None
    forget_grants(person)
    if role == CLINICIAN:
        confirmation = ClinicianConfirmation.objects.create(
            project=project, clinician=person, statement=CLINICIAN_STATEMENT, confirmed_name=confirmed_name,
            confirmed_by=by,
        )
        record('clinician_confirmed', project, by=by, request=request, confirmation=str(confirmation.pk))
    if role == ANNOTATOR and not can(person, LABEL, project):
        # The grant is rolled back with the step.
        raise StepRefused(
            'This person cannot label here. They know the project from another role, or they are an intern without '
            'a running placement or in a project that is not open to interns.'
        )
    tell_annotators(
        project, [person], 'You can label in a project', 'Read the label guide first. Then a short test comes.'
    )
    return person


@step
def remove_member(project: AnnotationProject, person_id, *, by, request=None) -> None:
    need(by, GRANT_TEAM, project, request=request)
    try:
        grants = list(team(project).filter(user_id=person_id))
    except (ValueError, ValidationError):
        grants = []
    if not grants:
        raise StepRefused('This person is not on the team.')
    try:
        for grant in grants:
            end_grant(grant, by=by, request=request)
    except ValidationError as error:
        raise StepRefused(' '.join(error.messages)) from None
