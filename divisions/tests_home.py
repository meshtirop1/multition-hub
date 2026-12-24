"""Division home pages: which template, which sections, whose words, and what the first content migration does."""

from __future__ import annotations

import importlib
from unittest import mock

from django.apps import apps
from django.contrib.staticfiles import finders
from django.core.exceptions import ValidationError
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from divisions import home, services
from divisions.migrations._seed import SEEDED
from divisions.models import Division, HomeBlock
from divisions.registry import Module
from divisions.tests import CacheCleanTestCase, create_division
from multition.testing import health_division, make_internship_setup, make_journal
from publishing.models import Journal
from website.models import Product

DRAWINGS = {'signal': 'class="mt-trace"', 'field': 'class="mt-field"', 'route': 'class="mt-map"'}
seed_migration = importlib.import_module('divisions.migrations.0005_home_words')


def add_product(division, number, **changes):
    return Product.objects.create(**{
        'division': division, 'slug': f'p{number}', 'name': f'Product {number}', 'technology_area': 'Soil', **changes,
    })


class HomePageTests(CacheCleanTestCase):
    def page(self, slug='energy'):
        response = self.client.get(f'/{slug}/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content.count(b'<h1'), 1)
        return response

    def test_the_picture_language_chooses_the_template_for_any_division(self):
        division = create_division()
        for motif in Division.Motif.values:
            division.motif = motif
            division.save()
            response = self.page()
            self.assertEqual(response.templates[0].name, f'divisions/home/{motif}.html')
            for name, drawing in DRAWINGS.items():
                self.assertEqual(drawing in response.content.decode(), name == motif, (motif, name))

    def test_unknown_picture_language_gets_the_plain_page(self):
        create_division()
        Division.objects.filter(slug='energy').update(motif='waves')
        services.invalidate_divisions()
        self.assertEqual(self.page().templates[0].name, 'divisions/home/plain.html')

    def test_a_new_division_shows_only_its_name_and_the_request_button(self):
        create_division()
        response = self.page()
        self.assertContains(response, '<h1 class="mt-title">Energy</h1>')
        self.assertContains(response, 'href="/contact/?division=energy#form"')
        for section in ('services', 'products', 'promise', 'journals', 'planned-journal', 'internships'):
            self.assertNotContains(response, f'id="{section}"')

    def test_every_template_shows_every_section_that_has_content(self):
        division = create_division()
        for section in HomeBlock.Section.values:
            division.home_blocks.create(section=section, title=f'Title {section}', text=f'Text {section}', note='Remark')
        add_product(division, 1)
        make_internship_setup()[1].__class__.objects.update(division=division)
        services.invalidate_divisions()

        def shown(present, absent):
            for motif in Division.Motif.values:
                division.motif = motif
                division.save()
                response = self.page()
                for section in present:
                    self.assertContains(response, f'Title {section}<', msg_prefix=motif)
                    self.assertContains(response, f'Text {section}<', msg_prefix=motif)
                self.assertNotContains(response, f'Title {absent}<', msg_prefix=motif)

        always = {'hero', 'service', 'services', 'products', 'promise', 'internships'}
        shown(always | {'planned_journal'}, absent='journals')
        make_journal()
        Journal.objects.update(division=division)
        services.invalidate_divisions()
        shown(always | {'journals'}, absent='planned_journal')

    def test_products_show_their_stage_and_link_to_their_page(self):
        health = health_division()
        product = add_product(health, 1, maturity_stage=Product.MaturityStage.PILOT)
        add_product(health, 2, is_published=False)
        response = self.page('health')
        self.assertContains(response, f'<a href="{product.get_absolute_url()}">Product 1</a>')
        self.assertContains(response, '<td role="cell" data-label="Stage">Controlled Pilot</td>', html=True)
        self.assertContains(response, 'None of these is a cleared medical device.')
        self.assertNotContains(response, 'Product 2')

    def test_open_journals_replace_the_planned_one(self):
        response = self.page('agriculture')
        self.assertContains(response, 'In preparation')
        self.assertContains(response, '?division=agriculture&amp;topic=editorial-board#form')
        self.assertNotContains(response, 'Submit a paper')
        journal = make_journal()
        journal.division = Division.objects.get(slug='agriculture')
        journal.save()
        response = self.page('agriculture')
        self.assertContains(response, journal.get_absolute_url())
        self.assertContains(response, reverse('publishing:submit_manuscript'))
        self.assertNotContains(response, 'In preparation')
        journal.is_active = False
        journal.save()
        self.assertNotContains(self.page('agriculture'), journal.title)

    def test_planned_journals_are_words_and_not_journal_records(self):
        self.assertFalse(Journal.objects.exists())

    def test_a_module_that_is_off_hides_its_section(self):
        agriculture = Division.objects.get(slug='agriculture')
        services.set_division_modules(agriculture, ['news'])
        response = self.page('agriculture')
        self.assertNotContains(response, 'Field image labelling')
        self.assertNotContains(response, 'In preparation')

    def test_internships_show_only_while_a_position_is_open(self):
        self.assertNotContains(self.page('health'), 'Learn clinical AI on real projects')
        make_internship_setup()
        response = self.page('health')
        self.assertContains(response, 'Learn clinical AI on real projects')
        self.assertContains(response, 'href="/health/internships/">See open internships</a>')

    def test_words_and_buttons_come_from_the_admin(self):
        hero = health_division().home_blocks.get(section='hero')
        hero.title, hero.text, hero.button = 'New <title>', 'One.\n\nTwo.', 'Talk to us'
        hero.save()
        response = self.page('health')
        self.assertContains(response, 'New &lt;title&gt;</h1>')
        self.assertContains(response, '<p>Two.</p>')
        self.assertContains(response, 'Talk to us</a>')

    def test_long_lists_are_cut_with_a_link_to_the_rest(self):
        health = health_division()
        for number in range(home.RECORDS_SHOWN):
            add_product(health, number)
        self.assertNotContains(self.page('health'), 'All products')
        add_product(health, 99, display_order=99)
        response = self.page('health')
        self.assertContains(response, '<a class="mt-text-link" href="/health/products/">All products</a>')
        self.assertNotContains(response, 'Product 99')

    def test_query_count_does_not_grow_with_rows(self):
        health = health_division()
        add_product(health, 0)
        make_journal('A')
        make_internship_setup()

        def queries():
            services.live_divisions()
            with CaptureQueriesContext(connection) as captured:
                self.page('health')
            return [query['sql'] for query in captured]

        # Outside the test transaction the registry is read from the cache; pretend the changes are committed.
        with mock.patch.object(services, '_change_is_pending', return_value=False):
            services._start_new_version()
            self.page('health')  # The site settings are cached by the first page.
            before = queries()
            for number in range(1, 7):
                add_product(health, number)
                make_journal(f'J{number}')
                make_internship_setup()
                health.home_blocks.create(section='service', title=f'Service {number}')
            services._start_new_version()
            after = queries()
        self.assertEqual(len(after), len(before), after)
        own_tables = ('divisions_homeblock', 'website_product', 'publishing_journal"')
        self.assertEqual(sum(any(table in sql for table in own_tables) for sql in after), 3, after)

    def test_search_engines(self):
        response = self.page('transport')
        self.assertContains(response, '<title>Multition Transport | Plan the road from how people really move</title>')
        self.assertContains(response, '<meta name="description" content="We turn road video,')
        self.assertContains(response, 'BreadcrumbList')
        self.assertLessEqual(len(response.context['page_seo']['description']), 160)
        Division.objects.filter(slug='agriculture').update(status='draft')
        services.invalidate_divisions()
        sitemap = self.client.get('/sitemap.xml').content.decode()
        self.assertIn('/health/</loc>', sitemap)
        self.assertIn('/transport/</loc>', sitemap)
        self.assertNotIn('/agriculture/</loc>', sitemap)

    def test_editorial_board_message_has_its_own_subject(self):
        self.assertContains(
            self.client.get('/contact/?division=agriculture&topic=editorial-board'), 'value="Editorial board: Agriculture"'
        )
        self.assertContains(self.client.get('/contact/?division=agriculture'), 'value="Service request: Agriculture"')

    def test_the_request_button_follows_the_services_module(self):
        response = self.page('transport')
        self.assertEqual(response.context['division_request_label'], 'Request a service')
        services.set_division_modules(Division.objects.get(slug='transport'), ['news'])
        response = self.page('transport')
        self.assertEqual(response.context['division_request_label'], 'Contact us')
        self.assertContains(response, '#form">Contact us</a>')
        self.assertContains(self.client.get('/contact/?division=transport'), 'value="Question: Transport"')

    def test_drawings_are_hidden_or_have_a_text_alternative(self):
        for slug in ('health', 'agriculture', 'transport', 'tourism'):
            html = self.page(slug).content.decode()
            drawings = [part.split('>')[0] for part in html.split('<svg ')[1:]]
            self.assertTrue(drawings)
            for drawing in drawings:
                self.assertTrue('aria-hidden="true"' in drawing or 'aria-label="' in drawing, drawing)

    def test_style_sheet_is_found(self):
        self.assertTrue(finders.find('divisions/css/home.css'))


class HomeBlockRuleTests(TestCase):
    def test_only_services_repeat(self):
        health = health_division()
        HomeBlock(division=health, section='service', title='Another').full_clean()
        with self.assertRaises(ValidationError):
            HomeBlock(division=health, section='hero', title='Another').full_clean()


class AdminTests(CacheCleanTestCase):
    def setUp(self):
        super().setUp()
        from accounts.models import User

        self.client.force_login(User.objects.create_superuser('root@example.org', 'StrongPass!2026x', full_name='Root'))

    def post(self, sections):
        data = {
            'name': 'Energy', 'nav_label': 'Energy', 'slug': 'energy', 'status': 'live', 'order': 40, 'motif': 'field',
            'color_main': '#4B2E83', 'color_tint': '#F3EFFA', 'modules': Module.values,
            'home_blocks-TOTAL_FORMS': len(sections), 'home_blocks-INITIAL_FORMS': 0,
        }
        for number, section in enumerate(sections):
            data |= {
                f'home_blocks-{number}-section': section, f'home_blocks-{number}-title': f'Words {number}',
                f'home_blocks-{number}-order': number,
            }
        return self.client.post(reverse('admin:divisions_division_add'), data)

    def test_words_are_written_with_the_division(self):
        self.assertEqual(self.post(['hero', 'service', 'service']).status_code, 302)
        response = self.client.get('/energy/')
        for number in range(3):
            self.assertContains(response, f'Words {number}<')

    def test_a_repeated_section_is_explained(self):
        self.assertContains(self.post(['hero', 'hero']), 'is there twice')
        self.assertFalse(Division.objects.filter(slug='energy').exists())


class SeedMigrationTests(TestCase):
    def setUp(self):
        for spec in SEEDED:
            Division.objects.filter(slug=spec['slug']).update(status=spec['status'])

    def statuses(self):
        seed_migration.publish_untouched_drafts(apps, None)
        return dict(Division.objects.values_list('slug', 'status'))

    def test_untouched_drafts_go_live(self):
        self.assertEqual(self.statuses(), {'health': 'live', 'agriculture': 'live', 'transport': 'live', 'tourism': 'live'})

    def test_edited_drafts_stay_drafts(self):
        Division.objects.filter(slug='agriculture').update(intro='Our own sentence.')
        services.set_division_modules(Division.objects.get(slug='transport'), ['news'])
        self.assertEqual(self.statuses(), {'health': 'live', 'agriculture': 'draft', 'transport': 'draft', 'tourism': 'live'})

    def test_tourism_is_added_once(self):
        add = importlib.import_module('divisions.migrations.0006_tourism')
        tourism = Division.objects.get(slug='tourism')
        words = tourism.home_blocks.count()
        Division.objects.filter(slug='tourism').update(slug='travel', intro='Our own sentence.')
        add.add_tourism(apps, None)
        add.add_journal_words(apps, None)
        self.assertEqual(Division.objects.get(name='Tourism').intro, 'Our own sentence.')
        self.assertFalse(Division.objects.filter(slug='tourism').exists())
        self.assertEqual(tourism.home_blocks.count(), words)

    def test_words_somebody_wrote_are_kept(self):
        health = health_division()
        health.home_blocks.exclude(section='hero').delete()
        Division.objects.get(slug='transport').home_blocks.all().delete()
        seed_migration.write_home_pages(apps, None)
        self.assertEqual(health.home_blocks.count(), 1)
        self.assertEqual(Division.objects.get(slug='transport').home_blocks.filter(section='service').count(), 4)

    def test_seeded_words_pass_the_same_rules_as_the_form(self):
        for block in HomeBlock.objects.all():
            block.full_clean()
