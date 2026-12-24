"""Moving papers of the research desk into a journal, and back. Everything runs through the two commands."""

import csv
import tempfile
from datetime import timedelta
from io import StringIO
from pathlib import Path
from unittest import mock

from django.core import mail
from django.core.exceptions import ValidationError
from django.core.management import CommandError, call_command
from django.db import IntegrityError, connection, transaction
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from accounts.access import can
from accounts.audit import events_visible_to
from accounts.models import AuditEvent
from multition.testing import grant, make_journal, make_manuscript, make_user
from payments.models import FeeRule as JournalFeeRule
from publishing.access_rules import EDITOR_IN_CHIEF, HANDLE_PAPER, PRODUCTION_EDITOR
from publishing.models import (
    EditorialDecisionRecord,
    Manuscript,
    ManuscriptAuthor,
    MovedSubmission,
    PeerReview,
    PublicationRecord,
    PublishingFeeInvoice,
    PublishingNotification,
)
from research.models import EditorialDecision, FeeRule, ManuscriptSubmission, PaymentTransaction
from research.moving import COLUMNS, author_problems, draft_lines, read_authors
from research.tests_desk_rules import FAKE_DOI, REAL_DOI, DeskCase, Status

Notice = ManuscriptSubmission.NoticeType
DAY = timedelta(days=1)
JANE = {
    'name': 'Jane Writer', 'department': '', 'affiliation': 'City Hospital', 'city': 'Nairobi', 'country': 'Kenya',
    'email': 'jane@writer.example', 'orcid': '',
}


class MoveCase(DeskCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.journal = make_journal('MOVE')
        cls.owner = make_user(email='owner@example.org', full_name='Olive Owner')
        cls.done = cls.published('MS-DONE')

    @classmethod
    def published(cls, code, *, reviews=2, editor=None, **extra):
        """A paper as the desk leaves it: reviewed, accepted, then published."""
        now = timezone.now()
        fields = {
            'status': Status.PUBLISHED, 'pdf_url': 'https://files.example.org/paper.pdf', 'keywords': 'heart, model',
            'ethics_statement': 'Approved by the ethics board.', 'data_availability_statement': 'On request.',
            'code_availability_statement': 'In a public archive.',
        }
        paper = cls.make_paper(code, **{**fields, 'status': Status.UNDER_REVIEW})
        case = cls('setUp')
        for reviewer in (cls.reader_one, cls.reader_two)[:reviews]:
            case.review(reviewer, paper, score_originality=4, confidential_to_editor='For the editor.')
        decision = EditorialDecision.objects.create(
            submission=paper, editor=editor or cls.manager, decision='accept', rationale='Sound methods.'
        )
        EditorialDecision.objects.filter(pk=decision.pk).update(created_at=now - 5 * DAY)
        values = {**fields, 'approved_at': now - 5 * DAY, 'published_at': now - 2 * DAY, 'created_at': now - 30 * DAY, **extra}
        ManuscriptSubmission.objects.filter(pk=paper.pk).update(**values)
        paper.refresh_from_db()
        return paper

    def file(self, *rows, **changes):
        """An authors file. Without rows it names Jane as the author of every paper."""
        rows = rows or [
            {'paper': code, **JANE, **changes} for code in ManuscriptSubmission.objects.values_list('submission_code', flat=True)
        ]
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = Path(folder.name) / 'authors.csv'
        with path.open('w', encoding='utf-8', newline='') as file:
            writer = csv.DictWriter(file, COLUMNS)
            writer.writeheader()
            writer.writerows(rows)
        return str(path)

    def run_move(self, *, apply=True, authors=True, exclude=('none',), **options):
        out = StringIO()
        if authors:
            options['authors'] = authors if isinstance(authors, str) else self.file()
        if apply:
            options['by'] = self.owner.email
        options = {'journal': 'MOVE', 'volume': '3', 'issue': '2', 'exclude': list(exclude), **options}
        call_command('move_research_papers', apply=apply, stdout=out, **options)
        return out.getvalue()

    def run_undo(self, *codes, apply=True):
        out = StringIO()
        call_command('undo_research_move', paper=list(codes), apply=apply, by=self.owner.email if apply else None, stdout=out)
        return out.getvalue()

    def moved(self, paper=None):
        self.run_move(paper=[(paper or self.done).submission_code])
        return Manuscript.objects.get(moved_record__submission=paper or self.done)

    def assertStays(self, paper, reason, **options):
        text = self.run_move(**options)
        line = next(line for line in text.splitlines() if line.startswith(f'{paper.submission_code}:'))
        self.assertIn('stays, because', line)
        self.assertIn(reason, line)
        self.assertFalse(MovedSubmission.objects.filter(submission=paper).exists())

    @staticmethod
    def old_addresses(paper):
        slug = {'slug': paper.slug}
        return {
            reverse('research_public:paper_detail', kwargs=slug): 'publishing:article_detail',
            reverse('research_public:paper_bibtex', kwargs=slug): 'publishing:article_cite_bibtex',
            reverse('research_public:paper_ris', kwargs=slug): 'publishing:article_cite_ris',
        }


class MoveTests(MoveCase):
    def test_without_apply_nothing_changes(self):
        before = AuditEvent.objects.count(), Manuscript.objects.count()
        text = self.run_move(apply=False)
        self.assertIn('MS-DONE: can move', text)
        self.assertIn('Jane Writer, City Hospital, jane@writer.example', text)
        self.assertIn('Not in the old record, so check it: author 1 city, author 1 country', text)
        self.assertIn('Can move: 1. Stay: 1. Moved before: 0.', text)
        self.assertIn('Nothing was changed', text)
        self.assertEqual((AuditEvent.objects.count(), Manuscript.objects.count()), before)

    def test_what_a_moved_paper_holds(self):
        old = ManuscriptSubmission.objects.filter(pk=self.done.pk).values().get()
        paper = self.moved()
        article = paper.publication_record
        self.assertEqual(ManuscriptSubmission.objects.filter(pk=self.done.pk).values().get(), old)
        self.assertEqual((paper.title, paper.abstract, paper.keywords), ('Paper MS-DONE', 'Abstract.', 'heart, model'))
        self.assertEqual(paper.status, Manuscript.Status.PUBLISHED)
        self.assertEqual(paper.ethical_approval_info, 'Approved by the ethics board.')
        self.assertEqual(paper.data_availability_statement, 'On request.\n\nCode availability: In a public archive.')
        self.assertEqual((paper.submitted_at, paper.published_at), (self.done.created_at, self.done.published_at))
        self.assertEqual(paper.accepted_at, self.done.editorial_decisions.get().created_at)
        self.assertEqual((article.article_number, article.volume, article.issue), ('MS-DONE', '3', '2'))
        self.assertEqual(article.publication_date, timezone.localdate(self.done.published_at))
        reviews = {review.reviewer: review for review in paper.peer_reviews.all()}
        self.assertEqual(set(reviews), {self.reader_one, self.reader_two})
        old_review = self.done.peer_reviews.get(reviewer=self.reader_one)
        new_review = reviews[self.reader_one]
        for name in ('assigned_at', 'completed_at', 'recommendation', 'score_originality', 'comments_to_author'):
            self.assertEqual(getattr(new_review, name), getattr(old_review, name), name)
        self.assertEqual(new_review.confidential_comments_to_editor, 'For the editor.')
        decision = paper.editorial_decisions.get()
        self.assertEqual((decision.editor, decision.decision, decision.internal_notes), (self.manager, 'accept', 'Sound methods.'))
        self.assertEqual(decision.created_at, paper.accepted_at)

    def test_nothing_is_made_up(self):
        paper = self.moved()
        article = paper.publication_record
        for name in ('funding_declaration', 'ai_use_disclosure_type', 'policy_version_accepted', 'cover_letter'):
            self.assertEqual(getattr(paper, name), '', name)
        for name in ('originality_confirmed', 'no_parallel_submission_confirmed', 'license_policy_confirmed', 'set_fees_apply'):
            self.assertIs(getattr(paper, name), False, name)
        self.assertIsNone(paper.template_version)
        self.assertEqual((article.page_range, article.doi, article.display_doi), ('', '', 'Not assigned'))
        self.assertIsNone(paper.peer_reviews.first().score_significance)
        self.assertEqual(paper.editorial_decisions.get().decision_letter, '')
        self.assertFalse(paper.versions.exists() or paper.state_transitions.exists())
        paper.save()
        self.assertIsNone(paper.template_version)

    def test_no_mail_no_fee_no_notification(self):
        for kind in (JournalFeeRule.Kind.PAPER_SUBMISSION, JournalFeeRule.Kind.PAPER_PUBLICATION):
            JournalFeeRule.objects.create(
                kind=kind, journal=self.journal, amount=50, currency='USD', status='approved', starts_at=timezone.now() - 90 * DAY
            )
        with self.captureOnCommitCallbacks(execute=True) as calls:
            self.moved()
        self.assertEqual((mail.outbox, calls), ([], []))
        self.assertFalse(PublishingFeeInvoice.objects.exists() or PublishingNotification.objects.exists())
        self.assertFalse(PaymentTransaction.objects.exists())

    def test_a_second_run_changes_nothing(self):
        self.run_move()
        before = Manuscript.objects.count(), AuditEvent.objects.count(), PeerReview.objects.count()
        text = self.run_move()
        self.assertIn('MS-DONE: moved before', text)
        self.assertIn('Moved: 0. Stay: 1. Moved before: 1.', text)
        self.assertEqual((Manuscript.objects.count(), AuditEvent.objects.count(), PeerReview.objects.count()), before)

    def test_the_audit_log_names_who_moved_what(self):
        paper = self.moved()
        event = AuditEvent.objects.get(action='research.manuscript.moved_to_journal')
        self.assertEqual((event.actor, event.resource_id), (self.owner, str(self.done.pk)))
        self.assertEqual(event.metadata['manuscript'], paper.manuscript_number)
        self.assertEqual(event.metadata['added_by_hand'], ['author 1 city', 'author 1 country'])

    def test_one_failure_leaves_the_other_papers_alone(self):
        other = self.published('MS-OTHER')
        original = PublicationRecord.objects.create

        def fail_once(**fields):
            if fields['article_number'] == 'MS-DONE':
                raise RuntimeError('disk full')
            return original(**fields)

        with mock.patch.object(PublicationRecord.objects, 'create', side_effect=fail_once):
            text = self.run_move()
        self.assertIn('MS-DONE: stays, because an error stopped it: RuntimeError: disk full', text)
        self.assertEqual(MovedSubmission.objects.get().submission, other)
        self.assertEqual(Manuscript.objects.count(), 1)
        self.assertEqual((ManuscriptAuthor.objects.count(), PeerReview.objects.count()), (1, 2))

    def test_the_arguments_that_nobody_may_forget(self):
        for missing in ('journal', 'volume', 'issue', 'exclude'):
            given = {'journal': 'MOVE', 'volume': '1', 'issue': '1', 'exclude': 'none'}
            given.pop(missing)
            with self.subTest(missing), self.assertRaisesMessage(CommandError, missing):
                call_command('move_research_papers', *[f'--{name}={value}' for name, value in given.items()], stdout=StringIO())
        for wrong in ({'journal': 'NOPE'}, {'exclude': ['MS-TYPO']}, {'paper': ['MS-TYPO']}, {'volume': ' '}, {'by': 'x@y.example'}):
            with self.subTest(wrong), self.assertRaises(CommandError):
                self.run_move(**{**wrong}) if 'by' not in wrong else call_command(
                    'move_research_papers', journal='MOVE', volume='1', issue='1', exclude=['none'], apply=True, stdout=StringIO(), **wrong
                )
        self.assertFalse(MovedSubmission.objects.exists())


class WhatStaysTests(MoveCase):
    """Every kind of paper that check_research_move counts, and the other things a journal needs."""

    def test_only_published_papers_move(self):
        for status in (
            Status.DRAFT, Status.FEE_PENDING, Status.SUBMITTED, Status.SCREENING, Status.UNDER_REVIEW,
            Status.REVISION_REQUESTED, Status.APPROVED,
        ):
            with self.subTest(status):
                ManuscriptSubmission.objects.filter(pk=self.done.pk).update(status=status)
                self.assertStays(self.done, 'it is not finished on the research desk')
        ManuscriptSubmission.objects.filter(pk=self.done.pk).update(status=Status.REJECTED)
        self.assertStays(self.done, 'it was rejected')

    def test_a_sample_paper_stays_when_it_is_named(self):
        sample = self.published('MS-2026-001', doi=FAKE_DOI)
        self.assertStays(sample, 'you excluded it', exclude=['MS-2026-001'])
        self.assertTrue(MovedSubmission.objects.filter(submission=self.done).exists())

    def test_an_open_fee_keeps_an_accepted_paper_on_the_desk(self):
        FeeRule.objects.create(name='Fee', amount_usd=100)
        waiting = self.published('MS-FEE', status=Status.APPROVED, published_at=None)
        self.assertStays(waiting, 'it is not finished on the research desk')

    def test_no_acceptance(self):
        never = self.make_paper('MS-NEVER', status=Status.PUBLISHED, published_at=timezone.now(), pdf_url='https://files.example.org/a.pdf')
        self.assertStays(never, 'its last decision is not an acceptance')

    def test_decided_or_reviewed_by_somebody_who_may_be_an_author(self):
        own = self.published('MS-OWN', authors_text='Rose Achieng, City Hospital, jane@writer.example')
        self.assertStays(own, 'somebody who may be an author reviewed it or decided about it', authors=self.file(name='Rose Achieng'))
        read = self.published('MS-READ', authors_text='Jane Writer and Omar Hassan, City Hospital, jane@writer.example')
        self.assertStays(read, 'it has 1 completed reviews and the journal asks for 2')

    def test_too_few_reviews(self):
        self.assertStays(self.published('MS-ONE', reviews=1), 'it has 1 completed reviews and the journal asks for 2')

    def test_an_invented_doi_is_left_behind_and_a_real_one_needs_a_person(self):
        invented, real = self.published('MS-FAKE', doi=FAKE_DOI), self.published('MS-REAL', doi=REAL_DOI)
        self.assertStays(real, 'nobody has confirmed that its DOI is registered')
        article = PublicationRecord.objects.get(article_number='MS-FAKE')
        self.assertEqual((article.doi, article.doi_status), ('', PublicationRecord.DOIStatus.NOT_ASSIGNED))
        self.assertEqual(article.manuscript.moved_record.submission, invented)
        self.run_move(registered_doi=['MS-REAL'])
        article = PublicationRecord.objects.get(article_number='MS-REAL')
        self.assertEqual(article.doi_url, f'https://doi.org/{REAL_DOI}')

    def test_two_articles_never_share_a_doi(self):
        self.published('MS-REAL', doi=REAL_DOI)
        twin = self.published('MS-TWIN', doi=REAL_DOI)
        self.assertStays(twin, 'another article has its DOI', registered_doi=['MS-REAL', 'MS-TWIN'])

    def test_facts_of_the_paper_that_the_journal_cannot_show(self):
        for number, (changes, reason) in enumerate((
            ({'published_at': None}, 'no date of publication'),
            ({'pdf_url': ''}, 'no link to a PDF'),
            ({'pdf_url': 'ftp://files.example.org/a.pdf'}, 'no link to a PDF'),
            ({'review_mode': 'single_blind'}, 'reviewed in another way'),
            ({'license_spdx': 'CC-BY-NC-4.0'}, 'its licence'),
            ({'license_spdx': 'Unknown'}, 'its licence'),
            ({'version_label': 'draft b'}, 'whole numbers'),
            ({'created_at': timezone.now()}, 'contradict each other'),
            ({'notice_type': Notice.WITHDRAWAL, 'notice_text': 'Withdrawn.'}, 'its notice'),
            ({'notice_type': Notice.CORRECTION}, 'its notice'),
            ({'status': Status.RETRACTED}, 'its notice'),
            ({'notice_type': Notice.RETRACTION, 'notice_text': 'Wrong data.'}, 'its notice'),
        )):
            with self.subTest(reason, changes=changes):
                self.assertStays(self.published(f'MS-BAD-{number}', **changes), reason)

    def test_notices_move_with_the_paper(self):
        retracted = self.published('MS-RET', status=Status.RETRACTED, notice_type=Notice.RETRACTION, notice_text='Wrong data.')
        corrected = self.published('MS-COR', notice_type=Notice.CORRECTION, notice_text='Table 2 fixed.')
        self.run_move()
        for old, status in ((retracted, 'retracted'), (corrected, 'published')):
            paper = Manuscript.objects.get(moved_record__submission=old)
            self.assertEqual(paper.status, status)
            self.assertEqual(
                (paper.publication_record.notice_type, paper.publication_record.notice_text), (old.notice_type, old.notice_text)
            )
            self.assertContains(self.client.get(paper.publication_record.get_absolute_url()), old.notice_text)

    def test_an_address_that_a_journal_paper_has_already(self):
        taken = make_manuscript(self.journal, self.reader_two, slug=self.done.slug)
        paper = self.moved()
        self.assertNotIn(paper.slug, ('', taken.slug))
        old, _ = next(iter(self.old_addresses(self.done).items()))
        self.assertRedirects(self.client.get(old), paper.publication_record.get_absolute_url(), status_code=301)


class AuthorTests(MoveCase):
    def problems(self, paper, *rows):
        return ' / '.join(author_problems(paper, [{**JANE, **row} for row in rows]))

    def test_a_person_has_to_read_every_author_list(self):
        self.assertStays(self.done, 'a person has to put its authors in the authors file', authors=False)
        text = self.run_move(apply=False, authors=False)
        self.assertIn('MS-DONE,Jane Writer,,,,,jane@writer.example,', text)

    def test_the_file_has_to_agree_with_the_old_text(self):
        self.assertEqual(self.problems(self.done, {}), '')
        self.assertIn('no city', self.problems(self.done, {'city': ''}))
        self.assertIn('name of author 1 is not in the old', self.problems(self.done, {'name': 'John Other'}))
        self.assertIn('address of author 1 is not valid', self.problems(self.done, {'email': 'jane'}))
        self.assertIn('ORCID iD of author 1 is not valid', self.problems(self.done, {'orcid': '123'}))
        self.assertIn('same address', self.problems(self.done, {}, {}))
        self.assertIn('too long', self.problems(self.done, {'city': 'x' * 101}))
        self.assertIn('belongs to none of the authors', self.problems(self.done, {'email': 'other@writer.example'}))
        two = self.make_paper('MS-TWO', authors_text=(
            'Jane Writer, City Hospital, jane@writer.example; Max Second 0000-0002-1825-0097 max@writer.example'
        ))
        self.assertIn('an address in the old author text is missing', self.problems(two, {}))
        self.assertIn('an ORCID iD in the old author text is missing', self.problems(two, {}))
        second = {'name': 'Max Second', 'email': 'max@writer.example', 'orcid': '0000-0002-1825-0097'}
        self.assertEqual(self.problems(two, {}, second), '')
        self.assertEqual(draft_lines(two)[1][5:], ['', 'max@writer.example', '0000-0002-1825-0097'])

    def test_a_file_without_the_right_columns(self):
        with self.assertRaisesMessage(ValidationError, 'no column'):
            read_authors(['paper,name', 'MS-DONE,Jane Writer'])

    def test_an_account_is_never_guessed_from_an_address(self):
        make_user(email='jane@writer.example')
        self.assertIsNone(self.moved().submitting_author)

    def test_the_account_of_the_old_record_goes_with_the_paper(self):
        writer = make_user(email='jane@writer.example')
        ManuscriptSubmission.objects.filter(pk=self.done.pk).update(corresponding_author=writer)
        self.assertEqual(self.moved().submitting_author, writer)

    def test_an_address_that_was_private_stays_private(self):
        hidden = self.published('MS-HIDE', authors_text='Jane Writer, City Hospital')
        shown = self.moved()
        self.assertContains(self.client.get(shown.publication_record.get_absolute_url()), 'jane@writer.example')
        self.assertNotContains(self.client.get(self.moved(hidden).publication_record.get_absolute_url()), 'jane@writer.example')


class AddressTests(MoveCase):
    def test_old_addresses_work_before_and_lead_on_afterwards(self):
        for old in self.old_addresses(self.done):
            self.assertEqual(self.client.get(old).status_code, 200, old)
        paper = self.moved()
        for old, new in self.old_addresses(self.done).items():
            response = self.client.get(old)
            self.assertRedirects(response, reverse(new, kwargs={'slug': paper.slug}), status_code=301)
            self.assertIn('max-age=3600', response['Cache-Control'])

    def test_the_api_entry(self):
        old = reverse('api-public-papers-detail', kwargs={'slug': self.done.slug})
        self.assertEqual(self.client.get(old).json()['submission_code'], 'MS-DONE')
        paper = self.moved()
        response = self.client.get(old)
        self.assertRedirects(
            response, reverse('api-publishing-publications-detail', kwargs={'pk': paper.publication_record.pk}), status_code=301
        )
        self.assertEqual(self.client.get(response.url).json()['article_number'], 'MS-DONE')

    def test_a_paper_in_a_journal_that_is_switched_off_is_not_public(self):
        other = self.published('MS-STAY')
        paper = self.moved()
        type(self.journal).objects.filter(pk=self.journal.pk).update(is_active=False)
        entry = reverse('api-public-papers-detail', kwargs={'slug': self.done.slug})
        for address in (*self.old_addresses(self.done), entry):
            answer = self.client.get(address)
            self.assertEqual((answer.status_code, answer.get('Location')), (404, None), address)
        for address in (
            reverse('research_public:papers_list'), reverse('api-public-papers-list'), reverse('website:rss_feed'),
            reverse('django.contrib.sitemaps.views.sitemap'),
        ):
            page = self.client.get(address)
            self.assertContains(page, other.slug)
            for sign in (paper.slug + '/', self.done.slug + '/', 'MS-DONE'):
                self.assertNotContains(page, sign)

    def test_the_private_link_of_the_author_keeps_working(self):
        link = self.done.get_checkout_url()
        before = self.client.get(link)
        self.moved()
        after = self.client.get(link)
        self.assertEqual((before.status_code, after.status_code), (200, 200))
        self.assertContains(after, 'MS-DONE')

    def test_the_article_page_says_where_the_paper_comes_from(self):
        paper = self.moved()
        page = self.client.get(paper.publication_record.get_absolute_url())
        self.assertContains(page, 'as MS-DONE. It passed 0 of 6 checks there.')
        self.assertContains(page, 'Download PDF')
        for absent in ('Official Branded PDF', 'Funding:', 'pp. )', 'No external funding'):
            self.assertNotContains(page, absent)
        pdf = self.client.get(reverse('publishing:article_download_pdf', kwargs={'slug': paper.slug}))
        self.assertRedirects(pdf, 'https://files.example.org/paper.pdf', fetch_redirect_response=False)

    def test_every_public_page_that_lists_articles(self):
        paper = self.moved()
        for address in (
            reverse('publishing:publications_repository'),
            reverse('publishing:journal_issue', kwargs={'slug': self.journal.slug, 'volume': '3', 'issue': '2'}),
            reverse('publishing:journal_archive', kwargs={'slug': self.journal.slug}),
            reverse('django.contrib.sitemaps.views.sitemap'),
            reverse('website:rss_feed'),
        ):
            page = self.client.get(address)
            self.assertEqual(page.status_code, 200, address)
            if 'archive' not in address:
                self.assertContains(page, paper.publication_record.get_absolute_url())

    def test_old_lists_lead_to_the_article_and_show_its_notice(self):
        paper = self.moved()
        article = paper.publication_record
        PublicationRecord.objects.filter(pk=article.pk).update(notice_type='retraction', notice_text='Taken back.')
        Manuscript.objects.filter(pk=paper.pk).update(status='retracted')
        page = self.client.get(reverse('research_public:papers_list'))
        self.assertContains(page, article.get_absolute_url())
        self.assertContains(page, 'Taken back.')
        listed = self.client.get(reverse('api-public-papers-list')).json()
        listed = listed.get('results', listed) if isinstance(listed, dict) else listed
        self.assertEqual([row['notice_type'] for row in listed], ['retraction'])

    def test_a_longer_list_needs_no_more_queries(self):
        self.moved()
        address = reverse('research_public:papers_list')
        self.client.get(address)
        few = self.count(address)
        for number in range(3):
            self.moved(self.published(f'MS-MORE-{number}'))
        self.assertEqual(self.count(address), few)

    def count(self, address):
        with CaptureQueriesContext(connection) as queries:
            self.client.get(address)
        return len(queries)

    def test_the_sitemap_names_each_paper_once(self):
        from website.feeds import PublicUpdatesFeed
        from website.sitemaps import ApprovedPaperSitemap, PublishingArticleSitemap

        other = self.published('MS-STAY')
        paper = self.moved()
        self.assertEqual(list(ApprovedPaperSitemap().items()), [other])
        self.assertEqual(list(PublishingArticleSitemap().items()), [paper.publication_record])
        papers = [row[2] for row in PublicUpdatesFeed().items() if row[0] == 'paper']
        self.assertCountEqual(papers, [self.done, other])
        Manuscript.objects.filter(pk=paper.pk).update(status='retracted')
        self.assertEqual([row[2] for row in PublicUpdatesFeed().items() if row[0] == 'paper'], [other])


class OldDeskTests(MoveCase):
    def test_the_old_record_can_be_read_but_not_changed(self):
        paper = self.moved()
        page = self.open_page(self.manager, self.done)
        self.assertContains(page, paper.manuscript_number)
        self.assertNotContains(page, 'name="action"')
        response = self.desk(
            self.manager, 'post_notice', self.done, notice_type=Notice.CORRECTION, notice_text='Changed on the old desk.'
        )
        self.assertContains(response, 'This paper has moved to a journal.')
        self.assertEqual(self.done.notice_type, Notice.NONE)
        with self.assertRaisesMessage(ValidationError, 'moved to a journal'):
            EditorialDecision.objects.create(submission=self.done, editor=self.manager, decision='reject', rationale='No.')


class UndoTests(MoveCase):
    def test_a_move_can_be_undone(self):
        paper = self.moved()
        self.client.get(paper.publication_record.get_absolute_url())
        self.client.get(reverse('publishing:article_download_pdf', kwargs={'slug': paper.slug}))  # Counts a download.
        self.assertIn('MS-DONE: can go back', self.run_undo('MS-DONE', apply=False))
        self.assertTrue(MovedSubmission.objects.exists())
        self.assertIn('MS-DONE: back on the research desk', self.run_undo('MS-DONE'))
        for model in (Manuscript, ManuscriptAuthor, PeerReview, EditorialDecisionRecord, PublicationRecord, MovedSubmission):
            self.assertFalse(model.objects.exists(), model)
        for old in self.old_addresses(self.done):
            self.assertEqual(self.client.get(old).status_code, 200, old)
        event = AuditEvent.objects.get(action='research.manuscript.move_undone')
        self.assertEqual((event.actor, event.resource_id), (self.owner, str(self.done.pk)))
        self.assertIn('MS-DONE: moved', self.run_move())

    def test_anything_that_happened_in_the_journal_stops_it(self):
        paper = self.moved()
        article, author, review = paper.publication_record, paper.authors.get(), paper.peer_reviews.first()
        changes = (
            ('publishing.PublicationRecord', lambda: PublicationRecord.objects.filter(pk=article.pk).update(notice_text='New.')),
            ('publishing.Manuscript', lambda: Manuscript.objects.filter(pk=paper.pk).update(title='New')),
            ('publishing.ManuscriptAuthor', lambda: ManuscriptAuthor.objects.filter(pk=author.pk).update(city='Mombasa')),
            ('publishing.PeerReview', lambda: PeerReview.objects.filter(pk=review.pk).delete()),
            ('publishing.PublicationVersionHistory', lambda: article.version_history.create(version_number=2, notice_text='x')),
            ('publishing.PublishingNotification', lambda: PublishingNotification.objects.create(
                recipient=self.owner, manuscript=paper, event_type='x', subject='x', body='x')),
        )
        for label, change in changes:
            with self.subTest(label), self.assertRaises(ZeroDivisionError), transaction.atomic():
                change()
                for apply in (False, True):
                    out = StringIO()
                    with self.assertRaisesMessage(CommandError, 'Only a backup'):
                        call_command(
                            'undo_research_move', paper=['MS-DONE'], apply=apply, by=self.owner.email, stdout=out
                        )
                    self.assertIn(f'it was changed in the journal since the move ({label})', out.getvalue())
                self.assertTrue(MovedSubmission.objects.exists())
                raise ZeroDivisionError  # Take the change back.
        self.run_undo('MS-DONE')

    def test_a_paper_that_never_moved(self):
        with self.assertRaisesMessage(CommandError, 'have not moved: MS-DESK-1'):
            self.run_undo('MS-DESK-1')


class NoAccountTests(MoveCase):
    """A moved paper may have no submitting author. Nothing else may."""

    def setUp(self):
        self.article = self.moved()
        self.chief = make_user(full_name='Clara Chief')
        grant(self.chief, EDITOR_IN_CHIEF, self.journal)
        grant(self.chief, PRODUCTION_EDITOR, self.journal)

    def test_the_database_refuses_any_other_paper_without_an_author(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            make_manuscript(self.journal, None)
        self.assertFalse(Manuscript.objects.filter(moved_from_research=True, moved_record=None).exists())

    def test_pages_of_the_portal(self):
        self.client.force_login(self.chief)
        number = {'manuscript_number': self.article.manuscript_number}
        for page in ('manuscript_detail', 'editorial_manage', 'production_manage'):
            self.assertEqual(self.client.get(reverse(f'publishing:{page}', kwargs=number)).status_code, 200, page)
        self.assertEqual(self.client.get(reverse('publishing:production_studio')).status_code, 200)
        self.assertContains(self.client.get(reverse('publishing:editorial_desk')), 'No account')

    def test_admin_pages(self):
        boss = make_user(is_superuser=True, is_staff=True)
        self.client.force_login(boss)
        for address in (
            reverse('admin:publishing_manuscript_changelist'),
            reverse('admin:publishing_manuscript_change', args=[self.article.pk]),
            reverse('admin:research_manuscriptsubmission_change', args=[self.done.pk]),
        ):
            self.assertEqual(self.client.get(address, follow=True).status_code, 200, address)

    def test_a_listed_author_never_handles_the_paper(self):
        writer = make_user(email='jane@writer.example', full_name='Somebody Else')
        grant(writer, EDITOR_IN_CHIEF, self.journal)
        self.assertTrue(can(self.chief, HANDLE_PAPER, self.article))
        self.assertFalse(can(writer, HANDLE_PAPER, self.article))

    def test_an_empty_author_hides_no_other_audit_events(self):
        event = AuditEvent.objects.create(action='publishing.settings', resource_type='journal', actor=self.owner)
        self.assertIn(event, events_visible_to(self.reader_one))

    def test_a_correction_keeps_the_real_pdf(self):
        self.client.force_login(self.chief)
        page = reverse('publishing:production_manage', kwargs={'manuscript_number': self.article.manuscript_number})
        response = self.client.post(page, {'action': 'generate_preview'}, follow=True)
        self.assertContains(response, 'no manuscript file to make a new PDF from')
        self.client.post(page, {
            'action': 'save_metadata', 'article_number': 'MS-DONE', 'volume': '3', 'issue': '2', 'page_range': '', 'notice_type': 'retraction',
            'notice_text': 'The data were wrong.', 'publication_date': self.article.publication_record.publication_date.isoformat(),
        })
        article = PublicationRecord.objects.get(manuscript=self.article)
        self.assertEqual((article.notice_type, article.version_number), ('retraction', 2))
        self.assertEqual(article.manuscript.status, 'retracted')
        self.assertFalse(article.final_pdf_file or article.preview_pdf_file)
        self.assertEqual(article.version_history.get().archived_pdf_name, '')
        self.assertEqual(self.client.get(article.get_absolute_url()).status_code, 200)
        self.assertEqual(mail.outbox, [])

    def test_personal_data_of_an_author_without_an_account(self):
        from security_ops.privacy import collect_personal_data, plan_or_execute_erasure

        sections = collect_personal_data('jane@writer.example')['sections']
        self.assertEqual(len(sections['manuscripts']['records']), 1)
        kept = plan_or_execute_erasure('jane@writer.example').retain['Manuscripts and research submissions']
        self.assertEqual(kept[0], ManuscriptSubmission.objects.count() + 1)


class JournalThatOnlyKeepsArticlesTests(MoveCase):
    def test_it_takes_no_new_papers_and_stays_public(self):
        self.journal.takes_new_papers = False
        self.journal.save()
        paper = self.moved()
        self.assertFalse(self.journal.accepts_submissions)
        self.assertNotIn(self.journal, type(self.journal).objects.accepting_submissions())
        self.assertContains(self.client.get(self.journal.get_absolute_url()), 'does not accept new submissions')
        self.assertEqual(self.client.get(paper.publication_record.get_absolute_url()).status_code, 200)
