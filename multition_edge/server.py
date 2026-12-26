"""
Lightweight Threading HTTP REST & HL7 FHIR R4 Server for Hospital On-Premise & OEM Edge Appliances.
Runs completely offline inside a hospital LAN (zero PHI egress).

The answer to `POST /v1/inference` is complete, readings included. Only a result without readings
is saved, so `GET /v1/inference/<job_id>/fhir` returns less than the first answer did.
"""

from __future__ import annotations

import hmac
import ipaddress
import json
import secrets
import sys
import time
import traceback
from dataclasses import dataclass
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from multition_edge.cloud_sync import sync_with_multition
from multition_edge.engine import LocalModelRuntime, UnsupportedModalityError, analysis_is_on
from multition_edge.license_guard import EdgeLicenseGuard
from multition_edge.readings import ANALYSIS_PAUSED_MESSAGE, ReadingsRefused
from multition_edge.telemetry import OfflineTelemetryQueue


@dataclass
class EdgeServerConfig:
    device_id: str
    hardware_fingerprint: str
    license_guard: EdgeLicenseGuard
    runtime: LocalModelRuntime
    telemetry: OfflineTelemetryQueue
    local_token: str = ''
    cloud_base_url: str = ''
    cloud_api_key: str = ''


class EdgeHTTPServer(ThreadingHTTPServer):
    def handle_error(self, request: Any, client_address: Any) -> None:
        """Log where a request failed, without the error text, which could quote a reading."""
        exc_type, _, tb = sys.exc_info()
        print(f'Request failed: {exc_type.__name__}', file=sys.stderr)
        traceback.print_tb(tb)


def _refuse_json_constant(name: str) -> None:
    raise ValueError('NaN and Infinity are not valid JSON.')


def _is_loopback(host: str) -> bool:
    try:
        return host == 'localhost' or ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def require_local_token(host: str, token: str) -> None:
    """Raise ValueError when other machines could reach the server without a real token."""
    cleaned = (token or '').strip().lower()
    if (not cleaned or cleaned.startswith(('change-me', 'changeme'))) and not _is_loopback(host):
        raise ValueError(
            'MULTITION_EDGE_LOCAL_TOKEN is missing or still the placeholder. Set it to a long random value, '
            'or listen on 127.0.0.1 only.'
        )


def create_edge_server(host: str, port: int, config: EdgeServerConfig) -> ThreadingHTTPServer:
    """Create a configured ThreadingHTTPServer instance ready for `serve_forever()`."""
    require_local_token(host, config.local_token)

    class EdgeRequestHandler(BaseHTTPRequestHandler):
        server_version = 'MultitionEdge/1.0'
        timeout = 30  # Seconds without data after which a connection is closed, so that silent clients hold no thread.

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _send_json(self, payload: dict[str, Any], status_code: int = 200, content_type: str = 'application/json') -> None:
            raw = json.dumps(payload).encode('utf-8')
            self.send_response(status_code)
            self.send_header('Content-Type', content_type)
            self.send_header('Content-Length', str(len(raw)))
            self.send_header('Cache-Control', 'no-store, private')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.end_headers()
            self.wfile.write(raw)

        def _check_local_auth(self) -> bool:
            expected = (config.local_token or '').strip()
            if not expected:
                return True
            supplied = (self.headers.get('X-Edge-Token') or '').strip()
            if not supplied:
                auth = (self.headers.get('Authorization') or '').strip()
                if auth.lower().startswith('bearer '):
                    supplied = auth[7:].strip()
            if not hmac.compare_digest(supplied.encode('utf-8'), expected.encode('utf-8')):
                self._send_json({'detail': 'Invalid or missing X-Edge-Token for hospital LAN edge appliance.'}, HTTPStatus.UNAUTHORIZED)
                return False
            return True

        def do_GET(self) -> None:  # noqa: N802
            path = self.path.split('?', 1)[0].rstrip('/') or '/'
            if path == '/health':
                self._send_json(
                    {
                        'status': 'ok',
                        'mode': 'offline_edge_appliance',
                        'device_id': config.device_id,
                        'hardware_fingerprint': config.hardware_fingerprint,
                        'licensed_packages': len(config.license_guard.list_licensed_packages()),
                        'local_inferences_total': config.telemetry.total_count(),
                        'pending_heartbeat_sync': config.telemetry.pending_count(),
                    }
                )
                return

            if not self._check_local_auth():
                return

            if path == '/v1/license':
                self._send_json(
                    {
                        'device_id': config.device_id,
                        'hardware_fingerprint': config.hardware_fingerprint,
                        'licenses': config.license_guard.list_licensed_packages(),
                    }
                )
                return

            if path == '/v1/models':
                models = [lic for lic in config.license_guard.list_licensed_packages() if lic['valid']]
                self._send_json({'device_id': config.device_id, 'licensed_models': models})
                return

            if path.startswith('/v1/inference/') and path.endswith('/fhir'):
                job_id = path.split('/')[3]
                fhir = config.telemetry.get_fhir_report(job_id)
                if not fhir:
                    self._send_json({'detail': 'Local edge job not found.'}, HTTPStatus.NOT_FOUND)
                    return
                self._send_json(fhir, HTTPStatus.OK, content_type='application/fhir+json')
                return

            self._send_json({'detail': 'Not found.'}, HTTPStatus.NOT_FOUND)

        def do_POST(self) -> None:  # noqa: N802
            if not self._check_local_auth():
                return
            path = self.path.split('?', 1)[0].rstrip('/')
            try:
                content_len = int(self.headers.get('Content-Length') or 0)
            except ValueError:
                self._send_json({'detail': 'Invalid Content-Length header.'}, HTTPStatus.BAD_REQUEST)
                return
            raw_body = self.rfile.read(min(content_len, 5 * 1024 * 1024)) if content_len > 0 else b'{}'
            try:
                body = json.loads(raw_body.decode('utf-8'), parse_constant=_refuse_json_constant) if raw_body else {}
            except ValueError:
                self._send_json({'detail': 'Invalid JSON body.'}, HTTPStatus.BAD_REQUEST)
                return
            if not isinstance(body, dict):
                self._send_json({'detail': 'Request body must be a JSON object.'}, HTTPStatus.BAD_REQUEST)
                return

            if path == '/v1/inference':
                if not analysis_is_on():
                    self._send_json({'detail': ANALYSIS_PAUSED_MESSAGE}, HTTPStatus.SERVICE_UNAVAILABLE)
                    return
                raw_package_code = body.get('package_code')
                if raw_package_code is not None and not isinstance(raw_package_code, str):
                    self._send_json({'detail': 'package_code must be a string.'}, HTTPStatus.BAD_REQUEST)
                    return
                package_code = (raw_package_code or '').strip()
                if not package_code:
                    self._send_json({'detail': 'package_code is required.'}, HTTPStatus.BAD_REQUEST)
                    return
                lic = config.license_guard.authorize_package(package_code)
                if not lic.valid:
                    self._send_json({'detail': f'License rejected: {lic.reason}', 'license': lic.to_dict()}, HTTPStatus.FORBIDDEN)
                    return

                payload = body.get('payload')
                if payload is None:
                    payload = {}
                if not isinstance(payload, dict):
                    self._send_json({'detail': 'payload must be a JSON object.'}, HTTPStatus.BAD_REQUEST)
                    return

                started = time.perf_counter()
                job_id = f'edge-{secrets.token_hex(8)}'
                ref_code = f'EDGE-{secrets.token_hex(4).upper()}'
                ext_ref = str(body.get('external_study_ref') or '').strip()[:120]
                try:
                    result = config.runtime.run_inference(
                        package_code=package_code,
                        payload=payload,
                        modality=body.get('modality'),
                        model_ref=lic.model_ref,
                        reference_code=ref_code,
                        external_study_ref=ext_ref,
                        license_status=lic,
                    )
                except UnsupportedModalityError as exc:
                    self._send_json({'detail': str(exc)}, HTTPStatus.BAD_REQUEST)
                    return
                except ReadingsRefused as exc:
                    self._send_json({'detail': str(exc), 'fields': exc.fields}, HTTPStatus.BAD_REQUEST)
                    return
                latency_ms = max(1, int((time.perf_counter() - started) * 1000))
                config.telemetry.record_local_run(
                    job_id=job_id,
                    package_code=package_code,
                    risk_tier=result['risk_tier'],
                    latency_ms=latency_ms,
                    fhir_report=result['fhir_diagnostic_report'],
                )
                response_data: dict[str, Any] = {
                    'job_id': job_id,
                    'reference_code': ref_code,
                    'execution_mode': 'offline_hospital_edge',
                    'inference_engine': result.get('inference_engine', 'edge'),
                    'demonstration': result['demonstration'],
                    'device_id': config.device_id,
                    'package_code': package_code,
                    'modality': result['modality'],
                    'risk_tier': result['risk_tier'],
                    'risk_score': result['risk_score'],
                    'confidence_score': result['confidence_score'],
                    'latency_ms': latency_ms,
                    'clinical_report': result['clinical_report'],
                    'fhir_url': f'/v1/inference/{job_id}/fhir',
                }
                if body.get('include_fhir', True):
                    response_data['fhir_diagnostic_report'] = result['fhir_diagnostic_report']
                self._send_json(response_data, HTTPStatus.CREATED)
                return

            if path == '/v1/sync':
                if not config.cloud_base_url or not config.cloud_api_key:
                    self._send_json({'detail': 'Cloud sync URL/API key not configured (pure air-gapped mode).'}, HTTPStatus.BAD_REQUEST)
                    return
                try:
                    sync_res = sync_with_multition(
                        config.telemetry,
                        config.license_guard,
                        cloud_base_url=config.cloud_base_url,
                        api_key=config.cloud_api_key,
                        device_id=config.device_id,
                    )
                    refused = 'device_refused' in sync_res
                    self._send_json(sync_res, HTTPStatus.FORBIDDEN if refused else HTTPStatus.OK)
                except Exception as exc:
                    self._send_json({'detail': f'Cloud heartbeat sync failed: {exc}'}, HTTPStatus.BAD_GATEWAY)
                return

            self._send_json({'detail': 'Not found.'}, HTTPStatus.NOT_FOUND)

    return EdgeHTTPServer((host, port), EdgeRequestHandler)
