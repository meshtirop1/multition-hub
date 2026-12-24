"""The list pages behind the division menus: what they show, paging, search tags and query counts."""

import re
from datetime import date, timedelta
from unittest import mock

from django.core.cache import cache
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from deployments.models import ModelPackage
from divisions.models import Division
from divisions.services import invalidate_divisions
from internships.models import InternshipOpportunity
from multition.testing import (
    health_division,
    make_internship_setup,
    make_journal,
    make_manuscript,
    make_publication,
    make_user,
)
from research.models import Publication, ResearchStudy
from website.models import NewsArticle, Product


def make_product(name='CardioAI', **extra):
    return Product.objects.create(
        division=extra.pop('division', None) or health_division(), slug=name.lower(), name=name, tagline=f'{name} studies rhythm.', **extra
    )


def make_news(number, **extra):
    return NewsArticle.objects.create(
        slug=f'news-{number}', title=f'News {number}', summary='Summary.', body='Body.',
        published_at=date(2026, 1, 1) + timedelta(days=number), **{'division': health_division(), **extra},
    )


def make_study(number, **extra):
    return ResearchStudy.objects.create(
        division=health_division(), study_id=f'STD-{number}', title=f'Study {number}', objective='Find out.',
        principal_investigator=extra.pop('investigator', None) or make_user(full_name='Hidden Investigator'),
        **{'is_public': True, **extra},
    )


def make_package(number, **extra):
    return ModelPackage.objects.create(
        division=health_division(), code=f'PKG-{number}', slug=f'pkg-{number}', name=f'Model {number}',
        modality=ModelPackage.Modality.ECG_BIOSIGNAL, description='Finds every disease.', **extra,
    )


def live_transport():
    division = Division.objects.get(slug='transport')
    division.status = Division.Status.LIVE
    division.save()
    return division


class ListPageTestCase(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def assertQueriesDoNotGrow(self, address, add_rows):
        """The page costs the same few queries with one row and with many."""
        def count():
            # Uncommitted division changes are read from the database on purpose. Forget them, as a commit would.
            connection.run_on_commit.clear()
            self.client.get(address)
            with CaptureQueriesContext(connection) as queries:
                self.assertEqual(self.client.get(address).status_code, 200)
            return len(queries)

        first = count()
        self.assertLessEqual(first, 8)
        add_rows()
        self.assertEqual(count(), first)


class ProductPageTests(ListPageTestCase):
    def test_stage_comes_from_the_database(self):
        make_product(maturity_stage='internal_validation', claim_boundary='Tested on one data set.')
        make_product('Hidden', is_published=False)
        make_product('RouteAI', division=live_transport())
        response = self.client.get('/health/products/')
        self.assertContains(response, 'href="/technologies/cardioai/"')
        self.assertContains(response, 'Internal Validation')
        self.assertContains(response, 'Tested on one data set.')
        self.assertContains(response, 'None of these is authorized for use yet.')
        self.assertNotContains(response, 'Hidden')
        self.assertNotContains(response, 'RouteAI')
        self.assertContains(self.client.get('/transport/products/'), 'RouteAI')

    def test_the_table_of_clinical_stages_is_for_regulated_divisions(self):
        make_product()
        make_product('RouteAI', division=live_transport())
        self.assertContains(self.client.get('/health/products/'), 'Each must pass every stage below first.')
        response = self.client.get('/transport/products/')
        self.assertContains(response, 'None of these is authorized for use yet.')
        self.assertNotContains(response, 'every stage below')
        self.assertEqual(response.context['stage_sections'], [])

    def test_the_statement_goes_when_a_product_is_authorized(self):
        make_product(maturity_stage='authorized')
        self.assertNotContains(self.client.get('/health/products/'), 'None of these is authorized')

    def test_queries(self):
        make_product()
        self.assertQueriesDoNotGrow('/health/products/', lambda: [make_product(f'P{n}') for n in range(5)])

    def test_product_page_leads_back_to_its_division(self):
        product = make_product('RouteAI', division=live_transport())
        self.assertContains(self.client.get(product.get_absolute_url()), '<li><a href="/transport/products/">Products</a></li><li>')

    def test_product_page_speaks_for_its_own_division(self):
        route = make_product('RouteAI', division=live_transport())
        make_product('CityAI', division=route.division)
        cardio = make_product()
        response = self.client.get(route.get_absolute_url())
        self.assertContains(response, '<title>RouteAI | Multition Transport</title>')
        self.assertContains(response, 'BusinessApplication')
        self.assertContains(response, 'CityAI')
        self.assertContains(response, 'href="/contact/?division=transport&amp;product=routeai#form"', count=1)
        for word in ('HealthApplication', 'clinical requirements', 'CardioAI'):
            self.assertNotContains(response, word)
        response = self.client.get(cardio.get_absolute_url())
        self.assertContains(response, '<title>CardioAI | Multition Health Tech</title>')
        self.assertContains(response, 'HealthApplication')
        self.assertContains(response, 'href="/partnerships/?product=cardioai"', count=1)
        self.assertNotContains(response, 'RouteAI')


class TechnologiesRedirectTests(ListPageTestCase):
    def test_permanent_and_keeps_the_parameters(self):
        make_product()
        self.assertRedirects(self.client.get('/technologies/'), '/health/products/', status_code=301)
        self.assertEqual(
            self.client.get('/technologies/?utm_source=a%20b&x=1')['Location'], '/health/products/?utm_source=a%20b&x=1'
        )

    def test_temporary_while_there_is_nothing_to_show(self):
        self.assertRedirects(self.client.get('/technologies/'), '/', status_code=302)
        self.assertNotContains(self.client.get('/about/'), '/health/products/')

    def test_menus_name_the_new_address(self):
        make_product()
        for address in ('/about/', '/', '/health/products/'):
            self.assertNotContains(self.client.get(address), 'href="/technologies/"')
        self.assertContains(self.client.get('/about/'), 'href="/health/products/"')


class JournalPageTests(ListPageTestCase):
    def test_open_journals_with_a_link_to_submit(self):
        journal = make_journal()
        make_publication(make_manuscript(journal, make_user()))
        closed = make_journal('OLDJ')
        closed.is_active = False
        closed.save()
        response = self.client.get('/health/journals/')
        self.assertContains(response, f'href="{journal.get_absolute_url()}"')
        self.assertContains(response, 'Open for submissions', count=1)
        self.assertContains(response, '1 published article<')
        self.assertNotContains(response, closed.title)
        submit = f'/publishing/portal/author/submit/?journal={journal.slug}'
        self.assertContains(response, f'href="{submit}"')
        # The publishing portal keeps its own sign-in.
        self.assertTrue(self.client.get(submit)['Location'].startswith('/publishing/login/'))

    def test_queries(self):
        make_journal()
        self.assertQueriesDoNotGrow('/health/journals/', lambda: [make_journal(f'J{n}') for n in range(5)])


class ResearchPageTests(ListPageTestCase):
    def test_only_public_facts(self):
        study = make_study(1, hypothesis='Secret hypothesis', ethics_approval_ref='ETH-9')
        make_study(2, is_public=False)
        for title, public in (('Open paper', True), ('Private paper', False)):
            Publication.objects.create(title=title, authors='A. Author', abstract='x', related_study=study, is_public=public)
        response = self.client.get('/health/research/')
        self.assertContains(response, 'Study 1')
        self.assertContains(response, 'Open paper')
        for hidden in ('Study 2', 'Private paper', 'Hidden Investigator', 'Secret hypothesis', 'ETH-9', '/workspace/research/'):
            self.assertNotContains(response, hidden)

    def test_queries(self):
        make_study(1)
        self.assertQueriesDoNotGrow('/health/research/', lambda: [make_study(n) for n in range(2, 7)])


class InternshipPageTests(ListPageTestCase):
    def test_open_positions_of_the_programmes_of_the_division(self):
        _, _, position = make_internship_setup()
        _, _, closed = make_internship_setup()
        closed.close_date = timezone.localdate() - timedelta(days=1)
        closed.save()
        _, program, other = make_internship_setup()
        program.division = live_transport()
        program.save()
        response = self.client.get('/health/internships/')
        self.assertContains(response, f'href="{position.get_absolute_url()}"')
        self.assertContains(response, 'Application fee: USD 10.00')
        self.assertNotContains(response, closed.get_absolute_url())
        self.assertNotContains(response, other.get_absolute_url())
        self.assertContains(self.client.get('/transport/internships/'), other.get_absolute_url())

    def test_a_position_that_closed_since_the_menu_was_drawn(self):
        """The menu is cached for some minutes, so the page can open just after its last record has gone."""
        make_internship_setup()
        with mock.patch('divisions.views.visible_modules', return_value=['internships']):
            InternshipOpportunity.objects.update(status='closed')
            response = self.client.get('/health/internships/')
        self.assertContains(response, 'There is nothing to show here today.')
        self.assertContains(response, '<meta name="robots" content="noindex, follow">')

    def test_queries(self):
        make_internship_setup()
        self.assertQueriesDoNotGrow('/health/internships/', lambda: [make_internship_setup() for _ in range(5)])


class ModelPageTests(ListPageTestCase):
    def test_nothing_reads_like_an_offer(self):
        # The flag alone must not make the page say that a model is for sale.
        make_package(1, is_for_sale=True, regulatory_stage='pilot_only', monthly_rent_usd=650)
        make_package(2, is_active=False)
        response = self.client.get('/health/ai-models/')
        self.assertContains(response, 'Not for sale')
        self.assertContains(response, 'Fixed threshold rules (demonstration, no trained model)')
        self.assertContains(response, 'It must not be used for diagnosis, triage or treatment.')
        for claim in ('Model 2', '650', '$', 'Finds every disease', 'Pilot', 'Available'):
            self.assertNotContains(response, claim)

    def test_no_clinical_notice_without_patients(self):
        ModelPackage.objects.create(
            division=live_transport(), code='R', slug='r', name='Route', description='d', modality='vehicle_trips'
        )
        response = self.client.get('/transport/ai-models/')
        self.assertContains(response, 'are in preparation and give no answers.')
        self.assertNotContains(response, 'diagnosis')

    def test_a_sellable_model(self):
        make_package(1)
        with (
            mock.patch.object(ModelPackage, 'can_be_sold', True),
            mock.patch.object(ModelPackage, 'has_trained_model', True),
            mock.patch('deployments.division_views.has_trained_runtime', return_value=True),
        ):
            response = self.client.get('/health/ai-models/')
        self.assertContains(response, 'Available')
        self.assertNotContains(response, 'demonstration')

    def test_queries(self):
        make_package(1)
        self.assertQueriesDoNotGrow('/health/ai-models/', lambda: [make_package(n) for n in range(2, 7)])


class NewsPageTests(ListPageTestCase):
    def test_only_news_of_this_division(self):
        make_news(1)
        make_news(2, division=None)
        make_news(3, is_published=False)
        response = self.client.get('/health/news/')
        self.assertContains(response, 'href="/insights/news-1/"')
        self.assertNotContains(response, 'News 2')
        self.assertNotContains(response, 'News 3')

    def test_queries(self):
        make_news(1)
        self.assertQueriesDoNotGrow('/health/news/', lambda: [make_news(n) for n in range(2, 7)])


class PagingTests(ListPageTestCase):
    @classmethod
    def setUpTestData(cls):
        for number in range(45):
            make_news(number)

    def setUp(self):
        super().setUp()
        invalidate_divisions()

    def canonical(self, response):
        return re.search(r'<link rel="canonical" href="([^"]+)"', response.content.decode())[1]

    def test_each_page_has_its_own_address_and_title(self):
        first, second, last = (self.client.get(f'/health/news/{query}') for query in ('', '?page=2', '?page=3'))
        self.assertEqual(self.canonical(first), 'http://testserver/health/news/')
        self.assertEqual(self.canonical(second), 'http://testserver/health/news/?page=2')
        self.assertContains(second, '<meta property="og:url" content="http://testserver/health/news/?page=2">')
        self.assertContains(first, '<title>News | Multition Health Tech</title>')
        self.assertContains(second, '<title>News, page 2 | Multition Health Tech</title>')
        self.assertEqual([len(page.context['page_obj']) for page in (first, second, last)], [20, 20, 5])
        for page in (first, second, last):
            self.assertContains(page, '<meta name="robots" content="index, follow')
            self.assertTrue(page['X-Robots-Tag'].startswith('index, follow'))
        self.assertContains(second, '"position":21,')

    def test_links_between_pages(self):
        second = self.client.get('/health/news/?page=2')
        self.assertContains(second, 'rel="prev" href="/health/news/"')
        self.assertContains(second, 'rel="next" href="/health/news/?page=3"')
        self.assertNotContains(self.client.get('/health/news/'), 'rel="prev"')

    def test_wrong_page_numbers_and_other_parameters(self):
        for query, address in (
            ('page=abc', 'http://testserver/health/news/'),
            ('page=1', 'http://testserver/health/news/'),
            ('page=999', 'http://testserver/health/news/?page=3'),
            ('utm_source=x', 'http://testserver/health/news/'),
        ):
            self.assertEqual(self.canonical(self.client.get(f'/health/news/?{query}')), address)
        for query in ('utm_source=x', 'page=1', 'page=999', 'page=abc', 'page=02', 'page=', 'page=2&page=3', 'page=2&x=1'):
            response = self.client.get(f'/health/news/?{query}')
            self.assertEqual(response['X-Robots-Tag'], 'noindex, follow', query)
            self.assertContains(response, '<meta name="robots" content="noindex, follow"')

    def test_sitemap_lists_visible_modules_only(self):
        agriculture = Division.objects.get(slug='agriculture')
        agriculture.status = Division.Status.DRAFT
        agriculture.save()
        sitemap = self.client.get('/sitemap.xml').content.decode()
        self.assertIn('/health/news/</loc>', sitemap)
        self.assertNotIn('/health/products/</loc>', sitemap)
        self.assertNotIn('/agriculture/', sitemap)
        # Live, with nothing published: its home page is listed, its empty modules are not.
        self.assertIn('/transport/</loc>', sitemap)
        self.assertNotIn('/transport/news/', sitemap)
