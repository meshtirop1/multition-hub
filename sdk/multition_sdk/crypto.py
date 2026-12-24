"""
Cryptographic verification utilities for Multition webhooks, offline license certificates,
and model artifact SHA-256 integrity checks.
Matches `deployments/licensing.py` byte-for-byte with zero third-party dependencies.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def canonical_json(payload: dict[str, Any]) -> str:
    """Deterministic compact JSON encoding identical to Multition server signing."""
    return json.dumps(payload, sort_keys=True, separators=(',', ':'), ensure_ascii=True)


def derive_license_signing_key(raw_secret: str) -> bytes:
    """Derive the 256-bit license signing key matching `deployments.licensing._get_license_signing_secret`."""
    return hashlib.sha256(f'multition-license-v1:{raw_secret}'.encode('utf-8')).digest()


def verify_webhook_signature(
    payload: bytes | str | dict[str, Any],
    signature_header: str,
    webhook_secret: str,
    *,
    tolerance_seconds: int = 300,
    now_timestamp: int | None = None,
) -> bool:
    """
    Verify `X-Multition-Signature: t=<unix_ts>,v1=<hmac_sha256_hex>` in constant time.
    Rejects replayed timestamps outside `tolerance_seconds` when tolerance_seconds > 0.
    """
    if not signature_header or not webhook_secret:
        return False

    parts: dict[str, str] = {}
    for segment in signature_header.split(','):
        if '=' in segment:
            k, v = segment.split('=', 1)
            parts[k.strip()] = v.strip()

    ts_raw = parts.get('t', '')
    sig_hex = parts.get('v1', '').lower()
    if not ts_raw or not sig_hex:
        return False

    try:
        ts = int(ts_raw)
    except ValueError:
        return False

    now = int(now_timestamp if now_timestamp is not None else time.time())
    if tolerance_seconds > 0 and abs(now - ts) > tolerance_seconds:
        return False

    if isinstance(payload, dict):
        body_str = canonical_json(payload)
    elif isinstance(payload, bytes):
        body_str = payload.decode('utf-8')
    else:
        body_str = payload

    signed_content = f'{ts}.{body_str}'.encode('utf-8')
    expected = hmac.new(webhook_secret.encode('utf-8'), signed_content, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, sig_hex)


def verify_offline_license(
    bundle: dict[str, Any],
    signing_secret: str,
    *,
    hardware_fingerprint: str = '',
    expected_package_code: str = '',
    now_utc: datetime | None = None,
) -> tuple[bool, str]:
    """
    Verify a downloaded Multition portable license bundle (.json) completely offline.
    Checks HMAC-SHA256 signature, status, expiration, hardware binding, and package code.
    """
    if not isinstance(bundle, dict) or 'certificate' not in bundle or 'signature_hex' not in bundle:
        return False, 'Malformed license bundle: missing certificate or signature_hex.'

    claims = bundle['certificate']
    signature_hex = str(bundle.get('signature_hex') or '').strip().lower()
    if not isinstance(claims, dict) or not signature_hex:
        return False, 'Malformed license claims or empty signature.'

    key = derive_license_signing_key(signing_secret)
    expected_sig = hmac.new(key, canonical_json(claims).encode('utf-8'), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected_sig, signature_hex):
        return False, 'Cryptographic HMAC-SHA256 license signature mismatch (possible tampering).'

    if bundle.get('status') == 'revoked':
        return False, 'License certificate is marked revoked.'

    expires_raw = str(claims.get('expires_at') or '').strip()
    if expires_raw and expires_raw.upper() != 'PERPETUAL':
        try:
            exp_dt = datetime.fromisoformat(expires_raw.replace('Z', '+00:00'))
            if exp_dt.tzinfo is None:
                exp_dt = exp_dt.replace(tzinfo=timezone.utc)
        except ValueError:
            return False, f'Invalid expires_at timestamp in license: {expires_raw}'
        current = now_utc or datetime.now(timezone.utc)
        if exp_dt <= current:
            return False, 'Rental or trial license has expired.'

    bound_hw = str(claims.get('hardware_binding') or '').strip()
    if bound_hw and bound_hw != 'ANY_AUTHORIZED_HOST':
        if not hardware_fingerprint or hardware_fingerprint.strip() != bound_hw:
            return False, 'Hardware fingerprint does not match the bound hospital server or medical device.'

    if expected_package_code and claims.get('package_code') != expected_package_code:
        return False, f'License is for package {claims.get("package_code")}, not {expected_package_code}.'

    return True, 'Valid offline license entitlement.'


def compute_file_sha256(file_path: str | Path) -> str:
    """Stream-compute SHA-256 hex digest for an ONNX, TensorRT, or JSON model artifact."""
    hasher = hashlib.sha256()
    with open(file_path, 'rb') as fh:
        for chunk in iter(lambda: fh.read(65536), b''):
            hasher.update(chunk)
    return hasher.hexdigest()


def verify_artifact_sha256(file_path: str | Path, expected_sha256: str) -> bool:
    """Constant-time check that a local model weight file matches the signed license SHA-256."""
    if not expected_sha256:
        return False
    actual = compute_file_sha256(file_path)
    return hmac.compare_digest(actual.lower(), expected_sha256.strip().lower())
