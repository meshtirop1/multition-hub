"""Tests for production logging: privacy-safe error reports, throttled admin alerts, request ids, ADMINS parsing."""

from __future__ import annotations

import logging
import sys

from django.core import mail
from django.core.cache import cache
from django.test import RequestFactory, SimpleTestCase, TestCase, override_settings

from multition.logging_utils import (
    JsonFormatter,
    PrivacySafeExceptionReporterFilter,
    RequestIDFilter,
    ThrottledAdminEmailHandler,
)
from multition.settings import _parse_admins


class AdminsParsingTests(SimpleTestCase):
    def test_parses_named_and_plain_addresses(self):
        self.assertEqual(
            _parse_admins('Ops Team <ops@example.org>, dev@example.org ,'),
            [('Ops Team', 'ops@example.org'), ('dev@example.org', 'dev@example.org')],
        )
        self.assertEqual(_parse_admins(''), [])


class PrivacySafeReporterTests(SimpleTestCase):
    def test_masks_every_post_value_and_cookie(self):
        request = RequestFactory().post('/contact/', {'message': 'patient MRN 12345', 'email': 'a@b.co'})
        request.COOKIES['sessionid'] = 'secret-session'
        f = PrivacySafeExceptionReporterFilter()
        posted = f.get_post_parameters(request)
        self.assertEqual(set(posted), {'message', 'email'})
        self.assertNotIn('patient MRN 12345', str(dict(posted)))
        self.assertNotIn('secret-session', str(f.get_safe_cookies(request)))


class LogRecordTests(SimpleTestCase):
    def _record(self, exc=False):
        exc_info = None
        if exc:
            try:
                raise ValueError('boom')
            except ValueError:
                exc_info = sys.exc_info()
        return logging.LogRecord('django.request', logging.ERROR, __file__, 10, 'Server error %s', ('x',), exc_info)

    def test_request_id_filter_and_json_formatter(self):
        record = self._record(exc=True)
        RequestIDFilter().filter(record)
        self.assertEqual(record.request_id, '-')
        line = JsonFormatter().format(record)
        self.assertIn('"level": "ERROR"', line)
        self.assertIn('"request_id": "-"', line)
        self.assertIn('ValueError: boom', line)


@override_settings(
    ADMINS=[('Ops', 'ops@example.org')],
    EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend',
    CACHES={'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache', 'LOCATION': 'throttle-test'}},
)
class ThrottledAdminEmailTests(TestCase):
    def setUp(self):
        cache.clear()

    def _error(self):
        try:
            raise RuntimeError('database unavailable')
        except RuntimeError:
            return logging.LogRecord('django.request', logging.ERROR, __file__, 1, 'Internal Server Error', (), sys.exc_info())

    def test_same_error_alerts_once_within_window(self):
        handler = ThrottledAdminEmailHandler(include_html=False, throttle_seconds=600)
        record = self._error()
        handler.emit(record)
        handler.emit(record)
        handler.emit(record)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn('ops@example.org', mail.outbox[0].to)


@override_settings(EMAIL_BACKEND='multition.email_backends.BrandedLocmemEmailBackend', EMAIL_SUBJECT_PREFIX='[Multition] ')
class BrandedEmailTests(TestCase):
    def test_plain_text_mail_gets_branded_html_and_keeps_text(self):
        from django.core.mail import send_mail

        send_mail(
            '[Multition] Payment receipt R1',
            'Hello <script>x</script>,\n\nReference : R1\nAmount : USD 10.00\n\nOpen https://example.test/pay/ now.',
            'from@example.org',
            ['to@example.org'],
        )
        msg = mail.outbox[0]
        self.assertIn('<script>x</script>', msg.body)  # plain text untouched
        html = next(content for content, mimetype in msg.alternatives if mimetype == 'text/html')
        self.assertIn('MULTITION', html)
        self.assertIn('Payment receipt R1', html)
        self.assertNotIn('[Multition]', html)  # subject prefix stripped in the heading
        self.assertNotIn('<script>', html)  # user text is escaped
        self.assertIn('>USD 10.00<', html)  # label/value lines render as a table
        self.assertIn('href="https://example.test/pay/"', html)

    def test_existing_html_is_left_alone(self):
        from django.core.mail import send_mail

        send_mail('Hi', 'text', 'a@b.c', ['d@e.f'], html_message='<p>custom</p>')
        alternatives = mail.outbox[0].alternatives
        self.assertEqual(len(alternatives), 1)
        self.assertEqual(alternatives[0][0], '<p>custom</p>')
