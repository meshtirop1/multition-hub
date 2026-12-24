"""
Conversations and their messages.

A conversation names its record by portal and id, so this app depends on neither portal. Who may read it is asked from
``chat.channels`` every time. These models are left out of the admin on purpose: a list of conversations would tell an
editor who wrote a paper that somebody reviews it.
"""

from __future__ import annotations

from django.conf import settings
from django.db import models
from django.utils import timezone


class Conversation(models.Model):
    """The row appears with the first message."""

    portal = models.CharField(max_length=20)
    record_id = models.UUIDField()
    # The number of the newest message. Changing it locks the row, so numbers appear in their order.
    last_number = models.PositiveIntegerField(default=0)
    last_message_at = models.DateTimeField(null=True, blank=True, db_index=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['portal', 'record_id'], name='chat_one_for_each_record')]


class Message(models.Model):
    conversation = models.ForeignKey(Conversation, on_delete=models.CASCADE, db_index=False, related_name='messages')
    number = models.PositiveIntegerField()
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, db_index=False, related_name='chat_messages'
    )
    # Empty once the message is taken back.
    body = models.TextField(blank=True)
    # Made by the page. The same message sent twice has the same key.
    client_key = models.UUIDField()
    created_at = models.DateTimeField(default=timezone.now, db_index=True)
    removed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['conversation', 'number']
        constraints = [
            models.UniqueConstraint(fields=['conversation', 'number'], name='chat_message_number'),
            models.UniqueConstraint(fields=['conversation', 'author', 'client_key'], name='chat_message_sent_once'),
        ]
        indexes = [models.Index(fields=['author', 'created_at'], name='chat_message_author_idx')]


class ReadMark(models.Model):
    """How far one person has read, and up to which message they had an email. It gives no access."""

    conversation = models.ForeignKey(Conversation, on_delete=models.CASCADE, db_index=False, related_name='marks')
    person = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='+')
    read_until = models.PositiveIntegerField(default=0)
    mailed_until = models.PositiveIntegerField(default=0)
    mailed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['conversation', 'person'], name='chat_one_mark_each')]
