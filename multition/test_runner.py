"""
Test runner that keeps ``Client.force_login`` working with per-portal sessions.

Each portal reads its own session cookie (``accounts.portals``). Django's test client only sets the
default cookie when a test calls ``force_login`` or ``login``, so this runner makes it set the same
session under every portal cookie name. Tests that check portal separation sign in through the real
forms instead, which set only the cookie for that portal.

It also supplies a data encryption key when none is configured. Tests run with DEBUG off, where a missing
key is an error, and model analyses need one to fingerprint what was submitted.

With ``TEST_PART=2/4`` it runs the second of four parts of the tests. GitHub runs the parts side by side on their own
machines, each serially. Together the parts are all tests, each one once.
"""

from __future__ import annotations

import os
from collections import defaultdict

from django.core.mail.utils import DNS_NAME
from django.test import Client
from django.test.runner import DiscoverRunner
from django.test.utils import iter_test_cases

KEYS_OF_SERVICES = (
    'PAYSTACK_SECRET_KEY',
    'PAYSTACK_PUBLIC_KEY',
    'PAYSTACK_WEBHOOK_SIGNING_SECRET',
    'PAYSTACK_WEBHOOK_SECRET',
    'ORCID_CLIENT_ID',
    'ORCID_CLIENT_SECRET',
    'INDEXNOW_KEY',
    'OFFSITE_BACKUP_BUCKET',
)

_original_set_login_cookies = Client._set_login_cookies
_original_session = Client.session


def set_login_cookies_for_every_portal(self, request):
    from django.conf import settings

    from accounts.portals import all_session_cookie_names

    _original_set_login_cookies(self, request)

    default = self.cookies[settings.SESSION_COOKIE_NAME]
    for name in all_session_cookie_names():
        if name != settings.SESSION_COOKIE_NAME:
            self.cookies[name] = default.value
            self.cookies[name].update({'path': '/', 'max-age': None, 'expires': None})


def portal_aware_session(self):
    """``client.session`` for a test that only visited one portal reads that portal's session."""
    from importlib import import_module

    from django.conf import settings

    from accounts.portals import all_session_cookie_names

    if settings.SESSION_COOKIE_NAME not in self.cookies:
        for name in all_session_cookie_names():
            if name in self.cookies and self.cookies[name].value:
                return import_module(settings.SESSION_ENGINE).SessionStore(self.cookies[name].value)
    return _original_session.fget(self)


def tests_of_part(tests, part: int, parts: int) -> list:
    """
    One of ``parts`` shares of the tests, in their order. A test class stays whole, because its tests share data.

    Every share is worked out from the same full list, so no machine has to know what the others do.
    """
    if not 1 <= part <= parts:
        raise ValueError(f'There is no part {part} of {parts}.')
    tests = list(tests)
    classes = defaultdict(int)
    for test in tests:
        classes[f'{type(test).__module__}.{type(test).__qualname__}'] += 1
    sizes = [0] * parts
    share_of = {}
    for name, size in sorted(classes.items(), key=lambda row: (-row[1], row[0])):
        share_of[name] = sizes.index(min(sizes))
        sizes[share_of[name]] += size
    return [test for test in tests if share_of[f'{type(test).__module__}.{type(test).__qualname__}'] == part - 1]


class PortalAwareRunner(DiscoverRunner):
    def build_suite(self, test_labels=None, **kwargs):
        suite = super().build_suite(test_labels, **kwargs)
        if not os.environ.get('TEST_PART'):
            return suite
        part, parts = (int(number) for number in os.environ['TEST_PART'].split('/'))
        tests = list(iter_test_cases(suite))
        chosen = tests_of_part(tests, part, parts)
        self.log(f'Part {part} of {parts}: {len(chosen)} of {len(tests)} tests.')
        return self.test_suite(chosen)

    def setup_test_environment(self, **kwargs):
        super().setup_test_environment(**kwargs)
        from django.conf import settings

        # A key in the .env file of this computer would let tests talk to the real service. Tests bring their own.
        for name in KEYS_OF_SERVICES:
            if hasattr(settings, name):
                setattr(settings, name, '')
        # The publishing services read theirs from the environment each time.
        for name in [name for name in os.environ if name.startswith('PUBLISHING_') and name.endswith('_API_KEY')]:
            del os.environ[name]
        if not settings.MULTITION_DATA_ENCRYPTION_KEY:
            settings.MULTITION_DATA_ENCRYPTION_KEY = 'test-only-data-encryption-key'
        # The real hashers are slow on purpose, and tests make thousands of accounts. Nothing here is a secret.
        settings.PASSWORD_HASHERS = ['django.contrib.auth.hashers.MD5PasswordHasher', *settings.PASSWORD_HASHERS]
        # Emails sent in tests would otherwise ask the network for this computer's name, which can hang.
        DNS_NAME._fqdn = 'localhost'
        Client._set_login_cookies = set_login_cookies_for_every_portal
        Client.session = property(portal_aware_session)

    def teardown_test_environment(self, **kwargs):
        Client._set_login_cookies = _original_set_login_cookies
        Client.session = _original_session
        super().teardown_test_environment(**kwargs)
