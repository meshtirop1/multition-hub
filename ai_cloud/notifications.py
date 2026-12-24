"""
Messages to the people who can sign the gate that is open now.

They name the release and link to its page, nothing more: no evidence, no checksum and no client, because mail is not
private. They leave after the step is saved, so a message that fails stops nothing. ``gates.waiting_for`` finds the same
releases for the dashboard, also when a message was lost.
"""

from __future__ import annotations

from django.db import transaction
from django.urls import reverse

from accounts.access import can, role_holders
from ai_cloud.models import ModelRelease
from reminders.engine import absolute_url
from workspace.models import Notification, notify_user


def tell_signers(release) -> None:
    transaction.on_commit(lambda: _tell_signers(release.pk), robust=True)


def _tell_signers(release_id) -> None:
    from ai_cloud.gates import next_gate
    from services.tasks import send_email

    release = ModelRelease.objects.select_related('package__division').get(pk=release_id)
    rule = next_gate(release)
    if rule is None:
        return
    title = f'An AI release waits for your signature ({release})'
    text = f'It is your turn to sign the gate "{rule.name}".'
    path = reverse('ai_cloud:release', kwargs={'pk': release.pk})
    people = [person for person in role_holders(rule.action, release) if can(person, rule.action, release)]
    for person in people:
        notify_user(person, title=title[:180], body=text, category=Notification.Category.TASK, link_url=path)
    for address in sorted({person.email.lower() for person in people if person.email}):
        # Each on its own, so that one address that fails does not keep the message from the others.
        transaction.on_commit(lambda to=address: send_email.delay(to, title, text, absolute_url(path)), robust=True)
