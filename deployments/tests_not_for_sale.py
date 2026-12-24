"""
An AI package stays "not for sale" until a trained, validated model answers for it.

Covers the sale check itself, every place that could sell (API, licences, client contracts, invoices),
what staff and partners see, and the demonstration labels on hosted and edge output.
"""

from __future__ import annotations

import importlib
from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest import mock

from django.apps import apps as django_apps
from django.contrib import admin
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.db import connection, migrations
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import Role, User, UserRoleAssignment
from deployments.billing import (
    PackageNotForSale,
    generate_deployment_invoice,
)
from deployments.engine import (
    CLINICAL_SAFETY_NOTICE,
    DEMONSTRATION_PREFIX,
    DEMONSTRATION_REF,
    TRAINED_RUNTIMES,
    UnsupportedModalityError,
    run_model_analysis,
)
from deployments.forms import ClientDeploymentForm, IssueLicenseForm
from deployments.kinds import NOT_MEDICAL
from deployments.models import (
    ClientDeployment,
    DeploymentApiKey,
    DeploymentInvoice,
    InferenceJob,
    ModelLicenseCertificate,
    ModelPackage,
    RegisteredEdgeDevice,
)
from deployments.monthly_billing import run_monthly_billing
from deployments.seed_deployments import seed_deployments_demo
from deployments.tasks import execute_inference_job
from deployments.testing import A_LONG_TIME_AGO, bill_last_month
from multition.testing import EdgeAnalysisOn, health_division
from multition_edge.engine import LocalModelRuntime
from research.models import ModelVersion

INFERENCE_URL = '/api/v1/deployments/inference/'
NOT_FOR_SALE_BADGE = '<span class="badge badge-warning">Not for sale</span>'


def make_sellable(testcase, package: ModelPackage, approver: User) -> ModelPackage:
    """Clear every sale blocker for one package, including a stand-in trained runtime for this test."""
    from deployments import engine

    checksum = 'a' * 64
    owner, _ = User.objects.get_or_create(email='model-owner@multitionhealth.com')
    package.model_version = ModelVersion.objects.create(
        model_id=f'validated-{package.code.lower()}',
        version='1.0.0',
        architecture='Test',
        intended_use='Test',
        artifact_checksum=checksum,
        owner=owner,
        approved_by=approver,
        release_state=ModelVersion.ReleaseState.PILOT_APPROVED,
    )
    package.artifact_sha256 = checksum
    package.regulatory_stage = ModelPackage.RegulatoryStage.CLINICAL_ASSISTIVE
    package.is_for_sale = True
    patcher = mock.patch.object(engine, 'TRAINED_RUNTIMES', engine.TRAINED_RUNTIMES | {package.code})
    patcher.start()
    testcase.addCleanup(patcher.stop)
    package.clean()
    package.save()
    return package


@override_settings(CLINICAL_ANALYSIS_ENABLED=True)
class NotForSaleTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin_user = User.objects.create_superuser(
            email='sales-check@multitionhealth.com', password='StrongPassword123!', full_name='Sales Check'
        )

    def setUp(self):
        self.demo_pkg = self.make_package('PKG-DEMO-ECG', ModelPackage.Modality.ECG_BIOSIGNAL)
        self.client_dep = self.make_client('CLI-NFS-1', ClientDeployment.CommercialModel.RENT_SUBSCRIPTION)
        self.client_dep.licensed_packages.add(self.demo_pkg)

    def make_package(self, code, modality=ModelPackage.Modality.CLINICAL_LAB_PANEL, **extra):
        return ModelPackage.objects.create(
            division=health_division(),
            code=code,
            slug=code.lower(),
            name=f'{code} name',
            description='Test package',
            modality=modality,
            **{
                'monthly_rent_usd': Decimal('777.00'),
                'price_per_1k_calls_usd': Decimal('20.00'),
                'perpetual_buy_usd': Decimal('8888.00'),
                'oem_per_device_usd': Decimal('33.00'),
                **extra,
            },
        )

    def make_client(self, code, commercial_model, **extra):
        extra.setdefault('contract_start', timezone.localdate() - A_LONG_TIME_AGO)
        return ClientDeployment.objects.create(
            client_code=code, organization_name=f'{code} Hospital', commercial_model=commercial_model, **extra
        )

    def add_job(self, deployment, package, units=1):
        job = InferenceJob.objects.create(
            deployment=deployment, package=package, modality=package.modality, billable_units=units
        )
        execute_inference_job(job, {'heart_rate_bpm': 72, 'spo2_pct': 98})
        return job


class SaleCheckTests(NotForSaleTestCase):
    def test_new_package_is_not_for_sale_and_says_why(self):
        self.assertFalse(self.demo_pkg.is_for_sale)
        self.assertFalse(self.demo_pkg.can_be_sold)
        reasons = ' '.join(self.demo_pkg.sale_blockers())
        self.assertIn('No trained model is running', reasons)
        self.assertIn('No model version is linked', reasons)
        self.assertIn('checksum', reasons)
        self.assertIn('regulatory stage', reasons)

    def test_no_trained_runtime_is_registered_today(self):
        self.assertEqual(TRAINED_RUNTIMES, frozenset())

    def test_clean_refuses_the_flag_while_blockers_exist(self):
        self.demo_pkg.is_for_sale = True
        with self.assertRaises(ValidationError) as ctx:
            self.demo_pkg.full_clean()
        self.assertIn('is_for_sale', ctx.exception.message_dict)

    def test_setting_the_flag_without_clean_does_not_allow_a_sale(self):
        ModelPackage.objects.filter(pk=self.demo_pkg.pk).update(is_for_sale=True)
        self.demo_pkg.refresh_from_db()
        self.assertTrue(self.demo_pkg.is_for_sale)
        self.assertFalse(self.demo_pkg.can_be_sold)

        _key, raw = DeploymentApiKey.issue_key(deployment=self.client_dep, name='Live')
        resp = APIClient().post(
            INFERENCE_URL, {'package_code': self.demo_pkg.code, 'payload': {}}, format='json', HTTP_X_MULTITION_KEY=raw
        )
        self.assertEqual(resp.status_code, 403)
        with self.assertRaises(PackageNotForSale):
            generate_deployment_invoice(self.client_dep)

    def test_each_requirement_blocks_on_its_own(self):
        pkg = make_sellable(self, self.demo_pkg, self.admin_user)
        self.assertTrue(pkg.can_be_sold)

        pkg.artifact_sha256 = 'b' * 64
        self.assertFalse(pkg.can_be_sold)
        pkg.artifact_sha256 = pkg.model_version.artifact_checksum

        pkg.regulatory_stage = ModelPackage.RegulatoryStage.RESEARCH_EVAL
        self.assertFalse(pkg.can_be_sold)
        pkg.regulatory_stage = ModelPackage.RegulatoryStage.CLINICAL_ASSISTIVE

        pkg.model_version.approved_by = None
        self.assertFalse(pkg.can_be_sold)
        pkg.model_version.approved_by = self.admin_user

        pkg.model_version.release_state = ModelVersion.ReleaseState.DEPRECATED
        self.assertFalse(pkg.can_be_sold)
        pkg.model_version.release_state = ModelVersion.ReleaseState.PILOT_APPROVED

        with mock.patch('deployments.engine.TRAINED_RUNTIMES', frozenset()):
            self.assertFalse(pkg.can_be_sold)

        pkg.is_for_sale = False
        self.assertFalse(pkg.can_be_sold)


class InferenceApiTests(NotForSaleTestCase):
    def setUp(self):
        super().setUp()
        self.api = APIClient()
        _key, self.live_key = DeploymentApiKey.issue_key(deployment=self.client_dep, name='Live')
        _key, self.test_key = DeploymentApiKey.issue_key(deployment=self.client_dep, name='Test', environment='test')

    def submit(self, key, **body):
        return self.api.post(
            INFERENCE_URL,
            {'package_code': self.demo_pkg.code, 'payload': {'heart_rate_bpm': 130}, **body},
            format='json',
            HTTP_X_MULTITION_KEY=key,
        )

    @override_settings(CELERY_TASK_ALWAYS_EAGER=True)
    def test_live_key_is_refused_sync_and_async_and_nothing_is_stored(self):
        for run_async in (False, True):
            with self.subTest(run_async=run_async):
                resp = self.submit(self.live_key, **{'async': run_async})
                self.assertEqual(resp.status_code, 403)
                self.assertIn('not for sale', resp.json()['detail'])
                self.assertIn('mht_test_', resp.json()['detail'])
        self.assertEqual(InferenceJob.objects.count(), 0)

    def test_live_key_is_refused_for_a_pilot_client_too(self):
        self.client_dep.commercial_model = ClientDeployment.CommercialModel.PILOT_TRIAL
        self.client_dep.save(update_fields=['commercial_model'])
        self.assertEqual(self.submit(self.live_key).status_code, 403)

    def test_test_key_works_and_every_output_says_demonstration(self):
        resp = self.submit(self.test_key)
        self.assertEqual(resp.status_code, 201)
        data = resp.json()
        self.assertTrue(data['demonstration'])
        self.assertEqual(data['model_reference'], DEMONSTRATION_REF)
        self.assertEqual(data['clinical_report']['safety_disclaimer'], CLINICAL_SAFETY_NOTICE)

        fhir = self.api.get(data['fhir_url'], HTTP_X_MULTITION_KEY=self.test_key).json()
        self.assertIn('demonstration', fhir['code']['text'])
        self.assertTrue(fhir['conclusion'].startswith(DEMONSTRATION_PREFIX))
        self.assertEqual(fhir['extension'][0]['valueString'], CLINICAL_SAFETY_NOTICE)
        self.assertNotIn('calibrated confidence', str(fhir).lower())

    def test_live_key_works_once_the_package_can_be_sold(self):
        make_sellable(self, self.demo_pkg, self.admin_user)
        self.assertEqual(self.submit(self.live_key).status_code, 201)

    def test_reports_stored_before_this_change_are_relabelled_when_read(self):
        job = self.add_job(self.client_dep, self.demo_pkg)
        old_notice = 'Assistive analysis output generated by a governed Multition Health Tech model pipeline.'
        job.clinical_report = {'summary': 'Sinus', 'model_reference': 'cardio v1', 'safety_disclaimer': old_notice}
        job.fhir_diagnostic_report = {
            'resourceType': 'DiagnosticReport',
            'code': {'text': 'Cardio (cardio v1) Assistive Analysis Report'},
            'conclusion': 'Sinus',
            'extension': [{'url': 'x', 'valueString': old_notice}],
        }
        job.save()
        detail = self.api.get(f'{INFERENCE_URL}{job.pk}/', HTTP_X_MULTITION_KEY=self.live_key).json()
        fhir = self.api.get(f'{INFERENCE_URL}{job.pk}/fhir/', HTTP_X_MULTITION_KEY=self.live_key).json()
        for text in (str(detail), str(fhir)):
            self.assertNotIn('governed', text)
            self.assertNotIn('cardio v1', text)
            self.assertIn(CLINICAL_SAFETY_NOTICE, text)
        self.assertEqual(detail['clinical_report']['summary'], f'{DEMONSTRATION_PREFIX}Sinus')

    def test_catalogue_exposes_for_sale(self):
        sold = make_sellable(self, self.make_package('PKG-SOLD'), self.admin_user)
        self.client_dep.licensed_packages.add(sold)
        resp = self.api.get('/api/v1/deployments/models/', HTTP_X_MULTITION_KEY=self.live_key)
        flags = {item['code']: item['for_sale'] for item in resp.json()['licensed_models']}
        self.assertEqual(flags, {self.demo_pkg.code: False, sold.code: True})


class LicenceAndContractTests(NotForSaleTestCase):
    def licence_form(self, license_type, valid_days=30):
        return IssueLicenseForm({
            'package': self.demo_pkg.pk,
            'license_type': license_type,
            'max_seats_or_devices': 1,
            'offline_grace_days': 30,
            'valid_days': valid_days,
        })

    def contract_form(self, commercial_model):
        return ClientDeploymentForm({
            'client_code': 'CLI-NEW',
            'organization_name': 'New Hospital',
            'client_type': ClientDeployment.ClientType.HOSPITAL,
            'delivery_mode': ClientDeployment.DeliveryMode.HOSTED_CLOUD,
            'commercial_model': commercial_model,
            'status': ClientDeployment.Status.ACTIVE,
            'licensed_packages': [self.demo_pkg.pk],
            'monthly_call_quota': 100,
            'max_registered_devices': 1,
            'monthly_contract_value_usd': '0',
            'one_time_purchase_usd': '0',
            'country': 'Kenya',
        })

    def test_only_a_pilot_licence_with_an_end_date_can_be_issued(self):
        for license_type in ModelLicenseCertificate.LicenseType.values:
            with self.subTest(license_type=license_type):
                form = self.licence_form(license_type)
                self.assertEqual(form.is_valid(), license_type == 'pilot_trial', form.errors)
        endless = self.licence_form('pilot_trial', valid_days='')
        self.assertFalse(endless.is_valid())
        self.assertIn('valid_days', endless.errors)

        make_sellable(self, self.demo_pkg, self.admin_user)
        self.assertTrue(self.licence_form('buy_perpetual', valid_days='').is_valid())

    def test_licence_page_issues_nothing_and_shows_the_reason(self):
        self.client.force_login(self.admin_user)
        resp = self.client.post(
            reverse('deployments:client_detail', kwargs={'pk': self.client_dep.pk}),
            {
                'action': 'issue_license',
                'package': self.demo_pkg.pk,
                'license_type': 'buy_perpetual',
                'max_seats_or_devices': 1,
                'offline_grace_days': 30,
            },
        )
        self.assertContains(resp, 'Only an evaluation or pilot licence can be issued')
        self.assertEqual(ModelLicenseCertificate.objects.count(), 0)

    def test_licence_model_clean_guards_the_admin_form(self):
        cert = ModelLicenseCertificate(
            deployment=self.client_dep, package=self.demo_pkg, license_type='rent_subscription'
        )
        with self.assertRaises(ValidationError):
            cert.clean()
        cert.license_type = 'pilot_trial'
        with self.assertRaises(ValidationError) as ctx:
            cert.clean()
        self.assertIn('expires_at', ctx.exception.message_dict)
        cert.expires_at = timezone.now() + timedelta(days=30)
        cert.clean()
        # A paid licence that already exists can still be edited, for example to revoke it.
        cert.save()
        cert.license_type = 'rent_subscription'
        cert.clean()

    def test_client_contract_allows_such_packages_only_as_a_pilot(self):
        for commercial_model in ClientDeployment.CommercialModel.values:
            with self.subTest(commercial_model=commercial_model):
                form = self.contract_form(commercial_model)
                allowed = commercial_model == 'pilot_trial'
                self.assertEqual(form.is_valid(), allowed, form.errors)
                if not allowed:
                    self.assertIn(self.demo_pkg.code, str(form.errors['licensed_packages']))

        make_sellable(self, self.demo_pkg, self.admin_user)
        self.assertTrue(self.contract_form('rent_subscription').is_valid())

    def test_admin_follows_the_same_contract_rule(self):
        self.client.force_login(self.admin_user)
        data = {
            'client_code': 'CLI-ADMIN', 'organization_name': 'Admin Hospital', 'client_type': 'hospital',
            'delivery_mode': 'hosted_cloud', 'commercial_model': 'buy_perpetual', 'status': 'active',
            'licensed_packages': [self.demo_pkg.pk], 'monthly_call_quota': 1, 'max_registered_devices': 1,
            'monthly_contract_value_usd': '0', 'one_time_purchase_usd': '0', 'country': 'Kenya',
        }
        add = reverse('admin:deployments_clientdeployment_add')
        self.assertContains(self.client.post(add, data), f'Not for sale: {self.demo_pkg.code}')
        self.assertFalse(ClientDeployment.objects.filter(client_code='CLI-ADMIN').exists())
        self.assertEqual(self.client.post(add, {**data, 'commercial_model': 'pilot_trial'}).status_code, 302)
        saved = ClientDeployment.objects.get(client_code='CLI-ADMIN')
        self.assertEqual(list(saved.licensed_packages.all()), [self.demo_pkg])

        change = reverse('admin:deployments_clientdeployment_change', args=[saved.pk])
        self.assertContains(self.client.post(change, data), f'Not for sale: {self.demo_pkg.code}')
        saved.refresh_from_db()
        self.assertEqual(saved.commercial_model, 'pilot_trial')

    def test_admin_can_still_suspend_an_older_contract_that_breaks_the_rule(self):
        self.client.force_login(self.admin_user)
        response = self.client.post(
            reverse('admin:deployments_clientdeployment_change', args=[self.client_dep.pk]),
            {
                'client_code': self.client_dep.client_code, 'organization_name': 'Old', 'client_type': 'hospital',
                'delivery_mode': 'hosted_cloud', 'commercial_model': self.client_dep.commercial_model,
                'status': 'suspended', 'licensed_packages': [self.demo_pkg.pk], 'monthly_call_quota': 1,
                'max_registered_devices': 1, 'monthly_contract_value_usd': '0', 'one_time_purchase_usd': '0',
                'country': 'Kenya',
            },
        )
        self.assertEqual(response.status_code, 302)
        self.client_dep.refresh_from_db()
        self.assertEqual(self.client_dep.status, 'suspended')

    def test_existing_paying_contract_checks_only_newly_added_packages_when_model_unchanged(self):
        extra_demo = self.make_package('PKG-DEMO-EXTRA')
        sold = make_sellable(self, self.make_package('PKG-SOLD-NEW'), self.admin_user)
        self.client_dep.licensed_packages.set([self.demo_pkg, extra_demo])

        def payload(packages, commercial_model=None):
            return {
                'client_code': self.client_dep.client_code,
                'organization_name': self.client_dep.organization_name,
                'client_type': self.client_dep.client_type,
                'delivery_mode': self.client_dep.delivery_mode,
                'commercial_model': commercial_model or self.client_dep.commercial_model,
                'status': self.client_dep.status,
                'licensed_packages': [pkg.pk for pkg in packages],
                'monthly_call_quota': self.client_dep.monthly_call_quota,
                'max_registered_devices': self.client_dep.max_registered_devices,
                'monthly_contract_value_usd': '0',
                'one_time_purchase_usd': '0',
                'country': self.client_dep.country,
            }

        # Removing a package keeps the paying contract editable without being blocked by remaining older packages.
        remove_form = ClientDeploymentForm(payload([self.demo_pkg]), instance=self.client_dep)
        self.assertTrue(remove_form.is_valid(), remove_form.errors)
        remove_form.save()
        self.assertEqual(list(self.client_dep.licensed_packages.all()), [self.demo_pkg])

        # Adding a package that is for sale succeeds even though an older not-for-sale package is still attached.
        self.client.force_login(self.admin_user)
        change_url = reverse('admin:deployments_clientdeployment_change', args=[self.client_dep.pk])
        add_sold = self.client.post(change_url, payload([self.demo_pkg, sold]))
        self.assertEqual(add_sold.status_code, 302)
        self.assertEqual(set(self.client_dep.licensed_packages.all()), {self.demo_pkg, sold})

        # Adding another not-for-sale package is refused, naming only the newly added package.
        add_blocked = ClientDeploymentForm(payload([self.demo_pkg, sold, extra_demo]), instance=self.client_dep)
        self.assertFalse(add_blocked.is_valid())
        err_text = str(add_blocked.errors['licensed_packages'])
        self.assertIn(extra_demo.code, err_text)
        self.assertNotIn(self.demo_pkg.code, err_text)

        # Changing the commercial model to another paying model re-checks every package on the contract.
        switch_paid = ClientDeploymentForm(
            payload([self.demo_pkg, sold], commercial_model=ClientDeployment.CommercialModel.BUY_PERPETUAL),
            instance=self.client_dep,
        )
        self.assertFalse(switch_paid.is_valid())
        self.assertIn(self.demo_pkg.code, str(switch_paid.errors['licensed_packages']))


class InvoiceTests(NotForSaleTestCase):
    def test_client_with_no_package_for_sale_cannot_be_invoiced(self):
        self.client_dep.monthly_contract_value_usd = Decimal('1200.00')
        self.client_dep.save()
        for commercial_model in ('rent_subscription', 'rent_pay_per_call', 'buy_perpetual', 'oem_royalty'):
            with self.subTest(commercial_model=commercial_model):
                self.client_dep.commercial_model = commercial_model
                with self.assertRaises(PackageNotForSale):
                    generate_deployment_invoice(self.client_dep)
        self.assertEqual(DeploymentInvoice.objects.count(), 0)

    def test_pilot_is_exempt_and_pays_nothing(self):
        pilot = self.make_client('CLI-PILOT', 'pilot_trial', monthly_contract_value_usd=Decimal('400.00'))
        pilot.licensed_packages.add(self.demo_pkg)
        self.assertEqual(generate_deployment_invoice(pilot).total_usd, Decimal('0.00'))

    def test_demo_seed_can_turn_the_check_off(self):
        inv = generate_deployment_invoice(self.client_dep, enforce_sale_status=False)
        self.assertEqual(inv.total_usd, Decimal('777.00'))

    def test_monthly_job_skips_clients_with_nothing_for_sale(self):
        sold = make_sellable(self, self.make_package('PKG-SOLD'), self.admin_user)
        paying = self.make_client('CLI-PAYING', 'rent_subscription')
        paying.licensed_packages.add(sold)
        pilot = self.make_client('CLI-PILOT', 'pilot_trial')
        pilot.licensed_packages.add(self.demo_pkg)

        invoices = run_monthly_billing().invoices
        self.assertEqual({inv.deployment.client_code for inv in invoices}, {'CLI-PAYING', 'CLI-PILOT'})

    def test_mixed_client_is_charged_only_for_packages_for_sale(self):
        sold = make_sellable(self, self.make_package('PKG-SOLD', monthly_rent_usd=Decimal('100.00')), self.admin_user)
        self.client_dep.licensed_packages.add(sold)
        inv = generate_deployment_invoice(self.client_dep)
        self.assertEqual(inv.total_usd, Decimal('100.00'))
        self.assertNotIn(self.demo_pkg.code, ' '.join(inv.line_items.values_list('description', flat=True)))

    def test_flat_contract_price_is_capped_when_it_covers_a_package_not_for_sale(self):
        sold = make_sellable(
            self,
            self.make_package('PKG-SOLD', monthly_rent_usd=Decimal('100.00'), perpetual_buy_usd=Decimal('500.00')),
            self.admin_user,
        )
        flat = {'monthly_contract_value_usd': Decimal('900.00'), 'one_time_purchase_usd': Decimal('9000.00')}
        for commercial_model, capped, full in (
            ('rent_subscription', Decimal('100.00'), Decimal('900.00')),
            ('buy_perpetual', Decimal('500.00'), Decimal('9000.00')),
        ):
            with self.subTest(commercial_model=commercial_model):
                mixed = self.make_client(f'CLI-MIX-{commercial_model[:4]}', commercial_model, **flat)
                mixed.licensed_packages.set([sold, self.demo_pkg])
                self.assertEqual(generate_deployment_invoice(mixed).total_usd, capped)
                only_sold = self.make_client(f'CLI-ALL-{commercial_model[:4]}', commercial_model, **flat)
                only_sold.licensed_packages.set([sold])
                self.assertEqual(generate_deployment_invoice(only_sold).total_usd, full)

    def test_usage_and_devices_of_packages_not_for_sale_are_not_metered(self):
        sold = make_sellable(self, self.make_package('PKG-SOLD'), self.admin_user)
        metered = self.make_client('CLI-METER', 'rent_pay_per_call')
        metered.licensed_packages.set([sold, self.demo_pkg])
        self.add_job(metered, self.demo_pkg, units=5000)
        self.add_job(metered, sold, units=1000)
        inv = bill_last_month(metered)
        self.assertEqual(inv.metered_cloud_calls, 1000)
        self.assertEqual(inv.total_usd, Decimal('20.00'))

        oem = self.make_client('CLI-OEM', 'oem_royalty')
        oem.licensed_packages.set([sold, self.demo_pkg])
        for i, pkg in enumerate((sold, self.demo_pkg, None)):
            cert = pkg and ModelLicenseCertificate.objects.create(
                deployment=oem, package=pkg, license_type='pilot_trial'
            )
            RegisteredEdgeDevice.objects.create(
                device_id=f'DEV-{i}', deployment=oem, device_name='Unit', hardware_fingerprint=f'HW-{i}',
                license_certificate=cert,
            )
        oem_inv = generate_deployment_invoice(oem)
        self.assertEqual(oem_inv.active_edge_devices, 2)
        self.assertEqual(oem_inv.total_usd, Decimal('66.00'))

    def test_only_finance_staff_can_settle_or_void(self):
        call_command('seed_multition')
        invoice = generate_deployment_invoice(self.client_dep, enforce_sale_status=False)
        url = reverse('deployments:invoice_detail', kwargs={'pk': invoice.pk})
        for slug, allowed in (
            ('research-lead', False), ('ai-engineer-data-scientist', False), ('cto', False),
            ('medical-director', False), ('ceo-managing-director', True), ('super-administrator', True),
        ):
            user = User.objects.create_user(email=f'{slug}@multitionhealth.com', password='StrongPassword123!')
            UserRoleAssignment.objects.create(user=user, role=Role.objects.get(slug=slug))
            self.client.force_login(user)
            for action, status in (('void_invoice', 'void'), ('mark_paid', 'paid')):
                with self.subTest(role=slug, action=action):
                    DeploymentInvoice.objects.update(status='issued')
                    page = self.client.get(url)
                    self.assertEqual(page.status_code, 200)
                    self.assertEqual('Void Invoice</button>' in page.content.decode(), allowed)
                    response = self.client.post(url, {'action': action, 'payment_reference': 'WIRE-1'})
                    self.assertEqual(response.status_code, 302 if allowed else 403)
                    invoice.refresh_from_db()
                    self.assertEqual(invoice.status, status if allowed else 'issued')

    def test_test_keys_and_sandbox_runs_use_no_quota_and_are_not_billed(self):
        sold = make_sellable(self, self.make_package('PKG-SOLD'), self.admin_user)
        metered = self.make_client('CLI-METER', 'rent_pay_per_call', monthly_call_quota=1)
        metered.licensed_packages.set([sold])
        keys = {env: DeploymentApiKey.issue_key(deployment=metered, name=env, environment=env)[1] for env in ('test', 'live')}

        def call(env):
            return APIClient().post(
                INFERENCE_URL, {'package_code': sold.code, 'payload': {'crp_mg_l': 3}}, format='json',
                HTTP_X_MULTITION_KEY=keys[env],
            ).status_code

        self.client.force_login(self.admin_user)
        self.client.post(
            reverse('deployments:sandbox'),
            {'package_id': sold.pk, 'client_id': metered.pk, 'payload_json': '{"crp_mg_l": 3}'},
        )
        self.assertEqual([call('test'), call('test')], [201, 201])
        self.assertEqual(InferenceJob.objects.filter(deployment=metered, status='completed').count(), 3)
        self.assertEqual(metered.current_month_usage(), 0)

        self.assertEqual([call('live'), call('live')], [201, 402])
        self.assertEqual(call('test'), 201)  # a used up quota does not stop testing
        self.assertEqual(metered.current_month_usage(), 1)
        invoice = bill_last_month(metered)
        self.assertEqual(invoice.metered_cloud_calls, 1)
        self.assertEqual(invoice.line_items.get().quantity, 1)

    def test_migration_0011_zeros_only_past_test_key_jobs_in_one_update(self):
        migration = importlib.import_module('deployments.migrations.0011_zero_test_key_billable_units')
        self.assertEqual(migration.Migration.dependencies, [('deployments', '0010_division_required')])
        self.assertIs(migration.Migration.operations[0].reverse_code, migrations.RunPython.noop)

        sold = make_sellable(self, self.make_package('PKG-SOLD-MIG'), self.admin_user)
        metered = self.make_client('CLI-MIG-0011', 'rent_pay_per_call')
        metered.licensed_packages.set([sold])
        test_key, _ = DeploymentApiKey.issue_key(deployment=metered, name='Test', environment='test')
        live_key, _ = DeploymentApiKey.issue_key(deployment=metered, name='Live', environment='live')

        test_job = InferenceJob.objects.create(
            deployment=metered, package=sold, api_key=test_key, modality=sold.modality,
            status=InferenceJob.Status.COMPLETED, billable_units=3,
        )
        test_job_zero = InferenceJob.objects.create(
            deployment=metered, package=sold, api_key=test_key, modality=sold.modality,
            status=InferenceJob.Status.COMPLETED, billable_units=0,
        )
        live_job = InferenceJob.objects.create(
            deployment=metered, package=sold, api_key=live_key, modality=sold.modality,
            status=InferenceJob.Status.COMPLETED, billable_units=2,
        )
        sandbox_job = InferenceJob.objects.create(
            deployment=metered, package=sold, api_key=None, modality=sold.modality,
            status=InferenceJob.Status.COMPLETED, billable_units=0,
        )
        nokey_job = InferenceJob.objects.create(
            deployment=metered, package=sold, api_key=None, modality=sold.modality,
            status=InferenceJob.Status.COMPLETED, billable_units=4,
        )
        invoice = bill_last_month(metered)
        before_calls = invoice.metered_cloud_calls
        before_total = invoice.total_usd

        with CaptureQueriesContext(connection) as queries:
            migration.zero_test_key_billable_units(django_apps, SimpleNamespace(connection=connection))

        self.assertEqual(len(queries), 1)
        self.assertTrue(queries[0]['sql'].lstrip().upper().startswith('UPDATE '), queries[0]['sql'])
        for job, expected in (
            (test_job, 0),
            (test_job_zero, 0),
            (live_job, 2),
            (sandbox_job, 0),
            (nokey_job, 4),
        ):
            job.refresh_from_db()
            self.assertEqual(job.billable_units, expected)
        invoice.refresh_from_db()
        self.assertEqual(invoice.metered_cloud_calls, before_calls)
        self.assertEqual(invoice.total_usd, before_total)

    def test_an_invoice_for_test_calls_alone_has_no_usage_line(self):
        sold = make_sellable(self, self.make_package('PKG-SOLD'), self.admin_user)
        metered = self.make_client('CLI-METER', 'rent_pay_per_call')
        metered.licensed_packages.set([sold])
        self.add_job(metered, sold, units=0)
        invoice = bill_last_month(metered)
        self.assertEqual(invoice.total_usd, Decimal('0.00'))
        self.assertFalse(invoice.line_items.filter(category='api_usage').exists())

    def test_pay_per_call_usage_is_summed_by_the_database(self):
        sold = make_sellable(self, self.make_package('PKG-SOLD'), self.admin_user)
        also_sold = make_sellable(
            self, self.make_package('PKG-SOLD-2', price_per_1k_calls_usd=Decimal('50.00')), self.admin_user
        )
        metered = self.make_client('CLI-METER', 'rent_pay_per_call')
        metered.licensed_packages.set([sold, also_sold])
        for package, units in ((sold, 700), (also_sold, 2000), (sold, 300)):
            self.add_job(metered, package, units=units)
        with CaptureQueriesContext(connection) as queries:
            invoice = bill_last_month(metered)
        self.assertEqual(
            list(invoice.line_items.order_by('quantity').values_list('quantity', 'amount_usd')),
            [(1000, Decimal('20.00')), (2000, Decimal('100.00'))],
        )
        self.assertFalse([q for q in queries if 'clinical_report' in q['sql']])

    def test_billing_page_explains_the_refusal(self):
        self.client.force_login(self.admin_user)
        resp = self.client.post(
            reverse('deployments:billing_hub'),
            {'action': 'generate_single', 'client_id': self.client_dep.pk},
            follow=True,
        )
        self.assertContains(resp, 'no package that is for sale')
        self.assertEqual(DeploymentInvoice.objects.count(), 0)


class PagesTests(NotForSaleTestCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.admin_user)
        self.client_dep.monthly_contract_value_usd = Decimal('4321.00')
        self.client_dep.save()

    def test_hub_hides_prices_and_income_until_the_package_can_be_sold(self):
        url = reverse('deployments:hub')
        resp = self.client.get(url)
        self.assertContains(resp, NOT_FOR_SALE_BADGE)
        self.assertContains(resp, 'No trained model is running for this package.')
        for price in ('$777', '$20.00', '$8888', '$33', '$4321'):
            self.assertNotContains(resp, price)

        make_sellable(self, self.demo_pkg, self.admin_user)
        resp = self.client.get(url)
        self.assertNotContains(resp, NOT_FOR_SALE_BADGE)
        for price in ('$777', '$20.00', '$8888', '$33', '$4321'):
            self.assertContains(resp, price)

    def test_client_partner_and_sandbox_pages_mark_the_package(self):
        for url in (
            reverse('deployments:client_detail', kwargs={'pk': self.client_dep.pk}),
            reverse('partner_portal:integrations'),
        ):
            with self.subTest(url=url):
                self.assertContains(self.client.get(url), NOT_FOR_SALE_BADGE)
        self.assertContains(self.client.get(reverse('deployments:sandbox')), '[Not for sale]')

    def test_report_page_says_demonstration(self):
        job = self.add_job(self.client_dep, self.demo_pkg)
        resp = self.client.get(reverse('deployments:report_detail', kwargs={'pk': job.pk}))
        self.assertContains(resp, DEMONSTRATION_REF)
        self.assertContains(resp, CLINICAL_SAFETY_NOTICE)

    def test_admin_lists_filters_and_refuses_the_flag(self):
        model_admin = admin.site.get_model_admin(ModelPackage)
        self.assertIn('is_for_sale', model_admin.list_display)
        self.assertIn('is_for_sale', model_admin.list_filter)
        changelist = reverse('admin:deployments_modelpackage_changelist')
        self.assertContains(self.client.get(changelist, {'is_for_sale__exact': 0}), self.demo_pkg.code)
        self.assertNotContains(self.client.get(changelist, {'is_for_sale__exact': 1}), self.demo_pkg.code)

        form_class = model_admin.get_form(self.client.get(changelist).wsgi_request, self.demo_pkg)
        initial = form_class(instance=self.demo_pkg).initial
        data = {k: v for k, v in initial.items() if v is not None}
        data.update({'supported_runtimes': '[]', 'supported_standards': '[]', 'is_for_sale': 'on'})
        form = form_class(data, instance=self.demo_pkg)
        self.assertFalse(form.is_valid())
        self.assertEqual(list(form.errors), ['is_for_sale'])


# One main reading for each modality, so one payload works for all of them.
ONE_OF_EACH = {'heart_rate_bpm': 72, 'hba1c_pct': 5.4, 'cardiothoracic_ratio': 0.45, 'spo2_pct': 98}


@override_settings(CLINICAL_ANALYSIS_ENABLED=True)
class DemonstrationOutputTests(EdgeAnalysisOn, TestCase):
    def test_every_hosted_modality_is_labelled(self):
        for modality in NOT_MEDICAL:  # The engine has no answer for them at all.
            with self.subTest(modality=modality), self.assertRaises(UnsupportedModalityError):
                run_model_analysis(modality, {}, 'approved-model v9')
        for modality in set(ModelPackage.Modality.values) - NOT_MEDICAL:
            with self.subTest(modality=modality):
                report = run_model_analysis(modality, ONE_OF_EACH, 'approved-model v9')['clinical_report']
                self.assertEqual(report['model_reference'], DEMONSTRATION_REF)
                self.assertEqual(report['safety_disclaimer'], CLINICAL_SAFETY_NOTICE)
                self.assertTrue(report['summary'].startswith(DEMONSTRATION_PREFIX))
                self.assertNotIn('approved-model', str(report))

    def test_edge_rules_and_unlicensed_trained_weights_are_labelled(self):
        runtime = LocalModelRuntime()
        for code in ('PKG-CARDIO-ECG-01', 'PKG-METABOLIC-CGM-01', 'PKG-VISION-CXR-01', 'PKG-LAB-RISK-01'):
            with self.subTest(code=code):
                result = runtime.run_inference(package_code=code, payload=ONE_OF_EACH, model_ref='approved-model v9')
                self.assertTrue(result['demonstration'])
                self.assertNotIn('approved-model', str(result))
                self.assertIn('Demonstration', result['clinical_report']['safety_disclaimer'])
                fhir = result['fhir_diagnostic_report']
                self.assertIn('Demonstration', fhir['extension'][0]['valueString'])
                self.assertTrue(fhir['conclusion'].startswith('DEMONSTRATION ONLY: '))

        rules_only = runtime.run_inference(package_code='PKG-CARDIO-ECG-01', payload=ONE_OF_EACH, model_ref='bundle v1')
        runtime._bundles['PKG-CARDIO-ECG-01'] = {
            'feature_names': ['heart_rate_bpm'], 'feature_means': [70], 'feature_stds': [10], 'weights': [10], 'bias': 10,
        }
        # Unvalidated weights are never used to score; fixed threshold rules answer as a demonstration.
        unlicensed = runtime.run_inference(package_code='PKG-CARDIO-ECG-01', payload=ONE_OF_EACH, model_ref='bundle v1')
        self.assertEqual(unlicensed['inference_engine'], 'clinical_rule_engine')
        self.assertEqual(unlicensed['risk_score'], rules_only['risk_score'])
        self.assertTrue(unlicensed['demonstration'])
        self.assertNotIn('bundle v1', str(unlicensed))


class DemoSeedTests(TestCase):
    def test_demo_seed_runs_and_leaves_every_package_not_for_sale(self):
        call_command('seed_multition')
        seed_deployments_demo()
        packages = list(ModelPackage.objects.all())
        self.assertEqual(len(packages), 4)
        self.assertFalse(any(pkg.can_be_sold or pkg.is_for_sale for pkg in packages))
        self.assertEqual(DeploymentInvoice.objects.count(), 3)
