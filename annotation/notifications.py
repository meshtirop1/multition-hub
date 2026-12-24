"""
Messages about annotation work, in the workspace or the internship portal and by email.

They name the annotation project and nothing else: no client, no annotator and no item.
"""

from __future__ import annotations

from django.db import transaction
from django.urls import reverse

from accounts.access import can, role_holders
from accounts.audit import log_audit_event
from accounts.portals import INTERNSHIPS
from reminders.engine import absolute_url
from workspace.models import Notification, notify_user


def _send(person, title: str, text: str, path: str) -> None:
    from services.tasks import send_email

    if person.portal == INTERNSHIPS:
        # This account cannot open the workspace, so the message waits in its own portal.
        from internships.models import InternshipNotification

        InternshipNotification.objects.create(
            recipient=person, event_type='labelling', subject=title, body=text, target_url=path
        )
    else:
        notify_user(person, title=title, body=text, category=Notification.Category.SYSTEM, link_url=path)
    link = absolute_url(path) if path else ''
    transaction.on_commit(lambda: send_email.delay(person.email, title, text, link), robust=True)


def tell(project, action: str, subject: str, text: str) -> None:
    """Everybody whose role for this project allows ``action``."""
    from annotation.access_rules import CHECK

    path = reverse('checking:project' if action == CHECK else 'annotation:project', args=[project.pk])
    for person in role_holders(action, project):
        if can(person, action, project):
            _send(person, f'{subject} ({project.name})', text, path)


def tell_annotators(project, people, subject: str, text: str) -> None:
    """These people, with a link to the project in the portal of each of them."""
    from annotation.access_rules import LABEL

    for person in people:
        if can(person, LABEL, project):
            portal = 'intern_labelling' if person.portal == INTERNSHIPS else 'labelling'
            path = reverse('labelling:screen', args=[project.pk], current_app=portal)
            _send(person, f'{subject} ({project.name})', text, path)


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
