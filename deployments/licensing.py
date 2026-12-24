"""
Cryptographic licensing, API key hashing, and signed webhook utilities
for Multition Hosted SaaS, On-Premise Hospital Appliances, and OEM Medical Hardware.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
from functools import lru_cache
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from django.conf import settings
from django.utils import timezone

from security_ops.crypto import derive_aes256_key


LICENSE_SIGNATURE_ALG = 'Ed25519'
LICENSE_SCHEMA = 'multition-license-v2'


class LicenseSigningUnavailable(RuntimeError):
    """The licence private key is missing or unreadable, so nothing can be signed."""


def canonical_json(payload: dict[str, Any]) -> str:
    """Deterministic JSON encoding so signatures verify identically online and on offline hardware."""
    return json.dumps(payload, sort_keys=True, separators=(',', ':'), ensure_ascii=True)


def generate_license_keypair() -> tuple[str, str]:
    """Return a new (private_key_hex, public_key_hex) pair."""
    key = Ed25519PrivateKey.generate()
    return key.private_bytes_raw().hex(), key.public_key().public_bytes_raw().hex()


def _read_license_private_key_hex() -> str:
    raw = (getattr(settings, 'MULTITION_LICENSE_PRIVATE_KEY', '') or '').strip()
    if not raw:
        raise LicenseSigningUnavailable('MULTITION_LICENSE_PRIVATE_KEY is not set.')
    if not re.fullmatch(r'[0-9a-fA-F]{64}', raw):
        raise LicenseSigningUnavailable('MULTITION_LICENSE_PRIVATE_KEY must be 64 hexadecimal characters.')
    return raw.lower()


def _load_license_private_key() -> Ed25519PrivateKey:
    return Ed25519PrivateKey.from_private_bytes(bytes.fromhex(_read_license_private_key_hex()))


@lru_cache(maxsize=4)
def _derive_public_key_material(raw_private_hex: str) -> tuple[Ed25519PublicKey, str]:
    public_key = Ed25519PrivateKey.from_private_bytes(bytes.fromhex(raw_private_hex)).public_key()
    return public_key, public_key.public_bytes_raw().hex()


def get_license_public_key_hex() -> str:
    """The key clients check licences with. It cannot sign anything. Empty when no private key is set."""
    try:
        return _derive_public_key_material(_read_license_private_key_hex())[1]
    except LicenseSigningUnavailable:
        return ''


def sign_license_payload(payload: dict[str, Any]) -> str:
    """Produce a hex Ed25519 signature over canonical license claims."""
    return _load_license_private_key().sign(canonical_json(payload).encode('utf-8')).hex()


def verify_license_payload(payload: dict[str, Any], signature_hex: str) -> bool:
    """
    Check a license against our own key. The algorithm and key are fixed here and are never read from
    the license, and anything missing, malformed or in the old shared-secret format is refused.
    """
    if not isinstance(payload, dict) or payload.get('schema') != LICENSE_SCHEMA:
        return False
    signature = str(signature_hex or '').strip()
    if not re.fullmatch(r'[0-9a-fA-F]{128}', signature):
        return False
    try:
        public_key = _derive_public_key_material(_read_license_private_key_hex())[0]
        public_key.verify(bytes.fromhex(signature), canonical_json(payload).encode('utf-8'))
    except (InvalidSignature, LicenseSigningUnavailable):
        return False
    return True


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
