"""A journal at its own web address."""

from __future__ import annotations

from datetime import date

from django.core.exceptions import ValidationError
from django.test import TestCase, override_settings

from multition.testing import make_journal, make_manuscript, make_user
from publishing.journal_sites import RESERVED_NAMES, every_journal_host_is_allowed
from publishing.models import Journal, PublicationRecord

MAIN = 'multition.test'
OWN = 'health.multition.test'


@override_settings(JOURNAL_SITES_DOMAIN=MAIN, ALLOWED_HOSTS=[f'.{MAIN}'])
class JournalSiteTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.journal, cls.other = make_journal(), make_journal('OTHR')
        Journal.objects.filter(pk=cls.journal.pk).update(subdomain='health')
        cls.journal.refresh_from_db()
        author = make_user('author@uni.ac.ke')
        cls.article, cls.other_article = (
            PublicationRecord.objects.create(
                manuscript=make_manuscript(journal, author), journal=journal, is_published=True, volume='1', issue='2',
                publication_date=date(2026, 5, 1), article_number=f'e{number}',
            )
            for number, journal in enumerate((cls.journal, cls.other), start=1)
        )

    def ask(self, path, host=OWN, **extra):
        return self.client.get(path, headers={'host': host}, **extra)

    def test_the_pages_of_the_journal_have_short_addresses(self):
        slug = self.article.manuscript.slug
        for path in ('/', '/archive/', '/volume/1/issue/2/', f'/articles/{slug}/'):
            with self.subTest(path=path):
                page = self.ask(path)
                self.assertContains(page, self.journal.title)
                self.assertContains(page, f'<link rel="canonical" href="http://{OWN}{path}">')
                self.assertNotContains(page, f'/publishing/journals/{self.journal.slug}/')
                self.assertContains(page, f'<a class="mt-wordmark" href="http://{MAIN}/">')
        self.assertContains(self.ask(f'/articles/{slug}/cite.bib'), self.article.manuscript.title)

    def test_the_old_addresses_lead_to_the_new_ones(self):
        slug = self.article.manuscript.slug
        for old, new in {
            f'/publishing/journals/{self.journal.slug}/?from=doi': '/?from=doi',
            f'/publishing/journals/{self.journal.slug}/volume/1/issue/2/': '/volume/1/issue/2/',
            f'/publishing/publications/{slug}/': f'/articles/{slug}/',
        }.items():
            with self.subTest(old=old):
                answer = self.ask(old, MAIN)
                self.assertRedirects(answer, f'http://{OWN}{new}', fetch_redirect_response=False)

    def test_signing_in_sending_and_paying_stay_on_the_main_address(self):
        for path in ('/publishing/login/', '/publishing/portal/author/submit/?journal=x', '/workspace/', '/admin/'):
            with self.subTest(path=path):
                self.assertRedirects(self.ask(path), f'http://{MAIN}{path}', fetch_redirect_response=False)
        self.assertEqual(self.client.post('/publishing/login/', {}, headers={'host': OWN}).status_code, 404)

    def test_no_session_is_opened_at_the_address_of_a_journal(self):
        self.client.force_login(make_user('reader@uni.ac.ke'))
        self.client.cookies.clear()
        self.assertFalse(self.ask('/').cookies)

    def test_a_journal_without_an_address_stays_where_it_is(self):
        self.assertEqual(self.ask(f'/publishing/journals/{self.other.slug}/', MAIN).status_code, 200)
        foreign = f'/articles/{self.other_article.manuscript.slug}/'
        self.assertRedirects(
            self.ask(foreign), f'http://{MAIN}/publishing/publications/{self.other_article.manuscript.slug}/',
            fetch_redirect_response=False,
        )

    def test_unknown_names_and_hidden_journals_lead_to_the_main_page(self):
        self.assertRedirects(self.ask('/archive/', f'nothing.{MAIN}'), f'http://{MAIN}/', fetch_redirect_response=False)
        Journal.objects.filter(pk=self.journal.pk).update(is_active=False)
        self.assertRedirects(self.ask('/'), f'http://{MAIN}/', fetch_redirect_response=False)

    def test_search_engines_find_each_page_at_one_address(self):
        own, main = self.ask('/sitemap.xml'), self.ask('/sitemap.xml', MAIN)
        slug, other = self.article.manuscript.slug, self.other_article.manuscript.slug
        for path in ('/', '/archive/', '/volume/1/issue/2/', f'/articles/{slug}/'):
            self.assertContains(own, f'://{OWN}{path}</loc>')
        self.assertNotContains(own, f'/{other}/')
        self.assertNotContains(main, f'/{slug}/')
        self.assertNotContains(main, f'/publishing/journals/{self.journal.slug}/')
        self.assertContains(main, f'/{other}/')
        self.assertContains(self.ask('/robots.txt'), f'://{OWN}/sitemap.xml')

    def test_on_the_main_address_the_first_page_is_a_short_link(self):
        self.assertContains(self.ask('/publishing/journals/', MAIN), '<a class="mt-wordmark" href="/">')

    @override_settings(JOURNAL_SITES_DOMAIN='')
    def test_nothing_changes_while_the_setting_is_empty(self):
        self.assertEqual(self.ask(f'/publishing/journals/{self.journal.slug}/', MAIN).status_code, 200)
        self.assertContains(self.ask('/sitemap.xml', MAIN), self.article.manuscript.slug)

    def test_names_are_checked(self):
        for name in ('Health', 'he alth', '-health', 'health.x', '1st', *sorted(RESERVED_NAMES)[:3]):
            with self.subTest(name=name), self.assertRaises(ValidationError):
                self.other.subdomain = name
                self.other.clean_fields()
        self.other.subdomain = 'health'
        with self.assertRaises(ValidationError):
            self.other.validate_unique()
        self.other.subdomain = ''
        self.other.save()
        self.assertIsNone(self.other.subdomain)

    def test_the_check_before_a_release_asks_for_the_allowed_hosts(self):
        self.assertEqual(every_journal_host_is_allowed(None), [])
        with override_settings(ALLOWED_HOSTS=[MAIN]):
            self.assertEqual([error.id for error in every_journal_host_is_allowed(None)], ['publishing.E001'])
