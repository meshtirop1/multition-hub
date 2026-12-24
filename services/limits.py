"""A limit on how many emails strangers can make us send to one address."""

import hashlib

from django.core.cache import cache

PER_ADDRESS = 3
WINDOW_SECONDS = 24 * 3600


def too_many_for_address(address: str) -> bool:
    """Count one more request for this address and say whether that is too many for one day."""
    key = f'services:requests:{hashlib.sha256(address.strip().lower().encode()).hexdigest()[:32]}'
    if cache.add(key, 1, timeout=WINDOW_SECONDS):
        return False
    try:
        return cache.incr(key) > PER_ADDRESS
    except ValueError:  # It ran out between the two calls.
        cache.set(key, 1, timeout=WINDOW_SECONDS)
        return False
