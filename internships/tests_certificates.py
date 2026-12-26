"""Certificates for many interns at once."""

import io
import shutil
import tempfile
import uuid
import zipfile
from datetime import date, timedelta
from unittest import mock

from django.core import mail
from django.core.exceptions import ValidationError
from django.db import IntegrityError, connection, transaction
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from django.utils.formats import date_format

from accounts.models import AuditEvent
from internships.models import (
    CertificateBatch,
    CertificateBatchItem,
    CertificateTemplate,
    InternshipEnrollment,
    InternshipProfile,
    IssuedCertificate,
)
from internships.services import certificate_batches as service
from internships.services.workflows import issue_official_certificate, revoke_certificate
from internships.tasks import issue_batch_certificate
from multition.certificates import batches
from multition.testing import make_internship_setup, make_user
from security_ops.privacy import collect_personal_data, plan_or_execute_erasure

Line = CertificateBatchItem.Status
LIST = reverse('internships:bulk_certificates')


class CertificatesSetUp(TestCase):
    @classmethod
    def setUpClass(cls):
        media = tempfile.mkdtemp()
        cls.addClassCleanup(shutil.rmtree, media, ignore_errors=True)
        cls.enterClassContext(override_settings(MEDIA_ROOT=media, SITE_BASE_URL='https://example.test'))
        super().setUpClass()

    @classmethod
    def setUpTestData(cls):
        cls.department, cls.program, _ = make_internship_setup()
        cls.template = CertificateTemplate.objects.create(name='Main', is_default=True)
        cls.boss = make_user(full_name='Boss')
        InternshipProfile.objects.create(user=cls.boss, is_coordinator=True)
        cls.jane, cls.omar = cls.make_intern('Jane Doe'), cls.make_intern('Omar Ali')

    @classmethod
    def make_intern(cls, name, *, status=InternshipEnrollment.Status.ALUMNI, approved=True, **extra):
        return InternshipEnrollment.objects.create(
            intern=make_user(full_name=name), title='Data intern', department=extra.pop('department', cls.department),
            program=extra.pop('program', cls.program), status=status, start_date=date(2026, 1, 5),
            actual_end_date=extra.pop('actual_end_date', date(2026, 6, 5)),
            completion_approved_at=timezone.now() if approved else None, **extra,
        )

    def start(self, *people, replace_valid=False, batch_id=None, run=True):
        with self.captureOnCommitCallbacks(execute=run):
            return service.start_batch(
                batch_id or uuid.uuid4(), [str(person.pk) for person in people], certificate_type='completion',
                template=self.template, replace_valid=replace_valid, by=self.boss,
            )

    def lines(self, batch):
        return {item.enrollment_id: item for item in batch.items.select_related('certificate')}


class WorkTests(CertificatesSetUp):
    def test_everybody_who_may_gets_one_and_the_others_hear_why(self):
        had = issue_official_certificate(enrollment=self.omar, issued_by=self.boss)
        working = self.make_intern('Still Working', status=InternshipEnrollment.Status.ACTIVE, approved=False)
        nameless = self.make_intern('')
        batch = self.start(self.jane, self.omar, working, nameless)
        lines = self.lines(batch)
        self.assertEqual(lines[self.jane.pk].status, Line.ISSUED)
        certificate = lines[self.jane.pk].certificate
        self.assertEqual((certificate.recipient_full_name, certificate.issued_by), ('Jane Doe', self.boss))
        self.assertTrue(certificate.pdf_file.read().startswith(b'%PDF'))
        self.assertEqual({lines[person.pk].status for person in (self.omar, working, nameless)}, {Line.LEFT_OUT})
        self.assertIn('valid certificate already', lines[self.omar.pk].message)
        self.assertIn('not approved', lines[working.pk].message)
        self.assertIn('no name', lines[nameless.pk].message)
        had.refresh_from_db()
        self.assertEqual(had.status, IssuedCertificate.Status.VALID)

    def test_a_valid_certificate_is_replaced_only_on_purpose(self):
        old = issue_official_certificate(enrollment=self.jane, issued_by=self.boss)
        batch = self.start(self.jane, replace_valid=True)
        old.refresh_from_db()
        self.assertEqual(old.status, IssuedCertificate.Status.SUPERSEDED)
        self.assertEqual(self.lines(batch)[self.jane.pk].certificate.version_number, 2)
        with self.assertRaises(ValidationError):
            issue_official_certificate(enrollment=self.jane, issued_by=self.boss, replace_valid=False)

    def test_a_certificate_issued_after_the_preview_is_not_doubled(self):
        batch = self.start(self.jane, run=False)
        issue_official_certificate(enrollment=self.jane, issued_by=self.boss)
        line = batch.items.get()
        self.assertEqual(issue_batch_certificate(str(line.pk)), Line.LEFT_OUT)
        self.assertEqual(IssuedCertificate.objects.count(), 1)

    def test_a_task_that_runs_twice_and_a_second_click_issue_once(self):
        batch = self.start(self.jane, replace_valid=True)
        again = self.start(self.jane, replace_valid=True, batch_id=batch.pk)
        self.assertEqual(again, batch)
        self.assertEqual(issue_batch_certificate(str(batch.items.get().pk)), Line.ISSUED)
        self.assertEqual(IssuedCertificate.objects.count(), 1)

    def test_one_failure_stops_nobody_else_and_can_be_tried_again(self):
        real = service.issue_official_certificate

        def broken(**how):
            if how['enrollment'].pk == self.jane.pk:
                raise RuntimeError('disk full at /srv/secret')
            return real(**how)

        with mock.patch.object(service, 'issue_official_certificate', broken), self.assertLogs(batches.logger):
            batch = self.start(self.jane, self.omar)
        lines = self.lines(batch)
        self.assertEqual((lines[self.jane.pk].status, lines[self.omar.pk].status), (Line.FAILED, Line.ISSUED))
        self.assertNotIn('secret', lines[self.jane.pk].message)
        with self.captureOnCommitCallbacks(execute=True):
            service.try_again(batch, by=self.boss)
        self.assertEqual({line.status for line in self.lines(batch).values()}, {Line.ISSUED})
        self.assertEqual(IssuedCertificate.objects.count(), 2)

    def test_nothing_is_left_behind_when_the_line_cannot_be_saved(self):
        batch = self.start(self.jane, run=False)
        with (
            mock.patch.object(CertificateBatchItem, 'save', side_effect=RuntimeError), self.assertLogs(batches.logger),
        ):
            issue_batch_certificate(str(batch.items.get().pk))
        self.assertFalse(IssuedCertificate.objects.exists())

    def test_who_lost_the_right_meanwhile_issues_nothing(self):
        batch = self.start(self.jane, run=False)
        InternshipProfile.objects.filter(user=self.boss).update(is_coordinator=False)
        self.assertEqual(issue_batch_certificate(str(batch.items.get().pk)), Line.LEFT_OUT)
        self.assertFalse(IssuedCertificate.objects.exists())

    def test_the_size_has_a_limit(self):
        with self.assertRaises(ValidationError):
            self.start()
        with mock.patch.object(batches, 'MAX_IN_ONE_BATCH', 1), self.assertRaises(ValidationError):
            self.start(self.jane, self.omar)
        with self.assertRaises(ValidationError):
            service.chosen_interns([str(uuid.uuid4())])
        self.assertFalse(CertificateBatch.objects.exists())


class IssueTests(CertificatesSetUp):
    def issue(self, person=None, **extra):
        return issue_official_certificate(enrollment=person or self.jane, issued_by=self.boss, **extra)

    def test_a_number_is_too_long_to_guess_and_a_used_one_is_not_given_twice(self):
        first = self.issue()
        self.assertRegex(first.certificate_number, r'^MHT-CERT(-[0-9A-HJKMNP-TV-Z]{5}){4}$')
        free = 'MHT-CERT-AAAAA-AAAAA-AAAAA-AAAAA'
        with mock.patch('internships.models.new_intern_number', side_effect=[first.certificate_number, free]):
            self.assertEqual(self.issue(self.omar).certificate_number, free)
        # Another problem is not taken for a used number.
        with mock.patch('internships.models.new_intern_number', return_value='MHT-CERT-B') as asked:
            with self.assertRaises(IntegrityError), transaction.atomic():
                IssuedCertificate.objects.create(enrollment=self.jane, template=self.template, issued_by=self.boss)
            self.assertEqual(asked.call_count, 1)

    def test_a_short_number_from_earlier_is_still_known(self):
        certificate = self.issue()
        IssuedCertificate.objects.filter(pk=certificate.pk).update(certificate_number='MHT-CERT-2025-A1B2C3')
        page = self.client.get(reverse('internships:verify_certificate'), {'certificate_number': 'mht-cert-2025-a1b2c3'}, follow=True)
        self.assertContains(page, 'Jane Doe')

    def test_what_cannot_be_printed_is_refused(self):
        with self.assertRaisesMessage(ValidationError, 'title'):
            self.issue(custom_title='Data\x07intern')
        for name in ('Jane\x07Doe', '\u5f20\u4f1f'):
            type(self.jane.intern).objects.filter(pk=self.jane.intern_id).update(full_name=name)
            self.jane.intern.refresh_from_db()
            with self.assertRaisesMessage(ValidationError, 'name has letters'):
                self.issue()
        self.assertFalse(IssuedCertificate.objects.exists())

    def test_a_type_or_a_template_that_is_not_offered_is_refused(self):
        old = CertificateTemplate.objects.create(name='Old', is_active=False)
        for how in ({'certificate_type': 'nonsense'}, {'template': old}):
            with self.subTest(how), self.assertRaises(ValidationError):
                self.issue(**how)
        self.client.force_login(self.boss)
        address = reverse('internships:admin_dashboard')
        for how in ({'certificate_type': 'nonsense'}, {'template_id': old.pk}):
            with self.subTest(how):
                self.client.post(address, {'action': 'issue_certificate', 'enrollment_id': self.jane.pk, **how})
                self.assertFalse(IssuedCertificate.objects.exists())
        self.client.post(address, {'action': 'issue_certificate', 'enrollment_id': self.jane.pk, 'template_id': self.template.pk})
        self.assertTrue(IssuedCertificate.objects.exists())

    def test_wording_with_an_unknown_placeholder_is_explained(self):
        for wording in ('For {somebody}', 'For {recipient_name', 'For {0}', 'For {recipient_name.nothing}'):
            CertificateTemplate.objects.filter(pk=self.template.pk).update(body_wording_template=wording)
            with self.subTest(wording), self.assertRaisesMessage(ValidationError, 'wording of the template'):
                self.issue()
        self.assertFalse(IssuedCertificate.objects.exists())

    def test_the_completion_is_checked_again_on_the_saved_row(self):
        seen_before = InternshipEnrollment.objects.get(pk=self.jane.pk)
        InternshipEnrollment.objects.filter(pk=self.jane.pk).update(
            status=InternshipEnrollment.Status.TERMINATED, completion_approved_at=None
        )
        with self.assertRaisesMessage(ValidationError, 'completion approval'):
            self.issue(seen_before)

    def test_the_intern_is_told_once_the_certificate_is_saved(self):
        with self.captureOnCommitCallbacks(execute=True):
            certificate = self.issue()
            self.assertEqual(mail.outbox, [])
        self.assertIn(certificate.certificate_number, mail.outbox[0].body)

    def test_the_list_of_somebody_else_is_not_mistaken_for_the_own_one(self):
        batch = self.start(self.jane)
        colleague = make_user()
        InternshipProfile.objects.create(user=colleague, is_coordinator=True)
        with self.assertRaisesMessage(ValidationError, 'started already'):
            service.start_batch(
                batch.pk, [str(self.omar.pk)], certificate_type='completion', template=self.template, replace_valid=False,
                by=colleague,
            )

    def test_a_second_click_sends_nothing_twice(self):
        batch = self.start(self.jane, run=False)
        CertificateBatch.objects.update(created_at=timezone.now() - timedelta(minutes=5))
        batch.refresh_from_db()
        self.client.force_login(self.boss)
        address = reverse('internships:certificate_batch', args=[batch.pk])
        with mock.patch.object(issue_batch_certificate, 'delay') as sent, self.captureOnCommitCallbacks(execute=True):
            for _ in range(3):
                self.client.post(address)
        self.assertEqual(sent.call_count, 1)


class WhoGetsOneTests(CertificatesSetUp):
    """The same rules for one certificate, for a list and for a list that is tried again."""

    def setUp(self):
        # A coordinator who was an intern before.
        self.own = self.make_intern('Boss Before')
        InternshipEnrollment.objects.filter(pk=self.own.pk).update(intern=self.boss)
        self.own.refresh_from_db()
        self.colleague = make_user(full_name='Colleague')
        InternshipProfile.objects.create(user=self.colleague, is_coordinator=True, is_director=True)

    def test_nobody_issues_their_own(self):
        with self.assertRaisesMessage(ValidationError, 'Somebody else must issue'):
            issue_official_certificate(enrollment=self.own, issued_by=self.boss)
        line = self.lines(self.start(self.own, self.jane))[self.own.pk]
        self.assertEqual(line.status, Line.LEFT_OUT)
        self.assertIn('This is you', line.message)
        self.assertEqual(IssuedCertificate.objects.get().enrollment, self.jane)
        self.assertTrue(issue_official_certificate(enrollment=self.own, issued_by=self.colleague))

    def test_a_closed_account_and_one_without_a_name_get_none(self):
        for change, words in (({'is_active': False}, 'closed'), ({'is_active': True, 'full_name': ' '}, 'no name')):
            type(self.boss).objects.filter(pk=self.jane.intern_id).update(**change)
            with self.subTest(words), self.assertRaisesMessage(ValidationError, words):
                issue_official_certificate(enrollment=self.jane, issued_by=self.boss)
        self.assertFalse(IssuedCertificate.objects.exists())

    def test_nobody_revokes_their_own_and_only_a_valid_one_is_revoked(self):
        old = issue_official_certificate(enrollment=self.own, issued_by=self.colleague)
        with self.assertRaisesMessage(ValidationError, 'Somebody else must revoke'):
            revoke_certificate(certificate=old, actor=self.boss, reason='A private matter')
        new = issue_official_certificate(enrollment=self.own, issued_by=self.colleague)
        # ``old`` still says that it is valid. The saved row counts.
        with self.assertRaisesMessage(ValidationError, 'not valid any more'):
            revoke_certificate(certificate=old, actor=self.colleague, reason='A private matter')
        revoke_certificate(certificate=new, actor=self.colleague, reason='The first reason')
        with self.assertRaisesMessage(ValidationError, 'not valid any more'):
            revoke_certificate(certificate=new, actor=self.colleague, reason='Another reason')
        old.refresh_from_db()
        new.refresh_from_db()
        self.assertEqual((old.status, new.revocation_reason), ('superseded', 'The first reason'))

    def test_only_who_started_a_list_tries_it_again(self):
        batch = self.start(self.jane, run=False)
        batch.items.update(status=Line.FAILED)
        address = reverse('internships:certificate_batch', args=[batch.pk])
        for person, offered, status in ((self.colleague, False, Line.FAILED), (self.boss, True, Line.ISSUED)):
            self.client.force_login(person)
            with self.subTest(person=person.full_name):
                self.assertEqual(self.client.get(address).context['may_try_again'], offered)
                with self.captureOnCommitCallbacks(execute=True):
                    self.client.post(address)
                self.assertEqual(batch.items.get().status, status)

    def test_the_admin_only_shows_certificates(self):
        certificate = issue_official_certificate(enrollment=self.jane, issued_by=self.boss)
        self.client.force_login(make_user(is_staff=True, is_superuser=True))
        page = reverse('admin:internships_issuedcertificate_change', args=[certificate.pk])
        self.assertContains(self.client.get(page), certificate.certificate_number)
        for address in (
            page, reverse('admin:internships_issuedcertificate_add'),
            reverse('admin:internships_issuedcertificate_delete', args=[certificate.pk]),
        ):
            with self.subTest(address=address):
                self.assertEqual(self.client.post(address, {'status': 'revoked', 'post': 'yes'}).status_code, 403)
        certificate.refresh_from_db()
        self.assertEqual(certificate.status, IssuedCertificate.Status.VALID)


class NoLongerValidTests(CertificatesSetUp):
    """A certificate that was revoked or replaced: people learn that it existed, but nobody gets the file."""

    def setUp(self):
        batch = self.start(self.jane, self.omar)
        lines = self.lines(batch)
        self.revoked, self.replaced = lines[self.jane.pk].certificate, lines[self.omar.pk].certificate
        revoke_certificate(certificate=self.revoked, actor=self.boss, reason='A private matter')
        self.newer = issue_official_certificate(enrollment=self.omar, issued_by=self.boss)
        self.batch_page = reverse('internships:certificate_batch', args=[batch.pk])

    def pdf(self, certificate):
        return reverse('internships:download_certificate_pdf', args=[certificate.certificate_number])

    def test_only_a_valid_file_is_handed_out_and_no_cache_keeps_it(self):
        for person in (self.boss, self.omar.intern):
            self.client.force_login(person)
            answer = self.client.get(self.pdf(self.newer))
            self.assertEqual(answer.status_code, 200)
            self.assertLessEqual({'private', 'no-store'}, set(answer['Cache-Control'].split(', ')))
            # Reading to the end closes the file. close() would also end the PostgreSQL connection of the test.
            self.assertTrue(b''.join(answer.streaming_content).startswith(b'%PDF'))
            self.assertEqual(self.client.get(self.pdf(self.replaced)).status_code, 404)
        self.assertEqual(self.client.get(self.pdf(self.revoked)).status_code, 403)
        self.client.force_login(self.jane.intern)
        self.assertEqual(self.client.get(self.pdf(self.revoked)).status_code, 404)

    def test_the_pages_show_the_certificate_without_a_link_to_the_file(self):
        for person, address, gone in (
            (self.boss, self.batch_page, (self.revoked, self.replaced)),
            (self.boss, reverse('internships:admin_dashboard'), (self.revoked, self.replaced)),
            (self.jane.intern, reverse('internships:intern_dashboard'), (self.revoked,)),
            (self.omar.intern, reverse('internships:intern_dashboard'), (self.replaced,)),
        ):
            self.client.force_login(person)
            page = self.client.get(address)
            for certificate in gone:
                with self.subTest(address=address, status=certificate.status):
                    self.assertContains(page, certificate.certificate_number)
                    self.assertNotContains(page, self.pdf(certificate))
        self.assertContains(page, self.pdf(self.newer))

    def test_search_engines_leave_the_page_of_one_certificate_out(self):
        for certificate in (self.newer, self.revoked):
            page = self.client.get(certificate.get_verification_url())
            self.assertContains(page, '<meta name="robots" content="noindex, nofollow">')
            self.assertEqual(page['X-Robots-Tag'], 'noindex, nofollow')
        self.assertNotIn('X-Robots-Tag', self.client.get(reverse('internships:verify_certificate')))

    def test_only_the_intern_reads_the_reason(self):
        page = self.client.get(self.revoked.get_verification_url())
        self.assertContains(page, 'This certificate was revoked')
        self.revoked.refresh_from_db()
        self.assertContains(page, date_format(timezone.localtime(self.revoked.revoked_at), 'j F Y'))
        self.assertNotContains(page, 'A private matter')
        self.client.force_login(self.jane.intern)
        self.assertContains(self.client.get(reverse('internships:intern_dashboard')), 'A private matter')
        self.assertNotContains(self.client.get(self.revoked.get_verification_url()), 'A private matter')


class PageTests(CertificatesSetUp):
    def post(self, step, *people, **extra):
        return self.client.post(LIST, {
            'step': step, 'chosen': [str(person.pk) for person in people], 'certificate_type': 'completion',
            'template': str(self.template.pk), **extra,
        })

    def test_from_the_list_to_the_download(self):
        issue_official_certificate(enrollment=self.omar, issued_by=self.boss)
        self.client.force_login(self.boss)
        page = self.client.get(LIST)
        self.assertContains(page, 'Jane Doe')
        self.assertNotContains(page, 'Omar Ali')

        preview = self.post('preview', self.jane, self.omar)
        self.assertContains(preview, 'Gets a certificate (1)')
        self.assertContains(preview, 'Has a valid certificate already.')
        self.assertFalse(CertificateBatch.objects.exists())

        batch_id = dict(preview.context['hidden'])['batch_id']
        for _ in range(2):
            with self.captureOnCommitCallbacks(execute=True):
                answer = self.post('confirm', self.jane, self.omar, batch_id=batch_id)
        batch = CertificateBatch.objects.get()
        self.assertRedirects(answer, reverse('internships:certificate_batch', args=[batch.pk]))
        page = self.client.get(answer['Location'])
        self.assertContains(page, '1 issued, 1 left out, 0 failed, 0 waiting.')
        self.assertNotContains(page, 'http-equiv="refresh"')
        self.assertEqual(IssuedCertificate.objects.count(), 2)

        answer = self.client.get(reverse('internships:certificate_batch_zip', args=[batch.pk]))
        archive = zipfile.ZipFile(io.BytesIO(b''.join(answer.streaming_content)))
        number = batch.items.get(status=Line.ISSUED).certificate.certificate_number
        self.assertEqual(archive.namelist(), [f'jane-doe_{number}.pdf'])
        self.assertTrue(archive.read(archive.namelist()[0]).startswith(b'%PDF'))
        self.assertTrue(AuditEvent.objects.filter(action='internships.certificate_batch.downloaded').exists())

    def test_the_zip_leaves_out_what_was_revoked_and_says_what_is_missing(self):
        batch = self.start(self.jane, self.omar)
        lines = self.lines(batch)
        revoke_certificate(certificate=lines[self.jane.pk].certificate, actor=self.boss, reason='Wrong name')
        gone = lines[self.omar.pk].certificate
        gone.pdf_file.storage.delete(gone.pdf_file.name)
        self.client.force_login(self.boss)
        answer = self.client.get(reverse('internships:certificate_batch_zip', args=[batch.pk]))
        archive = zipfile.ZipFile(io.BytesIO(b''.join(answer.streaming_content)))
        self.assertEqual(archive.namelist(), ['MISSING.txt'])
        self.assertIn(gone.certificate_number, archive.read('MISSING.txt').decode())

    def test_filters(self):
        department, program, _ = make_internship_setup()
        later = self.make_intern('Later Person', department=department, program=program, actual_end_date=date(2026, 9, 1))
        self.client.force_login(self.boss)
        for query in (
            {'program': program.pk}, {'department': department.pk}, {'completed_from': '2026-08-01'},
            {'division': program.division_id, 'completed_from': '2026-08-01', 'completed_to': '2026-09-01'},
        ):
            with self.subTest(query):
                self.assertEqual([p['pk'] for p in self.client.get(LIST, query).context['people']], [later.pk])
        for text in ('abc', '9' * 40, '\u00e4'):
            page = self.client.get(LIST, {name: text for name in ('program', 'department', 'division', 'completed_from')})
            self.assertEqual(page.status_code, 200)

    def test_a_damaged_form_starts_nothing(self):
        self.client.force_login(self.boss)
        self.assertEqual(self.post('confirm', self.jane, batch_id='abc').status_code, 404)
        self.assertEqual(self.post('preview').status_code, 200)
        self.assertContains(self.client.post(LIST, {'step': 'preview', 'chosen': 'abc', 'certificate_type': 'completion', 'template': self.template.pk}), 'class="app-notice')
        self.assertFalse(CertificateBatch.objects.exists())

    def test_only_people_who_may_issue_get_in(self):
        batch = self.start(self.jane)
        supervisor = make_user()
        InternshipProfile.objects.create(user=supervisor, is_supervisor=True, is_recruitment_officer=True)
        addresses = (LIST, *(reverse(f'internships:{name}', args=[batch.pk]) for name in ('certificate_batch', 'certificate_batch_zip')))
        for user in (None, self.jane.intern, self.omar.intern, supervisor):
            self.client.logout()
            if user:
                self.client.force_login(user)
            for address in addresses:
                for ask in (self.client.get, self.client.post):
                    with self.subTest(user=user, address=address, how=ask.__name__):
                        self.assertEqual(ask(address).status_code, 403 if user else 302)

    def test_the_pages_ask_the_database_the_same_for_one_and_for_many(self):
        self.client.force_login(self.boss)
        batch = self.start(self.jane)
        address = reverse('internships:certificate_batch', args=[batch.pk])
        self.client.get(address)

        def queries(ask):
            with CaptureQueriesContext(connection) as counted:
                ask()
            return len(counted)

        def preview():
            self.post('preview', *InternshipEnrollment.objects.all())

        before = [queries(lambda: self.client.get(LIST, {'find': 1})), queries(preview), queries(lambda: self.client.get(address))]
        more = [self.make_intern(f'Person {number}') for number in range(6)]
        CertificateBatchItem.objects.bulk_create(CertificateBatchItem(batch=batch, enrollment=person) for person in more)
        after = [queries(lambda: self.client.get(LIST, {'find': 1})), queries(preview), queries(lambda: self.client.get(address))]
        self.assertEqual(before, after)

    def test_a_certificate_is_found_by_name_or_number(self):
        batch = self.start(self.jane, self.omar)
        jane = self.lines(batch)[self.jane.pk].certificate
        self.client.force_login(self.boss)
        for text in ('jane', jane.certificate_number[-6:]):
            found = self.client.get(reverse('internships:admin_dashboard'), {'certificate': text}).context['certificates']
            self.assertEqual(list(found), [jane])

    def test_export_and_erasure_know_the_certificates(self):
        self.start(self.jane)
        sections = collect_personal_data(self.jane.intern.email)['sections']
        self.assertEqual(len(sections['internship_certificates']['records']), 1)
        self.assertEqual(len(sections['internship_certificate_lists']['records']), 1)
        plan = plan_or_execute_erasure(self.jane.intern.email)
        self.assertEqual(plan.retain['Internship certificates'][0], 1)
