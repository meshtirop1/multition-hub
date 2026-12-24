"""What the chat holds about one person (``security_ops.privacy``), and how long it keeps messages."""

from __future__ import annotations

from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from chat.models import Conversation, Message, ReadMark


def messages_of(user):
    """Only what the person wrote. The messages of others would show, for example, which editor answered."""
    return Message.objects.filter(author=user) if user is not None else Message.objects.none()


def written_by(user):
    """Messages that still have a text."""
    return messages_of(user).filter(removed_at__isnull=True)


def erase(user) -> None:
    """The words go. The empty place stays, so that the answers of others still make sense."""
    written_by(user).update(body='', removed_at=timezone.now())
    if user is not None:
        ReadMark.objects.filter(person=user).delete()


def delete_old_messages(*, dry_run: bool = False) -> int:
    """Delete what is older than ``CHAT_RETENTION_DAYS``. With 0 days nothing is ever deleted."""
    if settings.CHAT_RETENTION_DAYS <= 0:
        return 0
    cutoff = timezone.now() - timedelta(days=settings.CHAT_RETENTION_DAYS)
    old = Message.objects.filter(created_at__lt=cutoff)
    if dry_run:
        return old.count()
    with transaction.atomic():
        count, _ = old.delete()
        Conversation.objects.filter(last_message_at__lt=cutoff).delete()
    return count
