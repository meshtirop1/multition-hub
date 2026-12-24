"""
Cache-backed atomic burst rate limiter for Multition Academic Publishing heavy endpoints.

Protects manuscript submission, revision upload, author registration, login, and PDF generation
against traffic spikes and abuse without database write overhead. Uses Redis atomic INCR in
production and LocMemCache locally.
"""

from __future__ import annotations

import hashlib

from django.conf import settings
from django.core.cache import cache
from django.http import HttpResponse


def _client_fingerprint(request) -> str:
    if getattr(request, 'user', None) and request.user.is_authenticated:
        return f'u:{request.user.pk}'
    xff = (request.META.get('HTTP_X_FORWARDED_FOR') or '').split(',')[0].strip()
    ip = xff or request.META.get('REMOTE_ADDR') or 'unknown'
    return f'ip:{hashlib.sha256(ip.encode("utf-8")).hexdigest()[:16]}'


def check_rate_limit(request, *, scope: str, limit: int, window_seconds: int) -> tuple[bool, int]:
    """
    Atomically increment a cache-backed request counter for (scope, client).
    Returns (is_allowed, retry_after_seconds).
    """
    if getattr(settings, 'PUBLISHING_RATE_LIMITS_DISABLED', False):
        return True, 0

    key = f'pub:rl:{scope}:{_client_fingerprint(request)}'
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
