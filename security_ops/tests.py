import tempfile
from pathlib import Path

from cryptography.exceptions import InvalidTag
from django.core.cache import cache
from django.core.exceptions import ImproperlyConfigured, ValidationError
from django.test import TestCase, override_settings
from django.urls import reverse

from accounts.audit import log_audit_event
from accounts.models import AuditEvent, Role, User, UserRoleAssignment
from security_ops.crypto import decrypt_bytes, decrypt_text, encrypt_bytes, encrypt_text
from security_ops.dlp import sanitize_metadata, scan_text_for_phi
from security_ops.models import (
    AuditIntegrityRecord,
    BackupSnapshot,
    IPBlockRule,
    RecoveryDrillLog,
    SecurityIncident,
    VulnerabilityFinding,
    VulnerabilityScan,
)
from security_ops.recovery import (
    create_encrypted_backup,
    restore_backup_snapshot,
    run_recovery_drill,
    verify_backup_snapshot,
)
from security_ops.scanner import run_vulnerability_scan
from security_ops.signals import verify_audit_chain
from security_ops.tasks import (
    enforce_retention_and_access_hygiene_task,
    run_scheduled_backup_task,
    run_vulnerability_scan_task,
    verify_audit_chain_task,
)


@override_settings(
    MULTITION_DATA_ENCRYPTION_KEY='test-hospital-aes256-data-key-32-bytes-minimum!',
    MULTITION_BACKUP_ENCRYPTION_KEY='test-hospital-aes256-backup-key-32-bytes-min!',
)
class HospitalMultiLayerSecurityAndRecoveryTests(TestCase):
    def setUp(self):
        cache.clear()
        self.sec_role = Role.objects.create(
            slug='security-officer',
            name='Security Officer',
            can_view_audit_logs=True,
        )
        self.basic_role = Role.objects.create(
            slug='staff-member',
            name='Staff Member',
            can_view_audit_logs=False,
        )
        self.sec_user = User.objects.create_user(
            email='secops@multitionhealth.com',
            password='StrongHospitalPassword#2026!',
            full_name='Security Officer',
        )
        UserRoleAssignment.objects.create(user=self.sec_user, role=self.sec_role)

        self.basic_user = User.objects.create_user(
            email='staff@multitionhealth.com',
            password='StrongHospitalPassword#2026!',
            full_name='General Staff',
        )
        UserRoleAssignment.objects.create(user=self.basic_user, role=self.basic_role)

    def test_aes256_gcm_encryption_and_tamper_rejection(self):
        payload = b'sensitive-clinical-metadata-payload'
        aad = b'record-42'
        blob = encrypt_bytes(payload, purpose='data', aad=aad)
        self.assertEqual(decrypt_bytes(blob, purpose='data', aad=aad), payload)

        # Tampering with any byte or AAD must fail GCM tag verification
        tampered = bytearray(blob)
        tampered[-1] ^= 0xFF
        with self.assertRaises(InvalidTag):
            decrypt_bytes(bytes(tampered), purpose='data', aad=aad)
        with self.assertRaises(InvalidTag):
            decrypt_bytes(blob, purpose='data', aad=b'wrong-aad')

        token = encrypt_text('TOTP-SECRET-BASE32', purpose='data')
        self.assertTrue(token.startswith('enc:v1:'))
        self.assertEqual(decrypt_text(token, purpose='data'), 'TOTP-SECRET-BASE32')

    def test_strict_decryption_refuses_text_that_was_never_encrypted(self):
        self.assertEqual(decrypt_text('legacy plaintext'), 'legacy plaintext')
        for text in ('legacy plaintext', '{"a": 1}', '', None):
            with self.subTest(text=text), self.assertRaises(ValueError):
                decrypt_text(text, require_encrypted=True)
        self.assertEqual(decrypt_text(encrypt_text('kept', aad='x'), aad='x', require_encrypted=True), 'kept')

        # Fail-closed guard: production (DEBUG=False) without encryption keys must raise ImproperlyConfigured
        with override_settings(DEBUG=False, MULTITION_DATA_ENCRYPTION_KEY='', MULTITION_BACKUP_ENCRYPTION_KEY=''):
            with self.assertRaises(ImproperlyConfigured):
                encrypt_bytes(b'test', purpose='data')

    def test_hospital_dlp_engine_audit_redaction_and_http_blocking(self):
        matches = scan_text_for_phi('Patient MRN: MRN-882910 with SSN 123-45-6789 and key sk_live_AbCdEfGhIjKlMnOpQrSt')
        rule_ids = {m.rule_id for m in matches}
        self.assertIn('DLP-PHI-MRN', rule_ids)
        self.assertIn('DLP-PHI-SSN', rule_ids)
        self.assertIn('DLP-SECRET-API-KEY', rule_ids)

        # Audit metadata sanitizer scrubs sensitive keys and inline PHI automatically
        event = log_audit_event(
            action='test.dlp.check',
            resource_type='patient_test',
            actor=self.sec_user,
            metadata={'password': 'secret', 'note': 'Do not store MRN-998877 here'},
        )
        self.assertEqual(event.metadata['password'], '[REDACTED:SENSITIVE_KEY]')
        self.assertIn('[REDACTED:DLP-PHI-MRN]', event.metadata['note'])

        # HTTP DLP middleware blocks raw PHI posted to public inquiry API
        resp = self.client.post(
            '/api/v1/public/inquiries/',
            data={
                'full_name': 'Clinician',
                'email': 'doc@hospital.org',
                'subject': 'Question',
                'message': 'Please check patient MRN-44556677',
                'consent_given': True,
            },
            content_type='application/json',
        )
        self.assertEqual(resp.status_code, 403)
        self.assertTrue(
            SecurityIncident.objects.filter(category=SecurityIncident.Category.DLP_PHI_LEAK, blocked=True).exists()
        )

    def test_waf_blocks_sqli_xss_and_auto_blocks_repeat_attacker_ip(self):
        # SQL injection attempt blocked
        resp = self.client.get('/research/?q=1%27%20OR%201=1%20UNION%20SELECT%20password%20FROM%20users', REMOTE_ADDR='198.51.100.22')
        self.assertEqual(resp.status_code, 403)
        self.assertTrue(
            SecurityIncident.objects.filter(
                category=SecurityIncident.Category.WAF_INTRUSION,
                source_ip='198.51.100.22',
            ).exists()
        )

        # XSS attempt blocked
        resp_xss = self.client.get('/research/?q=<script>alert(1)</script>', REMOTE_ADDR='198.51.100.22')
        self.assertEqual(resp_xss.status_code, 403)

        # Repeat strikes trigger automatic IP block rule
        for _ in range(3):
            self.client.get('/research/?q=../../etc/passwd', REMOTE_ADDR='198.51.100.22')

        self.assertTrue(IPBlockRule.objects.filter(ip_address='198.51.100.22', is_active=True).exists())
        # Even benign requests from that IP are now blocked at the WAF layer
        benign_from_attacker = self.client.get('/', REMOTE_ADDR='198.51.100.22')
        self.assertEqual(benign_from_attacker.status_code, 403)

    def test_a_zero_character_is_refused_before_it_reaches_the_database(self):
        for answer in (
            self.client.get('/research/?q=a%00b'),
            self.client.get('/api/v1/health/?q=%00'),
            self.client.post('/', 'note=a%00b', content_type='application/x-www-form-urlencoded'),
        ):
            self.assertEqual(answer.status_code, 400)
        self.assertFalse(SecurityIncident.objects.exists())

    def test_login_brute_force_lockout_and_security_headers(self):
        login_url = reverse('accounts:login')
        for _ in range(5):
            resp = self.client.post(
                login_url,
                {'email': self.basic_user.email, 'password': 'WrongPassword999!'},
                REMOTE_ADDR='203.0.113.10',
            )
            self.assertEqual(resp.status_code, 200)

        # 6th attempt must be rate-limited / locked out (HTTP 429)
        locked = self.client.post(
            login_url,
            {'email': self.basic_user.email, 'password': 'StrongHospitalPassword#2026!'},
            REMOTE_ADDR='203.0.113.10',
        )
        self.assertEqual(locked.status_code, 429)
        self.assertTrue(
            SecurityIncident.objects.filter(category=SecurityIncident.Category.BRUTE_FORCE).exists()
        )

        # Verify strict CSP + no-store headers on workspace routes
        self.client.force_login(self.sec_user)
        soc_resp = self.client.get(reverse('security_ops:center'))
        self.assertEqual(soc_resp.status_code, 200)
        self.assertIn("frame-ancestors 'none'", soc_resp['Content-Security-Policy'])
        self.assertIn('no-store', soc_resp['Cache-Control'])
        self.assertEqual(soc_resp['X-Content-Type-Options'], 'nosniff')

    def test_cryptographic_audit_chain_immutability_and_tamper_detection(self):
        e1 = log_audit_event(action='clinical.record.view', resource_type='study', resource_id='S1', actor=self.sec_user)
        log_audit_event(action='clinical.record.export', resource_type='study', resource_id='S2', actor=self.sec_user)

        report = verify_audit_chain(raise_incident_on_failure=False)
        self.assertTrue(report['valid'])
        self.assertGreaterEqual(report['checked_records'], 2)

        # AuditIntegrityRecord must refuse modification & deletion
        chain_rec = AuditIntegrityRecord.objects.get(audit_event=e1)
        with self.assertRaises(ValidationError):
            chain_rec.save()
        with self.assertRaises(ValidationError):
            chain_rec.delete()

        # Simulate raw SQL / queryset tampering of an AuditEvent bypassing signals
        AuditEvent.objects.filter(pk=e1.pk).update(action='tampered.action')
        tamper_report = verify_audit_chain(raise_incident_on_failure=True)
        self.assertFalse(tamper_report['valid'])
        self.assertEqual(tamper_report['broken_count'], 1)
        self.assertTrue(
            SecurityIncident.objects.filter(category=SecurityIncident.Category.AUDIT_TAMPER).exists()
        )

    def test_encrypted_backup_verify_drill_tamper_detection_and_restore(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            with override_settings(BACKUP_STORAGE_DIR=tmpdir):
                snap = create_encrypted_backup(
                    label='hospital-dr-test',
                    actor=self.sec_user,
                    apps=['accounts'],
                )
                self.assertEqual(snap.status, BackupSnapshot.Status.VERIFIED)
                self.assertTrue(Path(snap.file_path).exists())

                # Integrity verification passes
                v_log = verify_backup_snapshot(snap, actor=self.sec_user)
                self.assertEqual(v_log.outcome, RecoveryDrillLog.Outcome.PASSED)
                self.assertGreater(v_log.verified_objects, 0)

                # Dry-run recovery drill passes
                d_log = run_recovery_drill(snap, actor=self.sec_user)
                self.assertEqual(d_log.outcome, RecoveryDrillLog.Outcome.PASSED)

                # Controlled restore creates automatic pre-restore safety snapshot and succeeds
                r_log = restore_backup_snapshot(snap, actor=self.sec_user, create_safety_backup=True)
                self.assertEqual(r_log.outcome, RecoveryDrillLog.Outcome.PASSED)
                self.assertIsNotNone(r_log.pre_restore_snapshot)

                # Corrupting the encrypted file on disk is caught immediately
                p = Path(snap.file_path)
                corrupted = bytearray(p.read_bytes())
                corrupted[-5] ^= 0xAA
                p.write_bytes(bytes(corrupted))

                bad_log = verify_backup_snapshot(snap, actor=self.sec_user)
                self.assertEqual(bad_log.outcome, RecoveryDrillLog.Outcome.FAILED)
                snap.refresh_from_db()
                self.assertEqual(snap.status, BackupSnapshot.Status.CORRUPTED)
                self.assertTrue(
                    SecurityIncident.objects.filter(category=SecurityIncident.Category.BACKUP_CORRUPTION).exists()
                )

    def test_vulnerability_scanner_celery_tasks_and_soc_rbac(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            with override_settings(BACKUP_STORAGE_DIR=tmpdir, CELERY_TASK_ALWAYS_EAGER=True):
                # Celery scheduled backup + drill task
                backup_res = run_scheduled_backup_task.delay('celery-scheduled-test').get()
                self.assertEqual(backup_res['drill_outcome'], 'passed')

                # Celery scheduled vulnerability scan task
                scan_res = run_vulnerability_scan_task.delay().get()
                self.assertIn('posture_score', scan_res)
                self.assertEqual(VulnerabilityScan.objects.count(), 1)
                self.assertTrue(VulnerabilityFinding.objects.exists())

                # Celery audit-chain & hygiene tasks
                chain_res = verify_audit_chain_task.delay().get()
                self.assertTrue(chain_res['valid'])
                hygiene_res = enforce_retention_and_access_hygiene_task.delay().get()
                self.assertIn('revoked_expired_dars', hygiene_res)

                # RBAC: basic staff without can_view_audit_logs is denied SOC UI & API
                self.client.force_login(self.basic_user)
                self.assertEqual(self.client.get(reverse('security_ops:center')).status_code, 403)
                self.assertEqual(self.client.get('/api/v1/security/posture/').status_code, 403)

                # Security officer accesses SOC pages & API cleanly
                self.client.force_login(self.sec_user)
                for route in (
                    reverse('security_ops:center'),
                    reverse('security_ops:vulnerabilities'),
                    reverse('security_ops:recovery_vault'),
                    reverse('security_ops:incidents'),
                    '/api/v1/security/posture/',
                    '/api/v1/security/scans/',
                    '/api/v1/security/findings/',
                    '/api/v1/security/backups/',
                    '/api/v1/security/incidents/',
                    '/api/v1/health/',
                ):
                    res = self.client.get(route)
                    self.assertEqual(res.status_code, 200, f'Expected 200 for {route}, got {res.status_code}')
