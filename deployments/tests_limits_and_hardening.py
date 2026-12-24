"""
Tests for atomic quota/rate limits, fixed query counts and pagination, the partial retained-input
index, isolated webhook Celery queues, and coarse stored factor impacts.
"""

from __future__ import annotations

import importlib
import socket
import threading
import time
import zoneinfo
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from django.apps import apps as django_apps
from django.conf import settings
from django.core.cache import cache
from django.db import connection, migrations
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from kombu.exceptions import OperationalError
from rest_framework.test import APIClient

from accounts.models import AuditEvent, User
from deployments import webhooks
from deployments.checks import webhook_queue_is_isolated
from deployments.engine import bucket_impact, run_model_analysis, strip_echoed_inputs
from deployments.licensing import (
    _derive_public_key_material,
    generate_license_keypair,
    get_license_public_key_hex,
    verify_license_payload,
)
from deployments.limits import (
    _atomic_incr_with_seed,
    current_billing_month_start,
    monthly_quota_key,
    reserve_monthly_quota,
    reserve_rate_limit,
)
from deployments.models import (
    ClientDeployment,
    DeploymentApiKey,
    DeploymentInvoice,
    InferenceJob,
    InvoiceLineItem,
    ModelLicenseCertificate,
    ModelPackage,
    RegisteredEdgeDevice,
)
from deployments.tasks import (
    deliver_inference_webhook_task,
    execute_inference_job,
    purge_expired_inputs,
    run_inference_job_task,
)
from deployments.tests_not_for_sale import make_sellable
from deployments.webhooks import WebhookDeliveryFailed, post_webhook
from multition.testing import health_division
from research.models import ModelVersion
from security_ops.retention import apply_retention

INFERENCE_URL = '/api/v1/deployments/inference/'
MODELS_URL = '/api/v1/deployments/models/'
PUBLIC_IP = '93.184.215.14'


@override_settings(CLINICAL_ANALYSIS_ENABLED=True)
class AtomicLimitsAndQuotaTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin_user = User.objects.create_superuser(
            email='limits-admin@multitionhealth.com',
            password='StrongPassword2026!',
            full_name='Limits Admin',
        )

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.api = APIClient()
        pkg = ModelPackage.objects.create(
            division=health_division(),
            code='PKG-LIMIT-LAB',
            slug='pkg-limit-lab',
            name='Limit Lab Package',
            description='Test package',
            modality=ModelPackage.Modality.CLINICAL_LAB_PANEL,
        )
        self.package = make_sellable(self, pkg, self.admin_user)
        self.deployment = ClientDeployment.objects.create(
            client_code='CLI-LIMIT-1',
            organization_name='Limit Hospital',
            commercial_model=ClientDeployment.CommercialModel.RENT_SUBSCRIPTION,
            monthly_call_quota=3,
        )
        self.deployment.licensed_packages.add(self.package)
        self.live_key_obj, self.live_key = DeploymentApiKey.issue_key(
            deployment=self.deployment,
            name='Live Key',
            environment='live',
            rate_limit_per_minute=30,
        )
        self.test_key_obj, self.test_key = DeploymentApiKey.issue_key(
            deployment=self.deployment,
            name='Test Key',
            environment='test',
            rate_limit_per_minute=2,
        )

    def _submit(self, raw_key: str, *, payload=None, run_async: bool = False):
        return self.api.post(
            INFERENCE_URL,
            {
                'package_code': self.package.code,
                'async': run_async,
                'payload': {'crp_mg_l': 4.0} if payload is None else payload,
            },
            format='json',
            HTTP_X_MULTITION_KEY=raw_key,
        )

    def test_rate_limit_and_quota_reservations_are_atomic_under_concurrency(self):
        fixed_now = timezone.now()

        # 1. Per-minute rate limit: 8 simultaneous threads competing for 3 slots.
        barrier = threading.Barrier(8)

        def hit_rate_limit(_idx):
            barrier.wait()
            return reserve_rate_limit('concurrent-key', 3, now=fixed_now)

        with ThreadPoolExecutor(max_workers=8) as pool:
            allowed = list(pool.map(hit_rate_limit, range(8)))
        self.assertEqual(sum(allowed), 3)

        # 2. Cold-cache seed stampede: cache.add() sets the initial count once and incr() never loses updates.
        cold_barrier = threading.Barrier(8)

        def hit_cold(_idx):
            cold_barrier.wait()
            return _atomic_incr_with_seed('deploy:test:cold-stampede', 1, seed=lambda: 7, timeout=60)

        with ThreadPoolExecutor(max_workers=8) as pool:
            values = sorted(pool.map(hit_cold, range(8)))
        self.assertEqual(values, [8, 9, 10, 11, 12, 13, 14, 15])

        # 3. Monthly quota: warm cache at 1 of 4, 8 threads compete for the remaining 3 slots.
        self.deployment.monthly_call_quota = 4
        self.deployment.save(update_fields=['monthly_call_quota'])
        first = reserve_monthly_quota(self.deployment, 1, now=fixed_now)
        self.assertTrue(first.allowed)
        quota_barrier = threading.Barrier(8)

        def hit_quota(_idx):
            quota_barrier.wait()
            return reserve_monthly_quota(self.deployment, 1, now=fixed_now)

        with ThreadPoolExecutor(max_workers=8) as pool:
            reservations = list(pool.map(hit_quota, range(8)))
        self.assertEqual(sum(1 for r in reservations if r.allowed), 3)
        quota_key = monthly_quota_key(self.deployment.pk, current_billing_month_start(fixed_now))
        # Rejected callers released their increments, so the counter sits cleanly at the quota cap.
        self.assertEqual(cache.get(quota_key), 4)

    def test_failed_calls_return_their_quota_reservation_sync_async_and_on_create_error(self):
        self.deployment.monthly_call_quota = 1
        self.deployment.save(update_fields=['monthly_call_quota'])
        quota_key = monthly_quota_key(self.deployment.pk, current_billing_month_start())

        # Malformed payload returns 400 without consuming quota.
        bad = self._submit(self.live_key, payload='not-a-dict')
        self.assertEqual(bad.status_code, 400)
        self.assertIsNone(cache.get(quota_key))

        # Sync failure before the model answers returns the reservation and zeroes billable_units.
        with patch('deployments.tasks.run_model_analysis', side_effect=RuntimeError('model crash')):
            failed = self._submit(self.live_key)
        self.assertEqual(failed.status_code, 201)
        self.assertEqual(failed.json()['status'], InferenceJob.Status.FAILED)
        self.assertEqual(cache.get(quota_key), 0)
        self.assertEqual(self.deployment.current_month_usage(), 0)
        self.assertEqual(InferenceJob.objects.get(pk=failed.json()['job_id']).billable_units, 0)

        # Async broker failure when queuing also returns the reservation.
        with patch('deployments.tasks.run_inference_job_task.delay', side_effect=OperationalError('broker down')):
            queued_fail = self._submit(self.live_key, run_async=True)
        self.assertEqual(queued_fail.json()['status'], InferenceJob.Status.FAILED)
        self.assertEqual(cache.get(quota_key), 0)
        self.assertEqual(self.deployment.current_month_usage(), 0)

        # Async worker decryption failure returns the reservation too.
        res = reserve_monthly_quota(self.deployment, 1)
        self.assertTrue(res.allowed)
        queued_job = InferenceJob.objects.create(
            deployment=self.deployment,
            package=self.package,
            api_key=self.live_key_obj,
            modality=self.package.modality,
            status=InferenceJob.Status.QUEUED,
            billable_units=1,
        )
        run_inference_job_task(str(queued_job.pk), 'not-encrypted-at-all')
        queued_job.refresh_from_db()
        self.assertEqual((queued_job.status, queued_job.billable_units), (InferenceJob.Status.FAILED, 0))
        self.assertEqual(cache.get(quota_key), 0)

        # Database write error right after reserving also releases the reservation.
        with patch('deployments.api_views.InferenceJob.objects.create', side_effect=RuntimeError('db fail')):
            with self.assertRaises(RuntimeError):
                self._submit(self.live_key)
        self.assertEqual(cache.get(quota_key), 0)

        # The single quota slot is still available and gets used cleanly once the model works.
        self.assertEqual(self._submit(self.live_key).status_code, 201)
        self.assertEqual(self._submit(self.live_key).status_code, 402)

    def test_cache_outage_fails_closed_with_503_for_api_and_sandbox(self):
        with patch('deployments.limits.cache.incr', side_effect=OSError('redis unreachable')):
            models_resp = self.api.get(MODELS_URL, HTTP_X_MULTITION_KEY=self.live_key)
            self.assertEqual(models_resp.status_code, 503)
            self.assertIn('Retry-After', models_resp)

            infer_resp = self._submit(self.live_key)
            self.assertEqual(infer_resp.status_code, 503)
            self.assertIn('Retry-After', infer_resp)

        # Cache failure specifically during quota reservation also fails closed without creating a job.
        with patch('deployments.api_views.reserve_rate_limit', return_value=True):
            with patch('deployments.limits.cache.incr', side_effect=OSError('redis unreachable')):
                quota_down = self._submit(self.live_key)
        self.assertEqual(quota_down.status_code, 503)
        self.assertIn('Retry-After', quota_down)

        # Staff sandbox fails closed too when the cache is down.
        self.client.force_login(self.admin_user)
        with patch('deployments.limits.cache.incr', side_effect=OSError('redis unreachable')):
            sb_down = self.client.post(
                reverse('deployments:sandbox'),
                {'package_id': self.package.pk, 'client_id': self.deployment.pk, 'payload_json': '{"crp_mg_l": 4}'},
            )
        self.assertEqual(sb_down.status_code, 503)
        self.assertEqual(InferenceJob.objects.count(), 0)

    @override_settings(DEPLOYMENT_SANDBOX_RATE_LIMIT_PER_MINUTE=2)
    def test_test_keys_and_sandbox_do_not_use_paid_quota_but_have_per_minute_limit(self):
        self.deployment.monthly_call_quota = 1
        self.deployment.save(update_fields=['monthly_call_quota'])

        # Exhaust the single paid quota unit with a live key.
        self.assertEqual(self._submit(self.live_key).status_code, 201)
        self.assertEqual(self._submit(self.live_key).status_code, 402)

        # Test key bypasses the exhausted paid quota, but still hits its 2/min rate limit.
        self.assertEqual(self._submit(self.test_key).status_code, 201)
        self.assertEqual(self._submit(self.test_key).status_code, 201)
        limited = self._submit(self.test_key)
        self.assertEqual(limited.status_code, 429)
        self.assertIn('Retry-After', limited)

        # Staff sandbox also bypasses the paid quota and enforces its own per-minute limit.
        self.client.force_login(self.admin_user)
        sandbox_url = reverse('deployments:sandbox')
        form = {'package_id': self.package.pk, 'client_id': self.deployment.pk, 'payload_json': '{"crp_mg_l": 4}'}
        self.assertEqual(self.client.post(sandbox_url, form).status_code, 200)
        self.assertEqual(self.client.post(sandbox_url, form).status_code, 200)
        self.assertEqual(self.client.post(sandbox_url, form).status_code, 429)
        self.assertEqual(self.deployment.current_month_usage(), 1)

    def test_quota_matches_database_at_month_start_after_redis_restart_and_after_job_purge(self):
        self.deployment.monthly_call_quota = 2
        self.deployment.save(update_fields=['monthly_call_quota'])

        # 1. After a Redis restart, the cache re-seeds from the database.
        self.assertEqual(self._submit(self.live_key).status_code, 201)
        cache.clear()
        self.assertEqual(self._submit(self.live_key).status_code, 201)
        self.assertEqual(self._submit(self.live_key).status_code, 402)

        # 2. Deleting a previous month's old job does not free current-month quota;
        #    deleting a current-month job invalidates the cache so the reservation agrees with DB.
        prev_month_job = InferenceJob.objects.create(
            deployment=self.deployment,
            package=self.package,
            api_key=self.live_key_obj,
            modality=self.package.modality,
            status=InferenceJob.Status.COMPLETED,
            billable_units=1,
        )
        InferenceJob.objects.filter(pk=prev_month_job.pk).update(
            created_at=current_billing_month_start() - timedelta(days=5)
        )
        prev_month_job.refresh_from_db()
        InferenceJob.objects.filter(pk=prev_month_job.pk).delete()
        self.assertEqual(self._submit(self.live_key).status_code, 402)

        current_job = InferenceJob.objects.filter(deployment=self.deployment, billable_units=1).first()
        InferenceJob.objects.filter(pk=current_job.pk).delete()
        self.assertEqual(self._submit(self.live_key).status_code, 201)
        self.assertEqual(self._submit(self.live_key).status_code, 402)

        # 3. At the start of a new local billing month (even when UTC is still the old month),
        #    quota resets to 0 on a fresh month key.
        nairobi = zoneinfo.ZoneInfo('Africa/Nairobi')
        jan_end = datetime(2026, 1, 31, 23, 30, tzinfo=nairobi)
        feb_start = datetime(2026, 2, 1, 0, 15, tzinfo=nairobi)  # 2026-01-31 21:15 UTC
        jan_dep = ClientDeployment.objects.create(
            client_code='CLI-MONTH-ROLL',
            organization_name='Month Rollover Hospital',
            monthly_call_quota=1,
        )
        jan_job = InferenceJob.objects.create(
            deployment=jan_dep,
            package=self.package,
            modality=self.package.modality,
            status=InferenceJob.Status.COMPLETED,
            billable_units=1,
        )
        InferenceJob.objects.filter(pk=jan_job.pk).update(created_at=jan_end - timedelta(hours=2))
        self.assertFalse(reserve_monthly_quota(jan_dep, 1, now=jan_end).allowed)
        feb_res = reserve_monthly_quota(jan_dep, 1, now=feb_start)
        self.assertTrue(feb_res.allowed)
        self.assertEqual(feb_res.current_usage, 1)


class DeploymentsQueriesAndPaginationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin_user = User.objects.create_superuser(
            email='perf-admin@multitionhealth.com',
            password='StrongPassword2026!',
            full_name='Perf Admin',
        )

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.client.force_login(self.admin_user)
        self._seq = 0
        self.packages = [self._make_package() for _ in range(2)]
        self.primary_dep = self._make_client_bundle(with_invoices=2)
        self._make_client_bundle(with_invoices=1)

    def _next(self) -> int:
        self._seq += 1
        return self._seq

    def _make_package(self) -> ModelPackage:
        n = self._next()
        mv = ModelVersion.objects.create(
            model_id=f'perf-model-{n}',
            version='1.0.0',
            architecture='Test',
            intended_use='Test',
            artifact_checksum=f'{n:064x}',
            owner=self.admin_user,
        )
        return ModelPackage.objects.create(
            division=health_division(),
            code=f'PKG-PERF-{n:03d}',
            slug=f'pkg-perf-{n:03d}',
            name=f'Perf Package {n}',
            description='Test',
            modality=ModelPackage.Modality.CLINICAL_LAB_PANEL,
            model_version=mv,
            artifact_sha256=mv.artifact_checksum,
        )

    def _make_client_bundle(self, *, with_invoices: int = 1) -> ClientDeployment:
        n = self._next()
        dep = ClientDeployment.objects.create(
            client_code=f'CLI-PERF-{n:03d}',
            organization_name=f'Perf Hospital {n}',
            commercial_model=ClientDeployment.CommercialModel.PILOT_TRIAL,
            monthly_call_quota=100,
        )
        dep.licensed_packages.set(self.packages)
        for _ in range(2):
            k = self._next()
            DeploymentApiKey.issue_key(deployment=dep, name=f'Key {k}', environment='test')
            cert = ModelLicenseCertificate(
                deployment=dep,
                package=self.packages[k % len(self.packages)],
                license_type=ModelLicenseCertificate.LicenseType.PILOT_TRIAL,
                expires_at=timezone.now() + timedelta(days=30),
            )
            cert.sign_and_save()
            RegisteredEdgeDevice.objects.create(
                device_id=f'DEV-PERF-{k:04d}',
                deployment=dep,
                license_certificate=cert,
                device_name=f'Device {k}',
                hardware_fingerprint=f'HW-{k}',
            )
            InferenceJob.objects.create(
                deployment=dep,
                package=self.packages[0],
                modality=self.packages[0].modality,
                status=InferenceJob.Status.COMPLETED,
                billable_units=1,
            )
        for number in range(with_invoices):
            inv_n = self._next()
            inv = DeploymentInvoice.objects.create(
                deployment=dep,
                billing_period_start=date(2026 - number, 1, 1),
                billing_period_end=date(2026 - number, 1, 31),
                total_usd=Decimal('100.00'),
                total_currency_amount=Decimal('100.00'),
            )
            for _ in range(2):
                InvoiceLineItem.objects.create(
                    invoice=inv,
                    category=InvoiceLineItem.Category.SUBSCRIPTION,
                    description=f'Line {inv_n}',
                    quantity=1,
                    unit_price_usd=Decimal('50.00'),
                    amount_usd=Decimal('50.00'),
                )
        return dep

    def _measure(self, url: str) -> int:
        # Warm caches on the URL before capturing so session/IP/division caches are steady.
        self.assertEqual(self.client.get(url).status_code, 200)
        with CaptureQueriesContext(connection) as ctx:
            resp = self.client.get(url)
        self.assertEqual(resp.status_code, 200)
        return len(ctx)

    def test_query_counts_stay_constant_as_rows_grow(self):
        urls = {
            'hub': reverse('deployments:hub'),
            'client_detail': reverse('deployments:client_detail', kwargs={'pk': self.primary_dep.pk}),
            'billing_hub': reverse('deployments:billing_hub'),
            'partner_integrations': reverse('partner_portal:integrations'),
            'partner_billing': reverse('partner_portal:billing'),
        }
        before = {name: self._measure(url) for name, url in urls.items()}

        # Grow every table (still within one page so all added rows render in the templates).
        extra_packages = [self._make_package() for _ in range(4)]
        self.packages.extend(extra_packages)
        self.primary_dep.licensed_packages.set(self.packages)
        for _ in range(4):
            k = self._next()
            DeploymentApiKey.issue_key(deployment=self.primary_dep, name=f'Extra Key {k}', environment='test')
            cert = ModelLicenseCertificate(
                deployment=self.primary_dep,
                package=self.packages[k % len(self.packages)],
                license_type=ModelLicenseCertificate.LicenseType.PILOT_TRIAL,
                expires_at=timezone.now() + timedelta(days=30),
            )
            cert.sign_and_save()
            RegisteredEdgeDevice.objects.create(
                device_id=f'DEV-EXTRA-{k:04d}',
                deployment=self.primary_dep,
                license_certificate=cert,
                device_name=f'Extra Device {k}',
                hardware_fingerprint=f'HW-EXTRA-{k}',
            )
        for _ in range(4):
            self._make_client_bundle(with_invoices=2)

        after = {name: self._measure(url) for name, url in urls.items()}
        for name in urls:
            with self.subTest(view=name):
                self.assertEqual(after[name], before[name])

    def test_workspace_and_partner_lists_are_paginated(self):
        # We already have 2 deployments and 3 invoices; add enough to exceed 20 per page.
        for _ in range(23):
            n = self._next()
            dep = ClientDeployment.objects.create(
                client_code=f'CLI-PAGE-{n:03d}',
                organization_name=f'Page Hospital {n}',
                commercial_model=ClientDeployment.CommercialModel.PILOT_TRIAL,
            )
            DeploymentInvoice.objects.create(
                deployment=dep,
                billing_period_start=date(2026, 2, 1),
                billing_period_end=date(2026, 2, 28),
                total_usd=Decimal('10.00'),
                total_currency_amount=Decimal('10.00'),
            )

        for url, ctx_key, total in (
            (reverse('deployments:hub'), 'clients', 25),
            (reverse('deployments:billing_hub'), 'invoices', 26),
            (reverse('partner_portal:integrations'), 'deployments', 25),
            (reverse('partner_portal:billing'), 'invoices', 26),
        ):
            with self.subTest(url=url):
                p1 = self.client.get(url)
                self.assertEqual(p1.status_code, 200)
                self.assertEqual(len(p1.context[ctx_key]), 20)
                self.assertEqual(p1.context[ctx_key].paginator.count, total)
                self.assertContains(p1, 'Page 1 of 2')
                self.assertContains(p1, '?page=2')

                p2 = self.client.get(f'{url}?page=2')
                self.assertEqual(p2.status_code, 200)
                self.assertEqual(len(p2.context[ctx_key]), total - 20)
                self.assertContains(p2, 'Page 2 of 2')
                self.assertContains(p2, '?page=1')

    def test_license_public_key_derivation_is_cached_and_respects_key_rotation(self):
        cert = ModelLicenseCertificate(
            deployment=self.primary_dep,
            package=self.packages[0],
            license_type=ModelLicenseCertificate.LicenseType.PILOT_TRIAL,
            expires_at=timezone.now() + timedelta(days=30),
        )
        cert.sign_and_save()

        _derive_public_key_material.cache_clear()
        pub_first = get_license_public_key_hex()
        for _ in range(5):
            self.assertTrue(verify_license_payload(cert.payload_json, cert.signature_hex))
        info = _derive_public_key_material.cache_info()
        self.assertEqual(info.misses, 1)
        self.assertGreaterEqual(info.hits, 5)

        new_private, new_public = generate_license_keypair()
        with override_settings(MULTITION_LICENSE_PRIVATE_KEY=new_private):
            self.assertEqual(get_license_public_key_hex(), new_public)
            self.assertNotEqual(new_public, pub_first)


class RetainedInputIndexAndPurgeTests(TestCase):
    def setUp(self):
        self.package = ModelPackage.objects.create(
            division=health_division(),
            code='PKG-IDX-01',
            slug='pkg-idx-01',
            name='Index Package',
            description='Test',
            modality=ModelPackage.Modality.CLINICAL_LAB_PANEL,
        )

    def test_partial_index_exists_and_matches_migration_0013(self):
        migration = importlib.import_module('deployments.migrations.0013_inferencejob_retained_input_index')
        self.assertFalse(migration.Migration.atomic)
        self.assertEqual(migration.Migration.dependencies, [('deployments', '0012_modelpackage_artifact_format')])

        table = InferenceJob._meta.db_table
        with connection.cursor() as cursor:
            constraints = connection.introspection.get_constraints(cursor, table)
            self.assertIn('deployments_job_retained_idx', constraints)
            idx = constraints['deployments_job_retained_idx']
            self.assertTrue(idx['index'])
            self.assertEqual(idx['columns'], ['deployment_id'])

            if connection.vendor == 'sqlite':
                cursor.execute(
                    "SELECT sql FROM sqlite_master WHERE type = 'index' AND name = 'deployments_job_retained_idx'"
                )
                ddl = (cursor.fetchone() or [''])[0]
            elif connection.vendor == 'postgresql':
                cursor.execute(
                    "SELECT indexdef FROM pg_indexes WHERE indexname = 'deployments_job_retained_idx'"
                )
                ddl = (cursor.fetchone() or [''])[0]
            else:
                ddl = ''
        if ddl:
            upper = ddl.upper()
            self.assertIn('WHERE', upper)
            self.assertIn('RETAINED_INPUT', upper)
            self.assertIn('IS NOT NULL', upper)

    def test_purge_expired_inputs_batches_and_retention_runs_purge_once(self):
        today = timezone.localdate()
        expired_dep = ClientDeployment.objects.create(
            client_code='CLI-EXP-1',
            organization_name='Expired Opt-in',
            input_retention_until=today - timedelta(days=1),
        )
        withdrawn_dep = ClientDeployment.objects.create(
            client_code='CLI-WDR-1',
            organization_name='Withdrawn Opt-in',
            input_retention_until=None,
        )
        active_dep = ClientDeployment.objects.create(
            client_code='CLI-ACT-1',
            organization_name='Active Opt-in',
            input_retention_until=today + timedelta(days=30),
        )

        def make_job(dep, retained):
            return InferenceJob.objects.create(
                deployment=dep,
                package=self.package,
                modality=self.package.modality,
                retained_input=retained,
            )

        for i in range(5):
            make_job(expired_dep, f'enc:v1:expired-{i}')
        make_job(expired_dep, None)
        for i in range(2):
            make_job(withdrawn_dep, f'enc:v1:withdrawn-{i}')
            make_job(active_dep, f'enc:v1:active-{i}')

        self.assertEqual(purge_expired_inputs(dry_run=True), 7)
        self.assertEqual(InferenceJob.objects.filter(retained_input__isnull=False).count(), 9)

        self.assertEqual(purge_expired_inputs(batch_size=3), 7)
        self.assertEqual(InferenceJob.objects.filter(retained_input__isnull=False).count(), 2)
        self.assertEqual(InferenceJob.objects.filter(deployment=active_dep, retained_input__isnull=False).count(), 2)

        # apply_retention(dry_run=False) calls purge_expired_inputs once and records its real count.
        for i in range(3):
            make_job(expired_dep, f'enc:v1:again-{i}')
        with patch('deployments.tasks.purge_expired_inputs', wraps=purge_expired_inputs) as spy:
            summary = apply_retention(dry_run=False)
        self.assertEqual(spy.call_count, 1)
        self.assertEqual(summary['kept_model_inputs_deleted'], 3)
        self.assertEqual(InferenceJob.objects.filter(deployment=expired_dep, retained_input__isnull=False).count(), 0)


class WebhookQueueIsolationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.package = ModelPackage.objects.create(
            division=health_division(),
            code='PKG-WHQ-01',
            slug='pkg-whq-01',
            name='Webhook Queue Package',
            description='Test',
            modality=ModelPackage.Modality.CLINICAL_LAB_PANEL,
        )
        cls.deployment = ClientDeployment.objects.create(
            client_code='CLI-WHQ-1',
            organization_name='Webhook Queue Hospital',
            webhook_url='https://hooks.hospital.example/inference/',
        )

    def _completed_job(self) -> InferenceJob:
        return InferenceJob.objects.create(
            deployment=self.deployment,
            package=self.package,
            modality=self.package.modality,
            status=InferenceJob.Status.COMPLETED,
            clinical_report={'summary': 'Completed report'},
        )

    def test_run_inference_job_routes_webhooks_to_configured_queue_and_task_is_idempotent(self):
        job = self._completed_job()
        with override_settings(CELERY_WEBHOOK_QUEUE='default'):
            with patch.object(deliver_inference_webhook_task, 'apply_async') as enqueue:
                run_inference_job_task(str(job.pk))
            enqueue.assert_called_once_with(args=[str(job.pk)], queue='default')

        with override_settings(CELERY_WEBHOOK_QUEUE='webhooks'):
            with patch.object(deliver_inference_webhook_task, 'apply_async') as enqueue:
                run_inference_job_task(str(job.pk))
            enqueue.assert_called_once_with(args=[str(job.pk)], queue='webhooks')

        with patch('deployments.tasks.post_webhook', return_value=200) as post:
            first = deliver_inference_webhook_task(str(job.pk))
            second = deliver_inference_webhook_task(str(job.pk))
        self.assertEqual(post.call_count, 1)
        self.assertTrue(first['delivered'])
        self.assertTrue(second['skipped'])

    def test_webhook_enqueue_failure_is_audited_without_failing_completed_job(self):
        job = self._completed_job()
        with patch.object(deliver_inference_webhook_task, 'apply_async', side_effect=OperationalError('broker down')):
            result = run_inference_job_task(str(job.pk))
        self.assertEqual(result['status'], InferenceJob.Status.COMPLETED)
        job.refresh_from_db()
        self.assertEqual(job.status, InferenceJob.Status.COMPLETED)
        event = AuditEvent.objects.get(action='deployment.webhook.failed', resource_id=str(job.pk))
        self.assertEqual(event.outcome, AuditEvent.Outcome.FAILURE)

    def test_deploy_check_compose_and_entrypoint_configure_webhook_queue_safely(self):
        with override_settings(REDIS_URL='redis://redis:6379/0', CELERY_WEBHOOK_QUEUE='default'):
            self.assertEqual([m.id for m in webhook_queue_is_isolated(None)], ['deployments.I002'])
        with override_settings(REDIS_URL='redis://redis:6379/0', CELERY_WEBHOOK_QUEUE='webhooks'):
            self.assertEqual(webhook_queue_is_isolated(None), [])
        with override_settings(REDIS_URL='', CELERY_WEBHOOK_QUEUE='default'):
            self.assertEqual(webhook_queue_is_isolated(None), [])

        base_dir = Path(settings.BASE_DIR)
        compose = (base_dir / 'docker-compose.yml').read_text(encoding='utf-8')
        prod_compose = (base_dir / 'docker-compose.prod.yml').read_text(encoding='utf-8')
        entrypoint = (base_dir / 'docker' / 'entrypoint.sh').read_text(encoding='utf-8')
        self.assertIn('CELERY_WEBHOOK_QUEUE: "${CELERY_WEBHOOK_QUEUE:-webhooks}"', compose)
        self.assertIn('celery_webhooks:', compose)
        self.assertIn('command: ["celery_webhooks"]', compose)
        self.assertIn('celery_webhooks:', prod_compose)
        self.assertIn('celery_webhooks)', entrypoint)
        self.assertIn('-Q webhooks', entrypoint)

    def test_slow_dns_counts_against_total_webhook_timeout(self):
        def slow_dns(*_args, **_kwargs):
            time.sleep(0.08)
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, '', (PUBLIC_IP, 443))]

        with (
            patch.object(webhooks, 'TOTAL_TIMEOUT_SECONDS', 0.03),
            patch('deployments.webhooks.socket.getaddrinfo', side_effect=slow_dns),
            patch(
                'deployments.webhooks.socket.create_connection',
                side_effect=AssertionError('Connection should not open after deadline expired.'),
            ),
        ):
            with self.assertRaisesMessage(WebhookDeliveryFailed, 'TimeoutError'):
                post_webhook('https://hooks.hospital.example/slow-dns/', b'{}', {})


@override_settings(CLINICAL_ANALYSIS_ENABLED=True)
class StoredImpactPrivacyTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.deployment = ClientDeployment.objects.create(
            client_code='CLI-IMP-1',
            organization_name='Impact Privacy Hospital',
        )
        cls.packages = {
            modality: ModelPackage.objects.create(
                division=health_division(),
                code=f'PKG-IMP-{modality[:6].upper()}',
                slug=f'pkg-imp-{modality}',
                name=f'Impact {modality}',
                description='Test',
                modality=modality,
            )
            for modality in (
                ModelPackage.Modality.ECG_BIOSIGNAL,
                ModelPackage.Modality.CHEST_XRAY_DICOM,
                ModelPackage.Modality.CLINICAL_LAB_PANEL,
            )
        }

    def _run_and_reload(self, modality: str, payload: dict) -> tuple[InferenceJob, dict]:
        pkg = self.packages[modality]
        job = InferenceJob.objects.create(
            deployment=self.deployment,
            package=pkg,
            modality=modality,
        )
        full_report, _fhir = execute_inference_job(job, payload)
        job.refresh_from_db()
        return job, full_report

    def test_stored_factors_keep_a_band_and_the_client_gets_the_number_once(self):
        cases = (
            (ModelPackage.Modality.ECG_BIOSIGNAL, {'heart_rate_bpm': 127}),
            (ModelPackage.Modality.CHEST_XRAY_DICOM, {'pneumothorax_score': 0.64}),
            (ModelPackage.Modality.CLINICAL_LAB_PANEL, {'crp_mg_l': 42.5}),
        )
        for modality, payload in cases:
            with self.subTest(modality=modality):
                job, full = self._run_and_reload(modality, payload)
                factors = job.clinical_report['risk_factors']
                self.assertTrue(factors)
                for factor in factors:
                    self.assertIn(factor['impact'], {'low', 'moderate', 'high'})
                    self.assertNotIn('measured', factor)
                    self.assertTrue(factor['detail'])
                self.assertIn('metrics', full)
                self.assertIsInstance(full['risk_factors'][0]['impact'], float)

    def test_storing_bands_does_not_change_the_score(self):
        """What a reading adds to the score is a clinical decision, not a storage detail."""
        ecg, full = self._run_and_reload(ModelPackage.Modality.ECG_BIOSIGNAL, {'heart_rate_bpm': 127})
        self.assertEqual(full['risk_factors'][0]['impact'], 0.208)
        self.assertEqual(ecg.risk_score, run_model_analysis(
            modality=ecg.modality, payload={'heart_rate_bpm': 127}, model_ref=ecg.package.model_ref_label,
        )['risk_score'])

    def test_strip_echoed_inputs_coarsens_arbitrary_numeric_impacts_idempotently(self):
        raw = {
            'primary_classification': 'Test',
            'summary': 'Test',
            'risk_factors': [
                {'factor': 'A', 'measured': '1', 'impact': 0.04, 'direction': 'neutral', 'detail': 'low'},
                {'factor': 'B', 'measured': '2', 'impact': 0.217, 'direction': 'risk_up', 'detail': 'mid'},
                {'factor': 'C', 'measured': '3', 'impact': -0.412, 'direction': 'risk_down', 'detail': 'high'},
            ],
        }
        stripped, _ = strip_echoed_inputs(raw, {}, risk_tier='elevated', risk_score=0.5)
        self.assertEqual([f['impact'] for f in stripped['risk_factors']], ['low', 'moderate', 'high'])
        stripped_again, _ = strip_echoed_inputs(stripped, {}, risk_tier='elevated', risk_score=0.5)
        self.assertEqual(stripped_again['risk_factors'], stripped['risk_factors'])
        self.assertEqual(bucket_impact('not-a-number'), 'low')

    def test_migration_0014_buckets_existing_numeric_impacts(self):
        migration = importlib.import_module('deployments.migrations.0014_bucket_stored_factor_impacts')
        self.assertFalse(migration.Migration.atomic)
        self.assertEqual(migration.Migration.dependencies, [('deployments', '0013_inferencejob_retained_input_index')])
        self.assertIs(migration.Migration.operations[0].reverse_code, migrations.RunPython.noop)

        pkg = self.packages[ModelPackage.Modality.ECG_BIOSIGNAL]
        legacy = InferenceJob.objects.create(
            deployment=self.deployment,
            package=pkg,
            modality=pkg.modality,
            clinical_report={
                'summary': 'Old',
                'risk_factors': [
                    {'factor': 'Tachycardia', 'impact': 0.196, 'direction': 'risk_up', 'detail': 'Old'},
                    {'factor': 'ST', 'impact': 0.396, 'direction': 'risk_up', 'detail': 'Old'},
                    {'factor': 'Rate', 'impact': 0.02, 'direction': 'neutral', 'detail': 'Old'},
                ],
            },
        )
        already = InferenceJob.objects.create(
            deployment=self.deployment,
            package=pkg,
            modality=pkg.modality,
            clinical_report={
                'summary': 'New',
                'risk_factors': [{'factor': 'Rate', 'impact': 'low', 'direction': 'neutral', 'detail': 'New'}],
            },
        )

        migration.bucket_stored_factor_impacts(django_apps, SimpleNamespace(connection=connection))

        legacy.refresh_from_db()
        already.refresh_from_db()
        self.assertEqual([f['impact'] for f in legacy.clinical_report['risk_factors']], ['moderate', 'high', 'low'])
        self.assertEqual(already.clinical_report['risk_factors'][0]['impact'], 'low')
