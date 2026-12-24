"""
Reading and writing messages.

Every function takes a ``Seat``, which ``enter`` hands out after the portal has checked the person. A seat is made for
one request and never kept.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Count, F, IntegerField, OuterRef, Q, QuerySet, Subquery
from django.db.models.functions import Coalesce
from django.utils import timezone

from accounts.audit import log_audit_event
from accounts.models import AuditEvent
from chat.channels import Seat, channels
from chat.models import Conversation, Message, ReadMark
from security_ops.dlp import scan_text_for_phi

LONGEST = 4000
PAGE_SIZE = 50
TAKE_BACK_WITHIN = timedelta(minutes=15)
# A page that stays open also learns that one of the latest messages was taken back.
LOOK_BACK = 200
LARGEST_NUMBER = 2**31 - 1


class ChatRefused(Exception):
    """The message is safe to show to the person."""

    status = 400


class TooFast(ChatRefused):
    status = 429


class Ended(ChatRefused):
    status = 409


def enter(portal: str, person, record_id: UUID, *, request=None) -> Seat | None:
    """
    The place of the person in this conversation, or None.

    A refusal is recorded in the same words whether the conversation exists or not. People can see their own events,
    so a difference would tell an editor who wrote the paper that somebody reviews it.
    """
    channel = channels[portal]
    seat = channel.seat(person, record_id)
    if seat is None:
        log_audit_event(
            action=f'{channel.audit_action}.refused',
            resource_type=channel.audit_type,
            resource_id=str(record_id),
            actor=person,
            outcome=AuditEvent.Outcome.DENIED,
            request=request,
        )
    return seat


def record_visit(seat: Seat, request) -> None:
    """Somebody who is not part of the conversation was shown its messages."""
    if seat.passing_by:
        _record(seat, 'opened_by_other', request)


def _record(seat: Seat, step: str, request, **details) -> None:
    log_audit_event(
        action=f'{seat.channel.audit_action}.{step}',
        resource_type=seat.channel.audit_type,
        resource_id=str(seat.record.pk),
        actor=seat.person,
        request=request,
        metadata={**seat.channel.audit_details(seat.record), **details},
    )


# Reading ---------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Line:
    """One message as this person sees it. It holds no id of its author."""

    number: int
    writer: str
    mine: bool
    body: str
    at: datetime
    removed: bool
    can_take_back: bool


def _messages(seat: Seat) -> QuerySet:
    return Message.objects.filter(
        conversation__portal=seat.channel.portal, conversation__record_id=seat.record.pk
    ).select_related('author')


def _line(seat: Seat, message: Message) -> Line:
    mine = message.author_id == seat.person.pk
    removed = message.removed_at is not None
    return Line(
        number=message.number,
        writer='You' if mine else seat.channel.writer(seat.person, seat.record, message.author),
        mine=mine,
        body='' if removed else message.body,
        at=message.created_at,
        removed=removed,
        can_take_back=mine and not removed and seat.is_open and message.created_at > timezone.now() - TAKE_BACK_WITHIN,
    )


def latest(seat: Seat, *, before: int = 0) -> tuple[list[Line], bool]:
    """The newest messages, or those before a number, and whether there are older ones."""
    rows = _messages(seat).order_by('-number')
    if before:
        rows = rows.filter(number__lt=before)
    rows = list(rows[:PAGE_SIZE + 1])
    shown = rows[:PAGE_SIZE][::-1]
    if shown and not before:
        _mark_read(seat, shown[-1])
    return [_line(seat, message) for message in shown], len(rows) > PAGE_SIZE


def news(seat: Seat, after: int) -> tuple[list[Line], int, bool]:
    """
    Messages after a number, and the latest that were taken back.

    Also returns the number to ask after next time, and whether there is more to fetch at once.
    """
    most = LOOK_BACK + PAGE_SIZE
    rows = list(_messages(seat).filter(
        Q(number__gt=after) | Q(removed_at__isnull=False, number__gt=after - LOOK_BACK)
    ).order_by('number')[:most])
    last = after
    if rows and rows[-1].number > after:
        last = rows[-1].number
        _mark_read(seat, rows[-1])
    return [_line(seat, message) for message in rows], last, len(rows) == most


def _mark_read(seat: Seat, message: Message) -> None:
    if seat.passing_by:
        return
    marks = ReadMark.objects.filter(conversation=message.conversation_id, person=seat.person)
    if marks.filter(read_until__lt=message.number).update(read_until=message.number) or marks.exists():
        return
    ReadMark.objects.bulk_create(
        [ReadMark(conversation_id=message.conversation_id, person=seat.person, read_until=message.number)],
        ignore_conflicts=True,
    )


def _unread(portal: str, person) -> QuerySet:
    """Messages of others that the person has not seen, in every conversation of the portal. Narrow it to theirs."""
    seen = ReadMark.objects.filter(conversation=OuterRef('conversation'), person=person).values('read_until')
    return Message.objects.filter(conversation__portal=portal, removed_at__isnull=True).exclude(author=person).filter(
        number__gt=Coalesce(Subquery(seen[:1]), 0)
    ).order_by()


def unread_total(portal: str, person) -> int:
    """For the menu: one query for all conversations of the person."""
    mine = channels[portal].mine(person).order_by().values('pk')
    return _unread(portal, person).filter(conversation__record_id__in=mine).count()


def conversations_of(portal: str, person) -> QuerySet:
    """The records of the person with ``last_at`` and ``unread``. A closed one without messages is left out."""
    channel = channels[portal]
    own = Conversation.objects.filter(portal=portal, record_id=OuterRef('pk'))
    unread = _unread(portal, person).filter(conversation__record_id=OuterRef('pk')).values('conversation')
    return channel.mine(person).annotate(
        last_at=Subquery(own.values('last_message_at')[:1]),
        unread=Coalesce(Subquery(unread.annotate(many=Count('pk')).values('many')[:1], output_field=IntegerField()), 0),
    ).filter(channel.open_rule | Q(last_at__isnull=False)).order_by(F('last_at').desc(nulls_last=True), '-pk')


# Writing ---------------------------------------------------------------------------------------------------------


def clean_body(text: str) -> str:
    # Browsers send a new line as two characters. It counts as one.
    body = (text or '').replace('\r\n', '\n').replace('\r', '\n').replace('\x00', '').strip()
    if not body:
        raise ChatRefused('Write a message first.')
    if len(body) > LONGEST:
        raise ChatRefused(f'A message can have {LONGEST:,} characters. This one has {len(body):,}.')
    if found := scan_text_for_phi(body):
        # Messages are not encrypted like files are, so records of patients and card numbers do not belong here.
        raise ChatRefused(f'The message seems to contain: {", ".join(match.label for match in found)}. Leave it out.')
    return body


def send(seat: Seat, text: str, key: UUID) -> Message:
    """Store a message once, however often the same one arrives."""
    body = clean_body(text)
    if sent := _sent_before(seat, body, key):
        return sent
    if not seat.is_open:
        raise Ended(seat.channel.closed_text)
    try:
        with transaction.atomic():
            conversation, _ = Conversation.objects.get_or_create(portal=seat.channel.portal, record_id=seat.record.pk)
            now = timezone.now()
            # The change locks the row: two messages at the same moment get their numbers one after the other.
            Conversation.objects.filter(pk=conversation.pk).update(last_number=F('last_number') + 1, last_message_at=now)
            conversation.refresh_from_db()
            lately = Message.objects.filter(author=seat.person, created_at__gt=now - timedelta(minutes=1)).count()
            if lately >= settings.CHAT_MESSAGES_PER_MINUTE:
                raise TooFast('You sent many messages in a short time. Wait a minute, then send this one again.')
            return Message.objects.create(
                conversation=conversation, number=conversation.last_number, author=seat.person, body=body,
                client_key=key, created_at=now,
            )
    except IntegrityError:
        # The same message arrived twice at the same moment, and the other one was first.
        if sent := _sent_before(seat, body, key):
            return sent
        raise


def _sent_before(seat: Seat, body: str, key: UUID) -> Message | None:
    sent = _messages(seat).filter(author=seat.person, client_key=key).first()
    if sent and sent.removed_at is None and sent.body != body:
        # Somebody went back in the browser and changed the text. Dropping it without a word would lose it.
        raise ChatRefused('This page had already sent another message. Your new text is below: send it again.')
    return sent


def take_back(seat: Seat, number: int, *, request=None) -> None:
    """Remove the text of an own message for good. The place stays, and the log keeps that it happened."""
    if not seat.is_open:
        raise Ended(seat.channel.closed_text)
    own = _messages(seat).filter(author=seat.person, number=number)
    removed = Message.objects.filter(
        pk__in=own.values('pk'), removed_at__isnull=True, created_at__gt=timezone.now() - TAKE_BACK_WITHIN
    ).update(body='', removed_at=timezone.now())
    if removed:
        _record(seat, 'message_taken_back', request, message=number)
    elif not own.filter(removed_at__isnull=False).exists():
        raise ChatRefused('You can take back your own message for 15 minutes. This one stays.')
