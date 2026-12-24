"""CLI entrypoint for the Multition Hospital On-Premise & OEM Hardware Edge Agent."""

from __future__ import annotations

import argparse
import hmac
import json
import os
import sys

from multition_edge.cloud_sync import sync_with_multition
from multition_edge.engine import LocalModelRuntime
from multition_edge.hardware import get_hardware_fingerprint
from multition_edge.license_guard import EdgeLicenseGuard, compute_sha256
from multition_edge.license_state import LicenseState
from multition_edge.server import EdgeServerConfig, create_edge_server, require_local_token
from multition_edge.telemetry import OfflineTelemetryQueue


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog='multition-edge',
        description='Multition Health Tech Standalone Hospital On-Premise & OEM Hardware Edge Agent',
    )
    sub = parser.add_subparsers(dest='command', required=True)

    sub.add_parser('fingerprint', help='Print deterministic hardware fingerprint for license binding.')

    p_ver = sub.add_parser('verify-license', help='Verify a signed .json license bundle offline.')
    p_ver.add_argument('license_file', help='Path to downloaded MHT-LIC-*.json license file.')
    p_ver.add_argument('--public-key', default=os.environ.get('MULTITION_LICENSE_PUBLIC_KEY', ''), help='Multition public key (64 hex characters).')
    p_ver.add_argument('--fingerprint', default='', help='Override hardware fingerprint.')

    p_art = sub.add_parser('verify-artifact', help='Compute or verify SHA-256 checksum of a model_bundle.json artifact.')
    p_art.add_argument('artifact_file', help='Path to model_bundle.json (or another local artifact file).')
    p_art.add_argument('--expected-sha256', default='', help='Expected SHA-256 hex digest.')

    p_srv = sub.add_parser('serve', help='Run offline hospital LAN REST + HL7 FHIR R4 inference server.')
    p_srv.add_argument('--host', default=os.environ.get('MULTITION_EDGE_HOST', '0.0.0.0'))
    p_srv.add_argument('--port', type=int, default=int(os.environ.get('MULTITION_EDGE_PORT', '8090')))
    p_srv.add_argument('--license-dir', default=os.environ.get('MULTITION_EDGE_LICENSE_DIR', './licenses'))
    p_srv.add_argument('--artifact-dir', default=os.environ.get('MULTITION_EDGE_ARTIFACT_DIR', './artifacts'))
    p_srv.add_argument('--db-path', default=os.environ.get('MULTITION_EDGE_TELEMETRY_DB', './edge_telemetry.sqlite3'))
    p_srv.add_argument('--device-id', default=os.environ.get('MULTITION_EDGE_DEVICE_ID', 'EDGE-HOSP-NODE-01'))
    p_srv.add_argument('--public-key', default=os.environ.get('MULTITION_LICENSE_PUBLIC_KEY', ''), help='Multition public key (64 hex characters).')
    p_srv.add_argument('--local-token', default=os.environ.get('MULTITION_EDGE_LOCAL_TOKEN', ''))
    p_srv.add_argument('--cloud-url', default=os.environ.get('MULTITION_CLOUD_URL', ''))
    p_srv.add_argument('--cloud-api-key', default=os.environ.get('MULTITION_CLOUD_API_KEY', ''))

    p_sync = sub.add_parser('sync', help='Send the number of runs (zero PHI) to Multition and check the licenses.')
    p_sync.add_argument('--license-dir', default=os.environ.get('MULTITION_EDGE_LICENSE_DIR', './licenses'))
    p_sync.add_argument('--public-key', default=os.environ.get('MULTITION_LICENSE_PUBLIC_KEY', ''), help='Multition public key (64 hex characters).')
    p_sync.add_argument('--db-path', default=os.environ.get('MULTITION_EDGE_TELEMETRY_DB', './edge_telemetry.sqlite3'))
    p_sync.add_argument('--device-id', default=os.environ.get('MULTITION_EDGE_DEVICE_ID', 'EDGE-HOSP-NODE-01'))
    p_sync.add_argument('--cloud-url', default=os.environ.get('MULTITION_CLOUD_URL', 'http://127.0.0.1:8000'))
    p_sync.add_argument('--cloud-api-key', required=True)

    args = parser.parse_args(argv)

    if args.command == 'fingerprint':
        print(get_hardware_fingerprint())
        return 0

    if args.command == 'verify-license':
        fp = get_hardware_fingerprint(args.fingerprint)
        guard = EdgeLicenseGuard(public_key=args.public_key, hardware_fingerprint=fp)
        status = guard.load_license_file(args.license_file)
        print(json.dumps(status.to_dict(), indent=2))
        return 0 if status.valid else 2

    if args.command == 'verify-artifact':
        actual = compute_sha256(args.artifact_file)
        if args.expected_sha256:
            expected = args.expected_sha256.strip().lower()
            ok = hmac.compare_digest(actual.lower().encode('utf-8'), expected.encode('utf-8'))
            print(json.dumps({'file': args.artifact_file, 'sha256': actual, 'matches': ok}, indent=2))
            return 0 if ok else 3
        print(actual)
        return 0

    if args.command == 'sync':
        guard = EdgeLicenseGuard(
            public_key=args.public_key,
            hardware_fingerprint=get_hardware_fingerprint(),
            state=LicenseState.beside(args.db_path),
        )
        not_loaded = [st.reason for st in guard.load_license_dir(args.license_dir) if not st.valid]
        res = sync_with_multition(
            OfflineTelemetryQueue(args.db_path),
            guard,
            cloud_base_url=args.cloud_url,
            api_key=args.cloud_api_key,
            device_id=args.device_id,
        )
        if not_loaded:
            res['licenses_not_loaded'] = not_loaded
        print(json.dumps(res, indent=2))
        all_valid = 'device_refused' not in res and set(res['licenses'].values()) == {'valid'}
        return 0 if all_valid else 2

    if args.command == 'serve':
        fp = get_hardware_fingerprint()
        guard = EdgeLicenseGuard(
            public_key=args.public_key,
            hardware_fingerprint=fp,
            artifact_dir=args.artifact_dir,
            state=LicenseState.beside(args.db_path),
        )
        loaded = guard.load_license_dir(args.license_dir)
        valid_count = sum(1 for st in loaded if st.valid)
        if valid_count == 0:
            print(json.dumps({'error': 'Fail-closed: no valid license certificates loaded.', 'results': [s.to_dict() for s in loaded]}, indent=2), file=sys.stderr)
            return 2
        local_token = (args.local_token or '').strip()
        try:
            require_local_token(args.host, local_token)
        except ValueError as exc:
            print(json.dumps({'error': str(exc)}, indent=2), file=sys.stderr)
            return 2

        cfg = EdgeServerConfig(
            device_id=args.device_id,
            hardware_fingerprint=fp,
            license_guard=guard,
            runtime=LocalModelRuntime(artifact_dir=args.artifact_dir),
            telemetry=OfflineTelemetryQueue(args.db_path),
            local_token=local_token,
            cloud_base_url=args.cloud_url,
            cloud_api_key=args.cloud_api_key,
        )
        server = create_edge_server(args.host, args.port, cfg)
        print(
            f'Multition Edge Appliance listening on http://{args.host}:{args.port} '
            f'(device={args.device_id}, fp={fp}, valid_licenses={valid_count})',
            flush=True,
        )
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            server.shutdown()
        return 0

    return 1


if __name__ == '__main__':
    raise SystemExit(main())
