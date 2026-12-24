"""Zero-dependency HTTP client for Multition Health Tech Clinical AI APIs."""

from __future__ import annotations

import json
import ssl
from typing import Any
from urllib import error as urllib_error
from urllib import parse as urllib_parse
from urllib import request as urllib_request

from multition_sdk.exceptions import (
    MultitionApiError,
    MultitionAuthError,
    MultitionQuotaExceededError,
    MultitionRateLimitError,
)


class MultitionClient:
    """
    Client for `/api/v1/deployments/` supporting hospitals, digital health apps, and hardware OEMs.
    Uses Python stdlib only so it deploys cleanly in restricted hospital networks and embedded devices.
    """

    def __init__(
        self,
        api_key: str = '',
        base_url: str = 'http://127.0.0.1:8000',
        *,
        timeout: float = 30.0,
        ssl_context: ssl.SSLContext | None = None,
        user_agent: str = 'multition-sdk/1.0.0',
    ):
        self.api_key = api_key.strip()
        self.base_url = base_url.rstrip('/')
        self.timeout = timeout
        self.ssl_context = ssl_context
        self.user_agent = user_agent

    def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: dict[str, Any] | None = None,
        query: dict[str, Any] | None = None,
        authenticated: bool = True,
    ) -> dict[str, Any]:
        url = f'{self.base_url}{path}'
        if query:
            url = f'{url}?{urllib_parse.urlencode(query)}'

        headers = {
            'Accept': 'application/json',
            'User-Agent': self.user_agent,
        }
        if authenticated and self.api_key:
            headers['X-Multition-Key'] = self.api_key

        data_bytes = None
        if json_body is not None:
            headers['Content-Type'] = 'application/json'
            data_bytes = json.dumps(json_body).encode('utf-8')

        req = urllib_request.Request(url, data=data_bytes, headers=headers, method=method.upper())
        try:
            with urllib_request.urlopen(req, timeout=self.timeout, context=self.ssl_context) as resp:
                raw = resp.read().decode('utf-8')
                return json.loads(raw) if raw else {}
        except urllib_error.HTTPError as exc:
            raw_err = exc.read().decode('utf-8', errors='replace')
            try:
                err_payload = json.loads(raw_err)
                msg = err_payload.get('detail') or err_payload.get('error') or raw_err
            except ValueError:
                err_payload = {'raw': raw_err}
                msg = raw_err or exc.reason
            if exc.code in (401, 403):
                raise MultitionAuthError(exc.code, str(msg), err_payload) from exc
            if exc.code == 402:
                raise MultitionQuotaExceededError(exc.code, str(msg), err_payload) from exc
            if exc.code == 429:
                raise MultitionRateLimitError(exc.code, str(msg), err_payload) from exc
            raise MultitionApiError(exc.code, str(msg), err_payload) from exc

    def list_models(self) -> dict[str, Any]:
        """Return only the commercial AI model packages licensed to this tenant key."""
        return self._request('GET', '/api/v1/deployments/models/')

    def predict(
        self,
        *,
        package_code: str,
        payload: dict[str, Any],
        external_study_ref: str = '',
        device_id: str = '',
        include_fhir: bool = True,
        run_async: bool = False,
    ) -> dict[str, Any]:
        """Submit ECG, blood sugar/CGM, X-ray/scan, or clinical lab data for risk analysis."""
        body: dict[str, Any] = {
            'package_code': package_code,
            'payload': payload,
            'include_fhir': include_fhir,
            'async': run_async,
        }
        if external_study_ref:
            body['external_study_ref'] = external_study_ref
        if device_id:
            body['device_id'] = device_id
        return self._request('POST', '/api/v1/deployments/inference/', json_body=body)

    def get_job(self, job_id: str, *, include_fhir: bool = True) -> dict[str, Any]:
        """Fetch an inference job and its structured report by UUID."""
        return self._request(
            'GET',
            f'/api/v1/deployments/inference/{job_id}/',
            query={'include_fhir': 'true' if include_fhir else 'false'},
        )

    def get_fhir_report(self, job_id: str) -> dict[str, Any]:
        """Fetch pure HL7 FHIR R4 DiagnosticReport JSON for EMR/HMIS ingestion."""
        return self._request('GET', f'/api/v1/deployments/inference/{job_id}/fhir/')

    def submit_feedback(
        self,
        *,
        job_id: str,
        disposition: str,
        clinician_label: str = 'Authorized Clinician',
        notes: str = '',
    ) -> dict[str, Any]:
        """Record clinician agreement, modification, or override (`agreed` | `modified` | `overridden`)."""
        return self._request(
            'POST',
            f'/api/v1/deployments/inference/{job_id}/feedback/',
            json_body={
                'disposition': disposition,
                'clinician_label': clinician_label,
                'notes': notes,
            },
        )

    def verify_license(
        self,
        *,
        license_key: str,
        hardware_fingerprint: str = '',
        signature_hex: str = '',
    ) -> dict[str, Any]:
        """
        Verify an on-premise or hardware license online against Multition Licensing Control Plane.

        Pass `signature_hex` from the license file to also get the license type, package, end date and the
        reason for a refusal. Without it the answer is only whether the license is valid.
        """
        body = {'license_key': license_key}
        if hardware_fingerprint:
            body['hardware_fingerprint'] = hardware_fingerprint
        if signature_hex:
            body['signature_hex'] = signature_hex
        return self._request('POST', '/api/v1/deployments/licenses/verify/', json_body=body, authenticated=False)

    def send_heartbeat(
        self,
        *,
        device_id: str,
        hardware_fingerprint: str,
        offline_inferences_since_last_sync: int = 0,
        device_name: str = '',
        device_category: str = 'hospital_edge_box',
        runtime_target: str = 'onnx_edge',
        firmware_version: str = '1.0.0',
        installed_model_version: str = '',
    ) -> dict[str, Any]:
        """
        Report offline edge inference counts (zero PHI) and check device quarantine/update status.
        The count is sent as given. A count that cannot be right raises MultitionApiError with status 400.
        """
        body: dict[str, Any] = {
            'device_id': device_id,
            'hardware_fingerprint': hardware_fingerprint,
            'offline_inferences_since_last_sync': offline_inferences_since_last_sync,
            'device_category': device_category,
            'runtime_target': runtime_target,
            'firmware_version': firmware_version,
        }
        if device_name:
            body['device_name'] = device_name
        if installed_model_version:
            body['installed_model_version'] = installed_model_version
        return self._request('POST', '/api/v1/deployments/devices/heartbeat/', json_body=body)
