"""Which outside services get which key, when the settings are saved and when they are used."""

from __future__ import annotations

import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from multition.testing import make_user
from publishing.models import ExternalProviderConfig
from publishing.provider_rules import KEY_VARIABLES, open_without_redirects
from publishing.services import crossref

Service = ExternalProviderConfig.ServiceType
KEYS = {name: f'value of {name}' for names in KEY_VARIABLES.values() for name in names}
CROSSREF_KEY = 'PUBLISHING_CROSSREF_API_KEY'
REFUSED = (
    (Service.DOI_CROSSREF, 'https://test.crossref.org', 'DJANGO_SECRET_KEY'),
    (Service.DOI_CROSSREF, 'https://test.crossref.org', 'PUBLISHING_SIMILARITY_API_KEY'),
    (Service.DOI_CROSSREF, 'https://example.org', CROSSREF_KEY),
    (Service.DOI_CROSSREF, 'http://doi.crossref.org', CROSSREF_KEY),
    (Service.DOI_CROSSREF, 'https://doi.crossref.org.example.org', CROSSREF_KEY),
    (Service.DOI_CROSSREF, 'https://doi.crossref.org@example.org', CROSSREF_KEY),
    (Service.DOI_CROSSREF, 'https://doi.crossref.org:8443', CROSSREF_KEY),
    (Service.DOI_CROSSREF, 'https://doi.crossref.org/other', CROSSREF_KEY),
    (Service.DOI_CROSSREF, 'https://doi.crossref.org/?next=x', CROSSREF_KEY),
    (Service.AI_DETECTION, 'https://ai.example.org/scan', 'DATABASE_URL'),
    (Service.AI_DETECTION, 'http://ai.example.org/scan', 'PUBLISHING_AI_API_KEY'),
    (Service.PLAGIARISM_SIMILARITY, 'https://similar.example.org', CROSSREF_KEY),
)
ALLOWED = (
    (Service.DOI_CROSSREF, 'https://doi.crossref.org', CROSSREF_KEY),
    (Service.DOI_CROSSREF, 'https://test.crossref.org/', CROSSREF_KEY),
    (Service.AI_DETECTION, 'https://ai.example.org/scan', 'PUBLISHING_AI_DETECTOR_API_KEY'),
    (Service.AI_DETECTION, 'https://ai.example.org/scan', 'PUBLISHING_AI_API_KEY'),
    (Service.PLAGIARISM_SIMILARITY, 'https://similar.example.org:8443/x', 'PUBLISHING_SIMILARITY_API_KEY'),
)


def settings_of(service, address, key):
    return ExternalProviderConfig(
        service_type=service, provider_name='Provider', api_base_url=address, api_key_env_var=key,
        account_identifier='depositor', is_enabled=True,
    )


class ProviderRulesTests(TestCase):
    def setUp(self):
        ExternalProviderConfig.objects.all().delete()
        environment = patch.dict('os.environ', {**KEYS, 'DJANGO_SECRET_KEY': 'secret', 'DATABASE_URL': 'secret'})
        environment.start()
        self.addCleanup(environment.stop)

    def test_refused_when_saved_and_when_used(self):
        for case in REFUSED:
            with self.subTest(case=case):
                config = settings_of(*case)
                with self.assertRaises(ValidationError):
                    config.full_clean()
                config.save()  # Like a record from before this rule.
                self.assertEqual(config.get_api_key(), '')
                self.assertFalse(config.is_connected)
                if config.service_type == Service.DOI_CROSSREF:
                    with self.assertRaises(crossref.CrossrefNotConfigured):
                        crossref.get_connection()
                config.delete()

    def test_the_right_settings_work(self):
        for case in ALLOWED:
            with self.subTest(case=case):
                config = settings_of(*case)
                config.full_clean()
                config.save()
                self.assertEqual(config.get_api_key(), KEYS[case[2]])
                self.assertTrue(config.is_connected)
                if config.service_type == Service.DOI_CROSSREF:
                    self.assertEqual(crossref.get_connection().base_url, case[1].rstrip('/'))
                config.delete()

    def test_empty_settings_are_not_connected_and_no_mistake(self):
        config = settings_of(Service.DOI_CROSSREF, '', '')
        config.full_clean()
        self.assertFalse(config.is_connected)

    def test_the_admin_form_says_what_is_allowed(self):
        self.client.force_login(make_user(is_superuser=True, is_staff=True))
        url = reverse('admin:publishing_externalproviderconfig_add')
        data = {
            'service_type': Service.DOI_CROSSREF, 'provider_name': 'Crossref', 'account_identifier': 'depositor',
            'default_threshold_pct': '25', 'retention_policy_note': 'x', 'is_enabled': 'on',
        }
        page = self.client.post(url, {**data, 'api_base_url': 'https://example.org', 'api_key_env_var': 'DATABASE_URL'})
        self.assertEqual(set(page.context['adminform'].form.errors), {'api_base_url', 'api_key_env_var'})
        self.assertFalse(ExternalProviderConfig.objects.exists())
        page = self.client.post(
            url, {**data, 'api_base_url': 'https://doi.crossref.org', 'api_key_env_var': CROSSREF_KEY}
        )
        self.assertEqual(page.status_code, 302)


class RedirectTests(SimpleTestCase):
    def test_a_request_with_a_key_does_not_follow_a_redirect(self):
        seen = []

        class Answer(BaseHTTPRequestHandler):
            def do_GET(self):
                seen.append(self.path)
                self.rfile.read(int(self.headers.get('Content-Length') or 0))
                self.send_response(302 if self.path == '/first' else 200)
                self.send_header('Location', '/second')
                self.end_headers()

            do_POST = do_GET

            def log_message(self, *args):
                pass

        server = HTTPServer(('127.0.0.1', 0), Answer)
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        for data in (None, b'x'):
            request = urllib.request.Request(f'http://127.0.0.1:{server.server_port}/first', data=data)
            with self.assertRaises(urllib.error.HTTPError) as refused:
                open_without_redirects(request, timeout=5)
            self.assertEqual(refused.exception.code, 302)
            refused.exception.close()
        self.assertEqual(seen, ['/first', '/first'])
