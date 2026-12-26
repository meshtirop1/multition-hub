"""
Pure-Python RFC 6238 / RFC 4226 TOTP implementation, QR code SVG generator,
and hashed single-use recovery codes for Multition Health Tech accounts.
"""

import base64
import hashlib
import hmac
import io
import secrets
import struct
import time
from urllib.parse import quote

import segno
from django.contrib.auth.hashers import check_password, make_password
from django.db import transaction


def generate_base32_secret(num_bytes: int = 20) -> str:
    """Return a 160-bit Base32 secret (no padding) compatible with standard authenticator apps."""
    return base64.b32encode(secrets.token_bytes(num_bytes)).decode('ascii').rstrip('=')


def _decode_base32(secret: str) -> bytes:
    cleaned = secret.strip().replace(' ', '').upper()
    pad_len = (-len(cleaned)) % 8
    return base64.b32decode(cleaned + ('=' * pad_len), casefold=True)


def get_totp_code(secret: str, for_time: int | None = None, period: int = 30, digits: int = 6) -> str:
    """Compute the RFC 6238 TOTP code for the given Base32 secret and Unix timestamp."""
    if not secret:
        return ''
    ts = int(time.time() if for_time is None else for_time)
    counter = ts // period
    key = _decode_base32(secret)
    msg = struct.pack('>Q', counter)
    digest = hmac.new(key, msg, hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code_int = struct.unpack('>I', digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return str(code_int % (10**digits)).zfill(digits)


def verify_totp_code(secret: str, code: str, window: int = 1, period: int = 30) -> bool:
    """Constant-time verification of a 6-digit TOTP code allowing +/- `window` time steps."""
    if not secret or not code:
        return False
    normalized = ''.join(ch for ch in str(code).strip() if ch.isdigit())
    if len(normalized) != 6:
        return False
    now = int(time.time())
    for step in range(-window, window + 1):
        expected = get_totp_code(secret, for_time=now + (step * period), period=period)
        if hmac.compare_digest(expected, normalized):
            return True
    return False


def build_otpauth_uri(email: str, secret: str, issuer: str = 'Multition Health Tech') -> str:
    label = quote(f'{issuer}:{email}')
    issuer_q = quote(issuer)
    return f'otpauth://totp/{label}?secret={secret}&issuer={issuer_q}&algorithm=SHA1&digits=6&period=30'


def render_qr_svg_data_uri(uri: str) -> str:
    """Render an inline SVG data URI for authenticator QR code scanning."""
    qr = segno.make(uri, error='m')
    buf = io.BytesIO()
    qr.save(buf, kind='svg', scale=5, border=2, dark='#102D43', light='#FFFFFF', xmldecl=False)
    svg_b64 = base64.b64encode(buf.getvalue()).decode('ascii')
    return f'data:image/svg+xml;base64,{svg_b64}'


def generate_recovery_codes(count: int = 8) -> tuple[list[str], list[str]]:
    """
    Generate single-use recovery codes and their salted password hashes.
    Returns (plaintext_codes, hashed_codes). Plaintext is displayed once to the user.
    """
    alphabet = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789'
    plaintext_codes = []
    hashed_codes = []
    for _ in range(count):
        part1 = ''.join(secrets.choice(alphabet) for _ in range(4))
        part2 = ''.join(secrets.choice(alphabet) for _ in range(4))
        code = f'{part1}-{part2}'
        plaintext_codes.append(code)
        hashed_codes.append(make_password(code))
    return plaintext_codes, hashed_codes


def consume_recovery_code(user, raw_code: str) -> bool:
    """Verify a recovery code against the user's stored hashes and consume it if valid."""
    normalized = (raw_code or '').strip().upper().replace(' ', '')
    if not normalized:
        return False
    # The row is locked, so two simultaneous requests cannot both use the same code.
    with transaction.atomic():
        stored = type(user)._default_manager.select_for_update().get(pk=user.pk).mfa_recovery_hashes or []
        used = next((stored_hash for stored_hash in stored if check_password(normalized, stored_hash)), None)
        if used is None:
            return False
        user.mfa_recovery_hashes = [stored_hash for stored_hash in stored if stored_hash != used]
        user.save(update_fields=['mfa_recovery_hashes'])
    return True
