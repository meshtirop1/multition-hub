"""Certificate numbers. The letters in front say which check page knows the number."""

from __future__ import annotations

import re
import secrets

REVIEWER_PREFIX = 'MHT-REV'
INTERN_PREFIX = 'MHT-CERT'


def _new_number(prefix: str) -> str:
    """100 random bits, so nobody finds a certificate by trying numbers. Without letters that look like digits."""
    letters = '0123456789ABCDEFGHJKMNPQRSTVWXYZ'
    groups = (''.join(secrets.choice(letters) for _ in range(5)) for _ in range(4))
    return '-'.join((prefix, *groups))


def new_reviewer_number() -> str:
    return _new_number(REVIEWER_PREFIX)


def new_intern_number() -> str:
    """Older numbers have a year and six letters, such as MHT-CERT-2025-A1B2C3. They stay valid."""
    return _new_number(INTERN_PREFIX)


def clean_number(text: str) -> str:
    """The number as we write it. Letters that no number has are dropped, so they never reach the database."""
    return re.sub(r'[^0-9A-Z-]', '', (text or '').upper())[:64]
