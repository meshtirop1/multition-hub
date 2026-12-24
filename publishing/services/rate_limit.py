"""
Cache-backed atomic burst rate limiter for Multition Academic Publishing heavy endpoints.

Protects manuscript submission, revision upload, author registration, login, and PDF generation
against traffic spikes and abuse without database write overhead. Uses Redis atomic INCR in
production and LocMemCache locally.
"""

from __future__ import annotations

import hashlib
import ipaddress

from django.conf import settings
from django.core.cache import cache
from django.http import HttpResponse

from accounts.audit import get_client_ip


def _client_fingerprint(request) -> str:
    if getattr(request, 'user', None) and request.user.is_authenticated:
        return f'u:{request.user.pk}'
    ip = get_client_ip(request) or 'unknown'
    return f'ip:{hashlib.sha256(ip.encode("utf-8")).hexdigest()[:16]}'


def _address_fingerprint(request) -> str:
    """One internet connection. With IPv6 a home or an office has a whole /64 of addresses, so those count together."""
    address = get_client_ip(request) or 'unknown'
    if ':' in address:
        ipv4 = ipaddress.ip_address(address).ipv4_mapped
        address = str(ipv4 or ipaddress.ip_network((address, 64), strict=False))
    return f'ip:{hashlib.sha256(address.encode("utf-8")).hexdigest()[:16]}'


def check_rate_limit(
    request, *, scope: str, limit: int, window_seconds: int, by_address: bool = False
) -> tuple[bool, int]:
    """
    Atomically increment a cache-backed request counter for (scope, client).
    Returns (is_allowed, retry_after_seconds).

    Somebody who signed in is counted by account. With ``by_address`` everybody is counted by address, for pages
    where a second account must not give more tries.
    """
    if getattr(settings, 'PUBLISHING_RATE_LIMITS_DISABLED', False):
        return True, 0

    client = _address_fingerprint(request) if by_address else _client_fingerprint(request)
    key = f'pub:rl:{scope}:{client}'
    added = cache.add(key, 1, timeout=window_seconds)
    if added:
        return True, 0
    try:
        count = cache.incr(key)
    except ValueError:
        cache.set(key, 1, timeout=window_seconds)
        return True, 0

    if count > limit:
        return False, window_seconds
    return True, 0


def rate_limit_exceeded_response(message: str, retry_after_seconds: int) -> HttpResponse:
    resp = HttpResponse(message, status=429, content_type='text/plain; charset=utf-8')
    resp['Retry-After'] = str(max(1, int(retry_after_seconds)))
    return resp
