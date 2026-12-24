"""Exceptions raised by the Multition Health Tech Python SDK."""

from __future__ import annotations

from typing import Any


class MultitionError(Exception):
    """Base exception for all Multition SDK errors."""


class MultitionApiError(MultitionError):
    """HTTP error returned by the Multition Clinical AI API."""

    def __init__(self, status_code: int, message: str, payload: dict[str, Any] | None = None):
        super().__init__(f'HTTP {status_code}: {message}')
        self.status_code = status_code
        self.message = message
        self.payload = payload or {}


class MultitionAuthError(MultitionApiError):
    """Raised on 401/403 authentication, scope, IP allowlist, or license failures."""


class MultitionQuotaExceededError(MultitionApiError):
    """Raised on 402 monthly quota exhaustion."""


class MultitionRateLimitError(MultitionApiError):
    """Raised on 429 burst rate-limit responses."""


class MultitionLicenseError(MultitionError):
    """Raised when an offline license certificate or artifact integrity check fails."""
