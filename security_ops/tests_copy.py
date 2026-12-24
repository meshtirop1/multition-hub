"""The copy of somebody's data: complete, without secrets and without other people."""

from __future__ import annotations

import io
import json
import zipfile
from datetime import timedelta
from unittest import mock

from django.apps import apps
from django.contrib.auth import get_user_model
from django.core import mail
from django.core.cache import cache
from django.core.files.base import ContentFile
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import AuditEvent
from internships.models import (
    InternEvaluation,
    InternshipApplication,
    InternshipEnrollment,
    LeaveRequest,
    WeeklyReport,
)
from multition.testing import make_internship_setup, make_journal, make_manuscript, make_user
from publishing.models import ManuscriptAuthor, ManuscriptVersion, PeerReview
from security_ops import privacy
from security_ops.models import DataSubjectRequest
from security_ops.privacy import ANOTHER_PERSON, NOT_IN_THE_COPY, THE_PERSON, collect_personal_data, plan_or_execute_erasure
from security_ops.tests_privacy import TempMediaMixin
from workspace.models import Department

PASSWORD = 'A-long-test-password-1'


class EveryStoreIsKnownTests(TestCase):
    def test_a_model_that_names_people_is_in_the_copy_or_has_a_reason(self):
        subject = privacy.Subject(email='nobody@example.org', user=make_user('nobody@example.org'))
        copied = {builder(subject).model._meta.label for _, _, builder in privacy._sources()}
        excused = [label for labels in NOT_IN_THE_COPY.values() for label in labels]
        self.assertEqual(len(excused), len(set(excused)))
        self.assertFalse(copied & set(excused))
        people = {get_user_model(), InternshipEnrollment, InternshipApplication}
        names_people = set()
        for model in apps.get_models():
            if model._meta.app_label in {'admin', 'auth', 'contenttypes', 'sessions'}:
                continue
            fields = [*model._meta.concrete_fields, *model._meta.many_to_many]
            if any(f.related_model in people or 'email' in f.name for f in fields):
                names_people.add(model._meta.label)
        self.assertEqual(sorted(names_people - copied - set(excused)), [], 'Add it to _sources() or NOT_IN_THE_COPY.')
        self.assertEqual(sorted(set(excused) - names_people), [], 'No longer needed in NOT_IN_THE_COPY.')


class WithPeople(TempMediaMixin):
    def setUp(self):
        super().setUp()
        cache.clear()
        self.addCleanup(cache.clear)
        self.jane = make_user('jane@uni.example', full_name='Jane Writer', email_verified_at=timezone.now())
        self.jane.set_password(PASSWORD)
        self.jane.save()
        self.ravi = make_user('ravi@uni.example', full_name='Ravi Reviewer', email_verified_at=timezone.now())
        self.boss = make_user('boss@uni.example', full_name='Bo Supervisor')
        self.paper = make_manuscript(make_journal(), self.jane)
        self.paper.assigned_editor = self.boss
        self.paper.save()
        ManuscriptVersion.objects.filter(manuscript=self.paper).delete()
        self.version = ManuscriptVersion.objects.create(
            manuscript=self.paper, manuscript_file=ContentFile(b'the words of the paper', name='paper.docx'), uploaded_by=self.jane,
            security_warnings_json=['hidden words on page 3'],
        )
        PeerReview.objects.create(
            manuscript=self.paper, manuscript_version=self.version, reviewer=self.ravi, assigned_by=self.boss,
            comments_to_author='Please explain table two.', confidential_comments_to_editor='The method is weak.',
        )
        self.coauthor = ManuscriptAuthor.objects.create(
            manuscript=self.paper, order=7, full_name='Cora Author', affiliation='Uni', city='Kisumu', country='Kenya',
            email='cora@uni.example',
        )
        _, _, self.opening = make_internship_setup()
        self.place = InternshipEnrollment.objects.create(
            intern=self.jane, title='Data intern', department=Department.objects.first(), supervisor=self.boss,
            supervisor_recommendation_notes='Not for the intern.',
        )
        today = timezone.localdate()
        WeeklyReport.objects.create(
            enrollment=self.place, period_start=today - timedelta(days=7), period_end=today, tasks_completed='Counted cows.',
            reviewed_by=self.boss,
        )
        LeaveRequest.objects.create(enrollment=self.place, start_date=today, end_date=today, reason='A wedding')
        InternEvaluation.objects.create(
            enrollment=self.place, evaluator=self.boss, feedback_to_intern='Good work.', private_notes='Slow in the morning.'
        )


class CopyTests(WithPeople, TestCase):
    def copy_of(self, email):
        with io.BytesIO() as target:
            data = privacy.write_export(email, target)
            with zipfile.ZipFile(target) as archive:
                return data, {name: archive.read(name) for name in archive.namelist()}

    def test_the_work_and_the_files_of_the_person_are_in_it(self):
        data, files = self.copy_of(self.jane.email)
        sections = data['sections']
        for key in ('manuscripts', 'manuscript_versions', 'internship_places', 'internship_reports', 'internship_leave', 'internship_evaluations'):
            self.assertIn(key, sections)
        self.assertIn(b'the words of the paper', [body for name, body in files.items() if name.startswith('files/manuscript_versions/')])
        self.assertIn('Counted cows.', files['your_data.html'].decode())
        self.assertEqual(json.loads(files['personal_data.json'])['sections'].keys(), sections.keys())
        self.assertEqual(data['files_not_found'], [])

    def test_an_author_does_not_learn_who_handles_the_paper_or_what_reviewers_wrote(self):
        _, files = self.copy_of(self.jane.email)
        everything = b' '.join(files.values()).decode()
        for secret in (
            self.ravi.email, 'Ravi Reviewer', self.boss.email, 'Bo Supervisor',
            'Please explain table two.', 'The method is weak.', 'Slow in the morning.', 'Not for the intern.', 'hidden words on page 3',
        ):
            self.assertNotIn(secret, everything)
        row = collect_personal_data(self.jane.email)['sections']['manuscripts']['records'][0]
        self.assertEqual((row['submitting_author'], row['assigned_editor']), (THE_PERSON, ANOTHER_PERSON))

    def test_reviewers_get_their_own_words(self):
        row = collect_personal_data(self.ravi.email)['sections']['reviews']['records'][0]
        self.assertEqual(row['confidential_comments_to_editor'], 'The method is weak.')
        self.assertEqual((row['reviewer'], row['assigned_by']), (THE_PERSON, ANOTHER_PERSON))

    def test_a_coauthor_without_an_account_is_found_and_the_secret_link_is_not(self):
        data, files = self.copy_of('Cora@uni.example')
        self.assertFalse(data['has_account'])
        self.assertEqual(data['sections']['named_as_author']['records'][0]['full_name'], 'Cora Author')
        self.assertNotIn(str(self.coauthor.confirmation_token), b' '.join(files.values()).decode())
        self.assertNotIn('manuscripts', data['sections'])

    def test_a_missing_file_is_named_and_words_cannot_become_a_page(self):
        self.version.manuscript_file.storage.delete(self.version.manuscript_file.name)
        self.jane.full_name = '<script>alert(1)</script>'
        self.jane.save()
        data, files = self.copy_of(self.jane.email)
        self.assertEqual(len(data['files_not_found']), 1)
        self.assertNotIn(b'<script>', files['your_data.html'])

    def test_deletion_names_what_stays_and_hides_the_address_of_a_coauthor(self):
        plan = plan_or_execute_erasure('cora@uni.example')
        self.assertEqual(plan.retain['Name and author details on papers'][0], 1)
        plan_or_execute_erasure('cora@uni.example', execute=True)
        old = self.coauthor.confirmation_token
        self.coauthor.refresh_from_db()
        self.assertTrue(self.coauthor.email.endswith('@erased.invalid'))
        self.assertNotEqual(self.coauthor.confirmation_token, old)
        self.assertEqual(self.coauthor.full_name, 'Cora Author')
        plan = plan_or_execute_erasure(self.jane.email)
        self.assertEqual(plan.retain['Internship work, reports, attendance and evaluations'][0], 4)
        self.assertEqual(plan_or_execute_erasure(self.ravi.email).retain['Reviews of papers'][0], 1)


@override_settings(PUBLISHING_RATE_LIMITS_DISABLED=False)
class DownloadMyDataTests(WithPeople, TestCase):
    PORTALS = ('publishing', 'internships')

    def sign_in(self, portal, person):
        self.assertEqual(
            self.client.post(reverse(f'{portal}:login'), {'email': person.email, 'password': PASSWORD}).status_code, 302
        )

    def ask(self, portal, password=PASSWORD):
        return self.client.post(reverse(f'{portal}:my_data'), {'password': password})

    def test_both_portals_give_the_copy_and_leave_a_record(self):
        for portal in self.PORTALS:
            with self.subTest(portal):
                self.sign_in(portal, self.jane)
                self.assertContains(self.client.get(reverse(f'{portal}:my_data')), 'Weekly reports (1)')
                response = self.ask(portal)
                self.assertEqual(response.status_code, 200)
                self.assertIn('no-store', response['Cache-Control'])
                self.assertIn('attachment', response['Content-Disposition'])
                with zipfile.ZipFile(io.BytesIO(b''.join(response.streaming_content))) as archive:
                    self.assertEqual(json.loads(archive.read('personal_data.json'))['subject_email'], self.jane.email)
        asked = DataSubjectRequest.objects.filter(request_type='access', subject_email=self.jane.email)
        self.assertEqual([(r.status, bool(r.export_file)) for r in asked], [('completed', False)] * 2)
        self.assertEqual(AuditEvent.objects.filter(action='privacy.copy.self_service', actor=self.jane).count(), 2)
        self.assertEqual([m.to for m in mail.outbox if 'copy of your data' in m.subject], [[self.jane.email]] * 2)

    def test_a_wrong_password_gives_nothing_and_guessing_stops(self):
        self.sign_in('publishing', self.jane)
        for _ in range(5):
            self.assertContains(self.ask('publishing', 'wrong'), 'That password is not correct.')
        self.assertEqual(self.ask('publishing').status_code, 429)
        self.assertEqual(self.client.post(reverse('publishing:account_delete'), {'password': PASSWORD, 'confirm': 'DELETE'}).status_code, 429)
        self.assertFalse(DataSubjectRequest.objects.exists())

    def test_three_copies_a_day(self):
        self.sign_in('publishing', self.jane)
        for _ in range(3):
            b''.join(self.ask('publishing').streaming_content)
        self.assertEqual(self.ask('publishing').status_code, 429)

    def test_an_address_that_is_not_confirmed_shows_nothing(self):
        newcomer = make_user('cora@uni.example', email_verified_at=None)
        newcomer.set_password(PASSWORD)
        newcomer.save()
        self.assertFalse(newcomer.is_email_verified)
        self.sign_in('publishing', newcomer)
        for page in (self.client.get(reverse('publishing:my_data')), self.ask('publishing')):
            self.assertContains(page, 'Confirm your email address first')
            self.assertNotContains(page, 'Named as an author')

    def test_visitors_must_sign_in(self):
        for portal in self.PORTALS:
            self.assertIn(f'/{portal}/login/', self.client.get(reverse(f'{portal}:my_data'))['Location'])

    def test_the_profile_pages_lead_to_it(self):
        for portal, page in (('publishing', 'author_profile'), ('internships', 'profile')):
            self.sign_in(portal, self.jane)
            self.assertContains(self.client.get(reverse(f'{portal}:{page}')), reverse(f'{portal}:my_data'))

    def test_a_failure_leaves_no_record(self):
        self.sign_in('publishing', self.jane)
        with mock.patch('security_ops.privacy.write_export', side_effect=RuntimeError), self.assertRaises(RuntimeError):
            self.ask('publishing')
        self.assertFalse(DataSubjectRequest.objects.exists())
