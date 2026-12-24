"""
Production logging helpers.

- RequestIDFilter stamps every log record with the X-Request-ID of the request being served, so an
  error a user reports ("request id 8f3a...") can be found in the logs immediately.
- JsonFormatter emits one JSON object per line for log shippers (Docker, Loki, CloudWatch, etc.).
- ThrottledAdminEmailHandler emails ADMINS about server errors, but sends each distinct error at most
  once per window so an outage does not flood the inbox.
- PrivacySafeExceptionReporterFilter masks every POST value and cookie in error reports, because
  form posts on this platform can carry personal or clinical data.
"""

from __future__ import annotations

import hashlib
import json
import logging
import traceback
from datetime import UTC, datetime

from django.utils.log import AdminEmailHandler
from django.views.debug import SafeExceptionReporterFilter


class RequestIDFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        try:
            from accounts.middleware import get_current_request_id

            record.request_id = get_current_request_id() or '-'
        except Exception:  # noqa: BLE001 - logging must never raise
            record.request_id = '-'
        return True


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {
            'ts': datetime.fromtimestamp(record.created, tz=UTC).isoformat(),
            'level': record.levelname,
            'logger': record.name,
            'request_id': getattr(record, 'request_id', '-'),
            'message': record.getMessage(),
        }
        status_code = getattr(record, 'status_code', None)
        if status_code:
            payload['status_code'] = status_code
        request = getattr(record, 'request', None)
        if request is not None and hasattr(request, 'path'):
            payload['method'] = getattr(request, 'method', '')
            payload['path'] = request.path
        if record.exc_info:
            payload['exception'] = ''.join(traceback.format_exception(*record.exc_info))[-8000:]
        return json.dumps(payload, ensure_ascii=False)


class ThrottledAdminEmailHandler(AdminEmailHandler):
    """AdminEmailHandler that sends each distinct error at most once per ``throttle_seconds``."""

    def __init__(self, *args, throttle_seconds: int = 600, **kwargs):
        super().__init__(*args, **kwargs)
        self.throttle_seconds = throttle_seconds

    def _signature(self, record: logging.LogRecord) -> str:
        if record.exc_info and record.exc_info[1] is not None:
            exc = record.exc_info[1]
            tb = traceback.extract_tb(record.exc_info[2])
            where = f'{tb[-1].filename}:{tb[-1].lineno}' if tb else ''
            raw = f'{type(exc).__name__}|{where}'
        else:
            raw = f'{record.name}|{record.levelno}|{record.msg}'
        return hashlib.sha256(raw.encode('utf-8', 'replace')).hexdigest()[:32]

    def emit(self, record: logging.LogRecord) -> None:
        try:
            from django.core.cache import cache

            key = f'admin-error-mail:{self._signature(record)}'
            if not cache.add(key, 1, timeout=self.throttle_seconds):
                return
        except Exception:  # noqa: BLE001 - if the cache is down, still alert
            pass
        super().emit(record)


class PrivacySafeExceptionReporterFilter(SafeExceptionReporterFilter):
    """Never include submitted form values or cookies in error pages/emails."""

    def get_post_parameters(self, request):
        if request is None:
            return {}
        return {key: self.cleansed_substitute for key in request.POST}

    def get_safe_cookies(self, request):
        if request is None:
            return {}
        return {key: self.cleansed_substitute for key in getattr(request, 'COOKIES', {})}
