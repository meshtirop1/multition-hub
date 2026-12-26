import ipaddress

from django.conf import settings

from accounts.middleware import get_current_request_id
from accounts.models import AuditEvent


def _valid_ip(value) -> str | None:
    try:
        address = ipaddress.ip_address((value or '').strip())
    except ValueError:
        return None
    # A zone such as fe80::1%eth0 only means something on one machine, and PostgreSQL cannot store it.
    return None if getattr(address, 'scope_id', None) else str(address)


def get_client_ip(request):
    """
    The caller's address, or None when it is unknown.

    Each proxy adds the address it was called from to the right of X-Forwarded-For. Anything further left
    came with the request and can be made up, so only the last TRUSTED_PROXY_COUNT values count.
    """
    if request is None:
        return None
    proxies = settings.TRUSTED_PROXY_COUNT
    if proxies > 0:
        forwarded = request.META.get('HTTP_X_FORWARDED_FOR', '').split(',')
        if len(forwarded) >= proxies:
            address = _valid_ip(forwarded[-proxies])
            if address:
                return address
    return _valid_ip(request.META.get('REMOTE_ADDR'))


def client_network(request) -> str:
    """The caller, for counting. With IPv6 a home or an office has a whole /64 of addresses, so those count together."""
    address = get_client_ip(request) or 'unknown'
    if ':' not in address:
        return address
    ipv4 = ipaddress.ip_address(address).ipv4_mapped
    return str(ipv4 or ipaddress.ip_network((address, 64), strict=False))


_hidden_events = []


def hide_events(rule) -> None:
    """``rule(person)`` returns a ``Q`` with the events this person must not see, such as who reviews their paper."""
    if rule not in _hidden_events:
        _hidden_events.append(rule)


def events_visible_to(person):
    """Audit events for a page. Being allowed to read the log does not lift a conflict of interest."""
    events = AuditEvent.objects.all()
    for rule in _hidden_events:
        # By key, because an event without an actor or a detail would drop out of a plain exclude.
        events = events.exclude(pk__in=AuditEvent.objects.filter(rule(person)).values('pk'))
    return events


def log_audit_event(
    *,
    action: str,
    resource_type: str,
    resource_id: str = '',
    actor=None,
    actor_email: str = '',
    outcome: str = AuditEvent.Outcome.SUCCESS,
    request=None,
    metadata: dict | None = None,
):
    """Record a security or operational audit event without storing sensitive payloads."""
    resolved_actor = actor
    if resolved_actor is None and request is not None:
        user = getattr(request, 'user', None)
        if user is not None and user.is_authenticated:
            resolved_actor = user

    resolved_email = actor_email or (resolved_actor.email if resolved_actor else '')
    request_id = getattr(request, 'request_id', '') or get_current_request_id()

    from security_ops.dlp import sanitize_metadata

    cleaned_metadata = sanitize_metadata(metadata or {})

    return AuditEvent.objects.create(
        actor=resolved_actor,
        actor_email=resolved_email,
        action=action,
        resource_type=resource_type,
        resource_id=str(resource_id) if resource_id else '',
        outcome=outcome,
        request_id=request_id,
        ip_address=get_client_ip(request),
        metadata=cleaned_metadata,
    )
