"""
Tests for:
  1. Complete application backup coverage (discovered from INSTALLED_APPS, documented exclusions,
     safe restore ordering across newer apps, and backward compatibility with older backups).
  2. Per-app transactional retention cleanup with isolated failure recording and honest failure reporting.
"""

from __future__ import annotations

import gzip
import io
import json
import shutil
import tempfile
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from django.apps import apps as django_apps
from django.conf import settings
from django.core.files.base import ContentFile
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import DatabaseError
from django.db.models.query import QuerySet
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import AuditEvent, Role, User, UserRoleAssignment
from deployments.models import ClientDeployment, InferenceJob, ModelPackage
from internships.models import (
    ApplicationDocument,
    InternProject,
    InternTask,
    InternshipApplication,
    InternshipEnrollment,
    SubmissionVersion,
    WorkSubmission,
)
from multition.testing import (
    health_division,
    make_application,
    make_internship_setup,
    make_journal,
    make_manuscript,
    make_publication,
    make_user,
)
from payments.models import DiscountCode, DiscountRedemption
from publishing.models import EditorialDecisionRecord, Journal, Manuscript, PublicationRecord
from reminders.models import ReminderLog
from research.models import ResearchCall, ResearcherApplication
from security_ops.crypto import encrypt_bytes, get_key_fingerprint, sha256_bytes
from security_ops.models import BackupSnapshot, DataSubjectRequest, IPBlockRule, RecoveryDrillLog
from security_ops.recovery import (
    EXCLUDED_BACKUP_APPS,
    EXCLUDED_BACKUP_MODELS,
    _decrypt_and_validate_snapshot,
    create_encrypted_backup,
    find_unaccounted_backup_apps,
    get_backup_apps,
    get_project_app_configs,
    order_serialized_records_for_restore,
    restore_backup_snapshot,
    verify_backup_snapshot,
)
from security_ops.retention import RetentionRunFailed, apply_retention
from security_ops.tasks import apply_retention_schedule_task
from website.models import Inquiry
from workspace.models import Applicant


@override_settings(
    MULTITION_DATA_ENCRYPTION_KEY='test-hospital-aes256-data-key-32-bytes-minimum!',
    MULTITION_BACKUP_ENCRYPTION_KEY='test-hospital-aes256-backup-key-32-bytes-min!',
)
class ApplicationBackupCoverageAndRestoreTests(TestCase):
    def setUp(self):
        self._tmpdir = tempfile.mkdtemp(prefix='mlt-backup-cov-')
        self._override = override_settings(BACKUP_STORAGE_DIR=self._tmpdir)
        self._override.enable()

        self.sec_role = Role.objects.create(
            slug='backup-sec-officer',
            name='Backup Security Officer',
            can_view_audit_logs=True,
        )
        self.basic_role = Role.objects.create(
            slug='backup-basic-staff',
            name='Backup Basic Staff',
            can_view_audit_logs=False,
        )
        self.sec_user = make_user('backup-sec@multitionhealth.com', full_name='Backup Officer')
        UserRoleAssignment.objects.create(user=self.sec_user, role=self.sec_role)
        self.basic_user = make_user('backup-basic@multitionhealth.com', full_name='Basic Staff')
        UserRoleAssignment.objects.create(user=self.basic_user, role=self.basic_role)

    def tearDown(self):
        self._override.disable()
        shutil.rmtree(self._tmpdir, ignore_errors=True)
        super().tearDown()

    def test_every_installed_project_app_is_covered_or_documented_excluded(self):
        project_configs = get_project_app_configs()
        project_labels = {cfg.label for cfg in project_configs}
        included = get_backup_apps()
        included_set = set(included)
        excluded_set = set(EXCLUDED_BACKUP_APPS)

        # Every installed app of ours must be either backed up or explicitly excluded with a reason.
        self.assertEqual(find_unaccounted_backup_apps(), [])
        self.assertEqual(included_set & excluded_set, set())
        self.assertTrue(excluded_set <= project_labels)

        for label, reason in EXCLUDED_BACKUP_APPS.items():
            self.assertTrue(isinstance(reason, str) and reason.strip(), f'Missing exclusion reason for {label}')
        for model_label, reason in EXCLUDED_BACKUP_MODELS.items():
            self.assertTrue(isinstance(reason, str) and reason.strip(), f'Missing reason for {model_label}')
            # Confirm every excluded model name actually resolves in Django's app registry.
            self.assertIsNotNone(django_apps.get_model(model_label))

        expected_data_apps = {
            'accounts',
            'divisions',
            'website',
            'workspace',
            'research',
            'publishing',
            'internships',
            'deployments',
            'payments',
            'reminders',
            'security_ops',
            'services',
            'ai_cloud',
            'annotation',
        }
        self.assertTrue(expected_data_apps <= included_set)
        self.assertEqual(included[0], 'accounts')
        # Dependent apps must appear after the apps they reference. Payments has no fixed place next to publishing
        # and internships, because they refer to each other; the restore checks all links together at its end.
        self.assertLess(included.index('divisions'), included.index('publishing'))
        self.assertLess(included.index('workspace'), included.index('internships'))
        self.assertLess(included.index('deployments'), included.index('payments'))

    def test_new_app_neither_included_nor_excluded_is_caught(self):
        base = Path(settings.BASE_DIR).resolve()
        fake_no_models_app = SimpleNamespace(
            label='telemedicine_new',
            path=str(base / 'telemedicine_new'),
            get_models=lambda include_auto_created=False: [],
        )
        fake_venv_app = SimpleNamespace(
            label='third_party_pkg',
            path=str(base / '.venv' / 'lib' / 'python3.12' / 'site-packages' / 'third_party_pkg'),
            get_models=lambda include_auto_created=False: [],
        )
        augmented = list(django_apps.get_app_configs()) + [fake_no_models_app, fake_venv_app]

        # A new project app that is neither included nor in EXCLUDED_BACKUP_APPS fails the check.
        unaccounted = find_unaccounted_backup_apps(app_configs=augmented)
        self.assertEqual(unaccounted, ['telemedicine_new'])

        # If a new project app holds a concrete managed model, discovery includes it automatically.
        fake_model = SimpleNamespace(
            _meta=SimpleNamespace(
                proxy=False,
                managed=True,
                label_lower='telemedicine_data.visit',
                parents={},
                local_fields=(),
                local_many_to_many=(),
            )
        )
        fake_data_app = SimpleNamespace(
            label='telemedicine_data',
            path=str(base / 'telemedicine_data'),
            get_models=lambda include_auto_created=False: [fake_model],
        )
        with_data_app = list(django_apps.get_app_configs()) + [fake_data_app]
        self.assertIn('telemedicine_data', get_backup_apps(app_configs=with_data_app))
        # If someone omits a data app from an explicit backup list without documenting it, it is caught.
        self.assertEqual(
            find_unaccounted_backup_apps(app_configs=with_data_app, included_apps=get_backup_apps()),
            ['telemedicine_data'],
        )

    def test_full_backup_covers_newer_apps_and_restores_in_safe_order(self):
        author = make_user('bk-author@example.org', full_name='Backup Author')
        journal = make_journal('BKJ')
        manuscript = make_manuscript(journal, author, title='Backup Manuscript')
        decision = EditorialDecisionRecord.objects.create(
            manuscript=manuscript,
            editor=author,
            decision=EditorialDecisionRecord.Decision.ACCEPT,
            decision_letter='Accepted for publication.',
        )
        pub = make_publication(manuscript, article_number='BK000001')

        dept, program, opp = make_internship_setup()
        app = make_application(opp, author)
        enrollment = InternshipEnrollment.objects.create(
            intern=author,
            application=app,
            opportunity=opp,
            program=program,
            title='Clinical AI Internship',
            department=dept,
        )
        project = InternProject.objects.create(
            title='Backup Intern Project',
            description='Project to verify backup/restore.',
            department=dept,
            supervisor=self.sec_user,
        )
        parent_task = InternTask.objects.create(
            project=project,
            assigned_enrollment=enrollment,
            title='Parent Task',
            description='Must be restored before child task.',
        )
        child_task = InternTask.objects.create(
            project=project,
            assigned_enrollment=enrollment,
            parent_task=parent_task,
            depends_on=parent_task,
            title='Child Task',
            description='Depends on parent task.',
        )
        work_sub = WorkSubmission.objects.create(
            enrollment=enrollment,
            project=project,
            task=child_task,
            title='Initial Deliverable',
        )
        sub_ver = SubmissionVersion.objects.create(
            submission=work_sub,
            version_number=1,
            submitted_by=author,
            description='Version 1 submission.',
        )

        pkg = ModelPackage.objects.create(
            division=health_division(),
            code='PKG-BK-TEST-01',
            slug='pkg-bk-test-01',
            name='Backup Test Model',
            description='Backup test package.',
            modality=ModelPackage.Modality.ECG_BIOSIGNAL,
        )
        dep = ClientDeployment.objects.create(
            client_code='CLI-BK-01',
            organization_name='Backup Clinic',
        )
        dep.licensed_packages.add(pkg)
        job = InferenceJob.objects.create(
            deployment=dep,
            package=pkg,
            modality=pkg.modality,
            status=InferenceJob.Status.COMPLETED,
            risk_tier=InferenceJob.RiskTier.LOW,
        )

        code_intern = DiscountCode.objects.create(
            code='BKINT1',
            percent_off=50,
            applies_to=DiscountCode.AppliesTo.INTERNSHIP_APPLICATION,
            internship_opportunity=opp,
            created_by=self.sec_user,
        )
        code_journal = DiscountCode.objects.create(
            code='BKJRN1',
            percent_off=25,
            applies_to=DiscountCode.AppliesTo.PUBLISHING_INVOICE,
            journal=journal,
            created_by=self.sec_user,
        )
        code_dep = DiscountCode.objects.create(
            code='BKDEP1',
            percent_off=10,
            applies_to=DiscountCode.AppliesTo.PARTNER_INVOICE,
            client_deployment=dep,
            created_by=self.sec_user,
        )
        redemption = DiscountRedemption.objects.create(
            code=code_intern,
            applies_to=DiscountCode.AppliesTo.INTERNSHIP_APPLICATION,
            target_key='intern:bk-test-1',
            payer_user=author,
            payer_email=author.email,
            percent_off=50,
            original_amount=Decimal('10.00'),
            discount_amount=Decimal('5.00'),
            final_amount=Decimal('5.00'),
        )
        reminder = ReminderLog.objects.create(
            key='backup-test-reminder:1',
            kind='review_due',
            recipient_email=author.email,
        )
        dsr = DataSubjectRequest.objects.create(
            request_type=DataSubjectRequest.RequestType.ACCESS,
            subject_email=author.email,
            handled_by=self.sec_user,
        )
        ip_rule = IPBlockRule.objects.create(
            ip_address='198.51.100.77',
            reason='Backup restore test rule',
            created_by=self.sec_user,
        )

        snap = create_encrypted_backup(label='full-app-coverage', actor=self.sec_user)
        self.assertEqual(snap.status, BackupSnapshot.Status.VERIFIED)
        self.assertEqual(snap.encryption_algorithm, 'AES-256-GCM')
        self.assertEqual(len(snap.plaintext_sha256), 64)
        self.assertEqual(len(snap.ciphertext_sha256), 64)
        self.assertTrue(
            {'publishing', 'internships', 'deployments', 'payments', 'reminders', 'security_ops'}
            <= set(snap.included_apps)
        )

        # Excluded models must never appear in the decrypted dump.
        dumped = json.loads(_decrypt_and_validate_snapshot(snap).decode('utf-8'))
        dumped_models = {rec['model'] for rec in dumped}
        for excluded_model in EXCLUDED_BACKUP_MODELS:
            self.assertNotIn(excluded_model.lower(), dumped_models)

        # Verify parent InternTask appears before child InternTask in the ordered fixture.
        task_pks = [rec['pk'] for rec in dumped if rec['model'] == 'internships.interntask']
        self.assertLess(task_pks.index(str(parent_task.pk)), task_pks.index(str(child_task.pk)))

        # Delete records across all newer apps and the non-actor user, then restore.
        DiscountRedemption.objects.filter(pk=redemption.pk).delete()
        DiscountCode.objects.filter(pk__in=[code_intern.pk, code_journal.pk, code_dep.pk]).delete()
        ReminderLog.objects.filter(pk=reminder.pk).delete()
        InferenceJob.objects.filter(pk=job.pk).delete()
        ClientDeployment.objects.filter(pk=dep.pk).delete()
        ModelPackage.objects.filter(pk=pkg.pk).delete()
        SubmissionVersion.objects.filter(pk=sub_ver.pk).delete()
        WorkSubmission.objects.filter(pk=work_sub.pk).delete()
        InternTask.objects.filter(pk__in=[child_task.pk, parent_task.pk]).delete()
        InternProject.objects.filter(pk=project.pk).delete()
        InternshipEnrollment.objects.filter(pk=enrollment.pk).delete()
        InternshipApplication.objects.filter(pk=app.pk).delete()
        PublicationRecord.objects.filter(pk=pub.pk).delete()
        EditorialDecisionRecord.objects.filter(pk=decision.pk).delete()
        Manuscript.objects.filter(pk=manuscript.pk).delete()
        Journal.objects.filter(pk=journal.pk).delete()
        DataSubjectRequest.objects.filter(pk=dsr.pk).delete()
        IPBlockRule.objects.filter(pk=ip_rule.pk).delete()
        User.objects.filter(pk=author.pk).delete()

        r_log = restore_backup_snapshot(snap, actor=self.sec_user, create_safety_backup=True)
        self.assertEqual(r_log.outcome, RecoveryDrillLog.Outcome.PASSED, r_log.summary)
        self.assertIsNotNone(r_log.pre_restore_snapshot)

        # Every record across the newer apps and self-FK tasks must be back intact.
        self.assertTrue(User.objects.filter(pk=author.pk).exists())
        self.assertTrue(Journal.objects.filter(pk=journal.pk).exists())
        self.assertTrue(Manuscript.objects.filter(pk=manuscript.pk).exists())
        self.assertTrue(EditorialDecisionRecord.objects.filter(pk=decision.pk).exists())
        self.assertTrue(PublicationRecord.objects.filter(pk=pub.pk).exists())
        self.assertTrue(InternshipApplication.objects.filter(pk=app.pk).exists())
        self.assertTrue(InternshipEnrollment.objects.filter(pk=enrollment.pk).exists())
        restored_child = InternTask.objects.get(pk=child_task.pk)
        self.assertEqual(restored_child.parent_task_id, parent_task.pk)
        self.assertEqual(restored_child.depends_on_id, parent_task.pk)
        self.assertTrue(SubmissionVersion.objects.filter(pk=sub_ver.pk).exists())
        restored_dep = ClientDeployment.objects.get(pk=dep.pk)
        self.assertEqual(list(restored_dep.licensed_packages.values_list('pk', flat=True)), [pkg.pk])
        self.assertTrue(InferenceJob.objects.filter(pk=job.pk).exists())
        self.assertEqual(DiscountCode.objects.get(pk=code_intern.pk).internship_opportunity_id, opp.pk)
        self.assertEqual(DiscountCode.objects.get(pk=code_journal.pk).journal_id, journal.pk)
        self.assertEqual(DiscountCode.objects.get(pk=code_dep.pk).client_deployment_id, dep.pk)
        self.assertTrue(DiscountRedemption.objects.filter(pk=redemption.pk).exists())
        self.assertTrue(ReminderLog.objects.filter(pk=reminder.pk).exists())
        self.assertTrue(DataSubjectRequest.objects.filter(pk=dsr.pk).exists())
        self.assertTrue(IPBlockRule.objects.filter(pk=ip_rule.pk).exists())

    def test_old_legacy_backup_and_out_of_order_snapshot_still_restore(self):
        # 1. Legacy 5-app snapshot (matching the older DEFAULT_BACKUP_APPS set).
        inquiry = Inquiry.objects.create(
            full_name='Legacy Person',
            email='legacy@example.org',
            subject='Legacy',
            message='Legacy backup test.',
        )
        call = ResearchCall.objects.create(slug='legacy-call', title='Legacy Call', description='Desc')
        legacy_snap = create_encrypted_backup(
            label='legacy-five-apps',
            actor=self.sec_user,
            apps=['accounts', 'divisions', 'website', 'workspace', 'research'],
        )
        Inquiry.objects.filter(pk=inquiry.pk).delete()
        ResearchCall.objects.filter(pk=call.pk).delete()

        legacy_restore = restore_backup_snapshot(legacy_snap, actor=self.sec_user, create_safety_backup=False)
        self.assertEqual(legacy_restore.outcome, RecoveryDrillLog.Outcome.PASSED, legacy_restore.summary)
        self.assertTrue(Inquiry.objects.filter(pk=inquiry.pk).exists())
        self.assertTrue(ResearchCall.objects.filter(pk=call.pk).exists())

        # 2. Deliberately reversed fixture (children and payments before parents and accounts.User).
        payer = make_user('reversed-payer@example.org', full_name='Reversed Payer')
        journal = make_journal('REVJ')
        code = DiscountCode.objects.create(
            code='REVCODE1',
            percent_off=30,
            applies_to=DiscountCode.AppliesTo.PUBLISHING_INVOICE,
            journal=journal,
            created_by=payer,
        )
        redemption = DiscountRedemption.objects.create(
            code=code,
            applies_to=DiscountCode.AppliesTo.PUBLISHING_INVOICE,
            target_key='pub:rev-1',
            payer_user=payer,
            payer_email=payer.email,
            percent_off=30,
            original_amount=Decimal('100.00'),
            discount_amount=Decimal('30.00'),
            final_amount=Decimal('70.00'),
        )
        buf = io.StringIO()
        call_command(
            'dumpdata',
            'accounts',
            'divisions',
            'publishing',
            'payments',
            natural_foreign=True,
            natural_primary=False,
            exclude=list(EXCLUDED_BACKUP_MODELS),
            stdout=buf,
        )
        reversed_records = list(reversed(json.loads(buf.getvalue())))
        reordered = order_serialized_records_for_restore(reversed_records)
        reordered_models = [rec['model'] for rec in reordered]
        self.assertLess(reordered_models.index('accounts.user'), reordered_models.index('payments.discountcode'))
        self.assertLess(reordered_models.index('publishing.journal'), reordered_models.index('payments.discountcode'))
        self.assertLess(reordered_models.index('payments.discountcode'), reordered_models.index('payments.discountredemption'))

        raw_bytes = json.dumps(reversed_records).encode('utf-8')
        compressed = gzip.compress(raw_bytes, compresslevel=6)
        plain_sha = sha256_bytes(raw_bytes)
        label = 'reversed-old-snapshot'
        aad = f'multition-backup:{label}:{plain_sha}'.encode('utf-8')
        blob = encrypt_bytes(compressed, purpose='backup', aad=aad)
        cipher_sha = sha256_bytes(blob)
        file_path = Path(self._tmpdir) / 'reversed.mlt.enc'
        file_path.write_bytes(blob)
        reversed_snap = BackupSnapshot.objects.create(
            label=label,
            status=BackupSnapshot.Status.VERIFIED,
            file_path=str(file_path),
            encryption_algorithm='AES-256-GCM',
            key_fingerprint=get_key_fingerprint(purpose='backup'),
            plaintext_sha256=plain_sha,
            ciphertext_sha256=cipher_sha,
            size_bytes=len(blob),
            record_count=len(reversed_records),
            included_apps=[],
            created_by=self.sec_user,
        )

        DiscountRedemption.objects.filter(pk=redemption.pk).delete()
        DiscountCode.objects.filter(pk=code.pk).delete()
        Journal.objects.filter(pk=journal.pk).delete()
        User.objects.filter(pk=payer.pk).delete()

        rev_restore = restore_backup_snapshot(reversed_snap, actor=self.sec_user, create_safety_backup=False)
        self.assertEqual(rev_restore.outcome, RecoveryDrillLog.Outcome.PASSED, rev_restore.summary)
        self.assertTrue(User.objects.filter(pk=payer.pk).exists())
        self.assertTrue(Journal.objects.filter(pk=journal.pk).exists())
        self.assertTrue(DiscountCode.objects.filter(pk=code.pk).exists())
        self.assertTrue(DiscountRedemption.objects.filter(pk=redemption.pk).exists())

    def test_restore_permissions_confirmation_and_tamper_checks_remain_enforced(self):
        snap = create_encrypted_backup(label='auth-check-snap', actor=self.sec_user)
        restore_url = reverse('security_ops:restore_backup', kwargs={'snapshot_id': snap.pk})

        # Unprivileged staff cannot start a restore.
        self.client.force_login(self.basic_user)
        self.assertEqual(
            self.client.post(restore_url, {'confirmation': f'RESTORE {snap.label}'}).status_code,
            403,
        )

        # Seeing the audit log is not enough either.
        self.client.force_login(self.sec_user)
        self.assertEqual(self.client.post(restore_url, {'confirmation': f'RESTORE {snap.label}'}).status_code, 403)

        # Authorized officer must supply the exact confirmation phrase.
        Role.objects.filter(pk=self.sec_role.pk).update(can_restore_backups=True)
        resp = self.client.post(restore_url, {'confirmation': 'WRONG'}, follow=True)
        self.assertContains(resp, 'Restore cancelled')
        self.assertFalse(RecoveryDrillLog.objects.filter(operation=RecoveryDrillLog.OperationType.RESTORE).exists())

        # Tampering with ciphertext is still caught by checksum/AEAD verification.
        path = Path(snap.file_path)
        corrupted = bytearray(path.read_bytes())
        corrupted[-1] ^= 0xFF
        path.write_bytes(bytes(corrupted))
        self.assertEqual(verify_backup_snapshot(snap, actor=self.sec_user).outcome, RecoveryDrillLog.Outcome.FAILED)
        self.assertEqual(
            restore_backup_snapshot(snap, actor=self.sec_user, create_safety_backup=False).outcome,
            RecoveryDrillLog.Outcome.FAILED,
        )


@override_settings(
    MULTITION_DATA_ENCRYPTION_KEY='test-hospital-aes256-data-key-32-bytes-minimum!',
    MULTITION_BACKUP_ENCRYPTION_KEY='test-hospital-aes256-backup-key-32-bytes-min!',
)
class PerAppRetentionIsolationTests(TestCase):
    def setUp(self):
        self._media = tempfile.mkdtemp(prefix='mlt-ret-media-')
        self._override = override_settings(MEDIA_ROOT=self._media)
        self._override.enable()

    def tearDown(self):
        self._override.disable()
        shutil.rmtree(self._media, ignore_errors=True)
        super().tearDown()

    def _seed_expired_records_across_all_apps(self) -> dict:
        old_inquiry = Inquiry.objects.create(
            full_name='Old Inquiry',
            email='old-inq@example.org',
            subject='Old',
            message='Expired inquiry',
        )
        Inquiry.objects.filter(pk=old_inquiry.pk).update(
            created_at=timezone.now() - timedelta(days=800)
        )

        expired_applicant = Applicant.objects.create(
            full_name='Expired Applicant',
            email='old-app@example.org',
            retention_until=timezone.localdate() - timedelta(days=2),
        )

        call = ResearchCall.objects.create(slug='ret-call', title='Retention Call', description='Desc')
        rejected_researcher = ResearcherApplication.objects.create(
            call=call,
            full_name='Rejected Researcher',
            email='rej-res@example.org',
            affiliation='Uni',
            research_interests='AI',
            stage=ResearcherApplication.Stage.REJECTED,
        )
        ResearcherApplication.objects.filter(pk=rejected_researcher.pk).update(
            updated_at=timezone.now() - timedelta(days=400)
        )

        _, _, opp = make_internship_setup()
        closed_intern_app = make_application(
            opp,
            make_user('closed-intern@example.org', full_name='Closed Intern'),
            status=InternshipApplication.Status.REJECTED,
        )
        intern_doc = ApplicationDocument.objects.create(
            application=closed_intern_app,
            category=ApplicationDocument.Category.CV,
            file=ContentFile(b'%PDF intern cv', name='intern_cv.pdf'),
            original_filename='intern_cv.pdf',
        )
        intern_doc_path = Path(intern_doc.file.path)
        InternshipApplication.objects.filter(pk=closed_intern_app.pk).update(
            updated_at=timezone.now() - timedelta(days=400)
        )

        stale_dsr = DataSubjectRequest.objects.create(
            request_type=DataSubjectRequest.RequestType.ACCESS,
            subject_email='stale-dsr@example.org',
            export_file=ContentFile(b'PK-export-bytes', name='stale_export.zip'),
            export_generated_at=timezone.now() - timedelta(days=settings.DSR_EXPORT_TTL_DAYS + 3),
        )
        dsr_export_path = Path(stale_dsr.export_file.path)

        pkg = ModelPackage.objects.create(
            division=health_division(),
            code='PKG-RET-ISO-01',
            slug='pkg-ret-iso-01',
            name='Retention ISO Package',
            description='Retention test package.',
            modality=ModelPackage.Modality.ECG_BIOSIGNAL,
        )
        dep = ClientDeployment.objects.create(
            client_code='CLI-RET-ISO-01',
            organization_name='Retention ISO Clinic',
            input_retention_until=timezone.localdate() + timedelta(days=5),
        )
        kept_job = InferenceJob.objects.create(
            deployment=dep,
            package=pkg,
            modality=pkg.modality,
        )
        kept_job.retain_input({'heart_rate_bpm': 74})
        kept_job.save(update_fields=['retained_input'])
        ClientDeployment.objects.filter(pk=dep.pk).update(
            input_retention_until=timezone.localdate() - timedelta(days=1)
        )

        return {
            'inquiry': old_inquiry,
            'applicant': expired_applicant,
            'researcher': rejected_researcher,
            'intern_app': closed_intern_app,
            'intern_doc': intern_doc,
            'intern_doc_path': intern_doc_path,
            'dsr': stale_dsr,
            'dsr_export_path': dsr_export_path,
            'kept_job': kept_job,
        }

    def test_failure_in_one_app_rolls_back_only_that_app_and_reports_failure(self):
        seeded = self._seed_expired_records_across_all_apps()
        real_update = QuerySet.update

        def fail_internship_update(qs, **kwargs):
            if qs.model is InternshipApplication:
                raise DatabaseError('simulated internship write failure')
            return real_update(qs, **kwargs)

        with mock.patch.object(QuerySet, 'update', fail_internship_update):
            with self.assertLogs('security_ops.retention', level='ERROR') as log:
                summary = apply_retention()

        self.assertNotIn('simulated internship write failure', ' '.join(log.output))
        self.assertFalse(summary['ok'])
        self.assertIn('internships', summary['errors'])
        self.assertEqual(summary['errors']['internships'], 'DatabaseError', 'The text could repeat personal data.')
        self.assertEqual(summary['internship_applications_anonymized'], 0)
        self.assertEqual(summary['internship_documents_deleted'], 0)

        # The failed app's transaction rolled back completely (DB document row, file on disk, and PII intact).
        self.assertTrue(ApplicationDocument.objects.filter(pk=seeded['intern_doc'].pk).exists())
        self.assertTrue(seeded['intern_doc_path'].exists())
        seeded['intern_app'].refresh_from_db()
        self.assertNotEqual(seeded['intern_app'].full_legal_name, 'Retention-expired applicant')

        # Every other app ran in its own transaction and committed its cleanup.
        self.assertEqual(summary['inquiries_deleted'], 1)
        self.assertEqual(summary['job_applicants_deleted'], 1)
        self.assertEqual(summary['researcher_applications_deleted'], 1)
        self.assertEqual(summary['privacy_exports_deleted'], 1)
        self.assertEqual(summary['kept_model_inputs_deleted'], 1)

        self.assertFalse(Inquiry.objects.filter(pk=seeded['inquiry'].pk).exists())
        self.assertFalse(Applicant.objects.filter(pk=seeded['applicant'].pk).exists())
        self.assertFalse(ResearcherApplication.objects.filter(pk=seeded['researcher'].pk).exists())
        seeded['dsr'].refresh_from_db()
        self.assertEqual(seeded['dsr'].export_file.name, '')
        self.assertFalse(seeded['dsr_export_path'].exists())
        seeded['kept_job'].refresh_from_db()
        self.assertIsNone(seeded['kept_job'].retained_input)

    def test_failure_in_deployments_does_not_roll_back_other_apps(self):
        seeded = self._seed_expired_records_across_all_apps()

        with mock.patch('deployments.tasks.purge_expired_inputs', side_effect=RuntimeError('purge failure')):
            with self.assertLogs('security_ops.retention', level='ERROR'):
                summary = apply_retention()

        self.assertFalse(summary['ok'])
        self.assertIn('deployments', summary['errors'])
        self.assertEqual(summary['kept_model_inputs_deleted'], 0)
        self.assertEqual(summary['inquiries_deleted'], 1)
        self.assertEqual(summary['job_applicants_deleted'], 1)
        self.assertEqual(summary['researcher_applications_deleted'], 1)
        self.assertEqual(summary['internship_applications_anonymized'], 1)
        self.assertEqual(summary['privacy_exports_deleted'], 1)

        seeded['kept_job'].refresh_from_db()
        self.assertIsNotNone(seeded['kept_job'].retained_input)
        self.assertFalse(Inquiry.objects.filter(pk=seeded['inquiry'].pk).exists())
        self.assertFalse(seeded['intern_doc_path'].exists())

    def test_celery_task_and_management_command_report_failure_and_success_honestly(self):
        self._seed_expired_records_across_all_apps()

        # Failure path: Celery task audits FAILURE and raises RetentionRunFailed; CLI prints JSON and raises CommandError.
        with mock.patch('deployments.tasks.purge_expired_inputs', side_effect=RuntimeError('boom')):
            with self.assertLogs('security_ops.retention', level='ERROR'):
                with self.assertRaises(RetentionRunFailed) as ctx:
                    apply_retention_schedule_task()
            self.assertFalse(ctx.exception.summary['ok'])
            self.assertIn('deployments', ctx.exception.summary['errors'])

            event = AuditEvent.objects.filter(action='privacy.retention.applied').order_by('-created_at').first()
            self.assertIsNotNone(event)
            self.assertEqual(event.outcome, AuditEvent.Outcome.FAILURE)
            self.assertFalse(event.metadata['ok'])
            self.assertIn('deployments', event.metadata['errors'])
            failure_event_ids = set(
                AuditEvent.objects.filter(action='privacy.retention.applied').values_list('pk', flat=True)
            )

            stdout = io.StringIO()
            with self.assertLogs('security_ops.retention', level='ERROR'):
                with self.assertRaises(CommandError):
                    call_command('apply_retention', stdout=stdout)
            cli_payload = json.loads(stdout.getvalue())
            self.assertFalse(cli_payload['ok'])
            self.assertIn('deployments', cli_payload['errors'])

        # Success path: clean run audits SUCCESS and CLI exits cleanly with ok=True.
        ok_summary = apply_retention_schedule_task()
        self.assertTrue(ok_summary['ok'])
        self.assertEqual(ok_summary['errors'], {})
        ok_event = (
            AuditEvent.objects.filter(action='privacy.retention.applied')
            .exclude(pk__in=failure_event_ids)
            .get()
        )
        self.assertEqual(ok_event.outcome, AuditEvent.Outcome.SUCCESS)

        stdout_ok = io.StringIO()
        call_command('apply_retention', stdout=stdout_ok)
        self.assertTrue(json.loads(stdout_ok.getvalue())['ok'])

    def test_retention_periods_leave_non_expired_records_untouched(self):
        recent_inquiry = Inquiry.objects.create(
            full_name='Recent Inquiry',
            email='recent-inq@example.org',
            subject='Recent',
            message='Within retention period',
        )
        Inquiry.objects.filter(pk=recent_inquiry.pk).update(
            created_at=timezone.now() - timedelta(days=round((settings.RETENTION_INQUIRY_MONTHS - 1) * 30.44))
        )
        recent_applicant = Applicant.objects.create(
            full_name='Future Retention',
            email='future-app@example.org',
            retention_until=timezone.localdate() + timedelta(days=30),
        )
        call = ResearchCall.objects.create(slug='ret-keep-call', title='Keep Call', description='Desc')
        recent_researcher = ResearcherApplication.objects.create(
            call=call,
            full_name='Recent Rejected',
            email='recent-res@example.org',
            affiliation='Uni',
            research_interests='AI',
            stage=ResearcherApplication.Stage.REJECTED,
        )
        ResearcherApplication.objects.filter(pk=recent_researcher.pk).update(
            updated_at=timezone.now() - timedelta(days=round((settings.RETENTION_APPLICATION_MONTHS - 1) * 30.44))
        )
        fresh_dsr = DataSubjectRequest.objects.create(
            request_type=DataSubjectRequest.RequestType.ACCESS,
            subject_email='fresh-dsr@example.org',
            export_file=ContentFile(b'fresh-zip', name='fresh.zip'),
            export_generated_at=timezone.now() - timedelta(days=max(1, settings.DSR_EXPORT_TTL_DAYS - 2)),
        )
        pkg = ModelPackage.objects.create(
            division=health_division(),
            code='PKG-RET-KEEP-01',
            slug='pkg-ret-keep-01',
            name='Keep Model',
            description='Keep test.',
            modality=ModelPackage.Modality.ECG_BIOSIGNAL,
        )
        dep = ClientDeployment.objects.create(
            client_code='CLI-RET-KEEP-01',
            organization_name='Keep Clinic',
            input_retention_until=timezone.localdate() + timedelta(days=10),
        )
        kept_job = InferenceJob.objects.create(deployment=dep, package=pkg, modality=pkg.modality)
        kept_job.retain_input({'heart_rate_bpm': 70})
        kept_job.save(update_fields=['retained_input'])

        summary = apply_retention()
        self.assertTrue(summary['ok'])
        self.assertEqual(summary['inquiries_deleted'], 0)
        self.assertEqual(summary['job_applicants_deleted'], 0)
        self.assertEqual(summary['researcher_applications_deleted'], 0)
        self.assertEqual(summary['privacy_exports_deleted'], 0)
        self.assertEqual(summary['kept_model_inputs_deleted'], 0)
        self.assertTrue(Inquiry.objects.filter(pk=recent_inquiry.pk).exists())
        self.assertTrue(Applicant.objects.filter(pk=recent_applicant.pk).exists())
        self.assertTrue(ResearcherApplication.objects.filter(pk=recent_researcher.pk).exists())
        fresh_dsr.refresh_from_db()
        self.assertTrue(bool(fresh_dsr.export_file.name))
        kept_job.refresh_from_db()
        self.assertIsNotNone(kept_job.retained_input)
