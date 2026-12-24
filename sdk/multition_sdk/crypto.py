"""
Cryptographic verification utilities for Multition webhooks, offline license certificates,
and model artifact SHA-256 integrity checks.
License checks need only Multition's public key, which cannot be used to create a license.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

LICENSE_SCHEMA = 'multition-license-v2'


def canonical_json(payload: dict[str, Any]) -> str:
    """Deterministic compact JSON encoding identical to Multition server signing."""
    return json.dumps(payload, sort_keys=True, separators=(',', ':'), ensure_ascii=True)


def _verify_license_signature(claims: dict[str, Any], signature_hex: str, public_key: str) -> tuple[bool, str]:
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
    public_key: str,
    *,
    hardware_fingerprint: str = '',
    expected_package_code: str = '',
    now_utc: datetime | None = None,
) -> tuple[bool, str]:
    """
    Verify a downloaded Multition portable license bundle (.json) completely offline.
    `public_key` is the Multition public key shown beside your license download.
    Checks Ed25519 signature, status, expiration, hardware binding, and package code.
    """
    if not isinstance(bundle, dict) or 'certificate' not in bundle or 'signature_hex' not in bundle:
        return False, 'Malformed license bundle: missing certificate or signature_hex.'

    claims = bundle['certificate']
    signature_hex = str(bundle.get('signature_hex') or '').strip()
    if not isinstance(claims, dict) or not signature_hex:
        return False, 'Malformed license claims or empty signature.'

    signature_ok, signature_problem = _verify_license_signature(claims, signature_hex, public_key)
    if not signature_ok:
        return False, signature_problem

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
    """Stream-compute SHA-256 hex digest for a local model artifact (such as model_bundle.json)."""
    hasher = hashlib.sha256()
    with open(file_path, 'rb') as fh:
        for chunk in iter(lambda: fh.read(65536), b''):
            hasher.update(chunk)
    return hasher.hexdigest()


def verify_artifact_sha256(file_path: str | Path, expected_sha256: str) -> bool:
    """Constant-time check that a local model artifact (such as model_bundle.json) matches the signed license SHA-256."""
    expected = str(expected_sha256 or '').strip().lower()
    if not expected:
        return False
    actual = compute_file_sha256(file_path).lower()
    return hmac.compare_digest(actual.encode('utf-8'), expected.encode('utf-8'))
