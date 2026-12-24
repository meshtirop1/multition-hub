"""People and conversations that the tests of the chat share."""

from __future__ import annotations

import uuid

from django.test import TestCase
from django.urls import reverse

from accounts.models import User
from accounts.portals import INTERNSHIPS, PUBLISHING, all_session_cookie_names, session_cookie_name
from internships.models import InternshipEnrollment
from multition.testing import grant, make_internship_setup, make_journal, make_manuscript, make_user
from publishing.access_rules import EDITOR
from publishing.models import Journal, Manuscript, ManuscriptAuthor, PeerReview

JSON = {'Accept': 'application/json'}
AUTHOR_NAMES = ('Secret Submitter', 'Secret Colleague', 'secret.submitter@example.org', 'secret.colleague@example.org', 'Hidden Institute')


class ChatSetUp(TestCase):
    """One paper of a double-blind journal with two reviewers, and two internships."""

    @classmethod
    def setUpTestData(cls):
        cls.journal, cls.other_journal = make_journal('BLND'), make_journal('OTHR')
        Journal.objects.update(review_model=Journal.ReviewModel.DOUBLE_BLIND)
        cls.author = make_user('secret.submitter@example.org', full_name='Secret Submitter')
        cls.co_author = make_user('secret.colleague@example.org', full_name='Secret Colleague')
        cls.paper = make_manuscript(cls.journal, cls.author, status=Manuscript.Status.UNDER_REVIEW, title='Leaves and rust')
        for order, person in enumerate((cls.author, cls.co_author), start=1):
            ManuscriptAuthor.objects.create(
                manuscript=cls.paper, order=order, full_name=person.full_name, affiliation='Hidden Institute', city='N',
                country='K', email=person.email,
            )
        cls.reviewer = make_user('rita@example.org', full_name='Rita Reviewer')
        cls.second_reviewer = make_user('sam@example.org', full_name='Sam Second')
        cls.editor = make_user('edda@example.org', full_name='Edda Editor')
        cls.colleague = make_user('carl@example.org', full_name='Carl Coeditor')
        cls.far_editor = make_user('fay@example.org', full_name='Fay Faraway')
        for person, journal in ((cls.editor, cls.journal), (cls.colleague, cls.journal), (cls.far_editor, cls.other_journal)):
            grant(person, EDITOR, journal)
        Manuscript.objects.filter(pk=cls.paper.pk).update(assigned_editor=cls.editor)
        cls.review = cls.make_review(cls.reviewer)
        cls.second_review = cls.make_review(cls.second_reviewer)

        cls.department, cls.program, cls.opportunity = make_internship_setup()
        cls.intern = make_user('ines@example.org', full_name='Ines Intern', portal=INTERNSHIPS)
        cls.other_intern = make_user('otto@example.org', full_name='Otto Other', portal=INTERNSHIPS)
        cls.supervisor = make_user('susan@example.org', full_name='Susan Supervisor')
        cls.mentor = make_user('milo@example.org', full_name='Milo Mentor')
        cls.enrollment = cls.make_enrollment(cls.intern, supervisor=cls.supervisor, mentor=cls.mentor)
        cls.other_enrollment = cls.make_enrollment(cls.other_intern, supervisor=make_user())

    @classmethod
    def make_review(cls, reviewer, status=PeerReview.Status.ACCEPTED, **extra):
        return PeerReview.objects.create(
            manuscript=extra.pop('manuscript', cls.paper), reviewer=reviewer, status=status, assigned_by=cls.editor, **extra
        )

    @classmethod
    def make_enrollment(cls, intern, **extra):
        extra.setdefault('status', InternshipEnrollment.Status.ACTIVE)
        return InternshipEnrollment.objects.create(intern=intern, title='Data intern', department=cls.department, **extra)

    def as_person(self, person, portal=None):
        """A browser signed in to one portal only. The test runner signs in to every portal at once."""
        browser = self.client_class()
        if person is not None:
            browser.force_login(User.objects.get(pk=person.pk))
            for name in all_session_cookie_names() if portal else ():
                if name != session_cookie_name(portal):
                    del browser.cookies[name]
        return browser

    def address(self, record, name='conversation', *args):
        portal = PUBLISHING if isinstance(record, PeerReview) else INTERNSHIPS
        return reverse(f'{portal}_chat:{name}', args=[record.pk, *args])

    def write(self, person, record, body='Hello', key=None, json=True, **extra):
        data = {'body': body, 'client_key': str(key or uuid.uuid4()), **extra}
        return self.as_person(person).post(self.address(record), data, headers=JSON if json else {})

    def news(self, person, record, after=0):
        return self.as_person(person).get(self.address(record, 'news'), {'after': after}, headers=JSON)
