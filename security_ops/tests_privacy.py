"""Data subject requests, retention enforcement and off-site encrypted backups."""

from __future__ import annotations

import io
import json
import shutil
import tempfile
import zipfile
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

from django.apps import apps
from django.core.files.base import ContentFile
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import Role, User, UserRoleAssignment
from internships.models import ApplicationDocument, InternshipApplication
from multition.testing import make_application, make_internship_setup, make_user
from research.models import ManuscriptSubmission, PaymentTransaction, ResearchCall, ResearcherApplication
from security_ops import offsite
from security_ops.models import BackupSnapshot, DataSubjectRequest, OffsiteMediaObject
from security_ops import privacy
from security_ops.privacy import build_export_archive, plan_or_execute_erasure
from security_ops.retention import apply_retention
from website.models import Inquiry
from workspace.models import Applicant


class TempMediaMixin:
    def setUp(self):
        super().setUp()
        self._media = tempfile.mkdtemp(prefix='mlt-privacy-')
        self._backups = tempfile.mkdtemp(prefix='mlt-backups-')
        self._override = override_settings(
            MEDIA_ROOT=self._media,
            BACKUP_STORAGE_DIR=self._backups,
            MULTITION_BACKUP_ENCRYPTION_KEY='test-backup-key-material-for-unit-tests-only-0001',
            EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend',
        )
        self._override.enable()

    def tearDown(self):
        self._override.disable()
        shutil.rmtree(self._media, ignore_errors=True)
        shutil.rmtree(self._backups, ignore_errors=True)
        super().tearDown()


class DataSubjectRequestTests(TempMediaMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.person = make_user('person@uni.ac.ke', full_name='Person Example')
        _, _, opp = make_internship_setup()
        self.app = make_application(opp, self.person, status=InternshipApplication.Status.REJECTED)
        ApplicationDocument.objects.create(
            application=self.app, category=ApplicationDocument.Category.CV, file=ContentFile(b'%PDF cv', name='cv.pdf'), original_filename='cv.pdf'
        )
        Inquiry.objects.create(full_name='Person Example', email='person@uni.ac.ke', subject='Hi', message='Hello')
        sub = ManuscriptSubmission.objects.create(
            submission_code='MS-DSR-1', title='Paper', abstract='A', authors_text='P', corresponding_email='person@uni.ac.ke'
        )
        PaymentTransaction.objects.create(
            reference='MLT-PAY-DSR', submission=sub, payer_email='person@uni.ac.ke', amount_usd=Decimal('150.00'), status='paid'
        )
        self.officer = make_user('dpo@multitionhealth.com')
        role, _ = Role.objects.get_or_create(slug='dpo-test', defaults={'name': 'DPO Test', 'can_manage_users': True})
        UserRoleAssignment.objects.create(user=self.officer, role=role)

    def test_export_contains_every_store_and_the_uploaded_files_but_no_secrets(self):
        archive, data = build_export_archive('person@uni.ac.ke')
        self.assertTrue({'account', 'inquiries', 'internship_applications', 'research_payments'} <= set(data['sections']))
        with zipfile.ZipFile(io.BytesIO(archive)) as zf:
            names = zf.namelist()
            self.assertIn('README.txt', names)
            self.assertTrue(any(n.startswith('files/') and n.endswith('cv.pdf') for n in names))
            payload = json.loads(zf.read('personal_data.json'))
        account = payload['sections']['account']['records'][0]
        self.assertNotIn('password', account)
        self.assertNotIn('totp_secret', account)

    def test_each_kind_of_record_says_what_is_held_back_and_why(self):
        archive, data = build_export_archive('person@uni.ac.ke')
        self.assertIn('Security secrets', data['sections']['account']['held_back'])
        self.assertIn('notes', data['sections']['inquiries']['held_back'])
        for section in data['sections'].values():
            self.assertTrue(section['held_back'])
        with zipfile.ZipFile(io.BytesIO(archive)) as zf:
            self.assertIn('"held_back"', zf.read('README.txt').decode())
            self.assertEqual(json.loads(zf.read('personal_data.json'))['sections'], json.loads(json.dumps(data['sections'], default=str)))

    def test_messages_the_activity_log_and_details_of_others_say_that_something_is_left_out(self):
        from accounts.models import AuditEvent
        from internships.models import InternshipNotification, InternshipProfile
        from publishing.models import Manuscript

        self.assertIn('text of a message', privacy.held_back(InternshipNotification, 'internship_notifications'))
        self.assertIn('was changed', privacy.held_back(AuditEvent, 'activity_log'))
        self.assertIn('details of other people', privacy.held_back(InternshipProfile, 'internship_profile'))
        self.assertIn('details of other people', privacy.held_back(Manuscript, 'manuscripts'))

    def test_every_model_that_holds_more_back_says_why(self):
        for model in apps.get_models():
            if hasattr(model, 'WITHHELD_FROM_EXPORT'):
                with self.subTest(model=model.__name__):
                    self.assertGreater(len(model.WHY_WITHHELD), 40)
                    self.assertLessEqual(model.WITHHELD_FROM_EXPORT, {field.name for field in model._meta.concrete_fields})

    def test_erasure_deletes_anonymizes_and_retains_with_legal_basis(self):
        plan = plan_or_execute_erasure('person@uni.ac.ke', execute=True)
        self.assertTrue(plan.executed)
        self.assertFalse(Inquiry.objects.filter(email='person@uni.ac.ke').exists())
        self.assertFalse(ApplicationDocument.objects.exists())
        self.person.refresh_from_db()
        self.assertFalse(self.person.is_active)
        self.assertTrue(self.person.email.endswith('@erased.invalid'))
        self.assertFalse(self.person.has_usable_password())
        self.app.refresh_from_db()
        self.assertEqual(self.app.full_legal_name, 'Erased applicant')
        tx = PaymentTransaction.objects.get(reference='MLT-PAY-DSR')  # kept for tax law, contact address removed
        self.assertTrue(tx.payer_email.endswith('@erased.invalid'))
        self.assertIn('Payments and invoices', plan.retain)

    def test_staff_cannot_be_erased_through_self_service(self):
        plan = plan_or_execute_erasure('dpo@multitionhealth.com', execute=True)
        self.assertFalse(plan.executed)
        self.assertTrue(plan.blocked_reason)
        self.assertTrue(User.objects.get(pk=self.officer.pk).is_active)

    def test_officer_workflow_requires_identity_check_and_typed_confirmation(self):
        self.client.force_login(self.officer)
        self.client.post(reverse('security_ops:dsr_list'), {'subject_email': 'person@uni.ac.ke', 'request_type': 'erasure'})
        dsr = DataSubjectRequest.objects.get()
        self.assertEqual((dsr.due_at - dsr.received_at).days, 7)
        url = reverse('security_ops:dsr_detail', kwargs={'pk': dsr.pk})

        self.client.post(url, {'action': 'execute_erasure', 'confirm_email': 'person@uni.ac.ke'})
        self.assertTrue(User.objects.get(pk=self.person.pk).is_active)  # identity not yet verified

        self.client.post(url, {'action': 'verify_identity', 'notes': 'Replied from the address with application number.'})
        self.client.post(url, {'action': 'execute_erasure', 'confirm_email': 'wrong@x.org'})
        self.assertTrue(User.objects.get(pk=self.person.pk).is_active)  # confirmation mismatch

        self.client.post(url, {'action': 'execute_erasure', 'confirm_email': 'person@uni.ac.ke'})
        dsr.refresh_from_db()
        self.assertEqual(dsr.status, DataSubjectRequest.Status.COMPLETED)
        self.assertFalse(User.objects.get(pk=self.person.pk).is_active)

    def test_export_download_is_permission_checked(self):
        dsr = DataSubjectRequest.objects.create(request_type='access', subject_email='person@uni.ac.ke', status='identity_verified')
        self.client.force_login(self.officer)
        self.client.post(reverse('security_ops:dsr_detail', kwargs={'pk': dsr.pk}), {'action': 'generate_export'})
        dsr.refresh_from_db()
        self.assertEqual(len(dsr.export_sha256), 64)
        self.assertEqual(self.client.get(reverse('security_ops:dsr_export_download', kwargs={'pk': dsr.pk})).status_code, 200)
        self.client.force_login(make_user('random@example.org'))
        self.assertNotEqual(self.client.get(reverse('security_ops:dsr_export_download', kwargs={'pk': dsr.pk})).status_code, 200)


class RetentionTests(TempMediaMixin, TestCase):
    def test_expired_personal_data_is_removed_and_recent_data_kept(self):
        old = Inquiry.objects.create(full_name='Old', email='old@x.org', subject='s', message='m')
        new = Inquiry.objects.create(full_name='New', email='new@x.org', subject='s', message='m')
        Inquiry.objects.filter(pk=old.pk).update(created_at=timezone.now() - timedelta(days=800))

        expired_applicant = Applicant.objects.create(full_name='Gone', email='g@x.org', retention_until=timezone.localdate() - timedelta(days=1))
        hired = Applicant.objects.create(full_name='Hired', email='h@x.org', stage=Applicant.Stage.HIRED, retention_until=timezone.localdate() - timedelta(days=1))

        call = ResearchCall.objects.create(slug='c', title='Call', description='d')
        rejected = ResearcherApplication.objects.create(
            call=call, full_name='R', email='r@x.org', affiliation='U', research_interests='x', stage=ResearcherApplication.Stage.REJECTED
        )
        ResearcherApplication.objects.filter(pk=rejected.pk).update(updated_at=timezone.now() - timedelta(days=400))

        _, _, opp = make_internship_setup()
        app = make_application(opp, make_user('closed@uni.ac.ke'), status=InternshipApplication.Status.REJECTED)
        doc = ApplicationDocument.objects.create(application=app, category='cv', file=ContentFile(b'cv', name='cv.pdf'))
        doc_path = Path(doc.file.path)
        InternshipApplication.objects.filter(pk=app.pk).update(updated_at=timezone.now() - timedelta(days=400))

        preview = apply_retention(dry_run=True)
        self.assertEqual(preview['inquiries_deleted'], 1)
        self.assertTrue(Inquiry.objects.filter(pk=old.pk).exists())

        apply_retention()
        self.assertFalse(Inquiry.objects.filter(pk=old.pk).exists())
        self.assertTrue(Inquiry.objects.filter(pk=new.pk).exists())
        self.assertFalse(Applicant.objects.filter(pk=expired_applicant.pk).exists())
        self.assertTrue(Applicant.objects.filter(pk=hired.pk).exists())
        self.assertFalse(ResearcherApplication.objects.filter(pk=rejected.pk).exists())
        app.refresh_from_db()
        self.assertEqual(app.full_legal_name, 'Retention-expired applicant')
        self.assertEqual(app.fee_amount, Decimal('10.00'))  # financial fields kept
        self.assertFalse(doc_path.exists())


class FakeS3:
    """Minimal in-memory stand-in for the boto3 S3 client calls the off-site module uses."""

    def __init__(self):
        self.objects: dict[str, dict] = {}

    def put_object(self, Bucket, Key, Body, ContentType='', Metadata=None):
        self.objects[Key] = {'Body': bytes(Body), 'Metadata': dict(Metadata or {}), 'LastModified': timezone.now()}

    def head_object(self, Bucket, Key):
        return {'ContentLength': len(self.objects[Key]['Body'])}

    def get_object(self, Bucket, Key):
        obj = self.objects[Key]
        return {'Body': io.BytesIO(obj['Body']), 'Metadata': obj['Metadata'], 'LastModified': obj['LastModified']}

    def delete_object(self, Bucket, Key):
        self.objects.pop(Key, None)

    def list_objects_v2(self, Bucket, Prefix, ContinuationToken=None):
        items = [{'Key': k, 'Size': len(v['Body']), 'LastModified': v['LastModified']} for k, v in self.objects.items() if k.startswith(Prefix)]
        return {'Contents': items, 'IsTruncated': False}


@override_settings(OFFSITE_BACKUP_BUCKET='dr-bucket', OFFSITE_BACKUP_PREFIX='test', OFFSITE_BACKUP_RETENTION_COUNT=1)
class OffsiteBackupTests(TempMediaMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.s3 = FakeS3()

    def test_snapshot_round_trip_and_verification(self):
        from security_ops.recovery import create_encrypted_backup, verify_backup_snapshot

        snap = create_encrypted_backup(label='dr-test', apps=['website'])
        key = offsite.push_snapshot(snap, client=self.s3)
        snap.refresh_from_db()
        self.assertEqual(snap.offsite_key, key)
        self.assertIn('plaintext-sha256', self.s3.objects[key]['Metadata'])

        Path(snap.file_path).unlink()  # simulate losing the server's disk
        BackupSnapshot.objects.filter(pk=snap.pk).delete()
        pulled = offsite.pull_snapshot(key, client=self.s3)
        drill = verify_backup_snapshot(pulled)
        self.assertEqual(drill.outcome, 'passed')

    def test_media_is_encrypted_incremental_and_restorable(self):
        media = Path(self._media)
        (media / 'publishing').mkdir()
        (media / 'publishing' / 'paper.pdf').write_bytes(b'%PDF secret manuscript')
        (media / 'privacy_exports').mkdir()
        (media / 'privacy_exports' / 'x.zip').write_bytes(b'never leaves')

        first = offsite.sync_media(client=self.s3)
        self.assertEqual(first.uploaded, 1)
        self.assertFalse(any(b'secret manuscript' in o['Body'] for o in self.s3.objects.values()))
        self.assertFalse(any('privacy_exports' in k for k in self.s3.objects))
        self.assertEqual(offsite.sync_media(client=self.s3).uploaded, 0)  # nothing changed
        self.assertEqual(OffsiteMediaObject.objects.count(), 1)

        restore_dir = tempfile.mkdtemp(prefix='mlt-restore-')
        try:
            result = offsite.restore_media(restore_dir, client=self.s3)
            self.assertEqual(result['restored'], 1)
            self.assertEqual((Path(restore_dir) / 'publishing' / 'paper.pdf').read_bytes(), b'%PDF secret manuscript')
        finally:
            shutil.rmtree(restore_dir, ignore_errors=True)

    def test_remote_retention_prunes_old_snapshots(self):
        for name in ('20260101.mlt.enc', '20260102.mlt.enc', '20260103.mlt.enc'):
            self.s3.put_object(Bucket='dr-bucket', Key=f'test/db/{name}', Body=b'x')
        self.assertEqual(offsite.prune_remote_snapshots(client=self.s3), 2)
        self.assertEqual([o['key'] for o in offsite.list_remote_snapshots(client=self.s3)], ['test/db/20260103.mlt.enc'])

    @override_settings(OFFSITE_BACKUP_BUCKET='')
    def test_not_configured_is_reported_not_crashing(self):
        self.assertIn('skipped', offsite.run_offsite_backup())
