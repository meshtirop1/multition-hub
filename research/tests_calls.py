"""A call names a journal, and its papers go through the form of the journals."""

from decimal import Decimal
from html import unescape
from io import BytesIO
from unittest import mock

from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from docx import Document

from accounts.models import AuditEvent
from multition.testing import make_journal, make_user
from payments.models import FeeRule
from payments.tests_fee_rules import approved_rule
from publishing.models import Manuscript
from research.models import CallPaper, ManuscriptSubmission, Publication, ResearchCall, ResearcherApplication
from research.tests_desk_rules import DeskCase

SEND = 'publishing:submit_manuscript'


class CallCase(DeskCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.journal, cls.other = make_journal('CALLA'), make_journal('CALLB')
        cls.author = make_user(full_name='Grace Njeri')
        cls.call = cls.make_call('papers', cls.journal)

    @classmethod
    def make_call(cls, slug, journal=None, **extra):
        fields = {
            'title': f'Call {slug}', 'field': 'Health', 'description': 'Send us your work.',
            'call_type': ResearchCall.CallType.ABSTRACT_CALL, 'submission_fee_usd': Decimal('77.00'),
            'publication_fee_usd': Decimal('88.00'),
        }
        return ResearchCall.objects.create(slug=slug, journal=journal, **{**fields, **extra})

    def save_draft(self, address, journal, title='Draft for a call'):
        return self.client.post(address, {
            'submission_mode': 'draft', 'declarations_present': '1', 'journal': journal.pk, 'title': title,
            'article_type': 'Original Research', 'abstract': 'Work in progress.', 'keywords': 'one, two, three',
        })


class OldAddressTests(CallCase):
    old = '/research/submit/'

    def test_the_old_address_leads_to_the_journals_and_keeps_the_call(self):
        self.client.force_login(self.author)
        target = reverse(SEND)
        self.assertRedirects(self.client.get(self.old), target)
        self.assertRedirects(self.client.get(self.old, {'call': 'papers'}), f'{target}?call=papers')

    def test_a_form_sent_to_the_old_address_makes_no_paper(self):
        before = ManuscriptSubmission.objects.count()
        response = self.client.post(self.old, {'title': 'Old form', 'corresponding_email': 'x@example.org'})
        self.assertEqual((response.status_code, response['Location']), (302, reverse(SEND)))
        self.assertEqual(ManuscriptSubmission.objects.count(), before)

    def test_an_unknown_closed_or_other_kind_of_call_is_dropped(self):
        self.make_call('closed', self.journal, is_open=False)
        self.make_call('people', call_type=ResearchCall.CallType.FELLOWSHIP)
        for value in ('nothing', 'closed', 'people', '//evil.example', 'papers&next=//evil.example'):
            self.assertEqual(self.client.get(self.old, {'call': value})['Location'], reverse(SEND), value)

    def test_signing_in_keeps_the_call(self):
        response = self.client.get(self.old, {'call': 'papers'}, follow=True)
        self.assertIn('next=/publishing/portal/author/submit/%3Fcall%3Dpapers', response.redirect_chain[-1][0])
        self.assertContains(response, 'Sign in or create an account to send a paper')

    def test_the_old_address_is_not_in_the_sitemap(self):
        self.assertNotContains(self.client.get('/sitemap.xml'), self.old)


class SendingTests(CallCase):
    def setUp(self):
        self.client.force_login(self.author)
        self.address = f'{reverse(SEND)}?call=papers'

    def test_the_form_starts_with_the_journal_of_the_call(self):
        response = self.client.get(self.address)
        self.assertEqual(response.context['form'].initial['journal'], self.journal)
        self.assertContains(response, 'You are answering the call')

    def test_a_draft_answers_the_call_and_keeps_it_when_resumed(self):
        self.save_draft(self.address, self.journal)
        paper = Manuscript.objects.get(title='Draft for a call')
        self.assertEqual(paper.call_answer.call, self.call)
        page = reverse('publishing:resume_draft', args=[paper.manuscript_number])
        self.assertContains(self.client.get(page), 'You are answering the call')
        self.save_draft(page, self.journal, 'New title')
        self.assertEqual(CallPaper.objects.get().manuscript, paper)

    def send(self, journal, title):
        paper, document = BytesIO(), Document()
        document.add_heading('Abstract')  # The clean copy for blinded reviewers starts here.
        document.add_paragraph('We measured a signal.')
        document.save(paper)
        return self.client.post(self.address, {
            'journal': journal.pk, 'title': title, 'abstract': ' '.join(['signal'] * 90), 'keywords': 'one, two, three',
            'article_type': 'Original Research', 'funding_declaration': 'None.', 'coi_declaration': 'None.',
            'co_authors_lines': f'Grace Njeri | Cardiology | City Hospital | Nairobi | Kenya | {self.author.email} | | yes',
            'ai_use_disclosure_type': Manuscript.AIDisclosureType.NONE,
            'manuscript_file': SimpleUploadedFile('paper.docx', paper.getvalue()),
        })

    @mock.patch('publishing.portal_views.dispatch_verification_pipeline')
    def test_a_sent_paper_answers_the_call_only_in_its_journal(self, checks):
        for journal, answers in ((self.journal, True), (self.other, False)):
            title = f'Paper for {journal.code}'
            response = self.send(journal, title)
            self.assertEqual(response.status_code, 302)
            paper = Manuscript.objects.get(title=title)
            self.assertEqual(CallPaper.objects.filter(manuscript=paper).exists(), answers)
        self.assertEqual(checks.call_count, 2)

    def test_without_a_call_nothing_is_noted(self):
        self.save_draft(reverse(SEND), self.journal)
        self.assertFalse(CallPaper.objects.exists())

    def test_a_call_without_a_journal_lets_the_author_choose(self):
        self.make_call('free')
        self.save_draft(f'{reverse(SEND)}?call=free', self.other)
        self.assertEqual(CallPaper.objects.get().call.slug, 'free')


class CallPageTests(CallCase):
    def test_the_page_and_the_api_show_the_fees_of_the_journal(self):
        approved_rule(FeeRule.Kind.PAPER_SUBMISSION, self.journal, '15.00')
        self.make_call('undecided')
        response = self.client.get(reverse('research_public:calls_list'))
        self.assertContains(response, 'Submission fee: USD 15.00')
        self.assertContains(response, self.journal.title)
        self.assertContains(response, 'The journal you choose sets the fees')
        for old in ('USD 77.00', 'USD 88.00', 'Waivers available'):
            self.assertNotContains(response, old)
        data = self.client.get('/api/v1/public/calls/').json()
        rows = {row['slug']: row for row in data.get('results', data)}
        self.assertEqual(
            [rows['papers'][name] for name in ('journal', 'review_mode', 'submission_fee_usd', 'publication_fee_usd')],
            [self.journal.slug, self.journal.review_model, '15.00', '0.00'],
        )
        self.assertIsNone(rows['undecided']['submission_fee_usd'])

    def test_more_calls_need_no_more_queries(self):
        def queries(address):
            with CaptureQueriesContext(connection) as seen:
                self.assertEqual(self.client.get(address).status_code, 200)
            return len(seen)

        approved_rule(FeeRule.Kind.PAPER_SUBMISSION, self.journal, '15.00')
        self.make_call('two', self.other)
        addresses = ('/api/v1/public/calls/', reverse('research_public:calls_list'))
        for address in addresses:
            queries(address)  # Fills the caches of the site.
        with_two = [queries(address) for address in addresses]
        for number in range(4):
            self.make_call(f'more-{number}', make_journal(f'MORE{number}'))
        self.assertEqual([queries(address) for address in addresses], with_two)
        self.assertEqual(self.client.get(f'{addresses[0]}papers/').json()['submission_fee_usd'], '15.00')

    def new_call(self, person, **extra):
        self.client.force_login(person)
        return self.client.post(reverse('research:calls_manage'), {
            'action': 'create_call', 'title': 'Fresh call', 'slug': 'fresh', 'call_type': 'abstract_call', 'field': 'Health',
            'description': 'Text.', **extra,
        })

    def test_a_new_call_for_papers_needs_a_journal(self):
        response = self.new_call(self.manager)
        self.assertContains(response, 'Choose the journal that takes the papers of this call.')
        self.assertFalse(ResearchCall.objects.filter(title='Fresh call').exists())
        self.new_call(self.manager, journal=self.journal.pk)
        self.assertEqual(ResearchCall.objects.get(title='Fresh call').journal, self.journal)

    def test_a_manager_gives_an_old_call_a_journal(self):
        old = self.make_call('old')
        data = {'action': 'set_journal', 'call_pk': old.pk, 'journal': self.other.pk}
        for person, journal in ((self.reader_one, None), (self.manager, self.other)):
            self.client.force_login(person)
            self.client.post(reverse('research:calls_manage'), data)
            old.refresh_from_db()
            self.assertEqual(old.journal, journal)
        event = AuditEvent.objects.get(action='research.call.journal_set')
        self.assertEqual((event.actor, event.metadata['journal']), (self.manager, self.other.code))


class StudyPublicationDoiTests(CallCase):
    def test_an_invented_doi_is_kept_but_not_shown(self):
        for title, doi in (('Invented one', '10.5555/typed.by.staff'), ('Real one', '10.1234/real.99')):
            Publication.objects.create(title=title, authors='A. Writer', doi=doi, is_public=True)
        text = unescape(self.client.get(reverse('website:research')).content.decode())
        self.assertIn('Invented one', text)
        self.assertIn('10.1234/real.99', text)
        self.assertNotIn('10.5555', text)
        self.assertEqual(Publication.objects.get(title='Invented one').doi, '10.5555/typed.by.staff')


class ApplicationLimitTests(CallCase):
    def test_one_address_sends_a_few_applications_each_hour(self):
        cache.clear()
        self.addCleanup(cache.clear)
        call = self.make_call('people', call_type=ResearchCall.CallType.RESEARCHER_POSITION)
        for number in range(25):  # A visitor who sends no cookie back.
            answer = Client().post(reverse('research_public:call_apply', args=[call.slug]), {
                'full_name': 'Jane Doe', 'email': f'jane{number}@hospital.org', 'affiliation': 'Hospital',
                'research_interests': 'Hearts',
            })
        self.assertContains(answer, 'several requests in a short time')
        self.assertEqual(ResearcherApplication.objects.count(), 20)
