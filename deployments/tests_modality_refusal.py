"""
Tests that unknown modalities and unknown packages are refused with clear 4xx errors
across both engines and every caller (API, async job, staff sandbox, and edge server),
using no quota, storing no completed job, and logging no payload on the edge server.
"""

from __future__ import annotations

import contextlib
import io
import json
import logging
import tempfile
import threading
from datetime import timedelta
from pathlib import Path
from unittest import mock
from urllib import error as urllib_error
from urllib import request as urllib_request

from django.core.cache import cache
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import User
from deployments.engine import (
    SUPPORTED_MODALITIES,
    UnsupportedModalityError,
    run_model_analysis,
    validate_modality,
)
from deployments.licensing import get_license_public_key_hex
from deployments.limits import reserve_monthly_quota
from deployments.models import (
    ClientDeployment,
    DeploymentApiKey,
    InferenceJob,
    ModelLicenseCertificate,
    ModelPackage,
)
from deployments.tasks import (
    execute_inference_job,
    queue_inference_job,
    run_inference_job_task,
)
from deployments.tests_not_for_sale import make_sellable
from deployments.tests_payload_privacy import SUBMISSIONS
from multition.testing import EdgeAnalysisOn, health_division
from multition_edge.engine import (
    LocalModelRuntime,
    UnsupportedModalityError as EdgeUnsupportedModalityError,
)
from multition_edge.license_guard import EdgeLicenseGuard
from multition_edge.server import EdgeServerConfig, create_edge_server
from multition_edge.telemetry import OfflineTelemetryQueue
from security_ops.crypto import encrypt_text

INFERENCE_URL = '/api/v1/deployments/inference/'


class _MemoryLogHandler(logging.Handler):
    def __init__(self):
        super().__init__()
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.messages.append(self.format(record))


@override_settings(CLINICAL_ANALYSIS_ENABLED=True)
class HostedEngineModalityValidationTests(SimpleTestCase):
    def test_supported_modalities_all_run(self):
        for modality in sorted(SUPPORTED_MODALITIES):
            with self.subTest(modality=modality):
                self.assertEqual(validate_modality(modality), modality)
                result = run_model_analysis(modality, SUBMISSIONS[modality][0], 'demo v1')
                self.assertIn('risk_score', result)
                self.assertIn('clinical_report', result)

    def test_unknown_or_empty_modalities_raise_instead_of_running_lab_rules(self):
        for bad in ('dermatology_scan', 'unknown', '', '   ', None, 123, ['ecg_biosignal']):
            with self.subTest(modality=bad):
                with self.assertRaises(UnsupportedModalityError) as ctx:
                    run_model_analysis(bad, {'egfr_ml_min': 30, 'spo2_pct': 85}, 'demo v1')
                self.assertIn('Supported modalities', str(ctx.exception))


@override_settings(CLINICAL_ANALYSIS_ENABLED=True)
class HostedCallersModalityRefusalTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = User.objects.create_superuser(
            email='modality-admin@multitionhealth.com',
            password='StrongPassword2026!',
            full_name='Modality Admin',
        )

    def setUp(self):
        cache.clear()
        self.api = APIClient()
        self.valid_pkg = ModelPackage.objects.create(
            division=health_division(),
            code='PKG-VALID-ECG-01',
            slug='pkg-valid-ecg-01',
            name='Valid ECG Package',
            description='Supported modality test package.',
            modality=ModelPackage.Modality.ECG_BIOSIGNAL,
        )
        self.unknown_pkg = ModelPackage.objects.create(
            division=health_division(),
            code='PKG-UNKNOWN-MOD-01',
            slug='pkg-unknown-mod-01',
            name='Unknown Modality Package',
            description='Package with a modality not implemented in the engine.',
            modality='dermatology_scan',
        )
        make_sellable(self, self.valid_pkg, self.admin)
        make_sellable(self, self.unknown_pkg, self.admin)

        self.deployment = ClientDeployment.objects.create(
            client_code='CLI-MOD-01',
            organization_name='Modality Guard Hospital',
            monthly_call_quota=1,
            input_retention_until=timezone.localdate() + timedelta(days=30),
        )
        self.deployment.licensed_packages.set([self.valid_pkg, self.unknown_pkg])
        _, self.live_key = DeploymentApiKey.issue_key(
            deployment=self.deployment, name='Live Key', environment='live'
        )
        _, self.test_key = DeploymentApiKey.issue_key(
            deployment=self.deployment, name='Test Key', environment='test'
        )

    @override_settings(CELERY_TASK_ALWAYS_EAGER=True)
    def test_api_refuses_unknown_modality_sync_and_async_without_quota_or_job(self):
        for run_async in (False, True):
            for key in (self.live_key, self.test_key):
                with self.subTest(run_async=run_async, test_key=(key == self.test_key)):
                    resp = self.api.post(
                        INFERENCE_URL,
                        {
                            'package_code': self.unknown_pkg.code,
                            'async': run_async,
                            'payload': {'egfr_ml_min': 25, 'spo2_pct': 82},
                        },
                        format='json',
                        HTTP_X_MULTITION_KEY=key,
                    )
                    self.assertEqual(resp.status_code, 400)
                    self.assertIn('Unsupported modality', resp.json()['detail'])
                    self.assertNotIn('risk_score', resp.json())

        self.assertEqual(InferenceJob.objects.count(), 0)
        self.assertEqual(self.deployment.current_month_usage(), 0)

        # Confirm the single live quota unit is still available in cache and DB.
        ok_resp = self.api.post(
            INFERENCE_URL,
            {'package_code': self.valid_pkg.code, 'payload': {'heart_rate_bpm': 78}},
            format='json',
            HTTP_X_MULTITION_KEY=self.live_key,
        )
        self.assertEqual(ok_resp.status_code, 201)
        self.assertEqual(self.deployment.current_month_usage(), 1)

    def test_api_refuses_unknown_or_mismatched_request_modality_and_unknown_package(self):
        for body, expected_status in (
            ({'package_code': self.valid_pkg.code, 'modality': 'unknown_scan', 'payload': {}}, 400),
            ({'package_code': self.valid_pkg.code, 'modality': 'clinical_lab_panel', 'payload': {}}, 400),
            ({'package_code': 'PKG-DOES-NOT-EXIST', 'payload': {}}, 403),
            ({'package_code': ['not-a-string'], 'payload': {}}, 400),
        ):
            with self.subTest(body=body):
                resp = self.api.post(
                    INFERENCE_URL,
                    body,
                    format='json',
                    HTTP_X_MULTITION_KEY=self.live_key,
                )
                self.assertEqual(resp.status_code, expected_status)
                self.assertIn('detail', resp.json())

        self.assertEqual(InferenceJob.objects.count(), 0)
        self.assertEqual(self.deployment.current_month_usage(), 0)

    def test_execute_inference_job_refuses_unknown_modality_releases_quota_and_keeps_no_input(self):
        reservation = reserve_monthly_quota(self.deployment, 1)
        self.assertTrue(reservation.allowed)
        job = InferenceJob.objects.create(
            deployment=self.deployment,
            package=self.unknown_pkg,
            modality=self.unknown_pkg.modality,
            status=InferenceJob.Status.QUEUED,
            billable_units=1,
        )
        secret_marker = 'PATIENT-SENSITIVE-READING-9911'

        with self.assertLogs('deployments.tasks', level='WARNING') as captured:
            result = execute_inference_job(job, {'lesion_note': secret_marker, 'egfr_ml_min': 22})

        self.assertIsNone(result)
        job.refresh_from_db()
        self.assertEqual(job.status, InferenceJob.Status.FAILED)
        self.assertEqual(job.billable_units, 0)
        self.assertEqual(job.clinical_report, {})
        self.assertEqual(job.fhir_diagnostic_report, {})
        self.assertIsNone(job.retained_input)
        self.assertIn('Unsupported modality', job.error_message)
        self.assertNotIn(secret_marker, job.error_message)
        self.assertNotIn(secret_marker, '\n'.join(captured.output))

        # The reserved quota unit was released back to the cache.
        self.assertEqual(self.deployment.current_month_usage(), 0)
        self.assertTrue(reserve_monthly_quota(self.deployment, 1).allowed)

    def test_queue_and_async_worker_refuse_unknown_modality_and_release_quota(self):
        # 1. queue_inference_job refuses before enqueueing to Celery
        reservation = reserve_monthly_quota(self.deployment, 1)
        self.assertTrue(reservation.allowed)
        queued_job = InferenceJob.objects.create(
            deployment=self.deployment,
            package=self.unknown_pkg,
            modality=self.unknown_pkg.modality,
            status=InferenceJob.Status.QUEUED,
            billable_units=1,
        )
        with mock.patch('deployments.tasks.run_inference_job_task.delay') as delay_mock:
            queue_inference_job(queued_job, {'egfr_ml_min': 20})
        delay_mock.assert_not_called()
        queued_job.refresh_from_db()
        self.assertEqual(queued_job.status, InferenceJob.Status.FAILED)
        self.assertEqual(queued_job.billable_units, 0)
        self.assertIn('Unsupported modality', queued_job.error_message)

        # 2. run_inference_job_task refuses if a bad-modality job reaches a worker directly
        worker_reservation = reserve_monthly_quota(self.deployment, 1)
        self.assertTrue(worker_reservation.allowed)
        worker_job = InferenceJob.objects.create(
            deployment=self.deployment,
            package=self.unknown_pkg,
            modality=self.unknown_pkg.modality,
            status=InferenceJob.Status.QUEUED,
            billable_units=1,
        )
        encrypted = encrypt_text(json.dumps({'egfr_ml_min': 20}), aad=str(worker_job.id))
        task_result = run_inference_job_task(str(worker_job.pk), encrypted)
        self.assertEqual(task_result['status'], InferenceJob.Status.FAILED)
        worker_job.refresh_from_db()
        self.assertEqual(worker_job.status, InferenceJob.Status.FAILED)
        self.assertEqual(worker_job.billable_units, 0)
        self.assertEqual(worker_job.clinical_report, {})
        self.assertEqual(worker_job.fhir_diagnostic_report, {})
        self.assertIn('Unsupported modality', worker_job.error_message)
        self.assertEqual(self.deployment.current_month_usage(), 0)
        self.assertTrue(reserve_monthly_quota(self.deployment, 1).allowed)

    def test_sandbox_refuses_unknown_modality_with_400_and_stores_no_job(self):
        self.client.force_login(self.admin)
        sandbox_url = reverse('deployments:sandbox')

        resp = self.client.post(
            sandbox_url,
            {
                'package_id': str(self.unknown_pkg.pk),
                'client_id': str(self.deployment.pk),
                'payload_json': '{"egfr_ml_min": 25}',
            },
        )
        self.assertEqual(resp.status_code, 400)
        self.assertIn('Unsupported modality', resp.content.decode())
        self.assertEqual(InferenceJob.objects.count(), 0)
        self.assertEqual(self.deployment.current_month_usage(), 0)

        bad_id_resp = self.client.post(
            sandbox_url,
            {
                'package_id': 'not-a-valid-uuid',
                'client_id': str(self.deployment.pk),
                'payload_json': '{}',
            },
        )
        self.assertEqual(bad_id_resp.status_code, 404)
        self.assertEqual(InferenceJob.objects.count(), 0)


class EdgeEngineAndServerModalityRefusalTests(EdgeAnalysisOn, TestCase):
    def setUp(self):
        self.known_pkg = ModelPackage.objects.create(
            division=health_division(),
            code='PKG-CARDIO-ECG-01',
            slug='pkg-edge-refusal-cardio',
            name='Edge CardioAI',
            description='Known edge package.',
            modality=ModelPackage.Modality.ECG_BIOSIGNAL,
        )
        self.unknown_pkg = ModelPackage.objects.create(
            division=health_division(),
            code='PKG-DERM-UNKNOWN-01',
            slug='pkg-edge-refusal-derm',
            name='Unknown Edge Package',
            description='Unknown edge package.',
            modality='dermatology_scan',
        )
        self.dep = ClientDeployment.objects.create(
            client_code='CLI-EDGE-REFUSAL',
            organization_name='Edge Refusal Hospital',
            delivery_mode=ClientDeployment.DeliveryMode.ON_PREM_APPLIANCE,
        )
        self.dep.licensed_packages.set([self.known_pkg, self.unknown_pkg])

    def test_edge_runtime_refuses_unknown_package_and_bad_or_conflicting_modality(self):
        runtime = LocalModelRuntime()
        cases = [
            {'package_code': 'PKG-DERM-UNKNOWN-01', 'payload': {'egfr_ml_min': 20}},
            {'package_code': 'PKG-DERM-UNKNOWN-01', 'payload': {'modality': 'dermatology_scan'}},
            {'package_code': 'PKG-DERM-UNKNOWN-01', 'payload': {'modality': 42}},
            {'package_code': 'PKG-CARDIO-ECG-01', 'modality': 'clinical_lab_panel', 'payload': {}},
            {'package_code': 'PKG-CARDIO-ECG-01', 'modality': 'unknown_scan', 'payload': {}},
            {'package_code': '', 'payload': {}},
        ]
        for kwargs in cases:
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(EdgeUnsupportedModalityError):
                    runtime.run_inference(**kwargs)
        # An X-ray names its own kind of picture here. That says nothing about the package.
        answer = runtime.run_inference(package_code='PKG-VISION-CXR-01', payload={'modality': 'CR', 'cardiothoracic_ratio': 0.5})
        self.assertEqual(answer['modality'], 'chest_xray_dicom')

    def test_edge_server_returns_4xx_stores_no_run_and_logs_no_payload(self):
        hw_fp = 'EDGE-REFUSAL-HW-01'
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            lic_dir = tmp / 'licenses'
            lic_dir.mkdir()
            for pkg in (self.known_pkg, self.unknown_pkg):
                cert = ModelLicenseCertificate(
                    deployment=self.dep,
                    package=pkg,
                    license_type=ModelLicenseCertificate.LicenseType.PILOT_TRIAL,
                    hardware_binding=hw_fp,
                    expires_at=timezone.now() + timedelta(days=30),
                )
                cert.sign_and_save()
                (lic_dir / f'{cert.license_key}.json').write_text(
                    json.dumps(cert.export_portable_bundle()),
                    encoding='utf-8',
                )

            guard = EdgeLicenseGuard(
                public_key=get_license_public_key_hex(),
                hardware_fingerprint=hw_fp,
            )
            loaded = guard.load_license_dir(lic_dir)
            self.assertEqual(sum(1 for st in loaded if st.valid), 2)

            telemetry = OfflineTelemetryQueue(tmp / 'edge.sqlite3')
            cfg = EdgeServerConfig(
                device_id='EDGE-REFUSAL-01',
                hardware_fingerprint=hw_fp,
                license_guard=guard,
                runtime=LocalModelRuntime(),
                telemetry=telemetry,
                local_token='edge-test-token-1234',
            )
            server = create_edge_server('127.0.0.1', 0, cfg)
            port = server.server_address[1]
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()

            stdout_buf = io.StringIO()
            stderr_buf = io.StringIO()
            log_handler = _MemoryLogHandler()
            root_logger = logging.getLogger()
            root_logger.addHandler(log_handler)
            try:
                with contextlib.redirect_stdout(stdout_buf), contextlib.redirect_stderr(stderr_buf):
                    requests_to_refuse = [
                        (
                            {
                                'package_code': self.unknown_pkg.code,
                                'payload': {'secret_phi': 'EDGE-SECRET-PAYLOAD-1', 'egfr_ml_min': 20},
                            },
                            400,
                            'EDGE-SECRET-PAYLOAD-1',
                        ),
                        (
                            {
                                'package_code': self.known_pkg.code,
                                'modality': 'unknown_scan',
                                'payload': {'secret_phi': 'EDGE-SECRET-PAYLOAD-2', 'heart_rate_bpm': 130},
                            },
                            400,
                            'EDGE-SECRET-PAYLOAD-2',
                        ),
                        (
                            {
                                'package_code': 'PKG-UNLICENSED-99',
                                'payload': {'secret_phi': 'EDGE-SECRET-PAYLOAD-3'},
                            },
                            403,
                            'EDGE-SECRET-PAYLOAD-3',
                        ),
                    ]
                    for body, expected_code, marker in requests_to_refuse:
                        with self.subTest(package_code=body['package_code'], expected_code=expected_code):
                            req = urllib_request.Request(
                                f'http://127.0.0.1:{port}/v1/inference',
                                data=json.dumps(body).encode('utf-8'),
                                headers={
                                    'Content-Type': 'application/json',
                                    'X-Edge-Token': 'edge-test-token-1234',
                                },
                                method='POST',
                            )
                            with self.assertRaises(urllib_error.HTTPError) as ctx:
                                urllib_request.urlopen(req, timeout=5)
                            self.assertEqual(ctx.exception.code, expected_code)
                            err_body = json.loads(ctx.exception.read().decode('utf-8'))
                            self.assertIn('detail', err_body)
                            self.assertNotIn(marker, json.dumps(err_body))
            finally:
                root_logger.removeHandler(log_handler)
                server.shutdown()
                server.server_close()

            self.assertEqual(telemetry.total_count(), 0)
            self.assertEqual(telemetry.pending_count(), 0)
            combined_logs = stdout_buf.getvalue() + stderr_buf.getvalue() + '\n'.join(log_handler.messages)
            for marker in ('EDGE-SECRET-PAYLOAD-1', 'EDGE-SECRET-PAYLOAD-2', 'EDGE-SECRET-PAYLOAD-3'):
                self.assertNotIn(marker, combined_logs)
