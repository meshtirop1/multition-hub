"""
Test runner that keeps ``Client.force_login`` working with per-portal sessions.

Each portal reads its own session cookie (``accounts.portals``). Django's test client only sets the
default cookie when a test calls ``force_login`` or ``login``, so this runner makes it set the same
session under every portal cookie name. Tests that check portal separation sign in through the real
forms instead, which set only the cookie for that portal.

It also supplies a data encryption key when none is configured. Tests run with DEBUG off, where a missing
key is an error, and model analyses need one to fingerprint what was submitted.
"""

from __future__ import annotations

from django.core.mail.utils import DNS_NAME
from django.test import Client
from django.test.runner import DiscoverRunner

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


class PortalAwareRunner(DiscoverRunner):
    def setup_test_environment(self, **kwargs):
        super().setup_test_environment(**kwargs)
        from django.conf import settings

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
