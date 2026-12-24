"""
Which conversations exist and who may open them.

``chat`` knows no internship and no paper. Each portal registers one ``Channel`` when it starts, and the channel
answers every question about access from the records of that portal, each time it is asked. Nothing here keeps a list
of members, because such a list could be out of date.
"""

from __future__ import annotations

from dataclasses import dataclass

from django.core.exceptions import ImproperlyConfigured
from django.db.models import Q, QuerySet
from django.db.models.signals import post_delete


ONLY_READS = 'You can read this conversation, but you are not part of it, so you cannot write here.'


@dataclass(frozen=True)
class Seat:
    """The place of one person in one conversation, as it is at this moment."""

    channel: Channel
    person: object
    record: object
    is_open: bool
    title: str
    text: str
    back_url: str
    back_label: str
    # Shown beside the field for a new message.
    hints: tuple[str, ...] = ()
    # Gets in because of a general right, such as superuser. That is recorded, and nothing is unread for them.
    passing_by: bool = False

    @property
    def why_silent(self) -> str:
        """Why this person cannot write here now. Empty when they can."""
        if not self.is_open:
            return self.channel.closed_text
        return ONLY_READS if self.passing_by else ''


@dataclass(frozen=True)
class Heading:
    title: str
    text: str = ''


class Channel:
    """The conversations of one portal. One record, such as an enrollment, has one conversation."""

    portal: str
    model: type
    # The template around the pages, and the start of the subject of an email.
    frame: str
    mail_prefix: str
    # How the audit log names these events. The portal decides who may read them.
    audit_action: str
    audit_type: str
    closed_text: str
    open_rule: Q

    def seat(self, person, record_id) -> Seat | None:
        """The place of this person, or None when the conversation is not for them."""
        raise NotImplementedError

    def mine(self, person) -> QuerySet:
        """The records whose conversation belongs in the list and in the unread number of this person."""
        raise NotImplementedError

    def heading(self, person, record) -> Heading:
        """One row of the list. It must not need a query."""
        raise NotImplementedError

    def writer(self, viewer, record, author) -> str:
        """How ``viewer`` sees the author of a message of somebody else. ``author`` is None for a deleted account."""
        raise NotImplementedError

    def audience(self, record) -> list:
        """Who gets an email about a message they have not read. Only people who may open the conversation now."""
        raise NotImplementedError

    def mail_topic(self, record) -> str:
        """What an email calls the conversation. Mail is not private, so no names and no titles."""
        raise NotImplementedError

    def audit_details(self, record) -> dict:
        raise NotImplementedError

    def menu(self, person) -> dict:
        """What the frame of the portal needs for its menu."""
        raise NotImplementedError


channels: dict[str, Channel] = {}


def register_channel(channel: Channel) -> None:
    if channel.portal in channels:
        raise ImproperlyConfigured(f'The portal "{channel.portal}" already has its conversations.')
    channels[channel.portal] = channel
    post_delete.connect(_forget_record, sender=channel.model, dispatch_uid=f'chat:{channel.portal}')


def _forget_record(sender, instance, **kwargs) -> None:
    """Without its record nobody could open a conversation any more, so it goes as well."""
    from chat.models import Conversation

    for channel in channels.values():
        if channel.model is sender:
            Conversation.objects.filter(portal=channel.portal, record_id=instance.pk).delete()
