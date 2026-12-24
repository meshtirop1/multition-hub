"""
Emails about each step.

An email names the reference and links to the page, nothing more: no names of files, prices, messages or
descriptions, because mail is not private. It leaves after the step is saved, on the default queue.
"""

from __future__ import annotations

from django.db import transaction
from django.urls import reverse

from accounts.access import can, role_holders
from accounts.audit import log_audit_event
from accounts.models import User, UserRoleAssignment
from accounts.role_registry import roles_with
from reminders.engine import absolute_url
from services.access_rules import OPEN_SPACE
from workspace.models import Notification, notify_user


def _send(addresses, subject: str, text: str, path: str) -> None:
    from services.tasks import send_email

    link = absolute_url(path) if path else ''
    for address in sorted({address.lower() for address in addresses if address}):
        transaction.on_commit(lambda to=address: send_email.delay(to, subject, text, link), robust=True)


def client_people(service_request, action: str = OPEN_SPACE):
    """Active people who hold a client role with this action for the organization of the request."""
    if service_request.organization_id is None:
        return User.objects.none()
    grants = UserRoleAssignment.objects.live().filter(
        scope_type='client', scope_id=str(service_request.organization_id), role__slug__in=roles_with(action)
    )
    return User.objects.filter(is_active=True, pk__in=grants.values('user'))


def tell_client(service_request, subject: str, text: str, *, action: str = OPEN_SPACE, path: str = '') -> None:
    path = path or reverse('partner_portal:service_request', kwargs={'pk': service_request.pk})
    addresses = client_people(service_request, action).values_list('email', flat=True)
    _send(addresses, f'{subject} ({service_request.reference})', text, path)


def tell_staff(service_request, action: str, subject: str, text: str, *, record=None, path: str = '') -> None:
    """Everybody who may do ``action`` hears about it by email and in the workspace, except people it may not involve."""
    record = record or service_request
    # A project also has a team; its place leads on to the division and the group.
    project = getattr(service_request, 'engagement', None) if record == service_request else None
    path = path or reverse('services:request', kwargs={'pk': service_request.pk})
    title = f'{subject} ({service_request.reference})'
    people = [person for person in role_holders(action, project or record) if can(person, action, record)]
    for person in people:
        notify_user(person, title=title, body=text, category=Notification.Category.SYSTEM, link_url=path)
    _send([person.email for person in people], title, text, path)


def tell_requester(service_request, subject: str, text: str) -> None:
    """The person who sent the public form, who may have no account yet."""
    _send([service_request.contact_email], f'{subject} ({service_request.reference})', text, '')


def record(step: str, service_request, *, by=None, request=None, **details) -> None:
    """The audit entry of one step. Details are ids, numbers and statuses, never text somebody wrote."""
    log_audit_event(
        action=f'services.{step}', resource_type='service_request', resource_id=str(service_request.pk), actor=by,
        request=request, metadata={'reference': service_request.reference, **details},
    )

