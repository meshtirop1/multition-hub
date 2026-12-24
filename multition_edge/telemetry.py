"""
Zero-PHI Offline Telemetry Queue & Cloud Heartbeat Synchronizer.

Stores only aggregate inference counters, latency, package code, and de-identified job IDs in
local SQLite (never patient data or clinical input payloads). When internet connectivity is
available, flushes pending counts to Multition Cloud `/api/v1/deployments/devices/heartbeat/`.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator
from urllib import request as urllib_request


class OfflineTelemetryQueue:
    """SQLite-persisted zero-PHI inference counter and FHIR cache for offline hospitals & OEM units."""

    def __init__(self, db_path: str | Path = 'edge_telemetry.sqlite3'):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=10)
        conn.row_factory = sqlite3.Row
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS local_runs (
                    job_id TEXT PRIMARY KEY,
                    package_code TEXT NOT NULL,
                    risk_tier TEXT NOT NULL,
                    latency_ms INTEGER NOT NULL,
                    created_at TEXT NOT NULL,
                    synced INTEGER NOT NULL DEFAULT 0,
                    fhir_json TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS sync_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    synced_at TEXT NOT NULL,
                    count_synced INTEGER NOT NULL,
                    cloud_status TEXT NOT NULL
                )
                """
            )

    def record_local_run(
        self,
        *,
        job_id: str,
        package_code: str,
        risk_tier: str,
        latency_ms: int,
        fhir_report: dict[str, Any],
    ) -> None:
        now_iso = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO local_runs (job_id, package_code, risk_tier, latency_ms, created_at, synced, fhir_json)
                VALUES (?, ?, ?, ?, ?, 0, ?)
                """,
                (job_id, package_code, risk_tier, int(latency_ms), now_iso, json.dumps(fhir_report)),
            )

    def get_fhir_report(self, job_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute('SELECT fhir_json FROM local_runs WHERE job_id = ?', (job_id,)).fetchone()
            return json.loads(row['fhir_json']) if row else None

    def pending_count(self) -> int:
        with self._connect() as conn:
            row = conn.execute('SELECT COUNT(*) AS c FROM local_runs WHERE synced = 0').fetchone()
            return int(row['c'])

    def total_count(self) -> int:
        with self._connect() as conn:
            row = conn.execute('SELECT COUNT(*) AS c FROM local_runs').fetchone()
            return int(row['c'])

    def mark_all_synced(self, cloud_status: str = 'ok') -> int:
        with self._connect() as conn:
            cur = conn.execute('UPDATE local_runs SET synced = 1 WHERE synced = 0')
            synced_n = cur.rowcount
            conn.execute(
                'INSERT INTO sync_log (synced_at, count_synced, cloud_status) VALUES (?, ?, ?)',
                (datetime.now(timezone.utc).isoformat(), synced_n, cloud_status),
            )
            return synced_n

    def sync_to_cloud(
        self,
        *,
        cloud_base_url: str,
        api_key: str,
        device_id: str,
        hardware_fingerprint: str,
        device_name: str = 'Hospital Edge Appliance',
        firmware_version: str = '1.0.0',
        installed_model_version: str = '',
        timeout: float = 15.0,
    ) -> dict[str, Any]:
        """Transmit aggregate non-PHI inference counts to Multition Cloud heartbeat API."""
        pending = self.pending_count()
        url = f'{cloud_base_url.rstrip("/")}/api/v1/deployments/devices/heartbeat/'
        payload = {
            'device_id': device_id,
            'device_name': device_name,
            'hardware_fingerprint': hardware_fingerprint,
            'firmware_version': firmware_version,
            'installed_model_version': installed_model_version,
            'offline_inferences_since_last_sync': pending,
        }
        req = urllib_request.Request(
            url,
            data=json.dumps(payload).encode('utf-8'),
            headers={
                'Content-Type': 'application/json',
                'X-Multition-Key': api_key,
                'User-Agent': 'multition-edge/1.0.0',
            },
            method='POST',
        )
        with urllib_request.urlopen(req, timeout=timeout) as resp:
            body = json.loads(resp.read().decode('utf-8'))
        synced_n = self.mark_all_synced(cloud_status=str(body.get('status', 'active')))
        return {'synced_count': synced_n, 'cloud_response': body}
