"""
Messages about annotation work, in the workspace and by email.

They name the annotation project and nothing else: no client, no annotator and no item.
"""

from __future__ import annotations

from django.db import transaction

from accounts.access import can, role_holders
from accounts.audit import log_audit_event
from workspace.models import Notification, notify_user


def tell(project, action: str, subject: str, text: str) -> None:
    """Everybody whose role for this project allows ``action``."""
    from services.tasks import send_email

    title = f'{subject} ({project.name})'
    for person in role_holders(action, project):
        if can(person, action, project):
            notify_user(person, title=title, body=text, category=Notification.Category.SYSTEM)
            transaction.on_commit(lambda to=person.email: send_email.delay(to, title, text), robust=True)


def record(step: str, project, *, by=None, request=None, **details) -> None:
    """
    The audit entry of one step. Details are ids, numbers and statuses, never text somebody wrote.

    What an annotator does with an item is not recorded here, because the label itself says who and when, and
    because people read the entries about themselves.
    """
    log_audit_event(
        action=f'annotation.{step}', resource_type='annotationproject', resource_id=str(project.pk), actor=by,
        request=request, metadata=details,
    )
