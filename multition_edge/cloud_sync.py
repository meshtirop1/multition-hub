"""Sync with Multition: send the number of runs, ask about each license, and remember the answers."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from http.client import HTTPException
from typing import Any
from urllib import error as urllib_error
from urllib import request as urllib_request

from multition_edge.license_guard import EdgeLicenseGuard
from multition_edge.license_state import CONTACT, DEVICE_REFUSED, LATEST_TIME, LICENSE_REFUSED, read_time
from multition_edge.telemetry import OfflineTelemetryQueue

# A contact counts only when both clocks agree, so a wrong clock cannot make a license last longer.
CLOCK_DIFFERENCE = timedelta(hours=1)
CLOCK_IS_WRONG = 'The clock of this device differs from the clock of Multition by more than an hour. Set it and sync again.'
NO_ANSWER = 'No answer from Multition about this license.'


def sync_with_multition(
    telemetry: OfflineTelemetryQueue,
    guard: EdgeLicenseGuard,
    *,
    cloud_base_url: str,
    api_key: str,
    device_id: str,
) -> dict[str, Any]:
    """
    Returns the answers. ``device_refused`` is there when Multition has quarantined or decommissioned this device. Any other
    failure of the heartbeat is raised, after the answers about the licenses are saved.
    """
    changes: dict[str, str | None] = {}
    result: dict[str, Any] = {'synced_count': 0}
    failure: Exception | None = None
    try:
        result = telemetry.sync_to_cloud(
            cloud_base_url=cloud_base_url,
            api_key=api_key,
            device_id=device_id,
            hardware_fingerprint=guard.hardware_fingerprint,
        )
        if result['cloud_response'].get('status') == 'active':  # a refused device never gets this answer
            changes[DEVICE_REFUSED] = None
    except urllib_error.HTTPError as exc:
        answer = _read_answer(exc)
        if exc.code == 403 and answer.get('status') in ('quarantined', 'decommissioned'):
            changes[DEVICE_REFUSED] = result['device_refused'] = _text(answer)
        else:
            failure = exc
    except (OSError, HTTPException, ValueError, AttributeError) as exc:  # AttributeError: JSON, but not an object
        failure = exc

    result['licenses'] = {}
    complete = DEVICE_REFUSED in changes
    for license_key, signature_hex in guard.loaded_licenses():
        answer = _ask_about_license(cloud_base_url, license_key, signature_hex, guard.hardware_fingerprint)
        if not isinstance(answer.get('valid'), bool):  # for example the page of a proxy
            result['licenses'][license_key] = NO_ANSWER
            complete = False
        elif answer['valid']:
            changes[LICENSE_REFUSED + license_key] = None
            now = datetime.now(timezone.utc)
            if _clocks_agree(answer, now):
                changes[LATEST_TIME] = changes[CONTACT + license_key] = now.isoformat()
                result['licenses'][license_key] = 'valid'
            else:
                result['licenses'][license_key] = CLOCK_IS_WRONG
                complete = False
        else:
            changes[LICENSE_REFUSED + license_key] = result['licenses'][license_key] = _text(answer)
    if guard.state is not None and changes:
        guard.state.remember(changes, complete=complete)
    if failure is not None:
        raise failure
    return result


def _ask_about_license(base_url: str, license_key: str, signature_hex: str, hardware_fingerprint: str) -> dict[str, Any]:
    body = {'license_key': license_key, 'signature_hex': signature_hex, 'hardware_fingerprint': hardware_fingerprint}
    request = urllib_request.Request(
        f'{base_url.rstrip("/")}/api/v1/deployments/licenses/verify/',
        data=json.dumps(body).encode('utf-8'),
        headers={'Content-Type': 'application/json', 'User-Agent': 'multition-edge/1.0.0'},
        method='POST',
    )
    try:
        with urllib_request.urlopen(request, timeout=15) as response:
            return _read_answer(response)
    except urllib_error.HTTPError as exc:
        return _read_answer(exc)
    except (OSError, HTTPException):
        return {}


def _read_answer(response: Any) -> dict[str, Any]:
    """The JSON object in an answer, or an empty one when there is none."""
    try:
        with response:
            answer = json.loads(response.read().decode('utf-8'))
    except (OSError, HTTPException, ValueError):
        return {}
    return answer if isinstance(answer, dict) else {}


def _text(answer: dict[str, Any]) -> str:
    return str(answer.get('detail') or 'No reason given.')[:300]


def _clocks_agree(answer: dict[str, Any], now: datetime) -> bool:
    try:
        return abs(read_time(answer.get('checked_at')) - now) <= CLOCK_DIFFERENCE
    except ValueError:
        return False
