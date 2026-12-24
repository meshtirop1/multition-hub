"""
Hospital-grade authenticated encryption (AES-256-GCM) and integrity utilities.

Uses HKDF-SHA256 to derive distinct 256-bit keys for application data encryption
vs. disaster-recovery backup encryption from environment-provided master secrets.
"""

from __future__ import annotations

import base64
import hashlib
import os

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

ENVELOPE_MAGIC = b'MLT1'  # Multition AEAD envelope v1
NONCE_SIZE = 12


def sha256_bytes(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def _get_master_key_material(purpose: str) -> bytes:
    if purpose == 'backup':
        raw = getattr(settings, 'MULTITION_BACKUP_ENCRYPTION_KEY', '') or getattr(
            settings, 'MULTITION_DATA_ENCRYPTION_KEY', ''
        )
    else:
        raw = getattr(settings, 'MULTITION_DATA_ENCRYPTION_KEY', '')

    if raw:
        return raw.encode('utf-8')

    if not settings.DEBUG:
        raise ImproperlyConfigured(
            'MULTITION_DATA_ENCRYPTION_KEY (and optionally MULTITION_BACKUP_ENCRYPTION_KEY) '
            'must be set in production when DEBUG=False.'
        )

    # Local dev / test fallback derived deterministically from SECRET_KEY
    return f'dev-only-fallback::{settings.SECRET_KEY}'.encode('utf-8')


def derive_aes256_key(purpose: str = 'data', key_version: str = 'v1') -> bytes:
    """Derive a 32-byte (256-bit) AES-GCM key scoped to a specific cryptographic purpose."""
    master = _get_master_key_material(purpose)
    hkdf = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=b'multition-health-tech-hkdf-salt-2026',
        info=f'multition:{purpose}:{key_version}'.encode('utf-8'),
    )
    return hkdf.derive(master)


def get_key_fingerprint(purpose: str = 'data', key_version: str = 'v1') -> str:
    """Non-sensitive 12-char fingerprint identifying which key encrypted a payload."""
    key = derive_aes256_key(purpose=purpose, key_version=key_version)
    return f'{key_version}:{hashlib.sha256(key).hexdigest()[:12]}'


def encrypt_bytes(plaintext: bytes, *, purpose: str = 'data', aad: bytes = b'') -> bytes:
    """
    Encrypt arbitrary bytes with AES-256-GCM.
    Format: MAGIC (4B) || NONCE (12B) || CIPHERTEXT+GCM_TAG (N+16B)
    """
    key = derive_aes256_key(purpose=purpose)
    nonce = os.urandom(NONCE_SIZE)
    aesgcm = AESGCM(key)
    ciphertext = aesgcm.encrypt(nonce, plaintext, aad or None)
    return ENVELOPE_MAGIC + nonce + ciphertext


def decrypt_bytes(blob: bytes, *, purpose: str = 'data', aad: bytes = b'') -> bytes:
    """Decrypt and authenticate an AES-256-GCM envelope produced by encrypt_bytes."""
    if len(blob) < len(ENVELOPE_MAGIC) + NONCE_SIZE + 16:
        raise ValueError('Encrypted payload is truncated or malformed.')
    if not blob.startswith(ENVELOPE_MAGIC):
        raise ValueError('Unrecognized encryption envelope header.')
    nonce_start = len(ENVELOPE_MAGIC)
    nonce_end = nonce_start + NONCE_SIZE
    nonce = blob[nonce_start:nonce_end]
    ciphertext = blob[nonce_end:]
    key = derive_aes256_key(purpose=purpose)
    aesgcm = AESGCM(key)
    return aesgcm.decrypt(nonce, ciphertext, aad or None)


def encrypt_text(plaintext: str, *, purpose: str = 'data', aad: str = '') -> str:
    """Encrypt a UTF-8 string into a URL-safe prefixed token (`enc:v1:...`)."""
    if not plaintext:
        return ''
    if plaintext.startswith('enc:v1:'):
        return plaintext
    raw = encrypt_bytes(plaintext.encode('utf-8'), purpose=purpose, aad=aad.encode('utf-8'))
    return 'enc:v1:' + base64.urlsafe_b64encode(raw).decode('ascii')


def decrypt_text(token: str, *, purpose: str = 'data', aad: str = '', require_encrypted: bool = False) -> str:
    """
    Decrypt a token produced by encrypt_text (passes through legacy plaintext if unprefixed).

    With ``require_encrypted``, anything that is not an encrypted token raises ValueError. Use it wherever
    plaintext was never stored, so that text put there by someone else is not trusted.
    """
    if require_encrypted and not (token or '').startswith('enc:v1:'):
        raise ValueError('Expected encrypted text.')
    if not token:
        return ''
    if not token.startswith('enc:v1:'):
        return token
    raw = base64.urlsafe_b64decode(token[len('enc:v1:') :].encode('ascii'))
    return decrypt_bytes(raw, purpose=purpose, aad=aad.encode('utf-8')).decode('utf-8')
