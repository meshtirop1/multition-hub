"""
End-to-End Automated Tests for Multition's Full 5-Track Ecosystem:
  1. Automated Hospital/App/OEM Billing, USD/KES Metering, Paystack Settlement & Tenant Isolation
  2. Official Python SDK (MultitionClient, Webhook HMAC Verification, Offline License Verification)
  3. Standalone Hospital On-Premise & OEM Edge Appliance (License Guard, Local HTTP+FHIR Server, Telemetry Queue)
  4. Reproducible Clinical ML Pipelines (Zero Patient Leakage, Calibration, Subgroup Audit, ONNX Export, Django Registration)
  5. Production CI Compliance Guards, Cryptographic Prod Env Generator & Kenya Regulatory Pack
"""

from __future__ import annotations

import io
import json
import sys
import tempfile
import threading
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from unittest import mock
from urllib import error as urllib_error
from urllib import request as urllib_request

from django.conf import settings
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import Role, User, UserRoleAssignment
from deployments.billing import (
    generate_deployment_invoice,
    initialize_invoice_paystack_checkout,
    mark_invoice_paid,
)
from deployments.licensing import get_license_public_key_hex, sign_webhook_payload
from deployments.models import (
    ClientDeployment,
    DeploymentInvoice,
    InferenceJob,
    ModelLicenseCertificate,
    ModelPackage,
    RegisteredEdgeDevice,
)
from deployments.tasks import execute_inference_job
from deployments.testing import A_LONG_TIME_AGO, bill_last_month
from deployments.tests_not_for_sale import make_sellable
from multition.testing import EdgeAnalysisOn, health_division
from research.models import (
    EvaluationReport,
    ExperimentRun,
    ModelVersion,
    PartnerOrganization,
    PartnerStudyAccess,
    ResearchStudy,
)

# Make sdk/ importable without requiring editable pip install in CI
SDK_PARENT = Path(settings.BASE_DIR) / 'sdk'
if str(SDK_PARENT) not in sys.path:
    sys.path.insert(0, str(SDK_PARENT))

from multition_sdk import (  # noqa: E402
    MultitionApiError,
    MultitionClient,
    verify_artifact_sha256,
    verify_offline_license,
    verify_webhook_signature,
)
from multition_edge.engine import LocalModelRuntime  # noqa: E402
from multition_edge.hardware import get_hardware_fingerprint  # noqa: E402
from multition_edge.license_guard import EdgeLicenseGuard  # noqa: E402
from multition_edge.server import EdgeServerConfig, create_edge_server  # noqa: E402
from multition_edge.telemetry import OfflineTelemetryQueue  # noqa: E402
from ml_pipelines.cohort import generate_cardio_ecg_cohort  # noqa: E402
from ml_pipelines.run_pipeline import run_single_pipeline  # noqa: E402
from ml_pipelines.trainer import patient_level_stratified_split  # noqa: E402
from scripts.ci_guards import run_all_guards  # noqa: E402
from scripts.generate_prod_env import render_prod_env  # noqa: E402


@override_settings(CLINICAL_ANALYSIS_ENABLED=True)
class CommercialBillingAndPaystackTests(TestCase):
    """Tests Track 4: Automated hospital, app, and OEM metered billing + Paystack checkout."""

    def setUp(self):
        call_command('seed_multition')
        self.admin = User.objects.create_superuser(
            email='billing-admin@multitionhealth.com',
            password='StrongPassword123!',
            full_name='Billing Admin',
        )
        self.partner_org = PartnerOrganization.objects.create(
            name='Nairobi Heart Hospital',
            institution_type=PartnerOrganization.InstitutionType.HOSPITAL,
            country='Kenya',
        )
        self.other_org = PartnerOrganization.objects.create(
            name='Other Clinic',
            institution_type=PartnerOrganization.InstitutionType.HOSPITAL,
            country='Kenya',
        )
        self.partner_user = User.objects.create_user(
            email='finance@nairobiheart.org',
            password='StrongPassword123!',
            full_name='Hospital Finance Lead',
        )
        UserRoleAssignment.objects.create(
            user=self.partner_user,
            role=Role.objects.get(slug='clinical-validation-partner'),
        )
        self.study = ResearchStudy.objects.create(
            division=health_division(),
            study_id='STD-BILL-001',
            title='Billing Pilot Study',
            objective='Clinical pilot study for partner scoping.',
            principal_investigator=self.admin,
        )
        PartnerStudyAccess.objects.create(
            partner_user=self.partner_user,
            organization=self.partner_org,
            study=self.study,
        )
        self.pkg_cgm = ModelPackage.objects.create(
            division=health_division(),
            code='PKG-METABOLIC-CGM-01',
            slug='pkg-metabolic-billing',
            name='MetabolicAI CGM',
            modality=ModelPackage.Modality.GLYCEMIC_METABOLIC,
            monthly_rent_usd=Decimal('420.00'),
            price_per_1k_calls_usd=Decimal('20.00'),
            perpetual_buy_usd=Decimal('16500.00'),
            oem_per_device_usd=Decimal('30.00'),
        )
        make_sellable(self, self.pkg_cgm, self.admin)
        self.hosp_dep = ClientDeployment.objects.create(
            client_code='CLI-BILL-HOSP',
            organization_name='Nairobi Heart Hospital',
            partner_organization=self.partner_org,
            client_type=ClientDeployment.ClientType.HOSPITAL,
            delivery_mode=ClientDeployment.DeliveryMode.HOSTED_CLOUD,
            commercial_model=ClientDeployment.CommercialModel.RENT_SUBSCRIPTION,
            monthly_call_quota=1000,
            monthly_contract_value_usd=Decimal('1200.00'),
            contact_email='finance@nairobiheart.org',
            contract_start=timezone.localdate() - A_LONG_TIME_AGO,
        )
        self.hosp_dep.licensed_packages.add(self.pkg_cgm)

        self.app_dep = ClientDeployment.objects.create(
            client_code='CLI-BILL-APP',
            organization_name='SugarTrack Mobile App',
            partner_organization=self.other_org,
            client_type=ClientDeployment.ClientType.APP_DEVELOPER,
            delivery_mode=ClientDeployment.DeliveryMode.HOSTED_CLOUD,
            commercial_model=ClientDeployment.CommercialModel.RENT_PAY_PER_CALL,
            monthly_contract_value_usd=Decimal('100.00'),
            contact_email='pay@sugartrack.co.ke',
            contract_start=timezone.localdate() - A_LONG_TIME_AGO,
        )
        self.app_dep.licensed_packages.add(self.pkg_cgm)

        self.oem_dep = ClientDeployment.objects.create(
            client_code='CLI-BILL-OEM',
            organization_name='EastMed OEM',
            client_type=ClientDeployment.ClientType.HARDWARE_OEM,
            delivery_mode=ClientDeployment.DeliveryMode.OEM_EMBEDDED,
            commercial_model=ClientDeployment.CommercialModel.OEM_ROYALTY,
            contact_email='oem@eastmed.com',
            contract_start=timezone.localdate() - A_LONG_TIME_AGO,
        )
        self.oem_dep.licensed_packages.add(self.pkg_cgm)
        RegisteredEdgeDevice.objects.create(
            device_id='DEV-OEM-B1',
            deployment=self.oem_dep,
            device_name='Portable Unit 1',
            hardware_fingerprint='HW-B1',
            local_inference_count=150,
        )
        RegisteredEdgeDevice.objects.create(
            device_id='DEV-OEM-B2',
            deployment=self.oem_dep,
            device_name='Portable Unit 2',
            hardware_fingerprint='HW-B2',
            local_inference_count=200,
        )

    def test_metered_invoice_generation_usd_kes_and_oem(self):
        # Record 500 completed billable units for app_dep ($100 base + 500/1000 * $20 = $110 USD)
        job = InferenceJob.objects.create(
            deployment=self.app_dep,
            package=self.pkg_cgm,
            modality=self.pkg_cgm.modality,
            billable_units=500,
        )
        execute_inference_job(job, {'fasting_glucose_mmol': 6.5, 'hba1c_pct': 7.0})

        app_inv = bill_last_month(self.app_dep, currency=DeploymentInvoice.Currency.KES)
        self.assertEqual(app_inv.metered_cloud_calls, 500)
        self.assertEqual(app_inv.total_usd, Decimal('110.00'))
        self.assertEqual(app_inv.currency, DeploymentInvoice.Currency.KES)
        self.assertEqual(app_inv.total_currency_amount, Decimal('14190.00'))
        self.assertEqual(len(app_inv.receipt_sha256), 64)

        # Idempotent re-generation returns same invoice
        same_inv = generate_deployment_invoice(self.app_dep, currency=DeploymentInvoice.Currency.KES)
        self.assertEqual(same_inv.pk, app_inv.pk)

        # OEM royalty meters 2 active devices * $30 = $60
        oem_inv = generate_deployment_invoice(self.oem_dep, currency=DeploymentInvoice.Currency.USD)
        self.assertEqual(oem_inv.active_edge_devices, 2)
        self.assertEqual(oem_inv.edge_local_inferences, 350)
        self.assertEqual(oem_inv.total_usd, Decimal('60.00'))

    @override_settings(DEBUG=True, PAYSTACK_SANDBOX_ENABLED=True, PAYSTACK_SECRET_KEY='')
    def test_partner_portal_paystack_sandbox_settlement_and_isolation(self):
        hosp_inv = generate_deployment_invoice(self.hosp_dep)
        other_inv = generate_deployment_invoice(self.app_dep)

        self.client.force_login(self.partner_user)
        resp = self.client.get(reverse('partner_portal:billing'))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, hosp_inv.invoice_number)
        self.assertNotContains(resp, other_inv.invoice_number)

        # Cross-tenant isolation: cannot pay or download another org's invoice
        resp_forbidden = self.client.get(reverse('partner_portal:billing_receipt', kwargs={'pk': other_inv.pk}))
        self.assertEqual(resp_forbidden.status_code, 404)

        # Pay own invoice via Paystack sandbox checkout
        pay_resp = self.client.post(reverse('partner_portal:billing_pay', kwargs={'pk': hosp_inv.pk}))
        self.assertEqual(pay_resp.status_code, 302)
        hosp_inv.refresh_from_db()
        self.assertEqual(hosp_inv.status, DeploymentInvoice.Status.PAID)
        self.assertTrue(hosp_inv.payment_reference.startswith('MHT-INV-PAY-'))
        self.assertIsNotNone(hosp_inv.paid_at)

        # Download JSON receipt with SHA-256 hash
        receipt_resp = self.client.get(reverse('partner_portal:billing_receipt', kwargs={'pk': hosp_inv.pk}))
        self.assertEqual(receipt_resp.status_code, 200)
        receipt = receipt_resp.json()
        self.assertEqual(receipt['invoice_number'], hosp_inv.invoice_number)
        self.assertEqual(receipt['status'], 'paid')
        self.assertEqual(len(receipt['receipt_sha256']), 64)

    @override_settings(DEBUG=False, PAYSTACK_SANDBOX_ENABLED=False, PAYSTACK_SECRET_KEY='')
    def test_partner_cannot_settle_invoice_without_real_payment(self):
        """Regression: the pay button and the verify callback used to mark invoices paid with no money moving."""
        inv = generate_deployment_invoice(self.hosp_dep)
        self.client.force_login(self.partner_user)

        self.client.post(reverse('partner_portal:billing_pay', kwargs={'pk': inv.pk}))
        inv.refresh_from_db()
        self.assertNotEqual(inv.status, DeploymentInvoice.Status.PAID)

        self.client.get(reverse('partner_portal:billing_verify', kwargs={'pk': inv.pk}) + '?reference=ANY-REF-123')
        inv.refresh_from_db()
        self.assertNotEqual(inv.status, DeploymentInvoice.Status.PAID)

    def test_shared_paystack_webhook_settles_partner_invoice_with_amount_check(self):
        from payments.tests import WEBHOOK_SECRET, signed_post

        inv = generate_deployment_invoice(self.hosp_dep)
        inv.payment_reference = 'MHT-INV-PAY-20261201-HOOK1'
        inv.save(update_fields=['payment_reference'])
        amount_minor = int(inv.total_currency_amount * 100)

        with override_settings(PAYSTACK_SECRET_KEY='', PAYSTACK_WEBHOOK_SECRET=WEBHOOK_SECRET):
            short = signed_post(
                self.client,
                {'event': 'charge.success', 'data': {'id': 70, 'reference': inv.payment_reference, 'amount': amount_minor - 1, 'currency': inv.currency}},
            )
            self.assertEqual(short.status_code, 400)
            inv.refresh_from_db()
            self.assertNotEqual(inv.status, DeploymentInvoice.Status.PAID)

            ok = signed_post(
                self.client,
                {'event': 'charge.success', 'data': {'id': 71, 'reference': inv.payment_reference, 'amount': amount_minor, 'currency': inv.currency}},
            )
            self.assertEqual(ok.status_code, 200)
        inv.refresh_from_db()
        self.assertEqual(inv.status, DeploymentInvoice.Status.PAID)
        self.assertEqual(len(inv.receipt_sha256), 64)

    @override_settings(DEBUG=True, PAYSTACK_SANDBOX_ENABLED=True, PAYSTACK_SECRET_KEY='')
    def test_staff_billing_hub_and_management_command(self):
        call_command('generate_deployment_invoices', '--currency', 'USD')
        self.assertEqual(DeploymentInvoice.objects.count(), 3)

        self.client.force_login(self.admin)
        resp = self.client.get(reverse('deployments:billing_hub'))
        self.assertEqual(resp.status_code, 200)
        inv = DeploymentInvoice.objects.filter(deployment=self.hosp_dep).first()
        self.assertIsNotNone(inv)

        checkout = initialize_invoice_paystack_checkout(inv, payer_email='finance@nairobiheart.org')
        self.assertEqual(checkout['mode'], 'sandbox')
        mark_invoice_paid(inv, payment_reference='WIRE-TEST-01', payment_method='wire_eft', actor=self.admin)
        inv.refresh_from_db()
        self.assertEqual(inv.status, DeploymentInvoice.Status.PAID)


class SdkAndHospitalEdgeApplianceTests(EdgeAnalysisOn, TestCase):
    """Tests Track 1: Official Python SDK & Standalone Hospital On-Premise Edge Agent."""

    def setUp(self):
        self.pkg = ModelPackage.objects.create(
            division=health_division(),
            code='PKG-CARDIO-ECG-01',
            slug='pkg-cardio-edge-test',
            name='CardioAI ECG',
            modality=ModelPackage.Modality.ECG_BIOSIGNAL,
            artifact_sha256='abc123',
        )
        self.dep = ClientDeployment.objects.create(
            client_code='CLI-EDGE-TEST',
            organization_name='Kenyatta Edge Pilot Hospital',
            delivery_mode=ClientDeployment.DeliveryMode.ON_PREM_APPLIANCE,
            commercial_model=ClientDeployment.CommercialModel.BUY_PERPETUAL,
        )
        self.dep.licensed_packages.add(self.pkg)

    def test_sdk_sends_the_run_count_as_given_and_raises_the_refusal(self):
        client = MultitionClient(api_key='key', base_url='http://testserver')

        def answer(request, **_kwargs):
            sent.append(json.loads(request.data)['offline_inferences_since_last_sync'])
            body = json.dumps({'detail': 'must be a whole number', 'fields': ['offline_inferences_since_last_sync']})
            raise urllib_error.HTTPError(request.full_url, 400, 'Bad Request', None, io.BytesIO(body.encode()))

        for count in (-1, -0.5, 2.5, 7):
            sent = []
            with (
                mock.patch('multition_sdk.client.urllib_request.urlopen', answer),
                self.assertRaisesMessage(MultitionApiError, 'HTTP 400: must be a whole number'),
            ):
                client.send_heartbeat(
                    device_id='DEV', hardware_fingerprint='HOST', offline_inferences_since_last_sync=count
                )
            self.assertEqual(sent, [count])

    def test_sdk_webhook_and_offline_license_verification(self):
        secret = 'whsec_test_secret_123'
        payload = {'event': 'inference.completed', 'job_id': '1234', 'risk_tier': 'high'}
        header, ts = sign_webhook_payload(secret, payload, timestamp=1700000000)

        self.assertTrue(verify_webhook_signature(payload, header, secret, now_timestamp=1700000010))
        self.assertFalse(verify_webhook_signature(payload, header, 'wrong_secret', now_timestamp=1700000010))
        self.assertFalse(verify_webhook_signature(payload, header, secret, tolerance_seconds=60, now_timestamp=1700000500))

        # Test offline verification of server-issued license bundle
        hw_fp = 'TPM2-HOSPITAL-NODE-77'
        cert = ModelLicenseCertificate(
            deployment=self.dep,
            package=self.pkg,
            license_type=ModelLicenseCertificate.LicenseType.BUY_PERPETUAL,
            hardware_binding=hw_fp,
            expires_at=None,
        )
        cert.sign_and_save()
        bundle = cert.export_portable_bundle()

        public_key = get_license_public_key_hex()
        ok, _msg = verify_offline_license(bundle, public_key, hardware_fingerprint=hw_fp, expected_package_code='PKG-CARDIO-ECG-01')
        self.assertTrue(ok)

        # Wrong hardware rejected
        bad_hw, _ = verify_offline_license(bundle, public_key, hardware_fingerprint='CLONED-SERVER-99')
        self.assertFalse(bad_hw)

        # Expired rental license rejected
        expired_cert = ModelLicenseCertificate(
            deployment=self.dep,
            package=self.pkg,
            license_type=ModelLicenseCertificate.LicenseType.RENT_SUBSCRIPTION,
            expires_at=timezone.now() - timedelta(days=2),
        )
        expired_cert.sign_and_save()
        ok_exp, reason_exp = verify_offline_license(expired_cert.export_portable_bundle(), public_key)
        self.assertFalse(ok_exp)
        self.assertIn('expired', reason_exp.lower())

    def test_standalone_edge_server_offline_inference_fhir_and_telemetry(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            manifest = run_single_pipeline('cardioai_ecg_baseline', artifacts_root=tmp / 'artifacts', num_patients=120)
            bundle_file = Path(manifest['artifacts']['bundle_file'])
            bundle_sha = manifest['artifacts']['bundle_sha256']
            onnx_sha = manifest['artifacts']['onnx_sha256']
            self.assertTrue(verify_artifact_sha256(bundle_file, bundle_sha))
            self.assertFalse(verify_artifact_sha256(bundle_file, onnx_sha))
            self.assertFalse(verify_artifact_sha256(bundle_file, ''))
            self.assertFalse(verify_artifact_sha256(bundle_file, '   '))
            self.assertFalse(verify_artifact_sha256(bundle_file, 'caf\xe9'))

            # Issue hardware-bound license matching model_bundle.json SHA-256
            hw_fp = get_hardware_fingerprint('TPM2-EDGE-UNIT-TEST-01')
            self.pkg.artifact_format = ModelPackage.ArtifactFormat.JSON_BUNDLE
            self.pkg.artifact_sha256 = bundle_sha
            self.pkg.save(update_fields=['artifact_format', 'artifact_sha256'])
            cert = ModelLicenseCertificate(
                deployment=self.dep,
                package=self.pkg,
                license_type=ModelLicenseCertificate.LicenseType.BUY_PERPETUAL,
                hardware_binding=hw_fp,
            )
            cert.sign_and_save()
            lic_dir = tmp / 'licenses'
            lic_dir.mkdir()
            (lic_dir / f'{cert.license_key}.json').write_text(
                json.dumps(cert.export_portable_bundle(), indent=2),
                encoding='utf-8',
            )

            guard = EdgeLicenseGuard(
                public_key=get_license_public_key_hex(),
                hardware_fingerprint=hw_fp,
                artifact_dir=tmp / 'artifacts',
            )
            loaded = guard.load_license_dir(lic_dir)
            self.assertEqual(len(loaded), 1)
            self.assertTrue(loaded[0].valid)

            # The appliance runs model_bundle.json, so only that file's checksum may pass.
            art_ok, _ = guard.verify_package_artifact('PKG-CARDIO-ECG-01', manifest['artifacts']['bundle_sha256'])
            self.assertTrue(art_ok)
            art_ok, _ = guard.verify_package_artifact('PKG-CARDIO-ECG-01', onnx_sha)
            self.assertFalse(art_ok)

            telemetry = OfflineTelemetryQueue(tmp / 'edge_telemetry.sqlite3')
            cfg = EdgeServerConfig(
                device_id='EDGE-TEST-01',
                hardware_fingerprint=hw_fp,
                license_guard=guard,
                runtime=LocalModelRuntime(artifact_dir=tmp / 'artifacts'),
                telemetry=telemetry,
                local_token='lan-secret-token',
            )
            server = create_edge_server('127.0.0.1', 0, cfg)
            port = server.server_address[1]
            t = threading.Thread(target=server.serve_forever, daemon=True)
            t.start()
            try:
                # 1. /health (unauthenticated probe)
                with urllib_request.urlopen(f'http://127.0.0.1:{port}/health', timeout=5) as resp:
                    health = json.loads(resp.read().decode('utf-8'))
                self.assertEqual(health['status'], 'ok')
                self.assertEqual(health['licensed_packages'], 1)

                # 2. Missing local token -> 401
                with self.assertRaises(urllib_error.HTTPError) as ctx:
                    urllib_request.urlopen(f'http://127.0.0.1:{port}/v1/models', timeout=5)
                self.assertEqual(ctx.exception.code, 401)

                # 3. Authorized offline ECG inference using trained ML artifact
                req = urllib_request.Request(
                    f'http://127.0.0.1:{port}/v1/inference',
                    data=json.dumps({
                        'package_code': 'PKG-CARDIO-ECG-01',
                        'external_study_ref': 'WARD-ECG-551',
                        'payload': {
                            'heart_rate_bpm': 134,
                            'rr_intervals_ms': [420, 580, 400, 650, 460],
                            'qtc_ms': 492,
                            'st_deviation_mm': 1.8,
                        },
                    }).encode('utf-8'),
                    headers={'Content-Type': 'application/json', 'X-Edge-Token': 'lan-secret-token'},
                    method='POST',
                )
                with urllib_request.urlopen(req, timeout=5) as resp:
                    result = json.loads(resp.read().decode('utf-8'))
                self.assertEqual(result['execution_mode'], 'offline_hospital_edge')
                self.assertEqual(result['inference_engine'], 'trained_ml_artifact')
                self.assertFalse(result['demonstration'])
                self.assertEqual(result['fhir_diagnostic_report']['resourceType'], 'DiagnosticReport')
                self.assertEqual(telemetry.pending_count(), 1)

                # 4. Retrieve FHIR report by edge job ID
                fhir_req = urllib_request.Request(
                    f'http://127.0.0.1:{port}{result["fhir_url"]}',
                    headers={'X-Edge-Token': 'lan-secret-token'},
                )
                with urllib_request.urlopen(fhir_req, timeout=5) as resp:
                    fhir_doc = json.loads(resp.read().decode('utf-8'))
                self.assertEqual(fhir_doc['resourceType'], 'DiagnosticReport')

                # 5. Unlicensed package -> 403 fail-closed
                req_unlic = urllib_request.Request(
                    f'http://127.0.0.1:{port}/v1/inference',
                    data=json.dumps({'package_code': 'PKG-VISION-CXR-01', 'payload': {}}).encode('utf-8'),
                    headers={'Content-Type': 'application/json', 'X-Edge-Token': 'lan-secret-token'},
                    method='POST',
                )
                with self.assertRaises(urllib_error.HTTPError) as ctx2:
                    urllib_request.urlopen(req_unlic, timeout=5)
                self.assertEqual(ctx2.exception.code, 403)
            finally:
                server.shutdown()
                server.server_close()


class ReproducibleMlPipelineAndGovernanceTests(TestCase):
    """Tests Track 2: Patient-level splitting, ONNX export, metrics, and Django registry sync."""

    def test_patient_level_split_zero_leakage(self):
        _features, samples = generate_cardio_ecg_cohort(num_patients=150, encounters_per_patient=3, seed=77)
        train_s, val_s, test_s = patient_level_stratified_split(samples, seed=77)
        train_ids = {s.patient_id for s in train_s}
        val_ids = {s.patient_id for s in val_s}
        test_ids = {s.patient_id for s in test_s}
        self.assertEqual(len(train_ids & val_ids), 0)
        self.assertEqual(len(train_ids & test_ids), 0)
        self.assertEqual(len(val_ids & test_ids), 0)
        self.assertEqual(len(train_s) + len(val_s) + len(test_s), len(samples))

    def test_register_ml_pipeline_command_populates_governance_and_packages(self):
        User.objects.create_superuser(email='ml-admin@multitionhealth.com', password='StrongPassword123!')
        pkg = ModelPackage.objects.create(
            division=health_division(),
            code='PKG-METABOLIC-CGM-01',
            slug='pkg-metabolic-ml-reg',
            name='MetabolicAI CGM',
            modality=ModelPackage.Modality.GLYCEMIC_METABOLIC,
        )
        # Written to a temporary folder, so running the tests does not change the tracked model files.
        manifests = []

        def _run_in_tmp(tmp_dir, key, **kwargs):
            m = run_single_pipeline(key, artifacts_root=tmp_dir, **kwargs)
            manifests.append(m)
            return m

        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch(
                'research.management.commands.register_ml_pipeline.run_single_pipeline',
                side_effect=lambda key, **kwargs: _run_in_tmp(tmp, key, **kwargs),
            ):
                call_command('register_ml_pipeline', '--model', 'metabolicai_glycemic_baseline', '--patients', '420')

            art = manifests[0]['artifacts']
            mv = ModelVersion.objects.get(model_id='metabolicai-glycemic-baseline')
            # The command signs for nobody.
            self.assertEqual((mv.leakage_check_passed, mv.leakage_checked_by), (False, None))
            self.assertEqual(len(mv.artifact_checksum), 64)
            self.assertEqual(mv.artifact_checksum, art['bundle_sha256'])
            self.assertEqual(mv.artifact_reference, art['bundle_file'])
            self.assertEqual(mv.model_card_completeness, 100)
            exp_run = ExperimentRun.objects.get(pk=mv.training_run_id)
            self.assertEqual(exp_run.artifact_reference, art['onnx_file'])
            self.assertEqual(exp_run.configuration['onnx_sha256'], art['onnx_sha256'])

            ev = EvaluationReport.objects.get(model_version=mv)
            self.assertEqual((ev.reviewer, ev.signed_off_at), (None, None))
            self.assertGreater(float(ev.roc_auc), 0.70)
            self.assertLess(float(ev.ece_calibration), 0.20)
            self.assertTrue(ev.subgroup_audit_passed)

            pkg.refresh_from_db()
            self.assertEqual(pkg.model_version_id, mv.pk)
            self.assertEqual(pkg.artifact_format, ModelPackage.ArtifactFormat.JSON_BUNDLE)
            self.assertEqual(pkg.artifact_sha256, art['bundle_sha256'])
            self.assertEqual(pkg.artifact_uri, art['bundle_file'])
            self.assertNotEqual(pkg.artifact_sha256, art['onnx_sha256'])
            self.assertEqual(pkg.artifact_sha256, mv.artifact_checksum)
            self.assertNotIn('checksum', ' '.join(pkg.sale_blockers()).lower())

            # Signed license carries the bundle format and checksum that the edge appliance and SDK verify.
            dep = ClientDeployment.objects.create(
                client_code='CLI-ML-REG-LIC',
                organization_name='ML Reg Hospital',
                delivery_mode=ClientDeployment.DeliveryMode.ON_PREM_APPLIANCE,
            )
            cert = ModelLicenseCertificate(
                deployment=dep,
                package=pkg,
                license_type=ModelLicenseCertificate.LicenseType.BUY_PERPETUAL,
            )
            cert.sign_and_save()
            claims = cert.export_portable_bundle()['certificate']
            self.assertEqual(claims['artifact_format'], 'json_bundle')
            self.assertEqual(claims['artifact_sha256'], art['bundle_sha256'])
            self.assertTrue(verify_artifact_sha256(pkg.artifact_uri, claims['artifact_sha256']))
            guard = EdgeLicenseGuard(
                public_key=get_license_public_key_hex(),
                hardware_fingerprint='TEST-HOST',
                artifact_dir=tmp,
            )
            self.assertTrue(guard.verify_package_artifact(pkg.code, claims['artifact_sha256'])[0])


class ProductionCiGuardsAndRegulatoryPackTests(TestCase):
    """Tests Track 3 & Track 5: CI compliance guards, production env generator, and regulatory docs."""

    def test_ci_compliance_guards_pass(self):
        ok, errors = run_all_guards()
        self.assertTrue(ok, msg=f'CI compliance guard errors: {errors}')

    def test_generate_prod_env_hardened_defaults(self):
        env_text = render_prod_env(domain='multitionhealth.com', email='ops@multitionhealth.com')
        self.assertIn('DJANGO_DEBUG=false', env_text)
        self.assertIn('MULTITION_ENABLE_API_DOCS=false', env_text)
        self.assertIn('SECURITY_DLP_MODE=block', env_text)
        self.assertIn('SECURITY_ENFORCE_PRIVILEGED_MFA=true', env_text)
        self.assertIn('CLINICAL_ANALYSIS_ENABLED=false', env_text)
        self.assertRegex(env_text, r'(?m)^MULTITION_LICENSE_PRIVATE_KEY=[0-9a-f]{64}$')
        self.assertRegex(env_text, r'(?m)^TRUSTED_PROXY_COUNT=1$')
        self.assertIn('Warning:', env_text)
        self.assertIn('DJANGO_CSRF_TRUSTED_ORIGINS=https://multitionhealth.com', env_text)

    def test_kenya_regulatory_and_pilot_pack_present_and_clean(self):
        reg_dir = Path(settings.BASE_DIR) / 'docs' / 'regulatory'
        expected = [
            'KENYA_DPA_2019_DPIA.md',
            'PPB_SAMD_READINESS_ANNEX.md',
            'HOSPITAL_PILOT_MOU_AND_DUA.md',
            'CLINICAL_SAFETY_AND_BIAS_PROTOCOL.md',
        ]
        for fname in expected:
            fpath = reg_dir / fname
            self.assertTrue(fpath.is_file(), msg=f'Missing regulatory doc: {fname}')
            text = fpath.read_text(encoding='utf-8')
            self.assertGreater(len(text), 1500)
            self.assertNotIn('\u2014', text)
