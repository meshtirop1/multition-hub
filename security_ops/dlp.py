"""
Hospital Data Loss Prevention (DLP) & PHI/Secret Redaction Engine.

Detects accidental patient-identifiable data (PHI) or secret material in general
workspace fields, public forms, API payloads, and audit metadata.
"""

from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class DLPMatch:
    rule_id: str
    label: str
    severity: str
    count: int


# Patterns tuned to minimize false positives while catching hospital PHI and secrets
DLP_PATTERNS: tuple[tuple[str, str, str, re.Pattern], ...] = (
    (
        'DLP-PHI-MRN',
        'Hospital Medical Record Number (MRN / Patient ID)',
        'critical',
        re.compile(r'\b(?:MRN|PATIENT[\s_-]?ID|HOSP[\s_-]?NO)[\s:#=-]{1,3}[A-Z0-9-]{5,18}\b', re.IGNORECASE),
    ),
    (
        'DLP-PHI-SSN',
        'National Social Security Number pattern',
        'critical',
        re.compile(r'\b(?!000|666|9\d\d)\d{3}-(?!00)\d{2}-(?!0000)\d{4}\b'),
    ),
    (
        'DLP-PHI-NHIF',
        'National Health Insurance / SHA Patient Number',
        'high',
        re.compile(r'\b(?:NHIF|SHA[\s_-]?NO|PATIENT[\s_-]?NHIF)[\s:#=-]{1,3}\d{6,12}\b', re.IGNORECASE),
    ),
    (
        'DLP-PHI-NATIONAL-ID',
        'Explicit National ID / Passport Patient Identifier',
        'high',
        re.compile(r'\b(?:NATIONAL[\s_-]?ID|PATIENT[\s_-]?ID[\s_-]?NO)[\s:#=-]{1,3}\d{7,10}\b', re.IGNORECASE),
    ),
    (
        'DLP-SECRET-PRIVATE-KEY',
        'PEM Private Key Material',
        'critical',
        re.compile(r'-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----'),
    ),
    (
        'DLP-SECRET-API-KEY',
        'Live Payment or Cloud API Secret Key',
        'critical',
        re.compile(r'\b(?:sk_live_[A-Za-z0-9]{16,}|AKIA[0-9A-Z]{16}|ghp_[A-Za-z0-9]{20,})\b'),
    ),
)

_CARD_CANDIDATE_RE = re.compile(r'\b(?:\d[ -]*?){13,19}\b')
_SENSITIVE_METADATA_KEYS = {
    'password',
    'secret',
    'token',
    'totp_secret',
    'authorization',
    'cookie',
    'api_key',
    'private_key',
    'credit_card',
    'card_number',
    'cvv',
    'ssn',
    'mrn',
    'patient_id',
}


def _passes_luhn(digits: str) -> bool:
    if not digits.isdigit() or not (13 <= len(digits) <= 19):
        return False
    total = 0
    reverse = digits[::-1]
    for idx, ch in enumerate(reverse):
        n = int(ch)
        if idx % 2 == 1:
            n *= 2
            if n > 9:
                n -= 9
        total += n
    return total % 10 == 0


def scan_text_for_phi(text: str) -> list[DLPMatch]:
    """Scan text for hospital PHI identifiers, payment cards, or leaked secrets."""
    if not text:
        return []
    matches: list[DLPMatch] = []
    for rule_id, label, severity, pattern in DLP_PATTERNS:
        found = pattern.findall(text)
        if found:
            matches.append(DLPMatch(rule_id=rule_id, label=label, severity=severity, count=len(found)))

    # Luhn-validated payment card check
    card_hits = 0
    for candidate in _CARD_CANDIDATE_RE.findall(text):
        digits = re.sub(r'\D', '', candidate)
        if _passes_luhn(digits):
            card_hits += 1
    if card_hits:
        matches.append(
            DLPMatch(
                rule_id='DLP-PCI-CARD',
                label='Payment Card Number (Luhn validated)',
                severity='critical',
                count=card_hits,
            )
        )
    return matches


def redact_sensitive_text(text: str) -> str:
    """Replace matched PHI / secrets with redacted placeholders."""
    if not text:
        return text
    redacted = text
    for rule_id, _, _, pattern in DLP_PATTERNS:
        redacted = pattern.sub(f'[REDACTED:{rule_id}]', redacted)

    def _mask_card(match: re.Match) -> str:
        raw = match.group(0)
        digits = re.sub(r'\D', '', raw)
        if _passes_luhn(digits):
            return '[REDACTED:DLP-PCI-CARD]'
        return raw

    return _CARD_CANDIDATE_RE.sub(_mask_card, redacted)


def sanitize_metadata(value):
    """Recursively scrub sensitive keys and PHI/secret patterns from audit metadata."""
    if isinstance(value, dict):
        cleaned = {}
        for k, v in value.items():
            key_lower = str(k).lower()
            if any(sens in key_lower for sens in _SENSITIVE_METADATA_KEYS):
                cleaned[k] = '[REDACTED:SENSITIVE_KEY]'
            else:
                cleaned[k] = sanitize_metadata(v)
        return cleaned
    if isinstance(value, list):
        return [sanitize_metadata(item) for item in value]
    if isinstance(value, str):
        return redact_sensitive_text(value)
    return value
