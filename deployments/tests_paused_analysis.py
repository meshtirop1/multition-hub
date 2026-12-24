"""While CLINICAL_ANALYSIS_ENABLED is off, no way into the engine gives a result, stores readings or costs anything."""

from __future__ import annotations

import json
import os
import runpy
import tempfile
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from urllib import error as urllib_error
from urllib import request as urllib_request

from django.conf import settings
from django.test import SimpleTestCase, override_settings
from django.urls import reverse
from rest_framework.test import APIClient

from accounts.models import AuditEvent
from deployments.engine import ANALYSIS_PAUSED_MESSAGE, OLD_RESULT_NOTICE, AnalysisPaused, run_model_analysis
from deployments.models import DeploymentApiKey, InferenceJob
from deployments.seed_deployments import seed_deployments_demo
from deployments.tasks import execute_inference_job, queue_inference_job, run_inference_job_task
from deployments.tests_not_for_sale import make_sellable
from deployments.tests_payload_privacy import PayloadPrivacyTestCase
from multition_edge.engine import PACKAGE_MODALITY_MAP, LocalModelRuntime
from multition_edge.readings import AnalysisPaused as EdgeAnalysisPaused
from multition_edge.server import EdgeServerConfig, create_edge_server
from multition_edge.telemetry import OfflineTelemetryQueue

READING = {'heart_rate_bpm': 72}
ADDRESS = '/api/v1/deployments/inference/'


class PauseDefaultTests(SimpleTestCase):
    def default(self, **env):
        production = {
            'DJANGO_SECRET_KEY': 'x' * 60, 'MULTITION_DATA_ENCRYPTION_KEY': 'y' * 60, 'DJANGO_ALLOWED_HOSTS': 'example.com',
        }
        with mock.patch.dict(os.environ, {**production, **env}):
            if 'CLINICAL_ANALYSIS_ENABLED' not in env:
                os.environ.pop('CLINICAL_ANALYSIS_ENABLED', None)
            return runpy.run_path(str(Path(settings.BASE_DIR) / 'multition' / 'settings.py'))['CLINICAL_ANALYSIS_ENABLED']

    def test_it_is_off_without_debug_until_somebody_turns_it_on(self):
        self.assertIs(self.default(DJANGO_DEBUG='false'), False)
        self.assertIs(self.default(DJANGO_DEBUG='false', CLINICAL_ANALYSIS_ENABLED=''), False)
        self.assertIs(self.default(DJANGO_DEBUG='false', CLINICAL_ANALYSIS_ENABLED='true'), True)

    def test_it_is_on_with_debug_unless_somebody_turns_it_off(self):
        self.assertIs(self.default(DJANGO_DEBUG='true'), True)
        self.assertIs(self.default(DJANGO_DEBUG='true', CLINICAL_ANALYSIS_ENABLED='false'), False)


@override_settings(CLINICAL_ANALYSIS_ENABLED=False)
class PausedAnalysisTests(PayloadPrivacyTestCase):
    def assertRefused(self, job):
        job.refresh_from_db()
        self.assertEqual((job.status, job.billable_units, job.error_message), ('failed', 0, ANALYSIS_PAUSED_MESSAGE))
        self.assertEqual(set(job.result.values()), {None})
        self.assertEqual((job.clinical_report, job.input_fingerprint, job.retained_input), ({}, '', None))

    def test_no_kind_of_model_answers(self):
        for modality in self.packages:
            with self.assertRaises(AnalysisPaused):
                run_model_analysis(modality, READING, 'any')

    def test_the_api_stores_nothing_and_uses_no_quota(self):
        make_sellable(self, self.packages['ecg_biosignal'], self.admin)
        _key, live = DeploymentApiKey.issue_key(deployment=self.deployment, name='Live')
        reserve = self.enterContext(mock.patch('deployments.api_views.reserve_monthly_quota'))
        for key in (self.raw_key, live):
            for extra in ({}, {'async': True}):
                for payload in (READING, {'heart_rate_bpm': 'bad'}):
                    body = {'package_code': self.packages['ecg_biosignal'].code, 'payload': payload, **extra}
                    answer = APIClient().post(ADDRESS, body, format='json', HTTP_X_MULTITION_KEY=key)
                    self.assertEqual((answer.status_code, answer.json()), (503, {'detail': ANALYSIS_PAUSED_MESSAGE}))
        self.assertFalse(InferenceJob.objects.exists())
        self.assertFalse(AuditEvent.objects.filter(action='clinical_inference_executed').exists())
        reserve.assert_not_called()

    def test_a_wrong_key_is_refused_first(self):
        answer = APIClient().post(ADDRESS, {}, format='json', HTTP_X_MULTITION_KEY='mht_live_wrong')
        self.assertEqual(answer.status_code, 401)

    def test_every_function_that_takes_a_job_refuses_it(self):
        for start in (execute_inference_job, queue_inference_job):
            job = self.new_job()
            with self.subTest(start=start.__name__), mock.patch('deployments.tasks.run_inference_job_task.delay') as send:
                self.assertIsNone(start(job, READING))
                send.assert_not_called()
                self.assertRefused(job)

    def test_a_waiting_job_fails_and_gives_its_quota_back_once(self):
        for status in ('queued', 'processing'):
            job = self.new_job()
            with override_settings(CLINICAL_ANALYSIS_ENABLED=True):
                with mock.patch('deployments.tasks.run_inference_job_task.delay') as send:
                    queue_inference_job(job, READING)
            message = send.call_args.args
            InferenceJob.objects.filter(pk=job.pk).update(billable_units=1, status=status, input_fingerprint='')
            with self.subTest(status=status), mock.patch('deployments.tasks.release_monthly_quota') as release:
                for _delivery in range(2):
                    self.assertEqual(run_inference_job_task(*message)['risk_tier'], None)
                self.assertRefused(job)
                release.assert_called_once_with(self.deployment.pk, 1, at=job.created_at)
            with override_settings(CLINICAL_ANALYSIS_ENABLED=True):
                run_inference_job_task(*message)  # the same message once more, after the pause
            self.assertRefused(job)

    def test_the_sandbox_shows_the_message_and_no_result(self):
        self.client.force_login(self.admin)
        page = self.client.post(
            reverse('deployments:sandbox'),
            {
                'package_id': self.packages['ecg_biosignal'].pk, 'client_id': self.deployment.pk,
                'payload_json': '{"heart_rate_bpm": 72}',
            },
        )
        self.assertContains(page, ANALYSIS_PAUSED_MESSAGE, status_code=503)
        self.assertIsNone(page.context['job'])
        self.assertContains(self.client.get(reverse('deployments:sandbox')), ANALYSIS_PAUSED_MESSAGE)
        self.assertFalse(InferenceJob.objects.exists())

    def test_the_sample_data_has_no_analysed_jobs(self):
        seed_deployments_demo()
        self.assertFalse(InferenceJob.objects.exists())

    def test_an_earlier_result_carries_a_warning(self):
        with override_settings(CLINICAL_ANALYSIS_ENABLED=True):
            answer = self.submit('ecg_biosignal', READING).json()
            self.assertNotIn('notice', answer)
        job = self.new_job()
        address = f'{ADDRESS}{answer["job_id"]}/'
        self.assertEqual(self.api.get(address).json()['notice'], OLD_RESULT_NOTICE)
        self.assertNotIn('notice', self.api.get(f'{ADDRESS}{job.pk}/').json())
        self.client.force_login(self.admin)
        page = reverse('deployments:report_detail', kwargs={'pk': answer['job_id']})
        self.assertContains(self.client.get(page), OLD_RESULT_NOTICE)
        with override_settings(CLINICAL_ANALYSIS_ENABLED=True):
            self.assertNotContains(self.client.get(page), OLD_RESULT_NOTICE)


class PausedEdgeTests(SimpleTestCase):
    """The edge program has the same switch, and it is off unless somebody turns it on."""

    def switch(self, value=None):
        patch = mock.patch.dict(os.environ, {} if value is None else {'CLINICAL_ANALYSIS_ENABLED': value})
        self.enterContext(patch)
        if value is None:
            os.environ.pop('CLINICAL_ANALYSIS_ENABLED', None)

    def ask(self, payload, token='secret-for-this-test'):
        """(status, answer, runs recorded) of the edge server."""
        folder = self.enterContext(tempfile.TemporaryDirectory())
        telemetry = OfflineTelemetryQueue(Path(folder) / 'edge.sqlite3')
        config = EdgeServerConfig(
            device_id='EDGE', hardware_fingerprint='HW', runtime=LocalModelRuntime(), telemetry=telemetry,
            license_guard=SimpleNamespace(authorize_package=lambda code: SimpleNamespace(valid=True, model_ref='')),
            local_token='secret-for-this-test',
        )  # fmt: skip
        server = create_edge_server('127.0.0.1', 0, config)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        request = urllib_request.Request(
            f'http://127.0.0.1:{server.server_address[1]}/v1/inference', headers={'X-Edge-Token': token},
            data=b'' if payload is None else json.dumps({'package_code': 'PKG-CARDIO-ECG-01', 'payload': payload}).encode(),
        )  # fmt: skip
        try:
            with urllib_request.urlopen(request, timeout=10) as response:
                return response.status, json.load(response), telemetry.total_count()
        except urllib_error.HTTPError as exc:
            with exc:
                return exc.code, json.load(exc), telemetry.total_count()
        finally:
            server.shutdown()
            server.server_close()

    def test_it_is_off_unless_somebody_turns_it_on(self):
        for value in (None, '', 'false', '0', 'off', 'no', 'maybe'):
            self.switch(value)
            for code in PACKAGE_MODALITY_MAP:
                with self.subTest(value=value, code=code), self.assertRaises(EdgeAnalysisPaused) as ctx:
                    LocalModelRuntime().run_inference(package_code=code, payload=READING)
                self.assertEqual(str(ctx.exception), ANALYSIS_PAUSED_MESSAGE)
        for value in ('true', 'TRUE', '1', 'yes', 'on', ' on '):
            self.switch(value)
            result = LocalModelRuntime().run_inference(package_code='PKG-CARDIO-ECG-01', payload=READING)
            self.assertTrue(result['risk_tier'])

    def test_the_server_refuses_and_records_nothing(self):
        self.switch()
        for payload in (READING, {'heart_rate_bpm': 'bad'}, {}):
            self.assertEqual(self.ask(payload), (503, {'detail': ANALYSIS_PAUSED_MESSAGE}, 0))
        self.switch('true')
        status, answer, runs = self.ask(READING)
        self.assertEqual((status, runs), (201, 1))
        self.assertTrue(answer['risk_tier'])

    def test_a_wrong_token_is_refused_first(self):
        self.switch()
        # Without a body: the server does not read it before a 401, and Windows may then cut the connection.
        self.assertEqual(self.ask(None, token='wrong')[0], 401)

    def test_the_container_file_keeps_it_off(self):
        compose = (Path(settings.BASE_DIR) / 'docker-compose.edge.yml').read_text(encoding='utf-8')
        self.assertIn('CLINICAL_ANALYSIS_ENABLED: "${CLINICAL_ANALYSIS_ENABLED:-false}"', compose)
