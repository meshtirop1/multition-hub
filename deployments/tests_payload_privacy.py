"""
What a client submits for analysis is health data and must not be stored.

Each entry point is given distinctive values, then every column of every table in the database is
searched for them.
"""

from __future__ import annotations

import hashlib
import importlib
import json
import re
from datetime import timedelta
from unittest import mock

from django.apps import apps
from django.contrib.admin.sites import site as admin_site
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from kombu.exceptions import OperationalError
from rest_framework.test import APIClient

from accounts.models import AuditEvent, Role, User, UserRoleAssignment
from deployments.engine import SUPPORTED_MODALITIES
from deployments.forms import ClientDeploymentForm
from deployments.licensing import canonical_json, fingerprint_payload
from deployments.models import JOB_KINDS, ClientDeployment, DeploymentApiKey, InferenceJob, ModelPackage
from deployments.tasks import (
    execute_inference_job,
    purge_expired_inputs,
    queue_inference_job,
    run_inference_job_task,
)
from multition.testing import health_division
from security_ops.crypto import encrypt_text
from security_ops.retention import apply_retention

# Submitted values for each kind of model, and how each would look if it leaked.
SUBMISSIONS = {
    'ecg_biosignal': (
        {'heart_rate_bpm': 137.4, 'qtc_ms': 493.7, 'st_deviation_mm': 1.37, 'rr_intervals_ms': [437.31, 611.17, 439.73]},
        ['137.4', '137 BPM', '493.7', '494 ms', '1.37', '+1.4 mm', '437.31', '611.17'],
    ),
    'glycemic_metabolic': (
        {
            'unit': 'mmol/L', 'fasting_glucose_mmol': 9.137, 'hba1c_pct': 8.73,
            'glucose_readings_24h': [3.171, 14.931, 17.313], 'bmi': 33.71,
        },
        ['9.137', '9.14', '8.73', '8.7%', '3.171', '14.931', '17.313', '11.8 mmol', 'TIR ', '33.71', '33.7 kg'],
    ),
    'chest_xray_dicom': (
        {'scan_type': 'ZEBRA-SCAN-LABEL', 'cardiothoracic_ratio': 0.5737, 'pulmonary_opacity_score': 0.6137},
        ['ZEBRA-SCAN-LABEL', '0.5737', '0.574', 'CTR 0.57', '0.6137', '0.614', 'p=0.61'],
    ),
    'clinical_lab_panel': (
        {'egfr_ml_min': 41.37, 'crp_mg_l': 73.19, 'spo2_pct': 88.37, 'free_text': 'ZEBRA-NOTE'},
        ['41.37', '41.4', '41 mL', '73.19', '73.2', '88.37', '88.4', '88%', 'ZEBRA-NOTE'],
    ),
}
SUBMISSIONS['multimodal_risk'] = SUBMISSIONS['clinical_lab_panel']  # answered by the same rules


def without_times(text: str) -> str:
    """The digits of a time of day such as 02:57:19.137293 can look like a reading."""
    return re.sub(r'\d\d:\d\d:\d\d(\.\d+)?', '', text)


def database_text() -> str:
    """Every value in every table, including sessions and the audit log, as one string."""
    parts = []
    with connection.cursor() as cursor:
        for table in connection.introspection.table_names(cursor):
            cursor.execute(f'SELECT * FROM {connection.ops.quote_name(table)}')
            parts.extend(str(value) for row in cursor.fetchall() for value in row if value is not None)
    return without_times('\n'.join(parts))


@override_settings(CLINICAL_ANALYSIS_ENABLED=True)
class PayloadPrivacyTestCase(TestCase):
    def setUp(self):
        cache.clear()
        self.admin = User.objects.create_superuser(
            email='privacy-admin@multitionhealth.com', password='StrongPassword123!', full_name='Privacy Admin'
        )
        self.deployment = ClientDeployment.objects.create(
            client_code='CLI-PRIVACY', organization_name='Privacy Hospital', monthly_call_quota=0
        )
        self.packages = {}
        for modality, _ in JOB_KINDS:  # The others are never analysed, see tests_kinds.py.
            package = ModelPackage.objects.create(
                division=health_division(),
                code=f'PKG-{modality}', slug=f'pkg-{modality}', name='Test Package', modality=modality
            )
            self.packages[modality] = package
            self.deployment.licensed_packages.add(package)
        _key, self.raw_key = DeploymentApiKey.issue_key(
            deployment=self.deployment, name='Privacy', environment='test', rate_limit_per_minute=1000
        )
        self.api = APIClient()
        self.api.credentials(HTTP_X_MULTITION_KEY=self.raw_key)

    def submit(self, modality, payload, **extra):
        return self.api.post(
            '/api/v1/deployments/inference/',
            {'package_code': self.packages[modality].code, 'payload': payload, **extra},
            format='json',
        )

    def new_job(self, modality='ecg_biosignal'):
        return InferenceJob.objects.create(
            deployment=self.deployment, package=self.packages[modality], modality=modality
        )

    def opt_in(self, days=30):
        self.deployment.input_retention_until = timezone.localdate() + timedelta(days=days)
        self.deployment.save()

    def assertNotStored(self, markers):
        stored = database_text()
        self.assertIn('CLI-PRIVACY', stored)  # the search really reads the tables
        for marker in markers:
            self.assertNotIn(marker, stored, f'{marker!r} was stored')


class NoPayloadStoredTests(PayloadPrivacyTestCase):
    def test_every_modality_is_covered(self):
        self.assertEqual(set(SUBMISSIONS), SUPPORTED_MODALITIES)
        # The engine answers for every kind of package but the technical test, which is not medical.
        self.assertEqual({kind for kind, _ in JOB_KINDS} - SUPPORTED_MODALITIES, {'technical_test'})

    def test_sync_api_returns_readings_once_and_stores_none(self):
        for modality, (payload, markers) in SUBMISSIONS.items():
            with self.subTest(modality=modality):
                response = self.submit(modality, payload)
                self.assertEqual(response.status_code, 201)
                self.assertEqual(response.json()['status'], 'completed')
                self.assertIn('metrics', response.json()['clinical_report'])
                self.assertIn('valueString', response.json()['fhir_diagnostic_report']['contained'][-1])
                self.assertNotStored(markers)

                job = InferenceJob.objects.get(pk=response.json()['job_id'])
                self.assertEqual(job.input_fingerprint, fingerprint_payload(payload))
                self.assertIsNone(job.retained_input)
                self.assertEqual(job.risk_score, response.json()['risk_score'])
                self.assertTrue(job.clinical_report['risk_factors'])
                self.assertIn(job.risk_tier.upper(), job.clinical_report['summary'])

    def test_later_reads_and_fhir_export_have_no_readings(self):
        for modality, (payload, markers) in SUBMISSIONS.items():
            with self.subTest(modality=modality):
                job_id = self.submit(modality, payload).json()['job_id']
                detail = self.api.get(f'/api/v1/deployments/inference/{job_id}/')
                fhir = self.api.get(f'/api/v1/deployments/inference/{job_id}/fhir/')
                self.assertEqual(fhir.json()['resourceType'], 'DiagnosticReport')
                for marker in markers:
                    self.assertNotIn(marker, without_times(detail.content.decode()))
                    self.assertNotIn(marker, without_times(fhir.content.decode()))

    def test_async_api_encrypts_the_queue_and_stores_nothing(self):
        for modality, (payload, markers) in SUBMISSIONS.items():
            with self.subTest(modality=modality):
                with mock.patch('deployments.tasks.run_inference_job_task.delay') as delay:
                    response = self.submit(modality, payload, **{'async': True})
                self.assertEqual(response.status_code, 202)
                job_id, token = delay.call_args.args
                self.assertTrue(token.startswith('enc:v1:'))
                for marker in markers:
                    self.assertNotIn(marker, token)
                self.assertNotStored(markers)

                result = run_inference_job_task(job_id, token)
                self.assertEqual(result['status'], 'completed')
                for marker in markers:
                    self.assertNotIn(marker, json.dumps(result))
                self.assertNotStored(markers)

    def test_async_api_runs_end_to_end(self):
        payload, markers = SUBMISSIONS['ecg_biosignal']
        response = self.submit('ecg_biosignal', payload, **{'async': True})
        self.assertEqual(response.json()['status'], 'completed')  # tests run Celery eagerly
        self.assertNotStored(markers)

    def test_webhook_body_has_no_readings(self):
        self.deployment.webhook_url = 'https://hospital.example/hook'
        self.deployment.save()
        for modality, (payload, markers) in SUBMISSIONS.items():
            with self.subTest(modality=modality), mock.patch('deployments.tasks.dispatch_signed_webhook') as dispatch:
                self.submit(modality, payload, **{'async': True})
                job = dispatch.call_args.args[0]
                sent = json.dumps([job.clinical_report, job.fhir_diagnostic_report])
                for marker in markers:
                    self.assertNotIn(marker, sent)

    def test_sandbox_shows_readings_once_and_stores_none(self):
        self.client.force_login(self.admin)
        for modality, (payload, markers) in SUBMISSIONS.items():
            with self.subTest(modality=modality):
                response = self.client.post(
                    reverse('deployments:sandbox'),
                    {
                        'package_id': self.packages[modality].pk,
                        'client_id': self.deployment.pk,
                        'external_study_ref': 'REF-1',
                        'payload_json': json.dumps(payload),
                    },
                )
                self.assertEqual(response.status_code, 200)
                self.assertTrue(response.context['report']['metrics'])
                self.assertNotStored(markers)

                job = InferenceJob.objects.first()
                page = self.client.get(reverse('deployments:report_detail', kwargs={'pk': job.pk}))
                self.assertContains(page, job.input_fingerprint)
                self.assertContains(page, 'are not stored')
                for marker in markers:
                    self.assertNotContains(page, marker)

    def test_sandbox_rejects_bad_json_without_repeating_it(self):
        self.client.force_login(self.admin)
        for text in ('{"note": ZEBRA-BROKEN}', '["ZEBRA-BROKEN"]'):
            response = self.client.post(
                reverse('deployments:sandbox'),
                {
                    'package_id': self.packages['ecg_biosignal'].pk,
                    'client_id': self.deployment.pk,
                    'payload_json': text,
                },
            )
            self.assertContains(response, 'must be a valid JSON object')
            self.assertNotStored(['ZEBRA-BROKEN'])
        self.assertFalse(InferenceJob.objects.exists())

    def test_failure_keeps_only_the_exception_type(self):
        def explode(**kwargs):
            raise ValueError(f'could not read {kwargs["payload"]}')

        payload = {'note': 'ZEBRA-FAIL', 'heart_rate_bpm': 72}
        with (
            mock.patch('deployments.tasks.run_model_analysis', side_effect=explode),
            self.assertLogs('deployments.tasks', 'ERROR') as logs,
        ):
            response = self.submit('ecg_biosignal', payload)
        self.assertEqual(response.json()['status'], 'failed')
        self.assertNotIn('ZEBRA-FAIL', response.content.decode())
        self.assertNotIn('ZEBRA-FAIL', '\n'.join(logs.output))
        self.assertIn('explode', '\n'.join(logs.output))  # still says where it failed
        self.assertNotStored(['ZEBRA-FAIL'])
        self.assertEqual(InferenceJob.objects.get().error_message, 'ValueError')

    def test_refused_requests_store_nothing(self):
        payload = {'note': 'ZEBRA-REFUSED'}
        self.api.post(
            '/api/v1/deployments/inference/', {'package_code': 'PKG-UNKNOWN', 'payload': payload}, format='json'
        )
        self.submit('ecg_biosignal', {**payload, 'id': 'MRN: 12345678'})  # stopped by the patient identifier check
        self.submit('ecg_biosignal', [payload])
        self.assertTrue(AuditEvent.objects.exists())
        self.assertNotStored(['ZEBRA-REFUSED', '12345678'])

    def test_fingerprint_is_keyed_and_stable(self):
        payload = {'b': 1, 'a': 7.4}
        self.assertEqual(fingerprint_payload(payload), fingerprint_payload({'a': 7.4, 'b': 1}))
        self.assertNotEqual(fingerprint_payload(payload), fingerprint_payload({'a': 7.5, 'b': 1}))
        self.assertNotEqual(fingerprint_payload(payload), hashlib.sha256(canonical_json(payload).encode()).hexdigest())


class QueueTests(PayloadPrivacyTestCase):
    def token(self, job, payload):
        return encrypt_text(json.dumps(payload), aad=str(job.id))

    def test_redelivery_reruns_an_unfinished_job_but_not_a_finished_one(self):
        job = self.new_job()
        InferenceJob.objects.filter(pk=job.pk).update(status='processing')  # the worker died part way
        token = self.token(job, {'heart_rate_bpm': 130})
        self.assertEqual(run_inference_job_task(str(job.id), token)['status'], 'completed')
        with mock.patch('deployments.tasks.execute_inference_job') as execute:
            self.assertEqual(run_inference_job_task(str(job.id), token)['status'], 'completed')
        execute.assert_not_called()

    def test_missing_or_foreign_payload_fails_the_job(self):
        other = self.new_job()
        for token in ('', self.token(other, {'heart_rate_bpm': 130})):
            job = self.new_job()
            with self.assertLogs('deployments.tasks', 'ERROR'):
                result = run_inference_job_task(str(job.id), token)
            self.assertEqual(result['status'], 'failed')

    def test_unreachable_queue_fails_the_job(self):
        job = self.new_job()
        with (
            mock.patch('deployments.tasks.run_inference_job_task.delay', side_effect=OperationalError('down')),
            self.assertLogs('deployments.tasks', 'ERROR'),
        ):
            queue_inference_job(job, {'heart_rate_bpm': 130})
        job.refresh_from_db()
        self.assertEqual(job.status, 'failed')

    def test_unencrypted_payloads_are_never_trusted(self):
        job = self.new_job()
        with self.assertLogs('deployments.tasks', 'ERROR'):
            result = run_inference_job_task(str(job.id), '{"heart_rate_bpm": 150}')
        self.assertEqual(result['status'], 'failed')
        job.refresh_from_db()
        self.assertEqual(job.input_fingerprint, '')

        self.opt_in()
        job.deployment = self.deployment
        job.retained_input = '{"heart_rate_bpm": 150}'
        with self.assertRaises(ValueError):
            job.read_retained_input()


class RetentionOptInTests(PayloadPrivacyTestCase):
    def test_opted_in_input_is_kept_encrypted(self):
        self.opt_in()
        payload, markers = SUBMISSIONS['ecg_biosignal']
        job = InferenceJob.objects.get(pk=self.submit('ecg_biosignal', payload).json()['job_id'])
        self.assertTrue(job.retained_input.startswith('enc:v1:'))
        self.assertEqual(job.read_retained_input(), payload)
        self.assertNotStored(markers)

        self.client.force_login(self.admin)
        page = self.client.get(reverse('deployments:report_detail', kwargs={'pk': job.pk}))
        self.assertContains(page, '437.31')

    def staff(self, *permissions):
        role = Role.objects.create(slug='-'.join(permissions), name=' '.join(permissions), **dict.fromkeys(permissions, True))
        user = User.objects.create_user(email=f'staff{role.pk}@multitionhealth.com', password='StrongPassword123!')
        UserRoleAssignment.objects.create(user=user, role=role)
        return user

    def kept_job_url(self):
        self.opt_in()
        payload, _markers = SUBMISSIONS['ecg_biosignal']
        self.job = InferenceJob.objects.get(pk=self.submit('ecg_biosignal', payload).json()['job_id'])
        return reverse('deployments:report_detail', kwargs={'pk': self.job.pk})

    def views(self):
        return AuditEvent.objects.filter(action='inference_retained_input_viewed')

    def test_kept_input_needs_restricted_access_and_every_view_is_audited(self):
        url = self.kept_job_url()
        self.client.force_login(self.staff('can_access_research'))
        page = self.client.get(url)
        self.assertContains(page, self.job.reference_code)
        self.assertContains(page, 'Your role can read the report, but not that data')
        self.assertNotContains(page, '437.31')
        self.assertFalse(self.views().exists())

        reader = self.staff('can_access_research', 'can_access_restricted_documents')
        self.client.force_login(reader)
        for count in (1, 2):
            self.assertContains(self.client.get(url), '437.31')
            self.assertEqual(self.views().count(), count)
        event = self.views().first()
        self.assertEqual((event.actor, event.resource_id, event.outcome), (reader, str(self.job.pk), 'success'))
        self.assertNotIn('437.31', str(event.metadata))
        self.assertNotStored(SUBMISSIONS['ecg_biosignal'][1])

    def test_kept_input_that_cannot_be_decrypted_shows_a_note(self):
        url = self.kept_job_url()
        self.client.force_login(self.admin)
        with override_settings(MULTITION_DATA_ENCRYPTION_KEY='another-key'):
            self.assertContains(self.client.get(url), 'The kept data cannot be opened')
        for damaged in ('enc:v1:AAAA', 'enc:v1:%%%', '{"heart_rate_bpm": 150}'):
            with self.subTest(damaged=damaged):
                InferenceJob.objects.update(retained_input=damaged)
                self.assertContains(self.client.get(url), 'The kept data cannot be opened')
        self.assertEqual(set(self.views().values_list('outcome', flat=True)), {'failure'})

    def test_purge_deletes_on_the_end_date_or_when_withdrawn(self):
        for ending in (timezone.localdate(), None):
            with self.subTest(ending=ending):
                self.opt_in()
                job = self.new_job()
                execute_inference_job(job, {'heart_rate_bpm': 130})
                self.assertEqual(purge_expired_inputs(), 0)
                self.assertIsNotNone(InferenceJob.objects.get(pk=job.pk).retained_input)

                ClientDeployment.objects.update(input_retention_until=ending)
                job = InferenceJob.objects.get(pk=job.pk)
                self.assertIsNone(job.read_retained_input())  # hidden even before the daily clean-up
                self.assertEqual(apply_retention(dry_run=True)['kept_model_inputs_deleted'], 1)
                self.assertIsNotNone(InferenceJob.objects.get(pk=job.pk).retained_input)
                self.assertEqual(apply_retention()['kept_model_inputs_deleted'], 1)
                job = InferenceJob.objects.get(pk=job.pk)
                self.assertIsNone(job.retained_input)
                self.assertTrue(job.input_fingerprint)
                self.assertEqual(job.status, 'completed')

    def test_purge_leaves_other_clients_alone(self):
        self.opt_in()
        job = self.new_job()
        execute_inference_job(job, {'heart_rate_bpm': 130})
        other = ClientDeployment.objects.create(client_code='CLI-OTHER', organization_name='Other')
        InferenceJob.objects.create(
            deployment=other, package=job.package, modality=job.modality, retained_input='enc:v1:old'
        )
        self.assertEqual(purge_expired_inputs(), 1)
        self.assertIsNotNone(InferenceJob.objects.get(pk=job.pk).retained_input)

    def test_end_date_limits(self):
        today = timezone.localdate()
        field = ClientDeploymentForm().fields['input_retention_until']
        self.assertFalse(field.required)
        for days, ok in ((-1, False), (0, False), (1, True), (365, True), (366, False)):
            form = ClientDeploymentForm({'input_retention_until': today + timedelta(days=days)})
            self.assertEqual('input_retention_until' not in form.errors, ok, days)
        self.deployment.input_retention_until = today + timedelta(days=366)
        with self.assertRaises(ValidationError):
            self.deployment.full_clean()

    def test_staff_pages_explain_the_choice(self):
        self.client.force_login(self.admin)
        self.assertContains(self.client.get(reverse('deployments:hub')), 'Keep submitted data until')
        detail = reverse('deployments:client_detail', kwargs={'pk': self.deployment.pk})
        self.assertContains(self.client.get(detail), 'Submitted data: not stored')
        self.opt_in()
        self.assertContains(self.client.get(detail), 'kept encrypted until')

    def test_admin_does_not_offer_the_kept_input(self):
        self.client.force_login(self.admin)
        self.assertIn('input_fingerprint', admin_site._registry[InferenceJob].readonly_fields)
        self.opt_in()
        job = self.new_job()
        execute_inference_job(job, {'heart_rate_bpm': 130})
        page = self.client.get(reverse('admin:deployments_inferencejob_change', args=[job.pk]))
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, 'enc:v1:')


@override_settings(CLINICAL_ANALYSIS_ENABLED=True)
class NoStoredPayloadsMigrationTests(TransactionTestCase):
    """Runs the real migration over rows as they looked before it."""

    def migrate(self, targets):
        executor = MigrationExecutor(connection)
        executor.migrate(targets)
        return MigrationExecutor(connection).loader

    def setUp(self):
        loader = MigrationExecutor(connection).loader
        # Found by its ending because the number changes when branches are merged.
        self.target = next(key for key in loader.disk_migrations if key[1].endswith('no_stored_payloads'))
        self.before = next(
            key for key in loader.disk_migrations[self.target].dependencies if key[0] == 'deployments'
        )
        self.addCleanup(self.migrate, loader.graph.leaf_nodes())

    def test_existing_rows_are_fingerprinted_then_emptied(self):
        old = self.migrate([self.before]).project_state([self.before]).apps
        deployment = old.get_model('deployments', 'ClientDeployment').objects.create(
            client_code='CLI-OLD', organization_name='Old Hospital'
        )
        Package = old.get_model('deployments', 'ModelPackage')
        Job = old.get_model('deployments', 'InferenceJob')
        all_markers, expected = [], {}
        from deployments.engine import build_fhir_diagnostic_report, run_model_analysis

        for modality, (payload, markers) in SUBMISSIONS.items():
            package = Package.objects.create(code=modality, slug=modality, name='Old', modality=modality)
            result = run_model_analysis(modality, payload, 'old-model')
            fhir = build_fhir_diagnostic_report(
                reference_code='R', external_study_ref='', package_name='Old', model_ref='old-model', modality=modality,
                **result,
            )
            job = Job.objects.create(
                deployment=deployment, package=package, modality=modality, reference_code=f'R-{modality}',
                input_summary=payload, status='completed', fhir_diagnostic_report=fhir, **result,
            )
            expected[job.pk] = payload
            all_markers += markers
        failed = Job.objects.create(
            deployment=deployment, package=package, modality=modality, reference_code='R-FAILED',
            input_summary={'note': 'ZEBRA-QUEUED'}, status='failed', error_message='bad value ZEBRA-ERROR',
        )
        all_markers += ['ZEBRA-QUEUED', 'ZEBRA-ERROR']
        self.assertIn('ZEBRA-QUEUED', database_text())

        with mock.patch.object(
            importlib.import_module(f'deployments.migrations.{self.target[1]}'), 'BATCH_SIZE', 2
        ):
            new = self.migrate([self.target]).project_state([self.target]).apps
        stored = database_text()
        for marker in all_markers:
            self.assertNotIn(marker, stored)
        NewJob = new.get_model('deployments', 'InferenceJob')
        self.assertNotIn('input_summary', [field.name for field in NewJob._meta.get_fields()])
        for pk, payload in expected.items():
            job = NewJob.objects.get(pk=pk)
            self.assertEqual(job.input_fingerprint, fingerprint_payload(payload))
            self.assertIsNone(job.retained_input)
            self.assertTrue(job.clinical_report['risk_factors'])
        self.assertEqual(NewJob.objects.get(pk=failed.pk).clinical_report, {})

        # Reversing works and does not bring the data back.
        back = self.migrate([self.before]).project_state([self.before]).apps
        self.assertEqual(
            set(map(str, back.get_model('deployments', 'InferenceJob').objects.values_list('input_summary', flat=True))),
            {'{}'},
        )

    def test_live_models_have_no_payload_column(self):
        names = {field.name for field in apps.get_model('deployments', 'InferenceJob')._meta.get_fields()}
        self.assertNotIn('input_summary', names)
