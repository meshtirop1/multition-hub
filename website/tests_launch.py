"""The public pages as a visitor finds them: every address works, and no page says what the code does not do."""

import re
from io import StringIO
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.core.cache import cache
from django.core.management import call_command
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from divisions.migrations._home_words import HOME_WORDS
from divisions.models import HomeBlock
from internships.models import InternshipOpportunity
from multition.testing import make_internship_setup, make_journal, make_manuscript, make_publication, make_user
from website.models import NewsArticle, PageSection, SitePage, SiteSettings
from website.public_texts import DIVISION_TEXTS, OLD_TEXTS, apply_new_texts, fingerprint, missing_sections

# Promises that nothing in the platform keeps, and sample wording. Each stood on a public page once.
FORBIDDEN = (
    'Every result shows its evidence', 'Farmers agree before', 'in the language the farmer reads',
    'Data is de-identified before', 'by at least two people', 'your formatting passes first time',
    'Verified during institutional', 'Pinned container workflow', 'Planning &amp; development build',
    'business days', 'envisioned as', 'VisionAI, and GenoAI', 'Lorem ipsum', 'Kyungdong', 'Dr. Amina Ochieng',
)


class PublicSiteTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command('seed_multition', stdout=StringIO())
        cls.author = make_user()
        cls.journal = make_journal()
        cls.publication = make_publication(make_manuscript(cls.journal, cls.author))
        cls.opportunity = make_internship_setup()[2]

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def pages(self):
        listed = re.findall(r'<loc>https?://[^/]+([^<]+)</loc>', self.client.get('/sitemap.xml').content.decode())
        self.assertGreater(len(listed), 30)
        return listed

    def test_every_address_of_the_sitemap_answers_and_keeps_its_word(self):
        for address in self.pages():
            with self.subTest(address):
                response = self.client.get(address)
                self.assertEqual(response.status_code, 200)
                page = response.content.decode()
                self.assertEqual(page.count('<h1'), 1)
                self.assertRegex(page, r'<meta name="description" content="[^"]{5,}')
                for words in FORBIDDEN:
                    self.assertNotIn(words, page)

    def test_only_the_research_page_loads_the_figures(self):
        self.assertContains(self.client.get('/research/'), 'website/js/figures.js')
        for address in ('/about/', '/contact/', '/legal/privacy/'):
            page = self.client.get(address)
            self.assertNotContains(page, 'figures.')
            self.assertNotContains(page, 'css/multition.css')

    def test_the_journal_seed_publishes_no_invented_article_or_editor(self):
        call_command('seed_publishing', stdout=StringIO())
        from publishing.models import Journal, PublicationRecord

        self.assertFalse(PublicationRecord.objects.filter(article_number='e20260001').exists())
        for journal in Journal.objects.exclude(pk=self.journal.pk):
            for seat in journal.editorial_board_lines():
                self.assertIn('position open', seat)

    def queries(self, address):
        with CaptureQueriesContext(connection) as found:
            self.assertEqual(self.client.get(address).status_code, 200)
        return len(found)

    def test_long_lists_have_pages_and_cost_the_same(self):
        self.queries('/insights/')
        few_news, few_positions = self.queries('/insights/'), self.queries('/internships/opportunities/')
        for number in range(25):
            NewsArticle.objects.create(
                slug=f'n{number}', title=f'News {number}', summary='Short', body='Text', category='event',
                published_at=timezone.localdate(),
            )
            self.opportunity.pk = None
            self.opportunity.slug, self.opportunity.reference_number = f'p{number}', f'INT-{number}'
            self.opportunity.save()
        self.assertLessEqual(self.queries('/insights/'), few_news + 1)
        self.assertLessEqual(self.queries('/internships/opportunities/'), few_positions + 1)
        first = self.client.get('/insights/?category=event')
        self.assertContains(first, 'href="/insights/?category=event&amp;page=2"')
        second = self.client.get('/insights/?category=event&page=2')
        self.assertContains(second, 'href="/insights/?category=event"')
        self.assertNotContains(self.client.get('/insights/?category=nonsense'), 'nonsense')

    def test_open_positions_come_first(self):
        closed = InternshipOpportunity.objects.get(pk=self.opportunity.pk)
        closed.pk, closed.slug, closed.reference_number = None, 'closed-one', 'INT-CLOSED'
        closed.status = InternshipOpportunity.Status.CLOSED
        closed.save()
        shown = self.client.get('/internships/opportunities/').context['opportunities']
        self.assertEqual([position.status for position in shown][-1], InternshipOpportunity.Status.CLOSED)


class EmptySiteTests(TestCase):
    def test_empty_lists_say_what_to_do_next(self):
        for address, words in (
            ('/publishing/', 'Ask us when the first one opens'),
            ('/internships/opportunities/', 'No position is open today'),
            ('/publishing/publications/', 'No article is published yet'),
            ('/publishing/journals/', 'Ask us when the first one opens'),
            ('/research/calls/', 'No call is open today'),
            ('/papers/', 'No paper is published yet'),
            ('/careers/', 'No role is open today'),
            ('/insights/', 'There is no news yet'),
            ('/research/', 'No study is public yet'),
        ):
            with self.subTest(address):
                self.assertContains(self.client.get(address), words)


class NewTextsTests(TestCase):
    def test_new_texts_replace_only_what_nobody_edited(self):
        contact = SitePage.objects.get(slug='contact')
        old = 'Start a conversation with our team'
        self.assertEqual(OLD_TEXTS['contact/headline'], fingerprint(old))
        SitePage.objects.filter(pk=contact.pk).update(headline=old, lead_paragraph='Our own words')
        settings_row = SiteSettings.objects.first()

        self.assertIn('contact/headline', apply_new_texts(save=False))
        contact.refresh_from_db()
        self.assertEqual(contact.headline, old)

        self.assertIn('contact/headline', apply_new_texts())
        contact.refresh_from_db()
        self.assertEqual((contact.headline, contact.lead_paragraph), ('Contact us', 'Our own words'))
        self.assertEqual(SiteSettings.objects.first().contact_email, settings_row.contact_email)
        self.assertEqual(apply_new_texts(), [])

    def test_the_division_texts_match_the_first_words_in_the_database(self):
        first = {
            (division, section, title, field): value
            for division, blocks in HOME_WORDS.items()
            for section, title, text, note in blocks
            for field, value in (('text', text), ('note', note))
        }
        for division, section, title, field, old, new in DIVISION_TEXTS:
            self.assertEqual(first[division, section, title, field], old)
            self.assertNotEqual(old, new)
        apply_new_texts()
        self.assertFalse(HomeBlock.objects.filter(text__contains='Farmers agree').exists())

    def test_two_sections_with_one_key_are_both_looked_at(self):
        page = SitePage.objects.get(slug='contact')
        with mock.patch.dict(OLD_TEXTS, {'contact/twice/heading': (fingerprint('Older'), fingerprint('Old'))}), \
                mock.patch('website.public_texts.DEFAULT_PAGES', [
                    {'slug': 'contact', 'sections': [{'section_key': 'twice', 'heading': 'New'}, {'section_key': 'gone'}]},
                ]):
            for title in ('Old', 'Older', 'Our own'):
                PageSection.objects.create(page=page, section_key='twice', heading=title)
            self.assertEqual(apply_new_texts().count('contact/twice/heading'), 2)
            self.assertEqual(missing_sections(), ['contact/gone'])
        titles = PageSection.objects.filter(page=page, section_key='twice').values_list('heading', flat=True)
        self.assertEqual(sorted(titles), ['New', 'New', 'Our own'])

    def test_the_command_can_be_tried_first(self):
        out = StringIO()
        call_command('update_public_texts', dry_run=True, stdout=out)
        self.assertIn('texts would change', out.getvalue())
        self.assertTrue(HomeBlock.objects.filter(text__contains='Farmers agree').exists())


class StyleTests(TestCase):
    def test_public_pages_use_no_old_style_sheet(self):
        for path in (Path(settings.BASE_DIR) / 'templates' / 'website').rglob('*.html'):
            text = path.read_text(encoding='utf-8')
            self.assertNotIn('multition.css', text, path)
            self.assertNotIn('class="container', text, path)
