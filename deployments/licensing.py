"""
Cryptographic licensing, API key hashing, and signed webhook utilities
for Multition Hosted SaaS, On-Premise Hospital Appliances, and OEM Medical Hardware.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
from typing import Any

from django.conf import settings
from django.utils import timezone

from security_ops.crypto import derive_aes256_key


def _get_license_signing_secret() -> bytes:
    raw = getattr(settings, 'MULTITION_LICENSE_SIGNING_KEY', '') or settings.SECRET_KEY
    return hashlib.sha256(f'multition-license-v1:{raw}'.encode('utf-8')).digest()


def canonical_json(payload: dict[str, Any]) -> str:
    """Deterministic JSON encoding so signatures verify identically online and on offline hardware."""
    return json.dumps(payload, sort_keys=True, separators=(',', ':'), ensure_ascii=True)


def sign_license_payload(payload: dict[str, Any]) -> str:
    """Produce a hex HMAC-SHA256 signature over canonical license claims."""
    digest = hmac.new(
        _get_license_signing_secret(),
        canonical_json(payload).encode('utf-8'),
        hashlib.sha256,
    ).hexdigest()
    return digest


def verify_license_payload(payload: dict[str, Any], signature_hex: str) -> bool:
    """Constant-time cryptographic verification of a license certificate."""
    if not signature_hex or not isinstance(payload, dict):
        return False
    expected = sign_license_payload(payload)
    return hmac.compare_digest(expected, signature_hex.strip().lower())


def generate_api_key_material(environment: str = 'live') -> tuple[str, str, str]:
    """
    Generate a scoped tenant API key.
    Returns (raw_secret_key, visible_prefix, sha256_hash).
    Raw secret is returned once at issuance and never stored in plaintext.
    """
    env_tag = 'test' if environment == 'test' else 'live'
    token = secrets.token_urlsafe(32)
    raw_key = f'mht_{env_tag}_{token}'
    prefix = raw_key[:18]
    key_hash = hash_api_key(raw_key)
    return raw_key, prefix, key_hash


def hash_api_key(raw_key: str) -> str:
    return hashlib.sha256(raw_key.strip().encode('utf-8')).hexdigest()


def generate_webhook_secret() -> str:
    return f'whsec_{secrets.token_hex(24)}'


def sign_webhook_payload(secret: str, payload: dict[str, Any], timestamp: int | None = None) -> tuple[str, int]:
    """Sign an outbound hospital/app webhook notification using HMAC-SHA256."""
    ts = int(timestamp if timestamp is not None else timezone.now().timestamp())
    body = canonical_json(payload)
    signed_content = f'{ts}.{body}'.encode('utf-8')
    sig = hmac.new(secret.encode('utf-8'), signed_content, hashlib.sha256).hexdigest()
    return f't={ts},v1={sig}', ts


def fingerprint_payload(payload: dict[str, Any]) -> str:
    """
    Keyed hash of a client's input, kept in place of the input itself.

    It is keyed because health readings are short numbers: anyone holding a plain SHA-256 could find
    the reading by trying every plausible value.
    """
    key = derive_aes256_key(purpose='input-fingerprint')
    return hmac.new(key, canonical_json(payload).encode('utf-8'), hashlib.sha256).hexdigest()
