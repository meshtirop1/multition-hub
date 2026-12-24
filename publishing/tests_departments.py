"""The first journals of Agriculture, Transport and Tourism, and the lists that group journals by division."""

import io

from django.core.cache import cache
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse
from reportlab.pdfgen import canvas

from divisions.models import Division
from divisions.theme import contrast_ratio
from publishing.department_journals import BEFORE_THE_FIRST, JOURNALS, OPEN, open_department_journals
from publishing.forms import ManuscriptSubmissionForm
from publishing.models import Journal, PublisherBrandTemplate
from publishing.services.publisher_engine import _draw_masthead_motif


class DepartmentJournalTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command('open_department_journals', stdout=io.StringIO())

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def test_each_department_has_its_own_journals(self):
        for slug in ('agriculture', 'transport', 'tourism'):
            journals = Journal.objects.accepting_submissions().filter(division__slug=slug)
            self.assertEqual(journals.count(), 2)
            page = self.client.get(f'/{slug}/')
            listing = self.client.get(f'/{slug}/journals/')
            self.assertNotContains(page, 'is forming its board')
            for journal in journals:
                self.assertContains(page, journal.get_absolute_url())
                self.assertContains(listing, journal.get_absolute_url())
                self.assertEqual(self.client.get(journal.get_absolute_url()).status_code, 200)
                journal.full_clean()
            for other in Journal.objects.exclude(division__slug=slug):
                self.assertNotContains(listing, other.get_absolute_url())

    def test_no_person_is_invented(self):
        for journal in Journal.objects.all():
            for line in journal.editorial_board.splitlines():
                self.assertIn('position open', line)

    def test_running_it_again_changes_nothing(self):
        Journal.objects.filter(code='MJSTH').update(title='Our own title', is_active=False)
        self.assertEqual(open_department_journals(), [])
        self.assertEqual(Journal.objects.count(), len(JOURNALS))
        self.assertEqual(PublisherBrandTemplate.objects.count(), len(JOURNALS))
        journal = Journal.objects.get(code='MJSTH')
        self.assertEqual((journal.title, journal.is_active), ('Our own title', False))

    def test_the_panel_says_that_journals_are_open(self):
        for division in Division.objects.exclude(slug='health'):
            self.assertIn(OPEN, division.highlight_list)
            self.assertNotIn(BEFORE_THE_FIRST, division.highlight_list)

    def test_words_of_an_editor_on_the_panel_stay(self):
        Journal.objects.all().delete()
        Division.objects.filter(slug='tourism').update(highlights='Our own point')
        Division.objects.filter(slug='transport').delete()
        self.assertEqual(len(open_department_journals()), 4)
        self.assertEqual(Division.objects.get(slug='tourism').highlights, 'Our own point')

    def test_a_journal_that_has_one_of_the_addresses_is_left_alone(self):
        Journal.objects.filter(code='MJSTH').update(code='OURS', title='Our own title')
        out = io.StringIO()
        call_command('open_department_journals', stdout=out)
        self.assertIn('0 journals opened', out.getvalue())
        self.assertIn('OURS', out.getvalue())
        self.assertEqual(Journal.objects.get(code='OURS').title, 'Our own title')
        self.assertFalse(Journal.objects.filter(code='MJSTH').exists())

    def test_the_promise_of_a_first_journal_goes_even_when_nothing_new_opens(self):
        Division.objects.filter(slug='tourism').update(highlights=f'Our own point\r\n{BEFORE_THE_FIRST} ')
        self.assertEqual(open_department_journals(), [])
        self.assertEqual(Division.objects.get(slug='tourism').highlight_list, ['Our own point', OPEN])

    def test_colours_can_be_read_on_paper(self):
        for brand in PublisherBrandTemplate.objects.all():
            self.assertGreaterEqual(contrast_ratio(brand.primary_color_hex, '#FFFFFF'), 4.5, brand)
            self.assertGreaterEqual(contrast_ratio(brand.accent_color_hex, '#FFFFFF'), 4.5, brand)

    def test_lists_are_grouped_in_menu_order(self):
        for name in ('publishing:home', 'publishing:journals_list'):
            html = self.client.get(reverse(name)).content.decode()
            places = [html.index(f'mt-pub-department__name">{name}<') for name in ('Agriculture', 'Transport', 'Tourism')]
            self.assertEqual(places, sorted(places))
            self.assertIn('.mt-division--tourism { --division: #8A2F5B;', html)
            self.assertIn('mt-division--tourism"', html)
        self.assertContains(self.client.get(reverse('publishing:publications_repository')), '<optgroup label="Tourism">')

    def test_the_form_groups_journals_and_still_checks_the_choice(self):
        field = ManuscriptSubmissionForm().fields['journal']
        groups = [label for label, choices in field.choices if isinstance(choices, list)]
        self.assertEqual(groups, ['Agriculture', 'Transport', 'Tourism'])
        journal = Journal.objects.get(code='MJHWT')
        self.assertIn(f'value="{journal.pk}"', str(ManuscriptSubmissionForm()['journal']))
        self.assertEqual(field.clean(str(journal.pk)), journal)
        Division.objects.filter(slug='tourism').update(status=Division.Status.DRAFT)
        self.assertNotIn(str(journal.pk), str(ManuscriptSubmissionForm()['journal']))

    def test_every_picture_language_can_be_drawn_on_a_paper(self):
        page = canvas.Canvas(io.BytesIO())
        for motif in Division.Motif.values:
            _draw_masthead_motif(page, motif, 100, 100)
        self.assertTrue(page.getpdfdata())
