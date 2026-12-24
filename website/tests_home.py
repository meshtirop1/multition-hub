"""The group home page: panels from the registry, editable words, honest statements and a fixed number of queries."""

from importlib import import_module
from unittest import mock

from django.apps import apps
from django.contrib import admin
from django.core.cache import cache
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext

from deployments.models import ModelPackage
from divisions.models import Division
from website.cms import get_cms_context
from website.models import NewsArticle, PageSection, Product, SitePage, SiteSettings


def add_division(number: int, **changes) -> Division:
    values = {
        'name': f'Division {number}', 'nav_label': f'D{number}', 'slug': f'division-{number}', 'status': 'live',
        'order': 50 + number, 'color_main': '#4B2E83', 'color_tint': '#F3EFFA',
        'intro': f'Introduction {number}', 'highlights': 'First point\n\n  Second point  ',
    }
    division = Division(**{**values, **changes})
    division.full_clean()
    division.save()
    return division


class HomePageTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def test_one_panel_for_each_live_division(self):
        response = self.client.get('/')
        self.assertContains(response, '<h1 class="mt-title mt-title--large">Research, software and AI for health, farming, transport and tourism</h1>', html=True)
        self.assertContains(response, 'class="mt-panel"', count=4)
        self.assertContains(response, 'Medical data annotation')
        for name, colour in (
            ('Health Tech', '#0B6668'), ('Agriculture', '#3D6B1F'), ('Transport', '#A8430A'), ('Tourism', '#8A2F5B'),
        ):
            self.assertContains(response, f'style="--division: {colour};')
            self.assertContains(response, f'Go to {name}')

    def test_a_draft_has_no_panel(self):
        division = Division.objects.get(slug='transport')
        division.status = Division.Status.DRAFT
        division.save()
        response = self.client.get('/')
        self.assertContains(response, 'class="mt-panel"', count=3)
        self.assertNotContains(response, 'Go to Transport')

    def test_a_new_division_appears_by_itself(self):
        division = add_division(1)
        self.assertEqual(division.motif, Division.Motif.PLAIN)
        self.assertEqual(division.highlight_list, ['First point', 'Second point'])
        response = self.client.get('/')
        self.assertContains(response, 'class="mt-panel"', count=5)
        self.assertContains(response, 'style="--division: #4B2E83;')
        self.assertContains(response, 'Introduction 1')
        self.assertContains(response, '<li>Second point</li>', html=True)
        self.assertContains(response, '<a class="mt-button mt-button--light" href="/division-1/">Go to Division 1</a>', html=True)

    def test_the_other_divisions_are_live_with_their_text(self):
        for slug in ('agriculture', 'transport', 'tourism'):
            division = Division.objects.get(slug=slug)
            self.assertEqual(division.status, Division.Status.LIVE)
            self.assertTrue(division.intro)
            self.assertEqual(len(division.highlight_list), 3)

    def test_no_model_is_offered_before_one_can_be_sold(self):
        response = self.client.get('/')
        self.assertContains(response, 'No model is for sale yet.')
        self.assertContains(response, 'href="/contact/">Ask us about our models</a>')
        Product.objects.create(division=Division.objects.get(slug='health'), slug='cardioai', name='CardioAI', tagline='x')
        response = self.client.get('/')
        self.assertContains(response, 'href="/health/products/">See what we are building</a>')
        self.assertNotContains(response, 'href="/technologies/"')
        self.assertNotContains(response, 'href="/ai/"')
        with mock.patch('website.views.any_package_for_sale', return_value=True), \
                mock.patch('website.home.page_exists', return_value=True):
            response = self.client.get('/')
        self.assertNotContains(response, 'No model is for sale yet.')
        self.assertContains(response, 'href="/ai/">See the AI cloud</a>')

    def test_the_two_statements_are_separate(self):
        sale, device = 'No model is for sale yet.', 'None of our work is a cleared medical device.'
        product = Product.objects.create(
            division=Division.objects.get(slug='transport'), slug='r', name='R', tagline='x', maturity_stage='authorized'
        )
        self.assertContains(self.client.get('/'), device)  # Not a medical product.
        with mock.patch('website.views.any_package_for_sale', return_value=True):
            response = self.client.get('/')
        self.assertContains(response, device)
        self.assertNotContains(response, sale)
        product.division = Division.objects.get(slug='health')
        product.save()
        response = self.client.get('/')
        self.assertContains(response, sale)
        self.assertNotContains(response, device)
        with mock.patch('website.views.any_package_for_sale', return_value=True):
            self.assertNotContains(self.client.get('/'), 'class="mt-notice"')

    def test_links_follow_what_any_division_offers(self):
        transport = Division.objects.get(slug='transport')
        response = self.client.get('/')
        self.assertContains(response, 'href="/contact/?topic=data-labelling#form"')
        self.assertContains(self.client.get('/contact/?topic=data-labelling'), 'value="Data labelling"')
        Product.objects.create(division=transport, slug='routeai', name='RouteAI', tagline='x')
        response = self.client.get('/')
        self.assertContains(response, 'href="/transport/products/">See what we are building</a>')
        self.assertNotContains(response, 'RouteAI')
        self.assertContains(self.client.get('/about/'), 'href="/transport/products/"')
        ModelPackage.objects.create(
            division=transport, code='R', slug='r', name='Route', description='d', modality='vehicle_trips'
        )
        response = self.client.get('/')
        self.assertContains(response, 'href="/transport/ai-models/">See our AI models</a>')
        self.assertEqual(response.context['paths'][-1]['url'], '/transport/ai-models/')

    def test_editors_change_the_words(self):
        page = SitePage.objects.get(slug='home')
        page.sections.filter(section_key='path-paper').update(heading='Publish with us')
        page.sections.filter(section_key='path-data').update(is_published=False)
        PageSection.objects.create(page=page, heading='A new section', body='Written by an editor.')
        SitePage.objects.filter(slug='home').update(closing_heading='Talk to us')
        response = self.client.get('/')
        self.assertContains(response, '<strong>Publish with us</strong>')
        self.assertNotContains(response, 'I need data labelled')
        self.assertContains(response, 'Written by an editor.')
        self.assertContains(response, 'Talk to us')

    def test_page_opens_without_cms_rows(self):
        SitePage.objects.all().delete()
        self.assertContains(self.client.get('/'), 'Go to Health Tech')

    def test_queries_do_not_grow_with_content(self):
        self.client.get('/')  # Fills the division cache.
        with CaptureQueriesContext(connection) as before:
            self.client.get('/')
        queries = len(before)  # Counted now: the next request clears the log.
        self.assertEqual(queries, 7)
        # bulk_create sends no signal, so the cached registry is filled again by hand.
        Division.objects.bulk_create([
            Division(name=f'N{i}', nav_label=f'N{i}', slug=f'n-{i}', status='live', color_main='#4B2E83', color_tint='#F3EFFA')
            for i in range(5)
        ])
        NewsArticle.objects.bulk_create([
            NewsArticle(slug=f'news-{i}', title=f'News {i}', summary='s', body='b', published_at='2026-01-01') for i in range(5)
        ])
        cache.clear()
        self.client.get('/')
        with self.assertNumQueries(queries):
            response = self.client.get('/')
        self.assertContains(response, 'class="mt-panel"', count=9)


class HomeMigrationTests(TestCase):
    """0008 turns the first home page into the group home page without losing anyone's edits."""

    def setUp(self):
        self.migration = import_module('website.migrations.0008_group_home_page')
        self.home = SitePage.objects.get(slug='home')
        self.research = SitePage.objects.get(slug='research')
        self.home.sections.all().delete()
        self.research.sections.filter(group_name='clinical').delete()
        SitePage.objects.filter(pk=self.home.pk).update(**self.migration.OLD_HOME)
        for key in ('solutions', *self.migration.MOVED_TO_RESEARCH, 'news'):
            PageSection.objects.create(page=self.home, section_key=key, group_name='home', heading=f'Edited {key}')

    def run_migration(self):
        self.migration.update_home(apps, None)
        self.home.refresh_from_db()

    def test_untouched_text_is_replaced_and_sections_move(self):
        SiteSettings.objects.update(masthead_subtitle=self.migration.OLD_SUBTITLE)
        self.run_migration()
        self.assertEqual(self.home.headline, 'Research, software and AI for health, farming and transport')
        self.assertEqual(self.home.closing_heading, '')
        self.assertNotEqual(SiteSettings.load().masthead_subtitle, self.migration.OLD_SUBTITLE)
        shown = get_cms_context('home')
        self.assertEqual(len(shown['cms_groups']['paths']), 4)
        self.assertNotIn('solutions', shown['cms_sections'])
        self.assertEqual(shown['cms_sections']['news'].heading, 'Edited news')
        self.assertEqual(get_cms_context('research')['cms_sections']['cardio'].heading, 'Edited cardio')
        self.assertContains(self.client.get('/research/'), 'Edited eight_gates')
        count = PageSection.objects.count()
        self.run_migration()
        self.assertEqual(PageSection.objects.count(), count)

    def test_the_address_of_the_products_page_is_corrected(self):
        page = SitePage.objects.filter(slug='technologies')
        page.update(route_path='/technologies/')
        self.run_migration()
        self.assertEqual(page.get().route_path, '/health/products/')
        page.update(route_path='/somewhere/')
        self.run_migration()
        self.assertEqual(page.get().route_path, '/somewhere/')

    def test_the_admin_says_which_fields_are_not_shown(self):
        page_admin = admin.site.get_model_admin(SitePage)
        notes = {
            slug: [name for name, options in page_admin.get_fieldsets(None, SitePage.objects.get(slug=slug)) if options.get('description')]
            for slug in ('technologies', 'about')
        }
        self.assertGreaterEqual(len(notes['technologies']), 3)
        self.assertLess(len(notes['about']), len(notes['technologies']))

    def test_edited_text_stays(self):
        SitePage.objects.filter(pk=self.home.pk).update(headline='Our own headline')
        SiteSettings.objects.update(masthead_subtitle='Our own subtitle')
        self.run_migration()
        self.assertEqual(self.home.headline, 'Our own headline')
        self.assertEqual(SiteSettings.load().masthead_subtitle, 'Our own subtitle')
