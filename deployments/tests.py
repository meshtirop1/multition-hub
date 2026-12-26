"""
Comprehensive test suite for Multition Clinical AI Model Distribution, Licensing,
Multi-Modality Inference (ECG, Blood Sugar/CGM, X-Ray/Scans, Multi-Factor Labs),
HL7 FHIR R4 Export, Cryptographic Offline/Online Licensing, and Medical Hardware OEMs.
"""

from __future__ import annotations

from datetime import timedelta

from django.core.cache import cache
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import AuditEvent, Role, User, UserRoleAssignment
from deployments.licensing import verify_license_payload
from deployments.models import (
    ClientDeployment,
    DeploymentApiKey,
    ModelLicenseCertificate,
    ModelPackage,
    RegisteredEdgeDevice,
)
from deployments.seed_deployments import seed_deployments_demo
from deployments.tests_not_for_sale import make_sellable
from multition.testing import health_division
from research.models import PartnerOrganization, PartnerStudyAccess, ResearchStudy


@override_settings(CLINICAL_ANALYSIS_ENABLED=True)
class ClinicalModelDistributionTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command('seed_multition')
        cls.admin_user = User.objects.create_superuser(
            email='deployadmin@multitionhealth.com',
            password='StrongPassword2026!',
            full_name='Deploy Admin',
        )
        cls.partner_user = User.objects.create_user(
            email='hospital.it@nairobiheart-demo.org',
            password='StrongPassword2026!',
            full_name='Hospital IT Lead',
        )
        UserRoleAssignment.objects.create(
            user=cls.partner_user,
            role=Role.objects.get(slug='clinical-validation-partner'),
        )
        cls.partner_org = PartnerOrganization.objects.create(
            name='Nairobi Heart & Referral Hospital',
            institution_type=PartnerOrganization.InstitutionType.HOSPITAL,
            country='Kenya',
        )
        cls.study = ResearchStudy.objects.create(
            division=health_division(),
            study_id='STD-DEPLOY-001',
            title='Cardiometabolic Clinical Validation Study',
            objective='Validate ECG and glycemic triage pipelines.',
            principal_investigator=cls.admin_user,
        )
        PartnerStudyAccess.objects.create(
            partner_user=cls.partner_user,
            organization=cls.partner_org,
            study=cls.study,
        )
        seed_deployments_demo()

    def setUp(self):
        self.api = APIClient()
        self.hospital = ClientDeployment.objects.get(client_code='CLI-HOSP-001')
        self.hospital.partner_organization = self.partner_org
        self.hospital.save(update_fields=['partner_organization'])
        self.app_client = ClientDeployment.objects.get(client_code='CLI-APP-002')
        self.oem_client = ClientDeployment.objects.get(client_code='CLI-OEM-003')

        self.hosp_key_obj, self.hosp_raw_key = DeploymentApiKey.issue_key(
            deployment=self.hospital,
            name='Test Hospital EMR Key',
            environment='test',  # the demo packages are not for sale, so live keys are refused
        )
        self.app_key_obj, self.app_raw_key = DeploymentApiKey.issue_key(
            deployment=self.app_client,
            name='Test Diabetes App Key',
            environment='test',
        )
        self.oem_key_obj, self.oem_raw_key = DeploymentApiKey.issue_key(
            deployment=self.oem_client,
            name='Test OEM Fleet Key',
        )

    def test_multimodality_inference_fhir_and_clinician_feedback(self):
        # 1. Hospital submits ECG payload (CardioAI)
        ecg_resp = self.api.post(
            '/api/v1/deployments/inference/',
            {
                'package_code': 'PKG-CARDIO-ECG-01',
                'external_study_ref': 'ENC-ECG-1001',
                'include_fhir': True,
                'payload': {
                    'heart_rate_bpm': 126,
                    'rr_intervals_ms': [450, 630, 420, 710, 490],
                    'qtc_ms': 492,
                    'st_deviation_mm': 1.4,
                    'irregular_rhythm': True,
                },
            },
            format='json',
            HTTP_X_MULTITION_KEY=self.hosp_raw_key,
        )
        self.assertEqual(ecg_resp.status_code, 201)
        ecg_data = ecg_resp.json()
        self.assertIn(ecg_data['risk_tier'], {'high', 'critical'})
        self.assertGreaterEqual(len(ecg_data['clinical_report']['risk_factors']), 3)
        self.assertEqual(ecg_data['fhir_diagnostic_report']['resourceType'], 'DiagnosticReport')

        # Export pure HL7 FHIR R4 bundle
        job_id = ecg_data['job_id']
        fhir_resp = self.api.get(
            f'/api/v1/deployments/inference/{job_id}/fhir/',
            HTTP_X_MULTITION_KEY=self.hosp_raw_key,
        )
        self.assertEqual(fhir_resp.status_code, 200)
        self.assertEqual(fhir_resp.json()['resourceType'], 'DiagnosticReport')

        # Cross-tenant isolation: App client cannot read Hospital's job
        leak_resp = self.api.get(
            f'/api/v1/deployments/inference/{job_id}/',
            HTTP_X_MULTITION_KEY=self.app_raw_key,
        )
        self.assertEqual(leak_resp.status_code, 404)

        # Clinician-in-the-loop feedback
        fb_resp = self.api.post(
            f'/api/v1/deployments/inference/{job_id}/feedback/',
            {'disposition': 'agreed', 'clinician_label': 'Dr. Amina Ochieng', 'notes': 'Confirmed on 12-lead ECG.'},
            format='json',
            HTTP_X_MULTITION_KEY=self.hosp_raw_key,
        )
        self.assertEqual(fb_resp.status_code, 200)
        self.assertEqual(fb_resp.json()['clinician_disposition'], 'agreed')

        # 2. Diabetes App submits 24h Blood Sugar / CGM payload (MetabolicAI)
        cgm_resp = self.api.post(
            '/api/v1/deployments/inference/',
            {
                'package_code': 'PKG-METABOLIC-CGM-01',
                'external_study_ref': 'APP-CGM-5501',
                'payload': {
                    'unit': 'mmol/L',
                    'fasting_glucose_mmol': 7.5,
                    'hba1c_pct': 8.2,
                    'glucose_readings_24h': [3.1, 3.6, 7.2, 13.4, 10.2, 6.8, 12.6, 8.1],
                    'resting_hr_bpm': 94,
                    'systolic_bp_mmhg': 144,
                },
            },
            format='json',
            HTTP_X_MULTITION_KEY=self.app_raw_key,
        )
        self.assertEqual(cgm_resp.status_code, 201)
        cgm_data = cgm_resp.json()
        self.assertEqual(cgm_data['clinical_report']['metrics']['readings_analyzed'], 8)
        self.assertGreater(cgm_data['clinical_report']['metrics']['time_below_range_pct'], 0)

        # 3. Hospital submits Chest X-Ray scan triage features (VisionAI)
        cxr_resp = self.api.post(
            '/api/v1/deployments/inference/',
            {
                'package_code': 'PKG-VISION-CXR-01',
                'external_study_ref': 'PACS-CXR-882',
                'payload': {
                    'scan_type': 'Chest X-Ray (PA)',
                    'cardiothoracic_ratio': 0.58,
                    'pulmonary_opacity_score': 0.72,
                    'pneumothorax_score': 0.55,
                    'image_quality_snr_db': 25.0,
                },
            },
            format='json',
            HTTP_X_MULTITION_KEY=self.hosp_raw_key,
        )
        self.assertEqual(cxr_resp.status_code, 201)
        self.assertIn(cxr_resp.json()['risk_tier'], {'high', 'critical'})

        # 4. Multi-factor Lab Panel
        lab_resp = self.api.post(
            '/api/v1/deployments/inference/',
            {
                'package_code': 'PKG-LAB-RISK-01',
                'external_study_ref': 'LAB-9001',
                'payload': {'egfr_ml_min': 44, 'crp_mg_l': 32, 'spo2_pct': 91, 'ldl_mmol_l': 4.5, 'hba1c_pct': 7.0},
            },
            format='json',
            HTTP_X_MULTITION_KEY=self.hosp_raw_key,
        )
        self.assertEqual(lab_resp.status_code, 201)
        self.assertIn(lab_resp.json()['risk_tier'], {'high', 'critical'})

    @override_settings(CELERY_TASK_ALWAYS_EAGER=True)
    def test_async_inference_and_entitlement_guardrails(self):
        # Missing API key -> 401
        self.assertEqual(self.api.get('/api/v1/deployments/models/').status_code, 401)

        # Unlicensed model package (App client is NOT licensed for VisionAI Chest X-Ray) -> 403
        unlicensed = self.api.post(
            '/api/v1/deployments/inference/',
            {'package_code': 'PKG-VISION-CXR-01', 'payload': {'cardiothoracic_ratio': 0.5}},
            format='json',
            HTTP_X_MULTITION_KEY=self.app_raw_key,
        )
        self.assertEqual(unlicensed.status_code, 403)

        # Async execution completes via Celery eager task
        async_resp = self.api.post(
            '/api/v1/deployments/inference/',
            {
                'package_code': 'PKG-METABOLIC-CGM-01',
                'external_study_ref': 'ASYNC-01',
                'async': True,
                'payload': {'fasting_glucose_mmol': 5.2, 'hba1c_pct': 5.4},
            },
            format='json',
            HTTP_X_MULTITION_KEY=self.app_raw_key,
        )
        self.assertIn(async_resp.status_code, {201, 202})
        self.assertEqual(async_resp.json()['status'], 'completed')

        # Monthly quota enforcement -> 402. Test keys use no quota, so this needs a live key.
        make_sellable(self, ModelPackage.objects.get(code='PKG-METABOLIC-CGM-01'), self.admin_user)
        _key, live_key = DeploymentApiKey.issue_key(deployment=self.app_client, name='Live')
        self.app_client.monthly_call_quota = self.app_client.current_month_usage()
        self.app_client.save(update_fields=['monthly_call_quota'])
        quota_resp = self.api.post(
            '/api/v1/deployments/inference/',
            {'package_code': 'PKG-METABOLIC-CGM-01', 'payload': {'fasting_glucose_mmol': 5.5}},
            format='json',
            HTTP_X_MULTITION_KEY=live_key,
        )
        self.assertEqual(quota_resp.status_code, 402)

        # Revoked key -> 401
        self.app_key_obj.is_active = False
        self.app_key_obj.save(update_fields=['is_active'])
        self.assertEqual(
            self.api.get('/api/v1/deployments/models/', HTTP_X_MULTITION_KEY=self.app_raw_key).status_code,
            401,
        )

    def test_ip_allowlist_ignores_an_address_the_caller_made_up(self):
        ClientDeployment.objects.filter(pk=self.hospital.pk).update(allowed_ip_cidrs='203.0.113.0/24')
        for forwarded, expected in (
            ('203.0.113.7', 200),
            ('203.0.113.7, 198.51.100.4', 403),
        ):
            with self.subTest(forwarded=forwarded):
                response = self.api.get(
                    '/api/v1/deployments/models/',
                    HTTP_X_MULTITION_KEY=self.hosp_raw_key,
                    HTTP_X_FORWARDED_FOR=forwarded,
                )
                self.assertEqual(response.status_code, expected)

    def test_cryptographic_licensing_and_oem_hardware_heartbeat(self):
        oem_cert = ModelLicenseCertificate.objects.get(license_key='MHT-LIC-2026-OEMECG01')
        bundle = oem_cert.export_portable_bundle()
        self.assertTrue(verify_license_payload(bundle['certificate'], bundle['signature_hex']))

        # Tampering with offline certificate payload breaks cryptographic verification
        tampered = dict(bundle['certificate'])
        tampered['max_devices'] = 999999
        self.assertFalse(verify_license_payload(tampered, bundle['signature_hex']))

        # Online verification passes with matching hardware fingerprint
        ok_resp = self.api.post(
            '/api/v1/deployments/licenses/verify/',
            {
                'license_key': oem_cert.license_key,
                'hardware_fingerprint': 'TPM2-EASTMED-ECG-BOARD-8841A',
                'signature_hex': bundle['signature_hex'],
            },
            format='json',
        )
        self.assertEqual(ok_resp.status_code, 200)
        self.assertTrue(ok_resp.json()['valid'])

        self.assertEqual(ok_resp.json()['package_code'], 'PKG-CARDIO-ECG-01')

        # Wrong hardware fingerprint rejected (403)
        bad_hw = self.api.post(
            '/api/v1/deployments/licenses/verify/',
            {
                'license_key': oem_cert.license_key,
                'hardware_fingerprint': 'CLONED-UNAUTHORIZED-BOARD',
            },
            format='json',
        )
        self.assertEqual(bad_hw.status_code, 403)
        self.assertFalse(bad_hw.json()['valid'])

        # Expired rental license rejected (403)
        expired_cert = ModelLicenseCertificate(
            deployment=self.hospital,
            package=ModelPackage.objects.get(code='PKG-CARDIO-ECG-01'),
            license_type=ModelLicenseCertificate.LicenseType.RENT_SUBSCRIPTION,
            expires_at=timezone.now() - timedelta(days=1),
        )
        expired_cert.sign_and_save()
        exp_resp = self.api.post(
            '/api/v1/deployments/licenses/verify/',
            {'license_key': expired_cert.license_key},
            format='json',
        )
        self.assertEqual(exp_resp.status_code, 403)

        # OEM Hardware Heartbeat syncs offline inference count
        dev = RegisteredEdgeDevice.objects.get(device_id='DEV-ECG-WARD4-01')
        before_count = dev.local_inference_count
        hb_resp = self.api.post(
            '/api/v1/deployments/devices/heartbeat/',
            {
                'device_id': dev.device_id,
                'hardware_fingerprint': dev.hardware_fingerprint,
                'offline_inferences_since_last_sync': 35,
            },
            format='json',
            HTTP_X_MULTITION_KEY=self.oem_raw_key,
        )
        self.assertEqual(hb_resp.status_code, 200)
        self.assertEqual(hb_resp.json()['cumulative_local_inferences'], before_count + 35)

    def heartbeat(self, device_id, fingerprint, count_text):
        """Send the run count exactly as written, and get a 500 as an answer instead of an exception."""
        body = (
            f'{{"device_id": "{device_id}", "hardware_fingerprint": "{fingerprint}", "firmware_version": "9.9.9",'
            f' "offline_inferences_since_last_sync": {count_text}}}'
        )
        return APIClient(raise_request_exception=False).post(
            '/api/v1/deployments/devices/heartbeat/', body, content_type='application/json',
            HTTP_X_MULTITION_KEY=self.oem_raw_key,
        )

    def test_heartbeat_refuses_a_run_count_that_cannot_be_right_and_changes_nothing(self):
        self.addCleanup(cache.clear)  # these requests would use up the shared request limit of other tests
        dev = RegisteredEdgeDevice.objects.get(device_id='DEV-ECG-WARD4-01')
        before = RegisteredEdgeDevice.objects.filter(pk=dev.pk).values().get()
        bad_counts = (
            '1e999', '-1e999', '1' + '0' * 400, '10000001', '-1', '-0.5', '2.5', '"many"', '""', '"nan"', '"inf"',
            '"1_0"', 'true', 'false', '[]', '[5]', '{}', 'NaN', 'Infinity',
        )  # fmt: skip
        for count in bad_counts:
            with self.subTest(count=count[:12]):
                self.assertEqual(self.heartbeat(dev.device_id, dev.hardware_fingerprint, count).status_code, 400)
                self.assertEqual(RegisteredEdgeDevice.objects.filter(pk=dev.pk).values().get(), before)
                self.assertEqual(self.heartbeat('DEV-NEVER-SEEN', 'NEW-HOST', count).status_code, 400)
                self.assertFalse(RegisteredEdgeDevice.objects.filter(device_id='DEV-NEVER-SEEN').exists())
        answer = self.heartbeat(dev.device_id, dev.hardware_fingerprint, '-1').json()
        self.assertEqual(answer['fields'], ['offline_inferences_since_last_sync'])
        self.assertIn('whole number from 0 to 10000000', answer['detail'])

    def test_heartbeat_total_cannot_outgrow_its_column(self):
        dev = RegisteredEdgeDevice.objects.get(device_id='DEV-ECG-WARD4-01')
        RegisteredEdgeDevice.objects.filter(pk=dev.pk).update(local_inference_count=2147483640)
        before = RegisteredEdgeDevice.objects.filter(pk=dev.pk).values().get()
        self.assertEqual(self.heartbeat(dev.device_id, dev.hardware_fingerprint, '8').status_code, 400)
        self.assertEqual(RegisteredEdgeDevice.objects.filter(pk=dev.pk).values().get(), before)
        self.assertEqual(self.heartbeat(dev.device_id, dev.hardware_fingerprint, '7').status_code, 200)

    def test_heartbeat_accepts_a_readable_run_count(self):
        dev = RegisteredEdgeDevice.objects.get(device_id='DEV-ECG-WARD4-01')
        total = dev.local_inference_count
        for count, added in (('0', 0), ('null', 0), ('5', 5), ('5.0', 5), ('"7"', 7), ('10000000', 10000000)):
            response = self.heartbeat(dev.device_id, dev.hardware_fingerprint, count)
            total += added
            self.assertEqual((response.status_code, response.json()['cumulative_local_inferences']), (200, total), count)

    def test_a_heartbeat_does_not_bring_a_refused_device_back(self):
        dev = RegisteredEdgeDevice.objects.get(device_id='DEV-ECG-WARD4-01')
        for status in ('quarantined', 'decommissioned'):
            RegisteredEdgeDevice.objects.filter(pk=dev.pk).update(status=status)
            before = RegisteredEdgeDevice.objects.filter(pk=dev.pk).values().get()
            answer = self.heartbeat(dev.device_id, dev.hardware_fingerprint, '5')
            self.assertEqual((answer.status_code, answer.json()['status']), (403, status))
            self.assertEqual(RegisteredEdgeDevice.objects.filter(pk=dev.pk).values().get(), before)

    def test_heartbeat_does_not_reveal_another_clients_device(self):
        owned = RegisteredEdgeDevice.objects.get(device_id='DEV-ECG-WARD4-01')
        response = self.api.post(
            '/api/v1/deployments/devices/heartbeat/',
            {'device_id': owned.device_id, 'hardware_fingerprint': 'OTHER-HOST', 'offline_inferences_since_last_sync': 5},
            format='json',
            HTTP_X_MULTITION_KEY=self.hosp_raw_key,
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.json(),
            {'detail': 'This device could not be registered. Check the values sent, or contact Multition support.'},
        )
        before = owned.local_inference_count
        owned.refresh_from_db()
        self.assertEqual((owned.deployment, owned.local_inference_count), (self.oem_client, before))
        self.assertTrue(AuditEvent.objects.filter(action='edge_device_registration_refused').exists())

    def test_workspace_and_private_partner_integration_views(self):
        # Staff workspace hub & live sandbox
        self.client.force_login(self.admin_user)
        hub_resp = self.client.get('/workspace/deployments/')
        self.assertEqual(hub_resp.status_code, 200)
        self.assertContains(hub_resp, 'PKG-CARDIO-ECG-01')

        sandbox_resp = self.client.get('/workspace/deployments/sandbox/?modality=glycemic_metabolic')
        self.assertEqual(sandbox_resp.status_code, 200)
        self.assertContains(sandbox_resp, 'HL7 FHIR R4')

        # Partner portal private integrations hub (scoped strictly to partner's hospital)
        self.client.force_login(self.partner_user)
        partner_resp = self.client.get('/partner-portal/integrations/')
        self.assertEqual(partner_resp.status_code, 200)
        self.assertContains(partner_resp, 'Nairobi Heart &amp; Referral Hospital')
        self.assertNotContains(partner_resp, 'EastMed Portable Diagnostics')
