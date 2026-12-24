"""Links in emails, to payment and sign-in services and for search engines use the configured address."""

from __future__ import annotations

from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from django.conf import settings
from django.core import mail
from django.test import RequestFactory, SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from multition.addresses import main_url
from multition.testing import make_user

HOSTS = {'ALLOWED_HOSTS': ['.example.test']}
OTHER = {'host': 'other.example.test:8443'}


@override_settings(SITE_BASE_URL='https://example.test/', **HOSTS)
class LinkTests(TestCase):
    def test_the_host_of_a_request_is_not_in_the_links(self):
        page = self.client.get('/', headers=OTHER)
        self.assertContains(page, '<link rel="canonical" href="https://example.test/">')
        for path in ('/', '/publishing/', '/robots.txt'):
            with self.subTest(path=path):
                self.assertNotContains(self.client.get(path, headers=OTHER), OTHER['host'])
        answer = self.client.get('/publishing/oai/', {'verb': 'Identify'}, headers=OTHER)
        self.assertContains(answer, '>https://example.test/publishing/oai/</')

    def test_the_email_that_confirms_an_address(self):
        self.client.force_login(make_user('new@example.org', portal='publishing', email_verified=False))
        self.client.post(reverse('publishing:resend_verification'), headers=OTHER)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn('https://example.test/account/verify-email/', mail.outbox[0].body)
        self.assertNotIn(OTHER['host'], mail.outbox[0].body)

    @override_settings(ORCID_CLIENT_ID='APP-TEST', ORCID_CLIENT_SECRET='secret', ORCID_BASE_URL='https://sandbox.orcid.org')
    def test_orcid_sends_people_back_to_the_main_address(self):
        answer = self.client.get(reverse('publishing:orcid_start'), headers=OTHER)
        back = parse_qs(urlsplit(answer['Location']).query)['redirect_uri']
        self.assertEqual(back, ['https://example.test' + reverse('publishing:orcid_callback')])


class MainUrlTests(SimpleTestCase):
    @override_settings(SITE_BASE_URL='', JOURNAL_SITES_DOMAIN='', **HOSTS)
    def test_without_settings_the_request_decides(self):
        request = RequestFactory().get('/', headers=OTHER)
        self.assertEqual(main_url(request, '/x/'), 'http://other.example.test:8443/x/')
        with override_settings(JOURNAL_SITES_DOMAIN='example.test:8000'):
            self.assertEqual(main_url(request, '/x/'), 'http://example.test:8000/x/')

    def test_no_code_builds_a_link_from_the_request(self):
        """``multition.addresses.main_url`` and ``publishing.journal_sites.page_url`` make the links."""
        found = [
            str(path.relative_to(settings.BASE_DIR))
            for app in settings.BASE_DIR.iterdir() if (app / '__init__.py').exists()
            for path in Path(app).rglob('*.py')
            if not path.name.startswith('tests') and 'build_absolute_uri' in path.read_text(encoding='utf-8')
        ]
        self.assertEqual(found, [])
