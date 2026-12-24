"""The old research desk only finishes what it has: no way leads to a new paper there. Nothing here needs a moved paper."""

import re
from decimal import Decimal
from io import StringIO
from pathlib import Path

from django.conf import settings
from django.contrib import admin
from django.core.management import call_command
from django.db import connection
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from multition.testing import make_journal, make_user
from publishing.models import MovedSubmission, PublicationRecord
from research.models import FeeRule, ManuscriptSubmission, PeerReviewAssignment, ResearchCall
from research.tests_desk_rules import REAL_DOI, DeskCase, Status
from research.tests_move import MoveCase

PAPER = {
    'submission_code': 'MS-NEW', 'title': 'A new paper', 'abstract': 'Text.', 'authors_text': 'Jane Writer',
    'corresponding_email': 'jane@writer.example', 'field': 'Health', 'status': 'submitted',
}


class NoNewPaperTests(DeskCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.chief = make_user(is_staff=True, is_superuser=True, full_name='Olive Owner')
        cls.call = ResearchCall.objects.create(
            slug='papers', title='Call for papers', field='Health', description='Send us your work.',
            call_type=ResearchCall.CallType.ABSTRACT_CALL,
        )

    def setUp(self):
        self.client.force_login(self.chief)
        self.before = set(ManuscriptSubmission.objects.values_list('pk', flat=True))

    def assertNoNewPaper(self):
        self.assertEqual(set(ManuscriptSubmission.objects.values_list('pk', flat=True)), self.before)

    def test_only_the_two_sample_files_can_write_one(self):
        """New code that creates a paper of the old desk fails here. Papers belong to a journal."""
        writes = re.compile(
            r'(?<!class )\bManuscriptSubmission(\.objects\.(a?create|a?get_or_create|a?update_or_create|a?bulk_create))?\('
        )
        found = set()
        for app in Path(settings.BASE_DIR).iterdir():
            if not (app / '__init__.py').exists():
                continue
            for file in app.rglob('*.py'):
                if file.name.startswith('tests') or 'migrations' in file.parts:
                    continue
                if writes.search(file.read_text(encoding='utf-8')):
                    found.add(file.relative_to(settings.BASE_DIR).as_posix())
        self.assertEqual(found, {'research/seed_institute.py', 'demo_data/scenarios/research.py'})

    def test_pages(self):
        self.client.post(reverse('research_public:submit_manuscript'), PAPER)
        self.client.post(reverse('research_public:papers_list'), PAPER)
        for action in ('', 'create', 'create_paper', 'create_submission', 'submit'):
            self.client.post(reverse('research:submissions_desk'), {'action': action, **PAPER})
        self.assertNoNewPaper()

    def test_api(self):
        paper = self.paper
        for address in (
            reverse('api-submissions-list'), reverse('api-submissions-detail', args=[paper.pk]),
            reverse('api-public-papers-list'), reverse('api-public-papers-detail', args=[paper.slug]),
        ):
            for method in (self.client.post, self.client.put, self.client.patch):
                self.assertEqual(method(address, PAPER, content_type='application/json').status_code, 405, address)
        self.assertNoNewPaper()

    def test_admin(self):
        add = reverse('admin:research_manuscriptsubmission_add')
        self.assertEqual(self.client.get(add).status_code, 403)
        self.assertEqual(self.client.post(add, PAPER).status_code, 403)
        change = reverse('admin:research_manuscriptsubmission_change', args=[self.paper.pk])
        self.client.post(change, {**PAPER, '_saveasnew': 'Save as new'})
        self.assertNoNewPaper()
        forms = [
            inline for model_admin in admin.site._registry.values() for inline in model_admin.inlines
            if inline.model is ManuscriptSubmission
        ]
        self.assertEqual(forms, [])

    def test_a_call(self):
        self.client.post(reverse('research:calls_manage'), {'action': 'create_call', 'title': 'Another', **PAPER})
        self.client.post(reverse('research_public:call_apply', args=[self.call.slug]), {
            'full_name': 'Jane Writer', 'email': 'jane@writer.example', 'affiliation': 'City Hospital',
            'research_interests': 'Hearts.', **PAPER,
        })
        self.assertEqual(self.call.applications.count(), 1)
        self.assertNoNewPaper()

    def test_the_seed_command_brings_samples_only_to_a_developer(self):
        call_command('seed_multition', demo=True, stdout=StringIO())
        self.assertNoNewPaper()
        with override_settings(DEBUG=True):
            call_command('seed_multition', demo=True, stdout=StringIO())
        samples = ManuscriptSubmission.objects.exclude(pk__in=self.before)
        self.assertEqual(set(samples.values_list('submission_code', flat=True)), {'MS-2026-001', 'MS-2026-002'})


class FinishTests(DeskCase):
    def waive(self, paper, kind):
        self.client.force_login(self.finance)
        self.client.post(reverse('research:payments_ledger'), {
            'action': 'grant_waiver', 'submission_pk': paper.pk, 'fee_type': kind, 'waiver_reason': 'No funding for this study.',
        })
        paper.refresh_from_db()

    def test_a_paper_in_progress_goes_all_the_way(self):
        """From the open submission fee to the public page, with no paper moved and no journal anywhere."""
        paper = self.make_paper('MS-LAST', status=Status.FEE_PENDING)
        for kind in FeeRule.FeeType.values:
            FeeRule.objects.create(name=kind, fee_type=kind, amount_usd=Decimal('40.00'))
        self.assertContains(self.client.get(paper.get_checkout_url()), '40.00')
        self.waive(paper, FeeRule.FeeType.ABSTRACT_SUBMISSION)
        self.assertEqual(paper.status, Status.SUBMITTED)
        for reviewer in (self.reader_one, self.reader_two):
            self.desk(self.manager, 'assign_reviewer', paper, reviewer_pk=reviewer.pk)
            self.desk(
                reviewer, 'submit_review', paper, recommendation='accept', comments_to_author='Good work.',
                score_originality=4, score_methodology=4, score_reproducibility=4, score_clarity=4, coi_declared_none='on',
            )
        self.assertEqual(PeerReviewAssignment.objects.filter(submission=paper, completed_at__isnull=False).count(), 2)
        self.decide(self.manager, paper=paper)
        self.assertEqual(paper.status, Status.APPROVED)
        self.assertContains(self.client.get(paper.get_checkout_url()), '40.00')
        self.desk(self.manager, 'publish_paper', paper)
        self.assertEqual(paper.status, Status.APPROVED, 'The fee is still open.')
        self.waive(paper, FeeRule.FeeType.PUBLICATION_FEE)
        self.desk(self.manager, 'publish_paper', paper)
        self.assertEqual(paper.status, Status.PUBLISHED)
        self.client.logout()
        self.assertContains(self.client.get(paper.get_absolute_url()), paper.title)
        self.assertContains(self.client.get(reverse('research_public:papers_list')), paper.get_absolute_url())
        self.assertFalse(MovedSubmission.objects.exists())


class FindingTests(MoveCase):
    """The old list in the API and on the page finds a paper by what it shows now."""

    def found(self, **query):
        rows = self.client.get(reverse('api-public-papers-list'), query).json()
        rows = rows.get('results', rows) if isinstance(rows, dict) else rows
        return {row['submission_code'] for row in rows}

    def on_the_page(self, words):
        page = self.client.get(reverse('research_public:papers_list'), {'q': words})
        return {paper.submission_code for paper in page.context['papers']}

    def test_notices_without_any_move(self):
        self.published('MS-FIXED', notice_type='correction', notice_text='Table 2.')
        self.published('MS-GONE', notice_type='withdrawal', notice_text='By the authors.')
        self.assertEqual(self.found(notice_type='none'), {'MS-DONE'})
        self.assertEqual(self.found(notice_type='correction'), {'MS-FIXED'})
        self.assertEqual(self.found(notice_type='withdrawal'), {'MS-GONE'})
        self.assertEqual(self.found(notice_type=''), {'MS-DONE', 'MS-FIXED', 'MS-GONE'})
        self.assertEqual(self.client.get(reverse('api-public-papers-list'), {'notice_type': 'other'}).status_code, 400)

    def test_a_notice_that_the_journal_gave_after_the_move(self):
        self.published('MS-STAY')
        article = self.moved().publication_record
        self.assertEqual(self.found(notice_type='none'), {'MS-DONE', 'MS-STAY'})
        PublicationRecord.objects.filter(pk=article.pk).update(notice_type='retraction', notice_text='Taken back.')
        self.assertEqual(self.found(notice_type='retraction'), {'MS-DONE'})
        self.assertEqual(self.found(notice_type='none'), {'MS-STAY'})

    def test_the_old_notice_of_a_moved_paper_no_longer_counts(self):
        paper = self.published('MS-FIXED', notice_type='correction', notice_text='Table 2.')
        article = self.moved(paper).publication_record
        self.assertEqual(self.found(notice_type='correction'), {'MS-FIXED'})
        PublicationRecord.objects.filter(pk=article.pk).update(notice_type='retraction', notice_text='Taken back.')
        self.assertEqual(self.found(notice_type='correction'), set())
        self.assertEqual(self.found(notice_type='retraction', field=paper.field), {'MS-FIXED'})

    def test_a_doi_before_and_after_the_move(self):
        paper = self.published('MS-REAL', doi=REAL_DOI)
        self.assertEqual((self.found(search=REAL_DOI), self.on_the_page(REAL_DOI)), ({'MS-REAL'}, {'MS-REAL'}))
        self.run_move(paper=['MS-REAL'], registered_doi=['MS-REAL'])
        self.assertTrue(MovedSubmission.objects.filter(submission=paper).exists())
        self.assertEqual((self.found(search=REAL_DOI), self.on_the_page(REAL_DOI)), ({'MS-REAL'}, {'MS-REAL'}))

    def test_a_doi_that_the_journal_registered_later(self):
        article = self.moved().publication_record
        given = '10.1234/journal.77'
        self.assertEqual((self.found(search=given), self.on_the_page(given)), (set(), set()))
        PublicationRecord.objects.filter(pk=article.pk).update(doi=given)
        self.assertEqual((self.found(search=given), self.on_the_page(given)), ({'MS-DONE'}, {'MS-DONE'}))


class BeforeMigratingTests(DeskCase):
    """The commands that look at the data run with the new code on the old database, so they may not read new columns."""

    def columns(self, command):
        with CaptureQueriesContext(connection) as queries:
            call_command(command, stdout=StringIO())
        return ' '.join(query['sql'] for query in queries)

    def test_they_read_no_column_that_the_release_adds(self):
        make_journal('OLDJ')
        call = ResearchCall.objects.create(slug='papers', title='Call', field='Health', description='Text.')
        self.make_paper('MS-CALL', call=call)
        fees, papers = self.columns('check_fee_move'), self.columns('check_research_move')
        self.assertIn('"publishing_journal"', fees)
        self.assertIn('"research_researchcall"', papers)
        for new in ('"division_id"', '"takes_new_papers"'):
            self.assertNotIn(new, fees)
        for new in ('"journal_id"', '"takes_new_papers"', '"moved_from_research"', 'movedsubmission'):
            self.assertNotIn(new, papers)
