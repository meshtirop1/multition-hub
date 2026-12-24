"""
ORCID OAuth 2.0 (three-legged, ``/authenticate`` scope): proves an author owns an ORCID iD.

Only the iD and public name are requested. Nothing is written to the author's ORCID record.
Configure ORCID_CLIENT_ID / ORCID_CLIENT_SECRET (register a public API client at orcid.org/developer-tools)
and ORCID_BASE_URL (https://sandbox.orcid.org for testing, https://orcid.org for production).
"""

from __future__ import annotations

import json
import logging
import re
from urllib import error as urllib_error
from urllib import parse as urllib_parse
from urllib import request as urllib_request

from django.conf import settings

logger = logging.getLogger(__name__)

ORCID_ID_RE = re.compile(r'^\d{4}-\d{4}-\d{4}-\d{3}[\dX]$')


def is_configured() -> bool:
    return bool(getattr(settings, 'ORCID_CLIENT_ID', '') and getattr(settings, 'ORCID_CLIENT_SECRET', ''))


def base_url() -> str:
    return (getattr(settings, 'ORCID_BASE_URL', '') or 'https://orcid.org').rstrip('/')


def authorize_url(*, redirect_uri: str, state: str) -> str:
    query = urllib_parse.urlencode(
        {
            'client_id': settings.ORCID_CLIENT_ID,
            'response_type': 'code',
            'scope': '/authenticate',
            'redirect_uri': redirect_uri,
            'state': state,
        }
    )
    return f'{base_url()}/oauth/authorize?{query}'


def exchange_code(*, code: str, redirect_uri: str) -> dict:
    """Swap the authorization code for the authenticated iD. Returns {'orcid', 'name'} or {'error'}."""
    body = urllib_parse.urlencode(
        {
            'client_id': settings.ORCID_CLIENT_ID,
            'client_secret': settings.ORCID_CLIENT_SECRET,
            'grant_type': 'authorization_code',
            'code': code,
            'redirect_uri': redirect_uri,
        }
    ).encode('utf-8')
    req = urllib_request.Request(
        f'{base_url()}/oauth/token',
        data=body,
        headers={
            'Accept': 'application/json',
            'Content-Type': 'application/x-www-form-urlencoded',
            'User-Agent': 'Multition/1.0 (+https://multition.com)',
        },
        method='POST',
    )
    try:
        with urllib_request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read().decode('utf-8'))
    except (urllib_error.URLError, TimeoutError, ValueError) as exc:
        logger.warning('ORCID token exchange failed: %s', exc)
        return {'error': 'ORCID could not be reached. Please try again.'}
    orcid_id = str(data.get('orcid') or '')
    if not ORCID_ID_RE.match(orcid_id):
        return {'error': 'ORCID did not return a valid iD.'}
    return {'orcid': orcid_id, 'name': str(data.get('name') or '')}
