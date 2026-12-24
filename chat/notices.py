"""
Emails about messages that stay unread.

An email names the conversation by its number and links to the page. It never holds a word of the message or the name of
the person who wrote it, because mail is not private.
"""

from __future__ import annotations

from datetime import timedelta

from django.db.models import Q
from django.urls import reverse
from django.utils import timezone

from accounts.email import _deliver_email
from chat.channels import channels
from chat.models import Conversation, Message, ReadMark
from reminders.engine import absolute_url

UNREAD_FOR = timedelta(minutes=15)
ONE_EMAIL_EVERY = timedelta(hours=1)
# Older messages cause no email any more, for example when somebody becomes the supervisor later.
LOOK_BACK = timedelta(days=2)


def page_address(portal: str, name: str, *args) -> str:
    return reverse(f'chat:{name}', args=args, current_app=f'{portal}_chat')


def tell_about_unread() -> int:
    """Run every few minutes. Two runs at the same time send one email."""
    now = timezone.now()
    due = Message.objects.filter(
        removed_at__isnull=True, created_at__gte=now - LOOK_BACK, created_at__lte=now - UNREAD_FOR
    )
    sent = 0
    for conversation in Conversation.objects.filter(pk__in=due.order_by().values('conversation')).iterator():
        channel = channels[conversation.portal]
        record = channel.model._base_manager.filter(pk=conversation.record_id).first()
        if record is None:
            continue
        numbers = list(due.filter(conversation=conversation).values_list('number', 'author_id'))
        marks = {mark.person_id: mark for mark in ReadMark.objects.filter(conversation=conversation)}
        for person in channel.audience(record):
            newest = max((number for number, author in numbers if author != person.pk), default=0)
            sent += _tell(channel, conversation, record, person, marks.get(person.pk), newest, now)
    return sent


def _tell(channel, conversation, record, person, mark, newest: int, now) -> int:
    if not newest or (mark and newest <= max(mark.read_until, mark.mailed_until)):
        return 0
    if mark is None:
        ReadMark.objects.bulk_create([ReadMark(conversation=conversation, person=person)], ignore_conflicts=True)
        mark = ReadMark.objects.get(conversation=conversation, person=person)
    marks = ReadMark.objects.filter(pk=mark.pk)
    # One statement checks and claims, so a second run finds nothing to do.
    claimed = marks.filter(
        Q(mailed_at__isnull=True) | Q(mailed_at__lte=now - ONE_EMAIL_EVERY), read_until__lt=newest, mailed_until__lt=newest
    ).update(mailed_until=newest, mailed_at=now)
    if not claimed:
        return 0
    topic = channel.mail_topic(record)
    link = absolute_url(page_address(channel.portal, 'conversation', record.pk))
    if _deliver_email(
        subject=f'[{channel.mail_prefix}] Unread message: {topic}',
        body=(
            f'Hello {person.full_name or "there"},\n\n'
            f'There is an unread message for you: {topic}.\n\n'
            f'Sign in to read and answer it:\n{link}\n\n'
            'Please do not answer this email. Nobody in the conversation would see it.\n\n'
            '- Multition Health Tech'
        ),
        recipient_email=person.email,
        context_label='unread message',
    ):
        return 1
    # It did not leave. The next try is in an hour.
    marks.filter(mailed_until=newest).update(mailed_until=mark.mailed_until)
    return 0
