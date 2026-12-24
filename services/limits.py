"""Limits on how many emails other people can make us send."""

import hashlib

from django.core.cache import cache

PER_ADDRESS = 3
WINDOW_SECONDS = 24 * 3600
INVITATIONS_PER_HOUR = 10


def too_many_for_address(address: str) -> bool:
    """Count one more request for this address and say whether that is too many for one day."""
    return _too_many(f'requests:{_short(address)}', PER_ADDRESS, WINDOW_SECONDS)


def too_many_invitations(organization_id, address: str) -> bool:
    """Count one more invitation, for the client and for the address. The answer does not say which was too many."""
    by_client = _too_many(f'invitations:{organization_id}', INVITATIONS_PER_HOUR, 3600)
    to_address = _too_many(f'invitations:{organization_id}:{_short(address)}', PER_ADDRESS, WINDOW_SECONDS)
    return by_client or to_address


def _short(address: str) -> str:
    return hashlib.sha256(address.strip().lower().encode()).hexdigest()[:32]


def _too_many(name: str, limit: int, seconds: int) -> bool:
    key = f'services:{name}'
    if cache.add(key, 1, timeout=seconds):
        return False
    try:
        return cache.incr(key) > limit
    except ValueError:  # It ran out between the two calls.
        cache.set(key, 1, timeout=seconds)
        return False
