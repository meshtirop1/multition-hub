"""
Who may do what with annotation work. Registered with ``accounts.role_registry`` when the app starts.

There are three sides, and no action belongs to two of them:

- staff who run the project (``RUN``, ``GRANT_TEAM``): the rules of the services app count, so a person who
  belongs to the client has no rights here
- the people who label and check (``LABEL``, ``CHECK``, ``CHECK_CLINICAL``): only a role for this one project
  opens these, never superuser status, and only while the client project is active
- the client (``FOLLOW``, ``AGREE_GUIDE``)

Nobody labels in a project whose inside they know: staff who may open the client's work, checkers, and everyone
who held such a role for this project before. That keeps the client, the other answers and the hidden checks secret.
"""

from __future__ import annotations

from django.db.models import Q

from accounts.access import EVERYTHING, NOTHING, granted
from accounts.audit import hide_events
from accounts.models import UserRoleAssignment
from accounts.portals import INTERNSHIPS
from accounts.role_registry import roles_with
from services.access_rules import OPEN_WORK, SEE_MONEY, conflict, find, ids_with, need, step

__all__ = ['find', 'need', 'step']

RUN = 'annotation.run_project'
GRANT_TEAM = 'annotation.grant_team'
LABEL = 'annotation.label'
CHECK = 'annotation.check'
CHECK_CLINICAL = 'annotation.check_clinical'
FOLLOW = 'annotation.follow'
AGREE_GUIDE = 'annotation.agree_guide'

TEAM_ACTIONS = {LABEL, CHECK, CHECK_CLINICAL}
CLIENT_ACTIONS = {FOLLOW, AGREE_GUIDE}
# Whoever may do one of these knows the client, sees answers of others, or knows the hidden checks.
INSIDE = (RUN, CHECK, OPEN_WORK, SEE_MONEY)

ANNOTATOR = 'annotator'
CHECKER = 'annotation-checker'
CLINICIAN = 'annotation-clinician'
TEAM_ROLES = (ANNOTATOR, CHECKER, CLINICIAN)


def settle_action(project) -> str:
    """The action that decides an answer: for health data only a clinician does."""
    return CHECK_CLINICAL if project.needs_clinician else CHECK


# ------------------------------------------------------------------------------ interns


def intern_state(person) -> str:
    """'' for somebody who is no intern, 'working' during a placement, 'away' before, between and after."""
    from internships.models import InternshipEnrollment

    status = InternshipEnrollment.Status
    held = set(InternshipEnrollment.objects.filter(intern=person).values_list('status', flat=True))
    if held & {status.ACTIVE, status.COMPLETION_REQUESTED}:
        return 'working'
    if held & {status.ONBOARDING, status.PAUSED} or person.portal == INTERNSHIPS:
        return 'away'
    return ''


# ------------------------------------------------------------------------------ rules


def knew_the_inside(person, path: str = '') -> Q:
    """Projects where the person held an inside role before, for the annotation or for the client project."""
    slugs = set().union(*(roles_with(action) for action in INSIDE))
    held = UserRoleAssignment.objects.filter(
        user=person, role__slug__in=slugs, scope_type__in=('annotation', 'project')
    ).values_list('scope_type', 'scope_id')
    ids = {'annotation': set(), 'project': set()}
    for kind, pk in held:
        ids[kind].add(pk)
    return (
        Q(**{f'{path}created_by': person})
        | Q(**{f'{path}pk__in': ids['annotation']})
        | Q(**{f'{path}engagement__in': ids['project']})
    )


def _may_not_label(person, model, path: str) -> Q:
    rule = knew_the_inside(person, path)
    for action in INSIDE:
        inside = granted(person, action, model)
        if inside is not NOTHING:
            rule |= inside
    state = intern_state(person)
    if state:
        # Interns handle only data that is not personal, in projects that are marked for them.
        rule |= Q(**{f'{path}open_to_interns': False}) | Q(**{f'{path}engagement__personal_data': True})
    return rule


def _limits(path: str):
    def limits(person, action):
        if action in TEAM_ACTIONS | CLIENT_ACTIONS:
            return EVERYTHING  # Opened below, and by nothing else.
        return conflict(person, f'{path}engagement__request__')

    return limits


def _own(model_name: str, path: str):
    def own(person, action):
        from django.apps import apps

        if action in CLIENT_ACTIONS:
            clients = ids_with(person, action, 'client')
            organization = f'{path}engagement__request__organization'
            return Q(**{f'{organization}__in': clients, f'{organization}__is_active': True}) if clients else None
        if action not in TEAM_ACTIONS:
            return None
        model = apps.get_model('annotation', model_name)
        rule = granted(person, action, model)
        if rule is NOTHING:
            return None
        rule &= Q(**{f'{path}engagement__status': 'active'}) & ~conflict(person, f'{path}engagement__request__')
        if action == CHECK_CLINICAL:
            # Wherever the role was granted: it decides about health data only after somebody confirmed the person.
            confirmed = apps.get_model('annotation', 'ClinicianConfirmation').objects.filter(clinician=person)
            rule &= Q(**{f'{path}pk__in': confirmed.values('project')})
        if action == LABEL:
            if person.is_superuser or intern_state(person) == 'away':
                return None
            rule &= ~_may_not_label(person, model, path)
        return rule

    return own


_item_own = _own('Item', 'project__')


def item_own(person, action):
    """Checkers get only items they never had themselves. Annotators ask about their labels, and clients about batches."""
    if action == LABEL or action in CLIENT_ACTIONS:
        return None
    rule = _item_own(person, action)
    if rule is not None:
        from annotation.models import Label

        rule &= ~Q(pk__in=Label.objects.filter(annotator__person=person).values('item'))
    return rule


_guide_own = _own('LabelGuide', 'project__')


def guide_own(person, action):
    """The client sees a guide once it has been sent, and never a draft."""
    rule = _guide_own(person, action)
    return rule & Q(sent_at__isnull=False) if rule is not None and action in CLIENT_ACTIONS else rule


_result_own = _own('Result', 'project__')


def result_own(person, action):
    """The client sees a result once it was delivered. For annotators and checkers there is nothing here."""
    if action not in CLIENT_ACTIONS:
        return None
    rule = _result_own(person, action)
    return rule & Q(delivery__isnull=False) if rule is not None else None


def nothing_by_role(person, action):
    return EVERYTHING


_label_own = _own('Label', 'item__project__')


def label_own(person, action):
    """A label is open to the person who makes it, and to nobody else under any other action."""
    rule = _label_own(person, action) if action == LABEL else None
    return rule & Q(annotator__person=person) if rule is not None else None


_annotator_own = _own('Annotator', 'project__')


def annotator_own(person, action):
    """The own row for an annotator. A checker looks after all the others."""
    if action in CLIENT_ACTIONS:
        return None
    rule = _annotator_own(person, action)
    if rule is None:
        return None
    return rule & (Q(person=person) if action == LABEL else ~Q(person=person))


def hidden_audit_events(person) -> Q:
    """The log would tell annotators which items have a known answer, so they see only their own entries."""
    projects = UserRoleAssignment.objects.filter(
        user=person, scope_type='annotation', role__slug=ANNOTATOR
    ).values('scope_id')
    return Q(resource_type='annotationproject', resource_id__in=projects) & ~Q(actor=person)


def register() -> None:
    from accounts.role_catalogue import DIVISION_MANAGER
    from accounts.role_registry import (
        extend_role,
        register_actions,
        register_place,
        register_role,
        register_subject,
    )
    from annotation import models
    from services.access_rules import CLIENT_OWNER, CLIENT_REVIEWER, COORDINATOR

    register_place(
        'annotation', label='Annotation project', model=models.AnnotationProject, parent='project',
        parent_path='engagement', limits=_limits(''), own=_own('AnnotationProject', ''),
    )
    for model in (models.Batch, models.Agreement):
        register_subject(model, path='project', same_as=models.AnnotationProject)
    register_subject(
        models.LabelGuide, path='project', place='annotation', limits=_limits('project__'), own=guide_own
    )
    register_subject(
        models.Result, path='project', place='annotation', limits=_limits('project__'), own=result_own
    )
    register_subject(
        models.Item, path='project', place='annotation', limits=_limits('project__'), own=item_own
    )
    register_subject(
        models.Annotator, path='project', place='annotation', limits=_limits('project__'), own=annotator_own
    )
    register_subject(
        models.Label, path='item__project', place='annotation', limits=nothing_by_role, own=label_own
    )

    register_actions('annotation', {
        RUN: 'Set up annotation projects, their guides and batches, and follow the progress.',
        GRANT_TEAM: 'Choose the annotators, checkers and clinicians of an annotation project.',
        LABEL: 'Take the test and label the items the system assigns.',
        CHECK: 'Settle items that need a decision, set known answers and look after the quality.',
        CHECK_CLINICAL: 'Settle items and set known answers in projects with health data.',
        FOLLOW: 'Client: see the progress and the label guide.',
        AGREE_GUIDE: 'Client: agree to a label guide, or ask for changes.',
    })
    extend_role(COORDINATOR, {RUN})
    # A role that grants roles is itself given from one level higher. Coordinators are appointed by the
    # manager of the division, so choosing the team stays with the manager, as for project members.
    extend_role(DIVISION_MANAGER, {RUN, GRANT_TEAM})
    extend_role(CLIENT_OWNER, {FOLLOW, AGREE_GUIDE})
    extend_role(CLIENT_REVIEWER, {FOLLOW})
    register_role(
        ANNOTATOR,
        name='Annotator',
        description=(
            'Labels the items of one annotation project that the system assigns. Sees no client, no other '
            'annotator and no list of items.'
        ),
        places=('annotation',),
        actions={LABEL},
        grant_action=GRANT_TEAM,
    )
    register_role(
        CHECKER,
        name='Annotation checker',
        description=(
            'Settles disagreements in one annotation project and looks after the quality. Never checks own labels. '
            'With health data a clinician settles.'
        ),
        places=('annotation',),
        actions={CHECK},
        grant_action=GRANT_TEAM,
    )
    register_role(
        CLINICIAN,
        name='Annotation clinician',
        description='A checker who is a clinician, and settles the items of an annotation project with health data.',
        places=('annotation',),
        actions={CHECK, CHECK_CLINICAL},
        grant_action=GRANT_TEAM,
    )
    hide_events(hidden_audit_events)
