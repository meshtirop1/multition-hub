"""Who can restore a backup, and what a restore leaves as it is now."""

import shutil
import tempfile
from datetime import timedelta

from django.contrib.admin.models import DELETION, LogEntry
from django.contrib.contenttypes.models import ContentType
from django.core.cache import cache
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import AuditEvent, Role, User, UserRoleAssignment
from accounts.role_services import end_grant, grant_role
from accounts.totp import generate_base32_secret, get_totp_code
from multition.testing import make_user
from publishing.models import AuthorProfile, PublishingNotification
from security_ops.models import DataSubjectRequest, RecoveryDrillLog
from security_ops.privacy import plan_or_execute_erasure
from security_ops.recovery import create_encrypted_backup, restore_backup_snapshot
from website.models import Inquiry


@override_settings(
    MULTITION_DATA_ENCRYPTION_KEY='test-data-key-material-for-unit-tests-only-0001',
    MULTITION_BACKUP_ENCRYPTION_KEY='test-backup-key-material-for-unit-tests-only-0001',
)
class RestoreCase(TestCase):
    def setUp(self):
        folder = tempfile.mkdtemp(prefix='mlt-restore-rules-')
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        self.enterContext(override_settings(BACKUP_STORAGE_DIR=folder))
        cache.clear()
        self.addCleanup(cache.clear)
        self.role = Role.objects.create(slug='helper', name='Helper', can_view_audit_logs=True)

    def restore(self, snapshot):
        log = restore_backup_snapshot(snapshot, create_safety_backup=False)
        self.assertEqual(log.outcome, RecoveryDrillLog.Outcome.PASSED, log.summary)
        return log


class WhoCanRestoreTests(RestoreCase):
    def setUp(self):
        super().setUp()
        self.snapshot = create_encrypted_backup(label='old')
        self.address = reverse('security_ops:restore_backup', args=[self.snapshot.pk])

    def person(self, enrolled=True, **rights):
        secret = generate_base32_secret() if enrolled else ''
        person = make_user(mfa_enabled=enrolled, totp_secret=secret)
        role = Role.objects.create(slug=f'r{person.pk}', name=f'R {person.pk}', can_view_audit_logs=True, **rights)
        UserRoleAssignment.objects.create(user=person, role=role)
        self.client.force_login(person)
        return person

    def send(self, code):
        return self.client.post(self.address, {'confirmation': 'RESTORE old', 'code': code}, follow=True)

    def restored(self):
        return RecoveryDrillLog.objects.filter(operation=RecoveryDrillLog.OperationType.RESTORE).exists()

    def test_seeing_the_audit_log_is_not_enough(self):
        person = self.person()
        self.assertNotContains(self.client.get(reverse('security_ops:recovery_vault')), 'RESTORE old')
        self.assertEqual(self.send(get_totp_code(person.totp_secret)).status_code, 403)
        self.assertFalse(self.restored())

    def test_it_needs_a_new_code(self):
        person = self.person(can_restore_backups=True)
        self.assertContains(self.client.get(reverse('security_ops:recovery_vault')), 'RESTORE old')
        for code in ('', '12345', 'abcdef'):
            self.assertContains(self.send(code), 'authenticator app is not correct')
        self.assertFalse(self.restored())
        self.assertEqual(AuditEvent.objects.filter(action='security.recovery.refused').count(), 3)
        self.assertContains(self.send(get_totp_code(person.totp_secret)), 'COMPLETED')
        self.assertTrue(self.restored())

    def test_a_code_that_was_used_does_not_restore(self):
        person = self.person(can_restore_backups=True)
        code = get_totp_code(person.totp_secret)
        self.client.logout()
        self.client.post(reverse('accounts:login'), {'email': person.email, 'password': 'StrongPass!2026x'})
        self.client.post(reverse('accounts:mfa_verify'), {'code': code})
        self.assertContains(self.send(code), 'already used')
        self.assertFalse(self.restored())
        cache.clear()  # As after two minutes.
        self.assertContains(self.send(code), 'COMPLETED')
        self.assertContains(self.send(code), 'already used')
        self.assertEqual(RecoveryDrillLog.objects.filter(operation=RecoveryDrillLog.OperationType.RESTORE).count(), 1)

    def test_tries_are_limited(self):
        person = self.person(can_restore_backups=True)
        for _ in range(5):
            self.send('')
        self.assertContains(self.send(get_totp_code(person.totp_secret)), 'Too many tries')
        self.assertFalse(self.restored())

    def test_an_account_without_an_app_cannot_restore(self):
        self.person(enrolled=False, can_restore_backups=True)
        self.assertContains(self.send('000000'), 'set up an authenticator app')
        self.assertFalse(self.restored())

    def test_only_the_super_administrator_role_has_the_right(self):
        call_command('seed_multition', verbosity=0)
        self.assertEqual(
            list(Role.objects.filter(can_restore_backups=True).values_list('slug', flat=True)), ['super-administrator']
        )


class WhatStaysTests(RestoreCase):
    def test_closed_accounts_and_ended_roles_stay_so(self):
        gone, deleted, lost = make_user(is_staff=True, is_superuser=True), make_user(), make_user()
        for person in (gone, deleted, lost):
            grant_role(person, 'helper')
        snapshot = create_encrypted_backup(label='old')

        User.objects.filter(pk=gone.pk).update(is_active=False, is_staff=False, is_superuser=False, full_name='Changed')
        end_grant(gone.role_assignments.get())
        LogEntry.objects.create(
            user=make_user(), content_type=ContentType.objects.get_for_model(User), object_id=str(deleted.pk),
            object_repr='x', action_flag=DELETION,
        )
        User.objects.filter(pk__in=[deleted.pk, lost.pk]).delete()
        self.restore(snapshot)

        for person in (gone, deleted):
            person = User.objects.get(pk=person.pk)
            self.assertFalse(person.is_active or person.is_staff or person.is_superuser)
            self.assertFalse(person.active_roles.exists())
        self.assertNotEqual(User.objects.get(pk=gone.pk).full_name, 'Changed', 'Everything else comes back.')
        back = User.objects.get(pk=lost.pk)
        self.assertTrue(back.is_active and back.active_roles.exists(), 'A row that was lost comes back whole.')

    def test_a_restore_gives_no_right_that_was_taken_away_or_never_given(self):
        person = make_user()
        grant = grant_role(person, 'helper', ends_at=timezone.now() + timedelta(days=9))
        snapshot = create_encrypted_backup(label='old')
        Role.objects.filter(pk=self.role.pk).update(can_view_audit_logs=False)
        UserRoleAssignment.objects.filter(pk=grant.pk).update(ends_at=timezone.now() - timedelta(minutes=1))
        self.restore(snapshot)
        self.role.refresh_from_db()
        self.assertFalse(self.role.can_view_audit_logs)
        self.assertFalse(User.objects.get(pk=person.pk).active_roles.exists())

    def test_the_way_people_sign_in_stays(self):
        person = make_user()
        snapshot = create_encrypted_backup(label='old')
        person.set_password('A new password 2026!')
        person.mfa_enabled, person.totp_secret = True, generate_base32_secret()
        person.save()
        self.restore(snapshot)
        person.refresh_from_db()
        self.assertTrue(person.check_password('A new password 2026!') and person.has_totp_enrolled)

    def test_erased_people_stay_erased(self):
        person = make_user('erased@example.org', full_name='Erin Erased')
        for address in ('erased@example.org', 'visitor@example.org', 'back@example.org'):
            Inquiry.objects.create(full_name='Erin Erased', email=address, subject='Hi', message='Hello')
        # Records that belong to the account name it by its address in the backup.
        AuthorProfile.objects.create(user=person, affiliation='Erin Institute', country='Kenya')
        PublishingNotification.objects.create(recipient=person, subject='To Erin', body='Hello')
        grant_role(person, 'helper')
        end_grant(person.role_assignments.get())
        snapshot = create_encrypted_backup(label='old')
        requests = {}
        for address in ('erased@example.org', 'visitor@example.org', 'back@example.org'):
            plan_or_execute_erasure(address, execute=True)
            requests[address] = DataSubjectRequest.objects.create(
                request_type='erasure', subject_email=address, status='completed', completed_at=timezone.now()
            )
        self.assertFalse(Inquiry.objects.exists())
        Inquiry.objects.create(full_name='Erin', email='back@example.org', subject='New', message='Hello again')

        log = self.restore(snapshot)
        person.refresh_from_db()
        self.assertTrue(person.email.endswith('@erased.invalid'))
        self.assertEqual((person.full_name, person.is_active), ('Erased user', False))
        self.assertFalse(Inquiry.objects.filter(email__in=['erased@example.org', 'visitor@example.org']).exists())
        self.assertEqual(AuthorProfile.objects.get(user=person).affiliation, '')
        self.assertFalse(PublishingNotification.objects.exists())
        # Somebody who wrote again after the erasure has new records too, so a person decides about these.
        self.assertEqual(Inquiry.objects.filter(email='back@example.org').count(), 2)
        self.assertIn(requests['back@example.org'].reference, log.summary)
        self.assertNotIn('example.org', log.summary)

    def erase(self, address, **options):
        """What the pages do: erase, and keep the request with the summary."""
        plan = plan_or_execute_erasure(address, execute=True, **options)
        return DataSubjectRequest.objects.create(
            request_type='erasure', subject_email=address, status='completed', completed_at=timezone.now(),
            erasure_summary=plan.as_dict(),
        )

    def unconfirmed(self, address='shared@example.org'):
        """An account under an address that it never confirmed, and a letter that somebody else wrote from there."""
        person = make_user(address, full_name='Una Unconfirmed', email_verified_at=None)
        self.assertFalse(person.is_email_verified)
        AuthorProfile.objects.create(user=person, affiliation='Una Institute')
        PublishingNotification.objects.create(recipient=person, subject='To Una', body='Hello')
        Inquiry.objects.create(full_name='Real Owner', email=address, subject='Hi', message='Hello')
        return person

    def test_only_the_account_is_erased_again_when_the_address_was_never_confirmed(self):
        person = self.unconfirmed()
        snapshot = create_encrypted_backup(label='old')
        request = self.erase('shared@example.org', only_account=True)
        self.assertTrue(request.erasure_summary['only_account'])
        Inquiry.objects.all().delete()  # Lost, so the backup has to bring it back.

        log = self.restore(snapshot)
        person.refresh_from_db()
        self.assertTrue(person.email.endswith('@erased.invalid') and not person.is_active)
        self.assertEqual(person.full_name, 'Erased user')
        self.assertEqual(AuthorProfile.objects.get(user=person).affiliation, '')
        self.assertFalse(PublishingNotification.objects.exists())
        self.assertEqual(Inquiry.objects.get().full_name, 'Real Owner')
        self.assertNotIn('Check these', log.summary)

    def test_an_account_that_is_gone_is_erased_again_too(self):
        person = self.unconfirmed()
        snapshot = create_encrypted_backup(label='old')
        self.erase('shared@example.org', only_account=True)
        User.objects.filter(pk=person.pk).delete()
        self.restore(snapshot)
        back = User.objects.get(pk=person.pk)
        self.assertEqual((back.full_name, back.is_active), ('Erased user', False))
        self.assertEqual(Inquiry.objects.count(), 1)

    def test_a_complete_erasure_of_the_same_address_counts(self):
        self.unconfirmed()
        snapshot = create_encrypted_backup(label='old')
        self.erase('shared@example.org', only_account=True)
        self.erase('shared@example.org')
        self.erase('shared@example.org', only_account=True)
        self.assertFalse(Inquiry.objects.exists())
        self.restore(snapshot)
        self.assertFalse(Inquiry.objects.exists())

    def test_the_later_owner_of_the_address_keeps_the_account(self):
        self.unconfirmed()
        self.erase('shared@example.org', only_account=True)
        owner = make_user('shared@example.org', full_name='Real Owner', email_verified_at=timezone.now())
        snapshot = create_encrypted_backup(label='old')
        User.objects.filter(pk=owner.pk).delete()
        log = self.restore(snapshot)
        owner = User.objects.get(pk=owner.pk)
        self.assertEqual((owner.full_name, owner.is_active), ('Real Owner', True))
        self.assertIn('Check these', log.summary)

    def test_an_old_address_that_was_never_confirmed_is_not_erased(self):
        person = self.unconfirmed()
        snapshot = create_encrypted_backup(label='old')
        User.objects.filter(pk=person.pk).update(email='own@example.org', email_verified_at=timezone.now())
        self.erase('own@example.org')
        self.restore(snapshot)
        self.assertEqual(User.objects.get(pk=person.pk).full_name, 'Erased user')
        self.assertEqual(Inquiry.objects.count(), 1)
