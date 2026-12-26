"""Requests are checked in time that grows with their length, not with its square."""

from __future__ import annotations

import time

from django.core.cache import cache
from django.http import HttpResponse
from django.test import RequestFactory, TestCase

from security_ops.dlp import scan_text_for_phi
from security_ops.middleware import HospitalWAFAndDLPMiddleware


class RequestCheckTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.check = HospitalWAFAndDLPMiddleware(lambda request: HttpResponse('page'))

    def _status(self, text):
        return self.check(RequestFactory().post('/', text, content_type='text/plain')).status_code

    def test_long_requests_are_checked_quickly(self):
        for word in ('select ', 'union ', "' ", '1-', 'MRN: ', '< ', '4111 '):
            with self.subTest(word=word):
                text = (word * 65536)[:65536]
                started = time.process_time()
                self._status(text)
                scan_text_for_phi(text)
                self.assertLess(time.process_time() - started, 3)

    def test_the_check_still_finds_what_it_is_for(self):
        for text in ('select x from information_schema.tables', '1 union all select 2', 'SELECT 1\nFROM  Information_Schema.columns'):
            with self.subTest(text=text):
                self.assertEqual(self._status(text), 403)
        self.assertEqual(self._status('We select patients from the ward and note the information.'), 200)
