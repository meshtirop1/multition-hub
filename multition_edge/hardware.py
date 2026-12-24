"""
Deterministic hardware fingerprinting for Hospital On-Premise Appliances & OEM Medical Hardware.
Reads Linux /etc/machine-id, DMI product UUID, or platform/MAC metadata to derive a stable
SHA-256 hardware fingerprint. Honors MULTITION_EDGE_FINGERPRINT for TPM2 / HSM attestation bridges.
"""

from __future__ import annotations

import hashlib
import os
import platform
import uuid
from pathlib import Path


def _read_first_existing(paths: list[str]) -> str:
    for raw_path in paths:
        p = Path(raw_path)
        try:
            if p.is_file():
                content = p.read_text(encoding='utf-8', errors='ignore').strip()
                if content:
                    return content
        except OSError:
            continue
    return ''


def get_hardware_fingerprint(override: str = '') -> str:
    """Return a deterministic hardware binding fingerprint for offline license verification."""
    explicit = (override or os.environ.get('MULTITION_EDGE_FINGERPRINT', '')).strip()
    if explicit:
        return explicit

    machine_id = _read_first_existing([
        '/etc/machine-id',
        '/var/lib/dbus/machine-id',
        '/sys/class/dmi/id/product_uuid',
        '/proc/device-tree/serial-number',
    ])
    components = [
        platform.system(),
        platform.machine(),
        platform.node(),
        str(uuid.getnode()),
        machine_id,
    ]
    digest = hashlib.sha256('|'.join(components).encode('utf-8')).hexdigest().upper()
    return f'MHT-HW-{digest[:24]}'
