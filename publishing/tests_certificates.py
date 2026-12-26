"""Certificates for reviewers: who gets one, who may issue, and that nobody learns who reviewed which paper."""

import io
import uuid
import zipfile
from datetime import datetime, timedelta
from unittest import mock

from django.core import mail
from django.core.exceptions import ValidationError
from django.db import IntegrityError, connection, transaction
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from pypdf import PdfReader

from accounts.audit import events_visible_to
from accounts.models import AuditEvent, UserRoleAssignment
from accounts.role_catalogue import DIVISION_MANAGER
from accounts.role_services import end_grant
from internships.models import CertificateVerificationLog
from multition.certificates.batches import MAX_IN_ONE_BATCH
from multition.testing import grant, make_journal, make_manuscript, make_user
from publishing.access_rules import (
    ADMINISTRATOR,
    EDITOR,
    EDITOR_IN_CHIEF,
    ISSUE_CERTIFICATES,
    PRODUCTION_EDITOR,
    REVIEWER,
)
from publishing.models import (
    AuthorProfile,
    EditorialDecisionRecord,
    Manuscript,
    ManuscriptAuthor,
    ManuscriptVersion,
    PeerReview,
    PublishingNotification,
    ReviewerCertificate,
    ReviewerCertificateBatch,
    ReviewerCertificateBatchItem,
    ReviewerCertificateCheck,
)
from publishing.services import reviewer_certificates as service
from publishing.services.lifecycle import transition_manuscript_status
from publishing.tasks import issue_reviewer_certificate
from security_ops.privacy import collect_personal_data, plan_or_execute_erasure

Decision = EditorialDecisionRecord.Decision
Line = ReviewerCertificateBatchItem.Status
LIST = reverse('publishing:issue_certificates')


@override_settings(SITE_BASE_URL='https://example.test')
class ReviewersSetUp(TestCase):
    """Last year the journal decided on six papers. Ada reviewed all of them, the four others some."""

    @classmethod
    def setUpTestData(cls):
        cls.year = service.years()[0]
        cls.journal, cls.other_journal = make_journal('MINE'), make_journal('THRS')
        cls.chief = make_user(full_name='Chief Editor')
        grant(cls.chief, EDITOR_IN_CHIEF, cls.journal)
        cls.author = make_user(full_name='Paper Author')
        cls.ada = make_user(full_name='Ada Reviewer')
        cls.others = [make_user(full_name=f'Reviewer {number}') for number in range(4)]
        cls.papers = [cls.decided_paper(cls.ada, *cls.others[number % 4:number % 4 + 1]) for number in range(6)]

    @classmethod
    def at(cls, month, year=None):
        return timezone.make_aware(datetime(year or cls.year, month, 10, 12))

    @classmethod
    def decided_paper(cls, *reviewers, author=None, year=None, decision=Decision.ACCEPT, editor=None, **extra):
        paper = make_manuscript(extra.pop('journal', cls.journal), author or cls.author, title='A Secret Title', **extra)
        paper.version = ManuscriptVersion.objects.create(
            manuscript=paper, version_number=1, file_format=ManuscriptVersion.FileFormat.PDF, uploaded_by=paper.submitting_author,
        )
        paper.reviews_made = [cls.review(paper, person, year=year) for person in reviewers]
        cls.decide(paper, decision, editor=editor, year=year)
        return paper

    @classmethod
    def review(cls, paper, person, *, month=3, year=None, **extra):
        return PeerReview.objects.create(**{
            'manuscript': paper, 'manuscript_version': paper.version, 'reviewer': person, 'round_number': 1,
            'due_date': timezone.localdate(), 'status': PeerReview.Status.COMPLETED,
            'recommendation': PeerReview.Recommendation.ACCEPT, 'coi_confirmed_none': True,
            'completed_at': cls.at(month, year), **extra,
        })

    @classmethod
    def decide(cls, paper, decision, *, editor=None, month=6, year=None):
        record = EditorialDecisionRecord.objects.create(
            manuscript=paper, editor=editor or cls.chief, decision=decision, decision_letter='Dear author.'
        )
        EditorialDecisionRecord.objects.filter(pk=record.pk).update(created_at=cls.at(month, year))

    def printed(self, person, year=None):
        return service.reviews_of(self.journal, year or self.year).printed.get(person.pk, 0)

    def start(self, *people, by=None, run=True, batch_id=None):
        with self.captureOnCommitCallbacks(execute=run):
            return service.start_batch(
                batch_id or uuid.uuid4(), [str(person.pk) for person in people], journal=self.journal, year=self.year,
                by=by or self.chief,
            )

    def issue(self, person=None):
        with self.captureOnCommitCallbacks(execute=True):
            return service.issue((person or self.ada).pk, journal=self.journal, year=self.year, by=self.chief)

    def text_of(self, pdf):
        reader = PdfReader(io.BytesIO(pdf))
        return ' '.join(' '.join([page.extract_text() for page in reader.pages] + [str(reader.metadata)]).split())


class CountingTests(ReviewersSetUp):
    def test_the_number_is_never_more_than_half_of_the_papers(self):
        self.assertEqual(self.printed(self.ada), 3)
        self.assertEqual([self.printed(person) for person in self.others], [2, 2, 1, 1])

    def test_only_reviews_that_count_are_counted(self):
        new = make_user()
        author = make_user()
        ManuscriptAuthor.objects.create(
            manuscript=self.papers[0], order=1, full_name='Named', email=author.email.upper(), affiliation='X', city='X', country='X',
        )
        cases = {
            'conflict of interest': {'coi_confirmed_none': False},
            'not finished': {'status': PeerReview.Status.ACCEPTED},
            'no recommendation': {'recommendation': PeerReview.Recommendation.PENDING},
            'no date': {'completed_at': None},
            'finished after the decision': {'month': 9},
        }
        for name, how in cases.items():
            with self.subTest(name), transaction.atomic():
                self.review(self.papers[0], new, **how)
                self.assertEqual(self.printed(new), 0)
                transaction.set_rollback(True)
        self.review(self.papers[0], author)
        self.review(self.papers[1], self.author)
        self.review(self.papers[2], self.chief)
        self.assertEqual([self.printed(person) for person in (author, self.author, self.chief)], [0, 0, 0])
        # Two rounds for one paper are one review.
        self.review(self.papers[0], new)
        self.review(self.papers[0], new, round_number=2, month=4)
        self.assertEqual(self.printed(new), 1)

    def test_a_paper_without_a_decision_says_nothing(self):
        person = make_user()
        self.decided_paper(person, decision=Decision.MAJOR_REVISION, status=Manuscript.Status.MAJOR_REVISION)
        # Rejected, and open again after an appeal.
        self.decided_paper(person, decision=Decision.REJECT, status=Manuscript.Status.UNDER_REVIEW)
        self.assertEqual(self.printed(person), 0)

    def test_the_year_is_that_of_the_decision_and_must_be_over(self):
        for paper in self.papers:
            PeerReview.objects.filter(manuscript=paper).update(completed_at=self.at(12, self.year - 1))
        self.assertEqual(self.printed(self.ada), 3)
        self.assertEqual(self.printed(self.ada, self.year - 1), 0)
        EditorialDecisionRecord.objects.update(created_at=timezone.now())
        self.assertFalse(service.reviews_of(self.journal, timezone.localdate().year).enough)

    def test_few_papers_or_few_reviewers_give_no_certificates(self):
        for name, change in (
            ('papers', lambda: Manuscript.objects.filter(pk__in=[paper.pk for paper in self.papers[:2]]).delete()),
            ('reviewers', lambda: PeerReview.objects.filter(reviewer=self.others[0]).delete()),
        ):
            with self.subTest(name), transaction.atomic():
                change()
                self.assertFalse(service.reviews_of(self.journal, self.year).enough)
                with self.assertRaisesMessage(ValidationError, 'at least 5 decided papers'):
                    self.start(self.ada)
                with self.assertRaises(ValidationError):
                    self.issue()
                transaction.set_rollback(True)


class AnonymityTests(ReviewersSetUp):
    """What is known about papers and people must not add up to who reviewed one paper."""

    @staticmethod
    def name_on(paper, person):
        order = ManuscriptAuthor.objects.filter(manuscript=paper).count() + 1
        ManuscriptAuthor.objects.create(
            manuscript=paper, order=order, full_name='Named', email=person.email, affiliation='X', city='X', country='X',
        )

    def test_the_number_is_at_most_half_of_the_papers_that_the_person_could_have_reviewed(self):
        writer = make_user()
        for _ in range(3):
            self.decided_paper(self.ada, self.others[0], author=writer)
        for paper in self.papers[:4]:
            self.review(paper, writer)
        # Nine papers, but the person wrote three of them.
        self.assertEqual((self.printed(writer), self.printed(self.ada)), (3, 4))

    def test_papers_that_the_person_decided_on_do_not_raise_the_number(self):
        decider = make_user()
        for _ in range(3):
            self.decided_paper(self.ada, self.others[0])
        EditorialDecisionRecord.objects.filter(manuscript__in=self.papers[4:]).update(editor=decider)
        for paper in self.papers[:4]:
            self.review(paper, decider)
        self.assertEqual(self.printed(decider), 3)

    def test_who_wrote_most_papers_of_a_year_gets_no_certificate_for_it(self):
        writer = make_user()
        for paper in self.papers[:4]:
            self.review(paper, writer)
        self.assertEqual(self.printed(writer), 3)
        for paper in self.papers[4:]:
            self.name_on(paper, writer)
        self.assertEqual((self.printed(writer), self.printed(self.ada)), (0, 3))
        self.assertNotIn(writer, [row['person'] for row in service.reviewers_of(self.chief, self.journal, self.year)])

    def test_a_paper_that_most_reviewers_of_the_year_reviewed_does_not_count(self):
        paper = self.papers[5]
        for person in (self.others[0], self.others[2]):
            self.review(paper, person)
        # Four of five people reviewed it, so its author would guess right about each of them.
        self.assertEqual([self.printed(person) for person in self.others], [2, 1, 1, 1])
        self.assertEqual(self.printed(self.ada), 2)

    def test_a_paper_that_few_reviewers_of_the_year_could_have_reviewed_does_not_count(self):
        paper = self.decided_paper(self.ada, self.others[3])
        self.assertEqual(self.printed(self.others[3]), 2)
        self.name_on(paper, self.others[0])
        self.assertEqual(self.printed(self.others[3]), 1)

    def test_a_paper_decided_again_counts_in_the_year_of_its_last_decision(self):
        person = make_user()
        paper = self.decided_paper(person, year=self.year - 1, decision=Decision.REJECT)
        self.assertEqual(self.printed(person), 0)
        self.decide(paper, Decision.ACCEPT)
        self.assertEqual(self.printed(person), 1)

    def test_a_year_that_is_over_never_gets_a_paper_back(self):
        person = make_user()
        paper = self.decided_paper(person, decision=Decision.REJECT, status=Manuscript.Status.REJECTED)
        withdrawn = self.decided_paper(person, decision=Decision.REJECT, status=Manuscript.Status.REJECTED)
        self.assertEqual(self.printed(person), 2)
        for reopened in (paper, withdrawn):
            transition_manuscript_status(reopened, Manuscript.Status.UNDER_REVIEW, actor=self.chief)
        self.assertEqual(self.printed(person), 0)
        transition_manuscript_status(paper, Manuscript.Status.REJECTED, actor=self.chief)
        EditorialDecisionRecord.objects.create(
            manuscript=paper, editor=self.chief, decision=Decision.REJECT, decision_letter='Dear author.'
        )
        transition_manuscript_status(withdrawn, Manuscript.Status.WITHDRAWN)
        self.assertEqual(self.printed(person), 0)

    def test_a_certificate_that_replaces_another_one_keeps_the_first_number(self):
        first = self.issue()
        service.revoke(first, reason='The name was wrong', by=self.chief)
        reopened = self.papers[:3]
        Manuscript.objects.filter(pk__in=[paper.pk for paper in reopened]).update(status=Manuscript.Status.UNDER_REVIEW)
        self.assertFalse(service.reviews_of(self.journal, self.year).enough)
        rows = service.reviewers_of(self.chief, self.journal, self.year)
        self.assertEqual([(row['person'], row['count'], row['reason']) for row in rows], [(self.ada, 3, '')])
        second = self.issue()
        self.assertEqual(second.review_count, first.review_count)
        # More papers do not raise it either.
        service.revoke(second, reason='The name was wrong again', by=self.chief)
        Manuscript.objects.filter(pk__in=[paper.pk for paper in reopened]).update(status=Manuscript.Status.ACCEPTED)
        for _ in range(4):
            self.decided_paper(self.ada, self.others[0])
        self.assertEqual(self.issue().review_count, first.review_count)
        with self.assertRaises(ValidationError):
            service.issue(self.author.pk, journal=self.journal, year=self.year, by=self.chief)

    def test_without_the_name_the_check_page_looks_the_same_for_every_reviewer(self):
        for paper in self.papers[:2]:
            self.review(paper, self.chief)
        EditorialDecisionRecord.objects.update(editor=make_user())
        boss = make_user(full_name='Boss')
        grant(boss, ADMINISTRATOR, self.journal)
        certificates = [self.issue(self.others[0]), service.issue(self.chief.pk, journal=self.journal, year=self.year, by=boss)]
        self.assertEqual([certificate.chief_name for certificate in certificates], ['Chief Editor', ''])
        ReviewerCertificate.objects.filter(pk=certificates[1].pk).update(issued_at=timezone.now() - timedelta(days=9))

        def pages():
            shown = []
            for certificate in certificates:
                page = self.client.get(certificate.get_check_url()).content.decode()
                shown.append(page.replace(certificate.certificate_number, 'NUMBER').partition('<main')[2])
            return shown

        self.assertIn('Chief Editor', pages()[0])
        for certificate in certificates:
            AuthorProfile.objects.update_or_create(user=certificate.reviewer, defaults={'named_on_certificates': False})
        first, second = pages()
        self.assertIn('chose not to be named', first)
        self.assertNotIn('Chief Editor', first)
        self.assertEqual(first, second)
        # The PDF always has the name of the reviewer, so a missing line tells nothing there.
        self.assertIn('Chief Editor', self.text_of(service.pdf_of(certificates[1])))

    def test_the_log_hides_certificates_from_who_wrote_a_paper_of_that_year(self):
        colleague = make_user()
        grant(colleague, EDITOR_IN_CHIEF, self.journal)
        self.review(self.papers[0], colleague)
        batch = self.start(self.others[0], colleague)
        own = ReviewerCertificate.objects.get(reviewer=colleague)
        self.client.force_login(colleague)
        self.assertEqual(self.client.get(reverse('publishing:certificate_manage', args=[own.pk])).status_code, 403)
        self.client.get(reverse('publishing:certificate_batch_zip', args=[batch.pk]))
        service.revoke(own, reason='Issued by mistake', by=self.chief)
        boss = make_user(is_superuser=True, is_staff=True)
        self.client.force_login(boss)
        self.assertEqual(self.client.get(reverse('publishing:certificate_manage', args=[own.pk])).status_code, 200)

        about = AuditEvent.objects.filter(resource_type__startswith='reviewer_certificate')
        self.assertEqual({event.action for event in about}, {
            'publishing.reviewer_certificate_batch.started', 'publishing.reviewer_certificate_batch.downloaded',
            'publishing.reviewer_certificate.issued', 'publishing.reviewer_certificate.revoked',
            f'permission.denied.{ISSUE_CERTIFICATES}', 'superuser.opened',
        })
        writer, elsewhere = make_user(is_superuser=True), make_user(is_superuser=True)
        self.decided_paper(author=writer)
        self.decided_paper(author=elsewhere, year=self.year - 1)
        self.assertFalse(events_visible_to(writer).filter(pk__in=about).exists())
        self.assertEqual(events_visible_to(elsewhere).filter(pk__in=about).count(), about.count())

    def test_the_log_has_no_numbers_that_depend_on_who_asks(self):
        batch = self.start(self.ada)
        self.client.force_login(self.chief)
        self.client.get(reverse('publishing:certificate_batch_zip', args=[batch.pk]))
        for event in AuditEvent.objects.filter(resource_type='reviewer_certificate_batch'):
            self.assertEqual(event.metadata, {'journal': self.journal.code, 'year': self.year}, event.action)


class IssueTests(ReviewersSetUp):
    def test_a_list_gives_everybody_one_certificate(self):
        batch = self.start(self.ada, *self.others)
        self.assertEqual({item.status for item in batch.items.all()}, {Line.ISSUED})
        self.assertEqual(self.start(self.ada, *self.others, batch_id=batch.pk), batch)
        issue_reviewer_certificate(str(batch.items.first().pk))
        self.assertEqual(ReviewerCertificate.objects.count(), 5)
        certificate = ReviewerCertificate.objects.get(reviewer=self.ada)
        self.assertEqual((certificate.review_count, certificate.chief_name), (3, 'Chief Editor'))
        self.assertRegex(certificate.certificate_number, r'^MHT-REV(-[0-9A-HJKMNP-TV-Z]{5}){4}$')

        with self.assertRaisesMessage(ValidationError, 'Nobody on this list'):
            self.start(self.ada)

    def test_the_database_refuses_a_second_valid_one(self):
        first = self.issue()
        with self.assertRaisesMessage(ValidationError, 'already'):
            self.issue()
        first.pk, first.certificate_number = uuid.uuid4(), 'MHT-REV-OTHER'
        with self.assertRaises(IntegrityError), transaction.atomic():
            first.save(force_insert=True)

    def test_who_is_left_out_and_why(self):
        self.issue(self.others[0])
        for person, change in ((self.others[1], {'is_active': False}), (self.others[2], {'full_name': ''}), (self.others[3], {'full_name': '\u5f20\u4f1f'})):
            type(person).objects.filter(pk=person.pk).update(**change)
        self.review(self.papers[0], self.chief)
        EditorialDecisionRecord.objects.update(editor=make_user())
        batch = self.start(self.ada, self.chief, *self.others)
        reasons = {item.reviewer_id: item.message for item in batch.items.all()}
        self.assertEqual(reasons[self.ada.pk], '')
        for person, words in zip([self.chief, *self.others], ('This is you', 'already', 'closed', 'no name', 'cannot print'), strict=True):
            self.assertIn(words, reasons[person.pk])
        self.assertEqual(ReviewerCertificate.objects.count(), 2)

    def test_the_right_to_issue_is_asked_again_for_each_person(self):
        batch = self.start(self.ada, run=False)
        end_grant(UserRoleAssignment.objects.get(user=self.chief))
        self.assertEqual(issue_reviewer_certificate(str(batch.items.get().pk)), Line.LEFT_OUT)
        self.assertFalse(ReviewerCertificate.objects.exists())

    def test_who_wrote_a_paper_of_that_year_issues_and_sees_nothing(self):
        certificate, batch = self.issue(self.others[0]), self.start(self.ada)
        author_chief = make_user()
        grant(author_chief, EDITOR_IN_CHIEF, self.journal)
        boss = make_user(is_superuser=True, is_staff=True)
        for person in (author_chief, boss):
            self.decided_paper(author=person)
            with self.assertRaisesMessage(ValidationError, 'a paper of yours'):
                self.start(self.others[1], by=person)
            self.client.force_login(person)
            page = self.client.get(LIST, {'journal': self.journal.slug, 'year': self.year})
            self.assertContains(page, 'a paper of yours')
            self.assertNotContains(page, 'Ada Reviewer')
            self.assertNotContains(page, 'Reviewer 0')
            for name, pk in (('certificate_manage', certificate.pk), ('certificate_pdf', certificate.pk),
                             ('certificate_batch', batch.pk), ('certificate_batch_zip', batch.pk)):
                self.assertEqual(self.client.get(reverse(f'publishing:{name}', args=[pk])).status_code, 403, name)

    def test_the_chief_on_the_certificate(self):
        division_chief = make_user(full_name='Division Chief')
        grant(division_chief, EDITOR_IN_CHIEF, self.journal.division)
        self.assertEqual(self.issue().chief_name, 'Chief Editor')
        end_grant(UserRoleAssignment.objects.get(user=self.chief))
        find = service._chief_of
        self.assertEqual(find(self.journal, issuer=self.chief, reviewer=self.ada), 'Division Chief')
        self.assertEqual(find(self.journal, issuer=self.chief, reviewer=division_chief), '')

    def test_revoke(self):
        certificate = self.issue()
        for by, reason in ((self.others[0], 'A good long reason'), (self.chief, 'short')):
            with self.assertRaises(ValidationError):
                service.revoke(certificate, reason=reason, by=by)
        grant(self.ada, EDITOR_IN_CHIEF, self.journal)
        with self.assertRaises(ValidationError):
            service.revoke(certificate, reason='My own certificate', by=self.ada)
        with self.captureOnCommitCallbacks(execute=True):
            service.revoke(certificate, reason='Issued for the wrong person', by=self.chief)
        self.assertIn('Issued for the wrong person', mail.outbox[-1].body)
        certificate.refresh_from_db()
        with self.assertRaises(ValidationError):
            service.pdf_of(certificate)
        with self.assertRaises(ValidationError):
            service.revoke(certificate, reason='Once more, please', by=self.chief)
        self.assertEqual(self.issue().status, 'valid')


    def test_only_who_started_a_list_tries_it_again_and_only_when_something_is_open(self):
        batch = self.start(self.ada, run=False)
        colleague = make_user()
        grant(colleague, EDITOR_IN_CHIEF, self.journal)
        address = reverse('publishing:certificate_batch', args=[batch.pk])
        ReviewerCertificateBatch.objects.update(created_at=timezone.now() - timedelta(minutes=5))

        def click(person):
            self.client.force_login(person)
            with mock.patch('publishing.tasks.issue_reviewer_certificate.delay') as sent, self.captureOnCommitCallbacks(execute=True):
                self.assertRedirects(self.client.post(address), address, fetch_redirect_response=False)
            return sent.call_count

        self.assertNotContains(self.as_user(colleague).get(address), 'Try the open ones again')
        self.assertContains(self.as_user(self.chief).get(address), 'Try the open ones again')
        # The second click comes before the first one could have done its work.
        self.assertEqual([click(colleague), click(self.chief), click(self.chief)], [0, 1, 0])
        batch.items.update(status=Line.FAILED)
        self.assertEqual([click(colleague), click(self.chief), click(self.chief)], [0, 1, 0])
        batch.items.update(status=Line.ISSUED)
        self.assertEqual(click(self.chief), 0)

    def as_user(self, person):
        self.client.force_login(person)
        return self.client


class SecretTests(ReviewersSetUp):
    def test_nothing_that_leaves_the_portal_names_a_paper_or_the_true_number(self):
        batch = self.start(self.ada)
        certificate = ReviewerCertificate.objects.get()
        self.client.force_login(self.ada)
        pdf = self.client.get(reverse('publishing:certificate_pdf', args=[certificate.pk]))
        text = self.text_of(pdf.content)
        self.assertIn('at least 3 peer reviews', text)
        self.assertIn('Ada Reviewer', text)
        self.assertIn('Chief Editor', text)
        self.client.logout()
        shown = {
            'pdf': text,
            'file name': pdf['Content-Disposition'],
            'check page': self.client.get(certificate.get_check_url()).content.decode(),
            'mail': ' '.join(message.subject + message.body for message in mail.outbox),
            'notice': ' '.join(PublishingNotification.objects.values_list('body', flat=True)),
            'log': ' '.join(f'{event.resource_id} {event.metadata}' for event in AuditEvent.objects.filter(action__contains='certificate')),
        }
        self.assertIn('Ada Reviewer', shown['check page'])
        self.assertNotIn('Ada', shown['log'])
        for place, text in shown.items():
            with self.subTest(place):
                self.assertTrue(text)
                for paper in self.papers:
                    self.assertNotIn(paper.manuscript_number, text)
                self.assertNotIn('Secret Title', text)
                self.assertNotIn('Paper Author', text)
                self.assertNotRegex(text, r'\b6 (peer )?review')
        self.assertIsNone(PublishingNotification.objects.get().manuscript)
        self.assertNotIn('Paper Author', self.text_of(service.pdf_of(batch.items.get().certificate)))

    def test_the_check_page(self):
        certificate = self.issue()
        address = certificate.get_check_url()
        page = self.client.get(address.lower().replace('/publishing/verify/mht', '/publishing/verify/MHT'))
        for words in ('This certificate is valid', 'Ada Reviewer', 'At least 3 peer reviews', self.journal.title, 'noindex'):
            self.assertContains(page, words)
        self.assertEqual(page['X-Robots-Tag'], 'noindex, nofollow')
        self.assertNotIn('X-Robots-Tag', self.client.get(reverse('publishing:verify_certificate')))
        AuthorProfile.objects.create(user=self.ada, named_on_certificates=False)
        page = self.client.get(address)
        self.assertNotContains(page, 'Ada Reviewer')
        self.assertContains(page, 'chose not to be named')
        self.assertContains(page, 'At least 3 peer reviews')
        service.revoke(certificate, reason='Something private', by=self.chief)
        page = self.client.get(address)
        self.assertContains(page, 'was revoked')
        for words in ('Something private', 'Ada Reviewer', 'At least'):
            self.assertNotContains(page, words)
        self.assertEqual(
            sorted(ReviewerCertificateCheck.objects.values_list('result_status', flat=True)), ['revoked', 'valid', 'valid']
        )

    def test_a_number_is_found_from_both_pages(self):
        certificate = self.issue()
        for name in ('publishing:verify_certificate', 'internships:verify_certificate'):
            answer = self.client.get(reverse(name), {'certificate_number': f' {certificate.certificate_number.lower()} '})
            self.assertRedirects(answer, certificate.get_check_url(), fetch_redirect_response=False)
            for text in ('a/b', '../x', '%', '\u00e4' * 200):
                self.assertIn(self.client.get(reverse(name), {'certificate_number': text}).status_code, (200, 302))
        answer = self.client.get(reverse('publishing:verify_certificate'), {'certificate_number': 'mht-cert-2026-abc'})
        self.assertRedirects(answer, reverse('internships:verify_certificate_detail', args=['MHT-CERT-2026-ABC']))
        self.assertContains(self.client.get(reverse('publishing:verify_certificate_detail', args=['MHT-REV-1'])), 'No such certificate')

    def test_both_check_pages_share_one_limit(self):
        with mock.patch('multition.certificates.checks.check_rate_limit', return_value=(False, 60)) as asked:
            for name in ('publishing', 'internships'):
                self.assertEqual(self.client.get(f'/{name}/verify/MHT-REV-1/').status_code, 429)
        self.assertEqual({call.kwargs['scope'] for call in asked.call_args_list}, {'ims_cert_verify'})
        self.assertFalse(ReviewerCertificateCheck.objects.exists() or CertificateVerificationLog.objects.exists())


class PageTests(ReviewersSetUp):
    def post(self, step, *people, **extra):
        return self.client.post(LIST, {
            'step': step, 'journal': self.journal.slug, 'year': self.year, 'chosen': [str(person.pk) for person in people], **extra,
        })

    def test_from_the_list_to_the_download(self):
        self.client.force_login(self.chief)
        page = self.client.get(LIST)
        self.assertEqual(len(page.context['people']), 5)
        self.assertNotContains(page, 'Secret Title')
        preview = self.post('preview', self.ada, self.others[0])
        self.assertContains(preview, 'Gets a certificate (2)')
        self.assertFalse(ReviewerCertificateBatch.objects.exists())
        batch_id = dict(preview.context['hidden'])['batch_id']
        for _ in range(2):
            with self.captureOnCommitCallbacks(execute=True):
                answer = self.post('confirm', self.ada, self.others[0], batch_id=batch_id)
        self.assertEqual(ReviewerCertificate.objects.count(), 2)
        self.assertContains(self.client.get(answer['Location']), '2 issued, 0 left out, 0 failed, 0 waiting.')
        answer = self.client.get(reverse('publishing:certificate_batch_zip', args=[batch_id]))
        archive = zipfile.ZipFile(io.BytesIO(b''.join(answer.streaming_content)))
        self.assertEqual(len(archive.namelist()), 2)
        self.assertIn('Ada Reviewer', self.text_of(archive.read(archive.namelist()[0])))
        page = self.client.get(LIST, {'journal': self.journal.slug, 'year': self.year})
        self.assertEqual((page.context['found'], len(page.context['left_out'])), (3, 2))

    def test_revoke_from_the_page_of_a_certificate(self):
        certificate = self.issue()
        address = reverse('publishing:certificate_manage', args=[certificate.pk])
        self.client.force_login(self.chief)
        self.assertContains(self.client.post(address, {'reason': 'no'}), 'errorlist')
        self.assertRedirects(self.client.post(address, {'reason': 'The number was wrong.'}), address)
        self.assertContains(self.client.get(address), 'The number was wrong.')
        self.assertEqual(self.client.get(reverse('publishing:certificate_pdf', args=[certificate.pk])).status_code, 404)

    def test_the_reviewer_sees_only_own_certificates_and_chooses_the_name(self):
        own, other = self.issue(), self.issue(self.others[0])
        self.client.force_login(self.ada)
        address = reverse('publishing:my_certificates')
        page = self.client.get(address)
        self.assertContains(page, own.certificate_number)
        self.assertNotContains(page, other.certificate_number)
        self.assertRedirects(self.client.post(address, {}), address)
        self.assertFalse(AuthorProfile.objects.get(user=self.ada).named_on_certificates)
        self.client.post(address, {'named_on_certificates': 'on'})
        self.assertTrue(AuthorProfile.objects.get(user=self.ada).named_on_certificates)
        self.assertEqual(self.client.get(reverse('publishing:certificate_pdf', args=[own.pk])).status_code, 200)

    def test_who_gets_in(self):
        batch = self.start(self.others[0])
        certificate = ReviewerCertificate.objects.get()
        protected = [LIST] + [
            reverse(f'publishing:{name}', args=[pk]) for name, pk in (
                ('certificate_manage', certificate.pk), ('certificate_batch', batch.pk), ('certificate_batch_zip', batch.pk),
            )
        ]
        pdf = reverse('publishing:certificate_pdf', args=[certificate.pk])

        def person(role=None, place=None):
            user = make_user()
            if role:
                grant(user, role, place)
            return user

        for who in ('author', 'another reviewer', 'nobody', EDITOR, PRODUCTION_EDITOR, REVIEWER, DIVISION_MANAGER):
            user = {'author': self.author, 'another reviewer': self.ada, 'nobody': person()}.get(who) or person(
                who, self.journal.division if who == DIVISION_MANAGER else self.journal
            )
            self.client.force_login(user)
            for address in (*protected, pdf):
                for ask in (self.client.get, self.client.post):
                    with self.subTest(who=who, address=address, how=ask.__name__):
                        self.assertEqual(ask(address, {'reason': 'A long enough reason'}).status_code, 403)
        for role in (EDITOR_IN_CHIEF, ADMINISTRATOR):
            self.client.force_login(person(role, self.other_journal))
            for address in (*protected[1:], pdf):
                self.assertEqual(self.client.get(address).status_code, 403)
                self.assertEqual(self.client.post(address, {'reason': 'A long enough reason'}).status_code, 403)
            page = self.client.get(LIST, {'journal': self.journal.slug, 'year': self.year})
            self.assertEqual((page.status_code, page.context['people']), (200, []))
            self.assertNotContains(page, 'Ada Reviewer')
            self.assertNotContains(self.post('preview', self.ada), 'Ada Reviewer')
            for place in (self.journal, self.journal.division, None):
                self.client.force_login(person(role, place))
                for address in (*protected, pdf):
                    self.assertEqual(self.client.get(address).status_code, 200, (role, place, address))
        self.client.logout()
        for address in (*protected, pdf, reverse('publishing:my_certificates')):
            self.assertIn('/publishing/login/', self.client.get(address)['Location'])
        certificate.refresh_from_db()
        self.assertEqual(certificate.status, 'valid')

    def test_a_damaged_form_starts_nothing(self):
        self.client.force_login(self.chief)
        self.assertEqual(self.post('confirm', self.ada, batch_id='abc').status_code, 404)
        for people in ((), (self.author,)):
            self.assertRedirects(
                self.post('preview', *people), f'{LIST}?journal={self.journal.slug}&year={self.year}',
            )
        self.assertEqual(self.client.post(LIST, {'step': 'preview', 'journal': 'x', 'year': 'x'}).status_code, 200)
        with self.assertRaises(ValidationError):
            service.chosen_reviewers(self.chief, self.journal, self.year, [str(number) for number in range(MAX_IN_ONE_BATCH + 1)])
        self.assertFalse(ReviewerCertificateBatch.objects.exists())

    def test_the_pages_ask_the_database_the_same_for_few_and_for_many(self):
        self.client.force_login(self.chief)
        batch = self.start(self.ada)

        def queries():
            counts = []
            for ask in (
                lambda: self.client.get(LIST),
                lambda: self.post('preview', *self.others),
                lambda: self.client.get(reverse('publishing:certificate_batch', args=[batch.pk])),
            ):
                with CaptureQueriesContext(connection) as counted:
                    ask()
                counts.append(len(counted))
            return counts

        queries()
        before = queries()
        self.others = [*self.others, *(make_user() for _ in range(5))]
        for paper, person in zip(self.papers, self.others[4:], strict=False):
            self.review(paper, person)
        for person in self.others[:3]:
            batch.items.create(reviewer=person, certificate=self.issue(person), status=Line.ISSUED)
        self.assertEqual(queries(), before)


class PersonalDataTests(ReviewersSetUp):
    def test_export_and_erasure(self):
        self.start(self.ada)
        certificate = ReviewerCertificate.objects.get()
        sections = collect_personal_data(self.ada.email)['sections']
        self.assertEqual(sections['reviewer_certificates']['records'][0]['reviewer_name'], 'Ada Reviewer')
        self.assertEqual(len(sections['reviewer_certificate_lists']['records']), 1)
        plan = plan_or_execute_erasure(self.ada.email, execute=True)
        self.assertTrue(plan.executed)
        self.assertIn('Certificates as a reviewer (the name goes, the number stays valid)', plan.anonymize)
        certificate.refresh_from_db()
        self.assertEqual((certificate.reviewer_name, certificate.status), ('', 'valid'))
        self.assertNotContains(self.client.get(certificate.get_check_url()), 'Ada')
        self.client.force_login(self.chief)
        self.assertEqual(self.client.get(reverse('publishing:certificate_pdf', args=[certificate.pk])).status_code, 404)
