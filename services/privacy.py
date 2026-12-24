"""What the services app holds about one person, for privacy requests (``security_ops.privacy``)."""

from __future__ import annotations

from django.db.models import Q

from services.models import Message, Quote, ServiceRequest


def requests_of(email: str, user=None):
    rule = Q(contact_email__iexact=email)
    if user is not None:
        rule |= Q(requester=user)
    return ServiceRequest.objects.filter(rule)


def messages_of(user):
    return Message.objects.filter(author=user) if user is not None else Message.objects.none()


def never_opened(requests):
    """Requests from the public form that no client organization was connected to. Nobody else needs them."""
    return requests.filter(organization__isnull=True)


def delete_never_opened(requests) -> None:
    ids = list(never_opened(requests).values_list('pk', flat=True))
    Message.objects.filter(request__in=ids).delete()
    Quote.objects.filter(request__in=ids).delete()
    ServiceRequest.objects.filter(pk__in=ids).delete()


def anonymize(requests, email: str) -> None:
    """The work belongs to the client organization, so it stays without the name of the person."""
    requests.update(contact_name='Erased person', contact_email=email)
