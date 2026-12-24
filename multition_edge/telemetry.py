"""
Offline Usage Queue & Cloud Heartbeat Synchronizer.

Each run is saved in local SQLite as a random job ID, package code, risk tier, latency, time and a
FHIR result holding only the risk score, risk tier, confidence, the names of readings that were not
given, not scored or have no limit in the rules, and the number of unknown fields. The submitted readings,
the names of readings beyond a limit and the hospital's own study reference are not saved: they are only in
the immediate answer.
A heartbeat sends the device details and the number of runs to Multition Cloud
`/api/v1/deployments/devices/heartbeat/`, and never a result.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator
from urllib import request as urllib_request

from multition_edge.readings import NOTE_FHIR_URLS, NOTHING_REACHED_NOTE

# PRAGMA user_version of a database file that has been cleaned of readings.
CLEANED_VERSION = 1

STORED_FHIR_FIELDS = ('resourceType', 'id', 'status', 'category', 'code', 'issued', 'extension')
STORED_OBSERVATIONS = ('obs-risk-score', 'obs-confidence')


def strip_readings(fhir: dict[str, Any]) -> dict[str, Any]:
    """Copy a report for storage, keeping only fields known to hold no reading or hospital reference."""
    observations = {obs['id']: obs for obs in fhir['contained'] if obs['id'] in STORED_OBSERVATIONS}
    risk = observations['obs-risk-score']
    prefix = 'DEMONSTRATION ONLY: ' if fhir['conclusion'].startswith('DEMONSTRATION ONLY: ') else ''
    tier, score = risk['interpretation'][0]['text'], risk['valueQuantity']['value']
    note = f'{NOTHING_REACHED_NOTE} ' if NOTHING_REACHED_NOTE in fhir['conclusion'] else ''
    # Which readings are beyond a limit says something about the values, so only the immediate answer has it.
    extensions = [item for item in fhir.get('extension', []) if item.get('url') != NOTE_FHIR_URLS['readings_beyond_limits']]
    return {
        **{key: fhir[key] for key in STORED_FHIR_FIELDS if key in fhir},
        **({'extension': extensions} if 'extension' in fhir else {}),
        'subject': {'identifier': {'system': 'urn:multition:deidentified-encounter', 'value': fhir['id']}},
        'conclusion': f'{prefix}Risk Tier {tier} (Score {score:.2f}). {note}Readings are not kept on this appliance.',
        'contained': list(observations.values()),
        'result': [{'reference': f'#{obs_id}'} for obs_id in observations],
    }


def _strip_stored_report(fhir_json: str) -> str:
    """Clean one old row. A report that cannot be understood is dropped; the run still counts."""
    try:
        return json.dumps(strip_readings(json.loads(fhir_json)))
    except (ValueError, KeyError, IndexError, TypeError, AttributeError):
        return '{}'


class OfflineTelemetryQueue:
    """SQLite record of runs, without readings, for offline hospitals & OEM units."""

    def __init__(self, db_path: str | Path = 'edge_telemetry.sqlite3'):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()
        self._remove_old_readings()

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
                CREATE INDEX IF NOT EXISTS idx_local_runs_unsynced
                ON local_runs (synced)
                WHERE synced = 0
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

    def _remove_old_readings(self) -> None:
        """
        Clean a file written by an earlier version, which saved full reports.

        The file is marked as cleaned last, so an interrupted clean runs again on the next start.
        """
        with self._connect() as conn:
            if conn.execute('PRAGMA user_version').fetchone()[0] >= CLEANED_VERSION:
                return
            conn.create_function('strip_stored_report', 1, _strip_stored_report)
            conn.execute('UPDATE local_runs SET fhir_json = strip_stored_report(fhir_json)')
        with self._connect() as conn:
            conn.execute('VACUUM')  # rewrites the file, so no old bytes stay in unused space
            conn.execute(f'PRAGMA user_version = {CLEANED_VERSION}')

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
                (job_id, package_code, risk_tier, int(latency_ms), now_iso, json.dumps(strip_readings(fhir_report))),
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
        """Send device details and the number of runs since the last sync to Multition Cloud heartbeat API."""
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
