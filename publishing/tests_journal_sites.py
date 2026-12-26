"""A journal at its own web address."""

from __future__ import annotations

import json
import re
from datetime import date

from django.core.exceptions import ValidationError
from django.test import TestCase, override_settings

from multition.testing import make_journal, make_manuscript, make_user
from publishing.journal_sites import RESERVED_NAMES, every_journal_host_is_allowed
from publishing.models import AuthorProfile, Journal, ManuscriptAuthor, PublicationRecord, PublicationVersionHistory
from website.middleware import SENSITIVE_PATH_PREFIXES

MAIN = 'multition.test'
OWN = 'health.multition.test'


@override_settings(JOURNAL_SITES_DOMAIN=MAIN, ALLOWED_HOSTS=[f'.{MAIN}'])
class JournalSiteTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.journal, cls.other = make_journal(), make_journal('OTHR')
        Journal.objects.filter(pk=cls.journal.pk).update(subdomain='health')
        cls.journal.refresh_from_db()
        author = cls.author = make_user('author@uni.ac.ke')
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
        # A private link is passed on from the address of a journal, but not from a name that nobody has.
        for path in ('/publishing/coauthor-confirm/x/', '/account/verify-email/x/'):
            with self.subTest(path=path):
                self.assertRedirects(self.ask(path), f'http://{MAIN}{path}', fetch_redirect_response=False)
                self.assertEqual(self.ask(path, f'nobody.{MAIN}').status_code, 404)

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

    def test_other_names_lead_to_the_same_page_of_the_main_site(self):
        for host in (f'nothing.{MAIN}', f'x.{OWN}', f'x.y.{MAIN}', f'x.www.{MAIN}'):
            for path in ('/', '/publishing/journals/?page=2'):
                with self.subTest(host=host, path=path):
                    self.assertRedirects(self.ask(path, host), f'http://{MAIN}{path}', fetch_redirect_response=False)
        Journal.objects.filter(pk=self.journal.pk).update(is_active=False)
        self.assertRedirects(self.ask('/'), f'http://{MAIN}/', fetch_redirect_response=False)

    def test_other_names_have_no_private_pages_and_take_no_forms(self):
        for host in (f'nothing.{MAIN}', f'x.{OWN}', f'x.{OWN}:443', f'x.{OWN}.'):
            for path in ('/admin/', '/workspace/login/', '/publishing/login/', '/internships/login/', '/api/v1/health/'):
                with self.subTest(host=host, path=path):
                    self.assertEqual(self.ask(path, host).status_code, 404)
            self.assertEqual(self.client.post('/contact/', {}, headers={'host': host}).status_code, 404)

    def test_a_port_a_last_dot_or_capitals_do_not_change_what_an_address_is(self):
        for host in (f'{OWN}:443', f'{OWN}.', f'{OWN}.:8443', OWN.upper()):
            with self.subTest(host=host):
                page = self.ask('/', host)
                self.assertContains(page, self.journal.title)
                self.assertContains(page, f'<link rel="canonical" href="http://{OWN}/">')
                self.assertRedirects(
                    self.ask('/publishing/login/', host), f'http://{MAIN}/publishing/login/', fetch_redirect_response=False
                )
        for host in (f'{MAIN}:443', f'{MAIN}.', MAIN.upper()):
            with self.subTest(host=host):
                page = self.ask('/publishing/journals/', host)
                self.assertContains(page, f'<link rel="canonical" href="http://{MAIN}/publishing/journals/">')

    def test_www_leads_to_the_main_name_for_good(self):
        for host in (f'www.{MAIN}', f'WWW.{MAIN}:443', f'www.{MAIN}.'):
            with self.subTest(host=host):
                self.assertRedirects(
                    self.ask('/publishing/login/?next=x', host), f'http://{MAIN}/publishing/login/?next=x',
                    status_code=301, fetch_redirect_response=False,
                )
        sent = self.client.post('/api/v1/public/inquiries/', {}, headers={'host': f'www.{MAIN}'})
        self.assertRedirects(sent, f'http://{MAIN}/api/v1/public/inquiries/', status_code=308, fetch_redirect_response=False)

    @override_settings(ALLOWED_HOSTS=[f'.{MAIN}', '127.0.0.1', 'web'])
    def test_the_server_answers_checks_that_do_not_use_its_name(self):
        for host in ('127.0.0.1', '127.0.0.1:8000', 'web:8000', MAIN):
            with self.subTest(host=host):
                self.assertEqual(self.ask('/api/v1/health/', host).status_code, 200)

    @override_settings(JOURNAL_SITES_DOMAIN='localhost:8990', ALLOWED_HOSTS=['.localhost', '127.0.0.1'])
    def test_on_a_computer_of_a_developer_the_port_stays_in_the_links(self):
        slug = self.article.manuscript.slug
        self.assertContains(self.ask('/', 'health.localhost:8990'), 'href="http://health.localhost:8990/"')
        self.assertContains(self.ask(f'/articles/{slug}/', 'health.localhost:8990'), 'href="http://localhost:8990/"')
        self.assertRedirects(
            self.ask(f'/publishing/publications/{slug}/', 'localhost:8990'),
            f'http://health.localhost:8990/articles/{slug}/', fetch_redirect_response=False,
        )
        self.assertRedirects(
            self.ask('/publishing/login/', 'health.localhost:8990'), 'http://localhost:8990/publishing/login/',
            fetch_redirect_response=False,
        )
        for host in ('localhost:8990', '127.0.0.1:8990', 'localhost:8997'):
            self.assertEqual(self.ask('/publishing/login/', host).status_code, 200)

    def test_every_file_of_an_article_has_one_address(self):
        snap = PublicationVersionHistory.objects.create(publication=self.article, version_number=1)
        other = PublicationVersionHistory.objects.create(publication=self.other_article, version_number=1)
        for end in ('', 'official.pdf', 'cite.bib', 'cite.ris', f'versions/{snap.pk}.pdf'):
            with self.subTest(end=end):
                slug = self.article.manuscript.slug
                self.assertRedirects(
                    self.ask(f'/publishing/publications/{slug}/{end}', MAIN), f'http://{OWN}/articles/{slug}/{end}',
                    fetch_redirect_response=False,
                )
                slug, end = self.other_article.manuscript.slug, end.replace(str(snap.pk), str(other.pk))
                self.assertRedirects(
                    self.ask(f'/articles/{slug}/{end}'), f'http://{MAIN}/publishing/publications/{slug}/{end}',
                    fetch_redirect_response=False,
                )
        Journal.objects.filter(pk=self.other.pk).update(subdomain='farms')
        slug = self.other_article.manuscript.slug
        self.assertRedirects(
            self.ask(f'/articles/{slug}/cite.bib'), f'http://farms.{MAIN}/articles/{slug}/cite.bib',
            fetch_redirect_response=False,
        )

    def test_search_engines_are_sent_to_the_address_where_a_page_lives(self):
        ManuscriptAuthor.objects.create(
            manuscript=self.article.manuscript, order=1, full_name='Ada Author', affiliation='Test University',
            city='Nairobi', country='Kenya', email=self.author.email,
        )
        AuthorProfile.objects.create(user=self.author, public_profile_enabled=True, public_slug='ada-author')
        page = self.ask(f'/articles/{self.article.manuscript.slug}/').content.decode()
        self.assertIn(f'<meta property="article:author" content="http://{MAIN}/publishing/authors/ada-author/">', page)
        blocks = [json.loads(block) for block in re.findall(r'<script type="application/ld\+json"[^>]*>(.*?)</script>', page, re.S)]
        text = json.dumps(blocks)
        for address in (f'http://{MAIN}/#organization', f'http://{MAIN}/publishing/publications/?q=', f'http://{MAIN}/publishing/journals/"'):
            self.assertIn(address, text)
        own = {'', *(path.split('/')[0] for path in ('articles/', 'volume/', 'archive/'))}
        found = re.findall(rf'http://{re.escape(OWN)}/([a-z]*)', page)
        self.assertTrue(found)
        self.assertLessEqual(set(found), own)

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

    def test_a_name_is_clean_however_it_is_saved(self):
        self.other.subdomain = ' Farms '
        self.other.save()
        self.assertEqual(Journal.objects.get(pk=self.other.pk).subdomain, 'farms')
        self.assertContains(self.ask('/', f'farms.{MAIN}'), self.other.title)

    def test_the_words_of_the_site_itself_are_kept(self):
        words = {path.split('/')[1] for path in SENSITIVE_PATH_PREFIXES} | {
            'ai', 'auth', 'docs', 'doi', 'journals', 'multition', 'oai', 'oauth', 'papers', 'partner', 'partners', 'portal',
            'press', 'research', 'sandbox', 'sso', 'verify', 'webhooks', 'contact', 'careers', 'legal', 'services',
        }
        self.assertEqual(words - RESERVED_NAMES, set())
        self.assertNotIn('health', RESERVED_NAMES)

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
