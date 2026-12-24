"""
Fail-closed offline cryptographic license & model artifact integrity guard for hospital LANs
and air-gapped medical hardware.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from multition_edge.license_state import LicenseState, grace_problem

LICENSE_SCHEMA = 'multition-license-v2'


def canonical_json(payload: dict[str, Any]) -> str:
    return json.dumps(payload, sort_keys=True, separators=(',', ':'), ensure_ascii=True)


def verify_signature(claims: dict[str, Any], signature_hex: str, public_key: str) -> tuple[bool, str]:
    """
    Check the Ed25519 signature on license claims with the public key set on this machine.
    The algorithm is fixed: nothing inside the license can choose another one or supply its own key.
    """
    key_hex = str(public_key or '').strip()
    if not key_hex:
        return False, 'No Multition public key is configured, so the license cannot be checked.'
    if not re.fullmatch(r'[0-9a-fA-F]{64}', key_hex):
        return False, 'The configured Multition public key is not valid: expected 64 hexadecimal characters.'
    if claims.get('schema') != LICENSE_SCHEMA:
        return False, 'This license uses an old or unknown format. Ask Multition to reissue it.'
    if not re.fullmatch(r'[0-9a-fA-F]{128}', signature_hex):
        return False, 'The license signature is malformed.'
    try:
        Ed25519PublicKey.from_public_bytes(bytes.fromhex(key_hex)).verify(
            bytes.fromhex(signature_hex), canonical_json(claims).encode('utf-8')
        )
    except (InvalidSignature, ValueError):
        return False, 'License signature check failed: it was not issued by Multition or has been changed.'
    return True, ''


def compute_sha256(path: str | Path) -> str:
    h = hashlib.sha256()
    with open(path, 'rb') as fh:
        for chunk in iter(lambda: fh.read(65536), b''):
            h.update(chunk)
    return h.hexdigest()


@dataclass
class LicenseStatus:
    valid: bool
    reason: str
    license_key: str = ''
    package_code: str = ''
    model_ref: str = ''
    organization: str = ''
    license_type: str = ''
    artifact_sha256: str = ''
    expires_at: str = ''
    offline_grace_days: int = 30
    hardware_binding: str = ''

    def to_dict(self) -> dict[str, Any]:
        return {
            'valid': self.valid,
            'reason': self.reason,
            'license_key': self.license_key,
            'package_code': self.package_code,
            'model_ref': self.model_ref,
            'organization': self.organization,
            'license_type': self.license_type,
            'artifact_sha256': self.artifact_sha256,
            'expires_at': self.expires_at,
            'offline_grace_days': self.offline_grace_days,
            'hardware_binding': self.hardware_binding,
        }


class EdgeLicenseGuard:
    """Loads and cryptographically verifies one or more Multition `.json` license bundles offline."""

    def __init__(
        self,
        *,
        public_key: str,
        hardware_fingerprint: str,
        artifact_dir: str | Path | None = None,
        state: LicenseState | None = None,
    ):
        """Without a ``state`` nothing is remembered, and the time without contact runs from the issue date."""
        self.public_key = public_key
        self.hardware_fingerprint = hardware_fingerprint
        self.artifact_dir = Path(artifact_dir) if artifact_dir else None
        self.state = state
        self._bundles_by_package: dict[str, dict[str, Any]] = {}

    def load_license_file(self, path: str | Path) -> LicenseStatus:
        raw = json.loads(Path(path).read_text(encoding='utf-8'))
        status = self.verify_bundle(raw)
        if status.valid and status.package_code:
            self._bundles_by_package[status.package_code] = raw
        return status

    def load_license_dir(self, directory: str | Path) -> list[LicenseStatus]:
        results: list[LicenseStatus] = []
        p = Path(directory)
        if p.is_file():
            return [self.load_license_file(p)]
        if not p.is_dir():
            return [LicenseStatus(valid=False, reason=f'License path does not exist: {p}')]
        for json_file in sorted(p.glob('*.json')):
            results.append(self.load_license_file(json_file))
        return results

    def verify_bundle(
        self,
        bundle: dict[str, Any],
        *,
        now_utc: datetime | None = None,
        verify_local_artifact: bool = False,
    ) -> LicenseStatus:
        if not isinstance(bundle, dict) or 'certificate' not in bundle or 'signature_hex' not in bundle:
            return LicenseStatus(valid=False, reason='Invalid license file structure.')

        claims = bundle['certificate']
        sig_hex = str(bundle.get('signature_hex') or '').strip()
        if not isinstance(claims, dict) or not sig_hex:
            return LicenseStatus(valid=False, reason='Missing certificate claims or signature.')

        grace = claims.get('offline_grace_days')
        base = dict(
            license_key=str(claims.get('license_key', '')),
            package_code=str(claims.get('package_code', '')),
            model_ref=str(claims.get('model_ref', '')),
            organization=str(claims.get('organization', '')),
            license_type=str(claims.get('license_type', '')),
            artifact_sha256=str(claims.get('artifact_sha256', '')),
            expires_at=str(claims.get('expires_at', '')),
            offline_grace_days=grace if isinstance(grace, int) and grace > 0 else 30,
            hardware_binding=str(claims.get('hardware_binding', '')),
        )

        signature_ok, signature_problem = verify_signature(claims, sig_hex, self.public_key)
        if not signature_ok:
            return LicenseStatus(valid=False, reason=signature_problem, **base)

        if bundle.get('status') == 'revoked':
            return LicenseStatus(valid=False, reason='License bundle is revoked.', **base)

        expires_raw = base['expires_at'].strip()
        if expires_raw and expires_raw.upper() != 'PERPETUAL':
            try:
                exp_dt = datetime.fromisoformat(expires_raw.replace('Z', '+00:00'))
                if exp_dt.tzinfo is None:
                    exp_dt = exp_dt.replace(tzinfo=timezone.utc)
            except ValueError:
                return LicenseStatus(valid=False, reason=f'Invalid expires_at field: {expires_raw}', **base)
            now = now_utc or datetime.now(timezone.utc)
            if exp_dt <= now:
                return LicenseStatus(valid=False, reason='Rental or pilot license has expired.', **base)

        bound_hw = base['hardware_binding'].strip()
        if bound_hw and bound_hw != 'ANY_AUTHORIZED_HOST':
            if self.hardware_fingerprint.strip() != bound_hw:
                return LicenseStatus(
                    valid=False,
                    reason=f'Hardware fingerprint mismatch (device={self.hardware_fingerprint}, bound={bound_hw}).',
                    **base,
                )

        if verify_local_artifact:
            artifact_ok, artifact_msg = self.verify_package_artifact(base['package_code'], base['artifact_sha256'])
            if not artifact_ok:
                return LicenseStatus(valid=False, reason=artifact_msg, **base)

        return LicenseStatus(valid=True, reason='Valid offline license entitlement.', **base)

    def verify_package_artifact(self, package_code: str, expected_sha256: str) -> tuple[bool, str]:
        if not self.artifact_dir:
            return False, 'No artifact directory configured.'
        expected = str(expected_sha256 or '').strip().lower()
        if not expected:
            return False, 'Expected artifact SHA-256 is missing.'
        if (
            not package_code
            or '/' in package_code
            or '\\' in package_code
            or package_code in {'.', '..'}
            or Path(package_code).name != package_code
        ):
            return False, f'Invalid package code: {package_code}.'
        bundle_path = self.artifact_dir / package_code / 'model_bundle.json'
        if not bundle_path.is_file():
            return False, f'No local model_bundle.json found for {package_code} in {self.artifact_dir}.'
        actual = compute_sha256(bundle_path)
        if hmac.compare_digest(actual.lower().encode('utf-8'), expected.encode('utf-8')):
            return True, f'Verified artifact SHA-256 for {bundle_path.name}.'
        return False, f'Artifact SHA-256 mismatch on {bundle_path.name} (expected {expected[:12]}..., got {actual[:12]}...).'

    def authorize_package(self, package_code: str, *, now_utc: datetime | None = None) -> LicenseStatus:
        bundle = self._bundles_by_package.get(package_code)
        if not bundle:
            return LicenseStatus(
                valid=False,
                reason=f'Package {package_code} is not licensed on this edge appliance.',
                package_code=package_code,
            )
        return self._check_now(bundle, now_utc or datetime.now(timezone.utc))

    def loaded_licenses(self) -> list[tuple[str, str]]:
        """(license key, signature) of each loaded license."""
        return [(str(b['certificate'].get('license_key', '')), str(b['signature_hex'])) for b in self._bundles_by_package.values()]

    def _check_now(self, bundle: dict[str, Any], now: datetime) -> LicenseStatus:
        """The license file itself, then the clock, the time since the last contact and what Multition refused."""
        status = self.verify_bundle(bundle, now_utc=now)
        issued_at, days = bundle['certificate'].get('issued_at'), status.offline_grace_days
        if self.state is None:
            problem = grace_problem(issued_at, None, days, now)
        else:  # also for a license that is not valid, so that its last time is remembered
            problem = self.state.problem(status.license_key, issued_at, days, now)
        return replace(status, valid=False, reason=problem) if status.valid and problem else status

    def list_licensed_packages(self) -> list[dict[str, Any]]:
        items = []
        for pkg_code, bundle in sorted(self._bundles_by_package.items()):
            st = self._check_now(bundle, datetime.now(timezone.utc))
            items.append(st.to_dict())
        return items
