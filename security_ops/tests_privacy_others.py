"""An export gives a person their own data and nothing about other people."""

from __future__ import annotations

import json
import shutil
import tempfile

from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.audit import log_audit_event
from accounts.models import Role, UserRoleAssignment
from internships.models import InternshipNotification
from multition.testing import grant, make_journal, make_manuscript, make_user
from publishing.access_rules import EDITOR
from publishing.models import ManuscriptAuthor, ManuscriptVersion, PeerReview, PublishingNotification
from security_ops.models import DataSubjectRequest
from security_ops.privacy import collect_personal_data


class ExportsAndOtherPeople(TestCase):
    @classmethod
    def setUpClass(cls):
        media = tempfile.mkdtemp()
        cls.addClassCleanup(shutil.rmtree, media, ignore_errors=True)
        cls.enterClassContext(override_settings(MEDIA_ROOT=media))
        super().setUpClass()

    @classmethod
    def setUpTestData(cls):
        cls.author, cls.reviewer = make_user('author@example.org'), make_user('reviewer@example.org')
        cls.editor = make_user('editor@example.org')
        cls.journal = make_journal('MINE')
        cls.paper = make_manuscript(
            cls.journal, cls.author, title='Own title', cover_letter='Own letter',
            suggested_reviewers='Rita Suggested', opposed_reviewers='Omar Opposed',
        )
        version = ManuscriptVersion.objects.create(manuscript=cls.paper, version_number=1, uploaded_by=cls.author)
        cls.review = PeerReview.objects.create(
            manuscript=cls.paper, manuscript_version=version, reviewer=cls.reviewer, round_number=1,
            due_date=timezone.localdate(),
        )
        role = Role.objects.create(slug='officer', name='Officer', can_manage_users=True)
        cls.officer = make_user('officer@example.org')
        for person in (cls.officer, cls.author, cls.reviewer):
            UserRoleAssignment.objects.create(user=person, role=role)

    def export(self, person) -> str:
        return json.dumps(collect_personal_data(person.email), default=str)

    def notice(self, recipient, body, paper=None):
        return PublishingNotification.objects.create(
            recipient=recipient, manuscript=paper, event_type='x', subject='Subject', body=body
        )

    def test_people_named_by_the_person_are_left_out(self):
        text = self.export(self.author)
        self.assertIn('Own letter', text)
        for name in ('Rita', 'Omar'):
            self.assertNotIn(name, text)

    def test_messages_keep_the_own_letters_and_lose_links_and_other_people(self):
        self.notice(self.author, 'Dear author, accepted. https://example.org/confirm/secret-token/ Regards', self.paper)
        self.notice(self.author, 'Welcome')
        self.notice(self.editor, 'Reviewer Rita declined.', self.paper)
        text = self.export(self.author)
        self.assertIn('Dear author, accepted.', text)
        self.assertIn('Welcome', text)
        self.assertNotIn('secret-token', text)
        self.assertNotIn('Rita', self.export(self.editor))

    def test_a_listed_author_keeps_messages_about_the_paper(self):
        other = make_user('second@example.org')
        self.notice(other, 'You were listed as an author.', self.paper)
        self.assertNotIn('You were listed', self.export(other))
        ManuscriptAuthor.objects.create(manuscript=self.paper, full_name='Second', email='Second@example.org', order=2)
        self.assertIn('You were listed', self.export(other))

    def test_messages_to_staff_about_interns_are_left_out(self):
        intern = make_user('intern@example.org')
        for person in (intern, self.officer):
            InternshipNotification.objects.create(recipient=person, event_type='x', subject='Ina Intern', body='Text')
        self.assertIn('Ina Intern', self.export(intern))
        self.assertNotIn('Ina Intern', self.export(self.officer))

    def test_the_activity_log_does_not_name_others(self):
        log_audit_event(action='x.assigned', resource_type='x', actor=self.editor, metadata={'reviewer': 'rita@example.org'})
        text = self.export(self.editor)
        self.assertIn('x.assigned', text)
        self.assertNotIn('rita@example.org', text)

    def handled(self, officer, person):
        """Try to make and download the export. Returns ``(was made, code of the download)``."""
        record = DataSubjectRequest.objects.create(
            subject_email=person.email, request_type='export', status='identity_verified'
        )
        self.client.force_login(officer)
        self.client.post(reverse('security_ops:dsr_detail', args=[record.pk]), {'action': 'generate_export'})
        record.refresh_from_db()
        made = bool(record.export_file)
        if not made:
            self.client.force_login(self.officer)
            self.client.post(reverse('security_ops:dsr_detail', args=[record.pk]), {'action': 'generate_export'})
            self.client.force_login(officer)
        return made, self.client.get(reverse('security_ops:dsr_export_download', args=[record.pk])).status_code

    def test_people_of_the_journals_do_not_handle_each_other(self):
        stranger = make_user('stranger@example.org')  # Reviews another paper.
        elsewhere = make_manuscript(self.journal, make_user(), title='Another')
        version = ManuscriptVersion.objects.create(manuscript=elsewhere, version_number=1, uploaded_by=stranger)
        PeerReview.objects.create(
            manuscript=elsewhere, manuscript_version=version, reviewer=stranger, round_number=1,
            due_date=timezone.localdate(),
        )
        for officer, person in ((self.author, self.reviewer), (self.reviewer, self.author), (self.author, stranger)):
            with self.subTest(officer=officer.email, person=person.email):
                self.assertEqual(self.handled(officer, person), (False, 403))
        chief = make_user('chief@example.org')  # Has no paper yet, but may handle every paper of a journal.
        UserRoleAssignment.objects.create(user=chief, role=Role.objects.get(slug='officer'))
        grant(chief, EDITOR, self.journal)
        for officer, person in ((chief, self.author), (self.author, chief)):
            with self.subTest(officer=officer.email, person=person.email):
                self.assertEqual(self.handled(officer, person), (False, 403))
        self.assertEqual(self.handled(make_user('root@example.org', is_superuser=True), self.author), (True, 200))
        outsider = make_user('outsider@example.org')
        for officer, person in ((self.officer, self.author), (self.officer, self.reviewer), (self.author, outsider)):
            with self.subTest(officer=officer.email, person=person.email):
                self.assertEqual(self.handled(officer, person), (True, 200))
