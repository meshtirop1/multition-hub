"""
The edge appliance must not keep the readings it is sent.

Distinctive values are submitted, then the raw bytes of every file it wrote are searched for them.
"""

from __future__ import annotations

import contextlib
import io
import json
import re
import sqlite3
import tempfile
import socket
import threading
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from urllib import request as urllib_request

from django.conf import settings
from django.test import SimpleTestCase

from multition.testing import EdgeAnalysisOn
from multition_edge import telemetry as telemetry_module
from multition_edge.cli import main as edge_main
from multition_edge.engine import LocalModelRuntime
from multition_edge.server import EdgeServerConfig, create_edge_server
from multition_edge.telemetry import OfflineTelemetryQueue

STUDY_REF = 'ZEBRA-WARD-551'
SUBMISSIONS = {
    'PKG-CARDIO-ECG-01': {'heart_rate_bpm': 137.4, 'qtc_ms': 493.7, 'rr_intervals_ms': [437.31, 611.17, 439.73]},
    'PKG-METABOLIC-CGM-01': {'unit': 'mmol/L', 'hba1c_pct': 8.73, 'glucose_readings_24h': [3.171, 14.931, 17.313]},
    'PKG-VISION-CXR-01': {'scan_type': 'ZEBRA-SCAN-LABEL', 'cardiothoracic_ratio': 0.5737},
    'PKG-LAB-RISK-01': {'egfr_ml_min': 41.37, 'crp_mg_l': 73.19, 'note': 'ZEBRA-NOTE'},
}
# How the values above look as sent, and as the engine quotes them in its summaries.
LEAKS = [
    'ZEBRA', '137.4', '493.7', '437.31', '611.17', '8.73', '3.171', '14.931', '17.313', 'TIR ', 'Mean 11.8',
    '0.5737', '41.37', '73.19',
]  # fmt: skip


# A time such as 09:52:10.573712 looks like the reading 0.5737 by chance.
TIME = re.compile(rb'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{6}\+00:00')


def run_engine(package_code: str) -> dict:
    return LocalModelRuntime().run_inference(
        package_code=package_code,
        payload=SUBMISSIONS[package_code],
        reference_code='EDGE-REF',
        external_study_ref=STUDY_REF,
    )


class EdgePrivacyTests(EdgeAnalysisOn, SimpleTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.db_path = self.folder / 'edge.sqlite3'

    def leaks(self) -> list[str]:
        stored = b''.join(path.read_bytes() for path in self.folder.iterdir())
        stored = TIME.sub(b'(time)', stored)
        return [value for value in LEAKS if value.encode() in stored]

    def write_old_database(self, copies: int = 1) -> None:
        """A file as the previous version wrote it: full reports, one of them unreadable."""
        conn = sqlite3.connect(self.db_path)
        conn.execute(
            'CREATE TABLE local_runs (job_id TEXT PRIMARY KEY, package_code TEXT NOT NULL, risk_tier TEXT NOT NULL,'
            ' latency_ms INTEGER NOT NULL, created_at TEXT NOT NULL, synced INTEGER NOT NULL DEFAULT 0,'
            ' fhir_json TEXT NOT NULL)'
        )
        rows = [
            (f'{code}-{n}', code, 'high', 1, '2026-01-01', n % 2, json.dumps(run_engine(code)['fhir_diagnostic_report']))
            for code in SUBMISSIONS
            for n in range(copies)
        ]
        rows.append(('broken', 'PKG-LAB-RISK-01', 'high', 1, '2026-01-01', 0, '{"conclusion": "ZEBRA'))
        conn.executemany('INSERT INTO local_runs VALUES (?, ?, ?, ?, ?, ?, ?)', rows)
        conn.commit()
        conn.close()

    @contextlib.contextmanager
    def serving(self, telemetry: OfflineTelemetryQueue):
        licence = SimpleNamespace(valid=True, model_ref='')
        config = EdgeServerConfig(
            device_id='EDGE-TEST',
            hardware_fingerprint='fp',
            license_guard=SimpleNamespace(authorize_package=lambda code: licence),
            runtime=LocalModelRuntime(),
            telemetry=telemetry,
        )
        server = create_edge_server('127.0.0.1', 0, config)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            yield f'http://127.0.0.1:{server.server_address[1]}', config
        finally:
            server.shutdown()
            server.server_close()

    def test_a_silent_connection_is_closed(self):
        server = create_edge_server('127.0.0.1', 0, SimpleNamespace(local_token=''))
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.assertEqual(server.RequestHandlerClass.timeout, 30)
        server.RequestHandlerClass.timeout = 0.2
        threading.Thread(target=server.serve_forever, daemon=True).start()
        with socket.create_connection(server.server_address, timeout=5) as connection:
            self.assertEqual(connection.recv(1), b'')

    def post(self, base: str, package_code: str) -> dict:
        body = {'package_code': package_code, 'external_study_ref': STUDY_REF, 'payload': SUBMISSIONS[package_code]}
        request = urllib_request.Request(f'{base}/v1/inference', data=json.dumps(body).encode(), method='POST')
        with urllib_request.urlopen(request, timeout=10) as response:
            return json.load(response)

    def test_answer_is_complete_but_the_file_holds_no_readings(self):
        telemetry = OfflineTelemetryQueue(self.db_path)
        with self.serving(telemetry) as (base, _):
            for package_code in SUBMISSIONS:
                with self.subTest(package_code):
                    answer = self.post(base, package_code)
                    expected = run_engine(package_code)
                    self.assertEqual(answer['clinical_report'], expected['clinical_report'])
                    full = answer['fhir_diagnostic_report']
                    self.assertEqual(full['conclusion'], expected['clinical_report']['summary'])
                    self.assertEqual(full['subject']['identifier']['value'], STUDY_REF)

                    with urllib_request.urlopen(base + answer['fhir_url'], timeout=10) as response:
                        saved = json.load(response)
                    self.assertEqual(saved['contained'], full['contained'])
                    beyond = 'https://multition.com/fhir/StructureDefinition/readings-beyond-limits'
                    kept = [item for item in full['extension'] if item['url'] != beyond]
                    self.assertEqual(saved['extension'], kept)
                    self.assertNotIn('range', json.dumps(saved))
                    self.assertTrue(saved['conclusion'].startswith('DEMONSTRATION ONLY: Risk Tier '))
        self.assertEqual(telemetry.pending_count(), len(SUBMISSIONS))
        self.assertEqual(self.leaks(), [])

    def test_a_time_is_not_taken_for_a_reading(self):
        moment = datetime(2026, 12, 24, 9, 52, 10, 573712, tzinfo=timezone.utc)
        with mock.patch('multition_edge.engine.datetime') as clock:
            clock.now.return_value = moment
            self.write_old_database()
        OfflineTelemetryQueue(self.db_path)
        self.assertIn(moment.isoformat().encode(), self.db_path.read_bytes())
        self.assertEqual(self.leaks(), [])

    def test_old_database_is_cleaned_once_and_keeps_its_counts(self):
        self.write_old_database(copies=30)
        self.assertIn('ZEBRA', self.leaks())
        self.assertIn('TIR ', self.leaks())

        telemetry = OfflineTelemetryQueue(self.db_path)
        self.assertEqual(self.leaks(), [])
        self.assertEqual(telemetry.total_count(), 121)
        self.assertEqual(telemetry.pending_count(), 61)
        self.assertEqual(telemetry.get_fhir_report('PKG-LAB-RISK-01-0')['resourceType'], 'DiagnosticReport')
        self.assertFalse(telemetry.get_fhir_report('broken'))

        with mock.patch.object(telemetry_module, '_strip_stored_report') as strip:
            OfflineTelemetryQueue(self.db_path)
        strip.assert_not_called()

    def test_interrupted_clean_runs_again(self):
        self.write_old_database()
        with mock.patch.object(telemetry_module, '_strip_stored_report', side_effect=RuntimeError):
            with self.assertRaises(sqlite3.OperationalError):
                OfflineTelemetryQueue(self.db_path)
        self.assertEqual(OfflineTelemetryQueue(self.db_path).total_count(), 5)
        self.assertEqual(self.leaks(), [])

    def test_failed_request_does_not_log_the_error_text(self):
        with self.serving(OfflineTelemetryQueue(self.db_path)) as (base, config):
            config.runtime = SimpleNamespace(run_inference=mock.Mock(side_effect=ValueError('ZEBRA 137.4')))
            with contextlib.redirect_stderr(io.StringIO()) as log, self.assertRaises(OSError):
                self.post(base, 'PKG-CARDIO-ECG-01')
                # The handler thread logs before it closes the connection, so the log is complete here.
        self.assertIn('Request failed: ValueError', log.getvalue())
        self.assertNotIn('ZEBRA', log.getvalue())


class EdgeLocalTokenTests(SimpleTestCase):
    def create(self, host: str, token: str):
        create_edge_server(host, 0, SimpleNamespace(local_token=token)).server_close()

    def test_a_real_token_is_needed_unless_only_this_machine_can_connect(self):
        for token in ('', '  ', 'change-me-hospital-lan-bearer-token', 'CHANGEME'):
            for host in ('0.0.0.0', ''):
                with self.subTest(host=host, token=token), self.assertRaisesMessage(ValueError, 'LOCAL_TOKEN'):
                    self.create(host, token)
            self.create('127.0.0.1', token)
            self.create('localhost', token)
        self.create('0.0.0.0', 'a-real-token')

    def test_serve_stops_with_a_clear_message(self):
        with (
            tempfile.TemporaryDirectory() as folder,
            mock.patch('multition_edge.cli.EdgeLicenseGuard') as guard,
            contextlib.redirect_stderr(io.StringIO()) as err,
        ):
            guard.return_value.load_license_dir.return_value = [SimpleNamespace(valid=True)]
            db_path = Path(folder) / 'edge.sqlite3'
            code = edge_main(['serve', '--host', '0.0.0.0', '--local-token', '', '--db-path', str(db_path)])
        self.assertEqual(code, 2)
        self.assertIn('MULTITION_EDGE_LOCAL_TOKEN is missing', err.getvalue())

    def test_compose_file_has_no_default_token(self):
        compose = (Path(settings.BASE_DIR) / 'docker-compose.edge.yml').read_text(encoding='utf-8')
        self.assertIn('${MULTITION_EDGE_LOCAL_TOKEN:?', compose)
        self.assertNotIn('change-me', compose)
