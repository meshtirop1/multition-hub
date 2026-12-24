"""
Who may do what with paid work. Registered with ``accounts.role_registry`` when the app starts.

Every question is asked about the request, a quote or an offering, never about the project itself: a project
is only the place where team roles are granted. Clients and staff have separate actions, so no role can mix
them, and somebody who belongs to a client never counts as staff for the work of that client.
"""

from __future__ import annotations

from functools import wraps

from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Q
from django.http import Http404

from accounts.access import EVERYTHING, can, live_grants
from accounts.audit import log_audit_event
from accounts.models import AuditEvent
from accounts.role_registry import roles_with

# Multition's side.
OPEN_WORK = 'services.open_work'
HANDLE_REQUEST = 'services.handle_request'
WRITE_QUOTE = 'services.write_quote'
APPROVE_QUOTE = 'services.approve_quote'
RUN_PROJECT = 'services.run_project'
WORK_ON_PROJECT = 'services.work_on_project'
SEE_MONEY = 'services.see_money'
MANAGE_INVOICES = 'services.manage_invoices'
MANAGE_OFFERINGS = 'services.manage_offerings'
GRANT_ROLES = 'services.grant_roles'
# No role holds this one, so only a superuser can appoint finance officers and client owners by hand.
APPOINT = 'services.appoint'

# The client's side.
OPEN_SPACE = 'services.open_space'
TAKE_PART = 'services.take_part'
DECIDE = 'services.decide'
CLIENT_MONEY = 'services.client_money'
GRANT_REVIEWER = 'services.grant_client_reviewer'

CLIENT_ACTIONS = {OPEN_SPACE, TAKE_PART, DECIDE, CLIENT_MONEY}

COORDINATOR = 'service-coordinator'
FINANCE = 'service-finance'
PROJECT_MEMBER = 'project-member'
CLIENT_OWNER = 'client-owner'
CLIENT_REVIEWER = 'client-reviewer'
CLIENT_ROLES = {CLIENT_OWNER, CLIENT_REVIEWER}


def ids_with(person, action: str, kind: str) -> set[str]:
    """The ids of the places of one kind where the person holds a role with this action."""
    slugs = roles_with(action)
    return {grant.scope_id for grant in live_grants(person) if grant.scope_type == kind and grant.role.slug in slugs}


def _own_organizations(person) -> set[str]:
    return {
        grant.scope_id for grant in live_grants(person)
        if grant.scope_type == 'client' and grant.role.slug in CLIENT_ROLES
    }


def is_client(person) -> bool:
    return bool(person.is_authenticated and person.is_active and _own_organizations(person))


def conflict(person, path: str = '') -> Q:
    """Work a person asked for themselves, or that belongs to a client they act for."""
    rule = Q(**{f'{path}requester': person})
    email = (getattr(person, 'email', '') or '').strip()
    if email:
        rule |= Q(**{f'{path}contact_email__iexact': email})
    organizations = _own_organizations(person)
    if organizations:
        rule |= Q(**{f'{path}organization__in': organizations})
    return rule


def _client_rows(person, action: str, path: str = '') -> Q | None:
    organizations = ids_with(person, action, 'client')
    if not organizations:
        return None
    return Q(**{f'{path}organization__in': organizations, f'{path}organization__is_active': True})


def request_limits(person, action):
    # Client actions come only from a client role, never from superuser status.
    return EVERYTHING if action in CLIENT_ACTIONS else conflict(person)


def engagement_limits(person, action):
    return EVERYTHING if action in CLIENT_ACTIONS else conflict(person, 'request__')


def request_own(person, action):
    if action in CLIENT_ACTIONS:
        return _client_rows(person, action)
    projects = ids_with(person, action, 'project')
    return Q(engagement__in=projects) & ~conflict(person) if projects else None


def quote_limits(person, action):
    if action in CLIENT_ACTIONS:
        return EVERYTHING
    rule = conflict(person, 'request__')
    if action == APPROVE_QUOTE:
        rule |= Q(writers=person) | Q(submitted_by=person)
    return rule


def quote_own(person, action):
    """A client sees a quote once it has been sent, and never a draft."""
    if action not in CLIENT_ACTIONS:
        return None
    rows = _client_rows(person, action, 'request__')
    return rows & Q(sent_at__isnull=False) if rows else None


def register() -> None:
    from accounts.role_catalogue import DIVISION_MANAGER
    from accounts.role_registry import (
        extend_role,
        register_actions,
        register_place,
        register_role,
        register_subject,
    )
    from services import models

    register_place(
        'project',
        label='Client project',
        model=models.Engagement,
        parent='division',
        parent_path='request__division',
        limits=engagement_limits,
    )
    register_subject(
        models.ServiceRequest, path='division', place='division', limits=request_limits, own=request_own
    )
    register_subject(models.Quote, path='request__division', place='division', limits=quote_limits, own=quote_own)
    register_subject(models.ServiceOffering, path='division', place='division')
    for model, path in (
        (models.Message, 'request'),
        (models.ProjectFile, 'engagement__request'),
        (models.ServiceInvoice, 'engagement__request'),
    ):
        register_subject(model, path=path, same_as=models.ServiceRequest)

    register_actions('services', {
        OPEN_WORK: 'Open requests and projects, with their messages and files.',
        HANDLE_REQUEST: 'Take, decline and discuss requests, and open the client space.',
        WRITE_QUOTE: 'Write quotes and submit them for approval.',
        APPROVE_QUOTE: 'Approve quotes that somebody else wrote.',
        RUN_PROJECT: 'Record data agreements, add change rounds, cancel projects and end their team roles.',
        WORK_ON_PROJECT: 'Deliver milestones, send messages and share files.',
        SEE_MONEY: 'See the quotes and invoices of requests, without messages or files.',
        MANAGE_INVOICES: 'Record bank payments and cancel invoices.',
        MANAGE_OFFERINGS: 'Add, change and switch off the services a division sells.',
        GRANT_ROLES: 'Grant the roles for the services of a division.',
        APPOINT: 'Appoint finance officers for services, and more owners of a client.',
        OPEN_SPACE: 'Client: open the requests and projects of the own organization.',
        TAKE_PART: 'Client: send messages and files.',
        DECIDE: 'Client: ask for work, accept quotes, and accept or return deliveries.',
        CLIENT_MONEY: 'Client: see quotes and invoices, and pay.',
        GRANT_REVIEWER: 'Client: add and remove the reviewers of the own organization.',
    })

    staff = {OPEN_WORK, HANDLE_REQUEST, WRITE_QUOTE, SEE_MONEY, WORK_ON_PROJECT, RUN_PROJECT}
    extend_role(DIVISION_MANAGER, staff | {APPROVE_QUOTE, MANAGE_OFFERINGS, GRANT_ROLES})
    register_role(
        COORDINATOR,
        name='Service coordinator',
        description='Handles requests, writes quotes and runs the client projects of a division. Approves no quotes.',
        places=('division',),
        actions=staff,
        grant_action=GRANT_ROLES,
    )
    register_role(
        FINANCE,
        name='Finance officer for services',
        description=(
            'Approves quotes that others wrote and looks after invoices. Sees no messages and no client files.'
        ),
        places=('division', 'group'),
        actions={SEE_MONEY, APPROVE_QUOTE, MANAGE_INVOICES},
        grant_action=APPOINT,
    )
    register_role(
        PROJECT_MEMBER,
        name='Project member',
        description='Works on one client project: deliveries, messages and files. Sees no prices.',
        places=('project',),
        actions={OPEN_WORK, WORK_ON_PROJECT},
        grant_action=GRANT_ROLES,
    )
    register_role(
        CLIENT_OWNER,
        name='Client owner',
        description=(
            'Decides for a client: asks for work, accepts quotes and deliveries, pays invoices, and adds reviewers.'
        ),
        places=('client',),
        actions=CLIENT_ACTIONS | {GRANT_REVIEWER},
        grant_action=APPOINT,
        outside=True,
    )
    register_role(
        CLIENT_REVIEWER,
        name='Client reviewer',
        description='Follows the projects of a client and sends messages and files. Sees no prices.',
        places=('client',),
        actions={OPEN_SPACE, TAKE_PART},
        grant_action=GRANT_REVIEWER,
        outside=True,
    )


# ------------------------------------------------------------------------------ asking


class Refused(PermissionDenied):
    """Carries what to record, because the transaction of the refused step is rolled back."""

    def __init__(self, details: dict):
        super().__init__('You do not have permission to do this.')
        self.details = details


def need(by, action: str, record, *, request=None) -> None:
    """
    Refuse unless ``by`` may do ``action`` to ``record``. Every step function calls this first.

    Each time a superuser gets in only because they are a superuser, that is recorded.
    """
    details = {
        'resource_type': record._meta.model_name, 'resource_id': str(record.pk), 'actor': by, 'request': request,
        'metadata': {'action': action},
    }
    if not can(by, action, record):
        raise Refused({'action': f'permission.denied.{action}', 'outcome': AuditEvent.Outcome.DENIED, **details})
    if by.is_superuser and not can(by, action, record, superuser_counts=False):
        log_audit_event(action='superuser.opened', **details)


def step(function):
    """
    A step of the work: all of it is saved, or nothing. A refusal is recorded after the rollback.
    """

    @wraps(function)
    def _wrapped(*args, **kwargs):
        try:
            with transaction.atomic():
                return function(*args, **kwargs)
        except Refused as refusal:
            log_audit_event(**refusal.details)
            raise

    return _wrapped


def find(request, actions, queryset, **lookup):
    """
    The one row the signed-in person may open under at least one of ``actions``, or "not found".

    The answer is the same for a row that does not exist and for one of somebody else. The attempt on
    somebody else's row is recorded.
    """
    record = queryset.filter(**lookup).first()
    if record is None:
        raise Http404
    for action in actions:
        if can(request.user, action, record):
            need(request.user, action, record, request=request)
            return record
    log_audit_event(
        action=f'permission.denied.{actions[0]}', resource_type=record._meta.model_name, resource_id=str(record.pk),
        outcome=AuditEvent.Outcome.DENIED, request=request, metadata={'path': request.path},
    )
    raise Http404

