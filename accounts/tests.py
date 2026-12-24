import os
from unittest import mock

from django.conf import settings
from django.core import mail
from django.core.checks import Tags, Warning as CheckWarning, run_checks
from django.test import RequestFactory, SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from accounts.audit import get_client_ip
from accounts.checks import trusted_proxy_count_is_set
from accounts.models import AuditEvent, Role, User, UserRoleAssignment
from accounts.totp import (
    build_otpauth_uri,
    generate_base32_secret,
    get_totp_code,
    render_qr_svg_data_uri,
    verify_totp_code,
)
from publishing.services.rate_limit import _client_fingerprint


@override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend')
class TotpMfaAndSecurityTests(TestCase):
    def setUp(self):
        self.role = Role.objects.create(
            name='AI Engineer',
            slug='ai-engineer',
            can_access_research=True,
        )
        self.user = User.objects.create_user(
            email='engineer@multitionhealth.com',
            password='StrongPassword2026!',
            full_name='Dr. Ada Lovelace',
            is_active=True,
        )
        UserRoleAssignment.objects.create(user=self.user, role=self.role)

    def test_totp_rfc6238_generation_and_qr(self):
        secret = generate_base32_secret()
        # Deterministic RFC 6238 check within the same 30s window (1700000010 % 30 == 0)
        fixed_code = get_totp_code(secret, for_time=1700000010)
        self.assertEqual(len(fixed_code), 6)
        self.assertTrue(fixed_code.isdigit())
        self.assertEqual(fixed_code, get_totp_code(secret, for_time=1700000025))

        # Live verification check
        live_code = get_totp_code(secret)
        self.assertTrue(verify_totp_code(secret, live_code))
        wrong_code = '000000' if live_code != '000000' else '999999'
        self.assertFalse(verify_totp_code(secret, wrong_code))

        uri = build_otpauth_uri(self.user.email, secret)
        self.assertTrue(uri.startswith('otpauth://totp/'))
        svg_uri = render_qr_svg_data_uri(uri)
        self.assertTrue(svg_uri.startswith('data:image/svg+xml;base64,'))

    def test_totp_enrollment_login_challenge_and_recovery_codes(self):
        self.client.force_login(self.user)

        # 1. Start TOTP setup -> stores pending_totp_secret in session and displays QR SVG
        resp = self.client.post(reverse('accounts:security'), {'action': 'start_totp'}, follow=True)
        self.assertEqual(resp.status_code, 200)
        pending_secret = self.client.session.get('pending_totp_secret')
        self.assertTrue(pending_secret)
        self.assertContains(resp, 'data:image/svg+xml;base64,')

        # 2. Invalid code rejected
        resp = self.client.post(
            reverse('accounts:security'),
            {'action': 'confirm_totp', 'totp_code': '999999'},
            follow=True,
        )
        self.user.refresh_from_db()
        self.assertFalse(self.user.has_totp_enrolled)

        # 3. Valid TOTP code confirms enrollment, creates 8 recovery codes, logs audit & sends email
        valid_code = get_totp_code(pending_secret)
        resp = self.client.post(
            reverse('accounts:security'),
            {'action': 'confirm_totp', 'totp_code': valid_code},
            follow=True,
        )
        self.assertEqual(resp.status_code, 200)
        self.user.refresh_from_db()
        self.assertTrue(self.user.has_totp_enrolled)
        self.assertEqual(len(self.user.mfa_recovery_hashes), 8)
        recovery_codes = resp.context['new_recovery_codes']
        self.assertEqual(len(recovery_codes), 8)
        self.assertTrue(AuditEvent.objects.filter(action='auth.mfa.enrolled', actor=self.user).exists())
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn('MFA Enrolled', mail.outbox[0].subject)

        # 4. Log out and test two-step login challenge
        self.client.logout()
        resp = self.client.post(
            reverse('accounts:login'),
            {'email': self.user.email, 'password': 'StrongPassword2026!'},
        )
        self.assertRedirects(resp, reverse('accounts:mfa_verify'))
        self.assertEqual(self.client.session.get('pending_mfa_user_id'), str(self.user.id))

        # 5. Wrong code fails and logs audit event
        resp = self.client.post(reverse('accounts:mfa_verify'), {'code': '111111'})
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'Invalid authenticator code')
        self.assertTrue(AuditEvent.objects.filter(action='auth.login.mfa_failed', actor=self.user).exists())

        # 6. Correct TOTP code completes login
        resp = self.client.post(
            reverse('accounts:mfa_verify'),
            {'code': get_totp_code(self.user.totp_secret)},
        )
        self.assertRedirects(resp, reverse('workspace:dashboard'))
        self.assertTrue(AuditEvent.objects.filter(action='auth.login.mfa_verified', actor=self.user).exists())

        # 7. Log out and verify single-use recovery code works once and cannot be reused
        self.client.logout()
        self.client.post(
            reverse('accounts:login'),
            {'email': self.user.email, 'password': 'StrongPassword2026!'},
        )
        one_time_code = recovery_codes[0]
        resp = self.client.post(reverse('accounts:mfa_verify'), {'code': one_time_code})
        self.assertRedirects(resp, reverse('workspace:dashboard'))
        self.user.refresh_from_db()
        self.assertEqual(len(self.user.mfa_recovery_hashes), 7)

        # Attempt to reuse the consumed recovery code -> must fail
        self.client.logout()
        self.client.post(
            reverse('accounts:login'),
            {'email': self.user.email, 'password': 'StrongPassword2026!'},
        )
        resp = self.client.post(reverse('accounts:mfa_verify'), {'code': one_time_code})
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'Invalid authenticator code')

    def test_password_reset_flow_and_smtp_command(self):
        from io import StringIO
        from django.core.management import call_command

        # The password pages are in the public design.
        get_resp = self.client.get(reverse('accounts:password_reset'))
        self.assertEqual(get_resp.status_code, 200)
        self.assertContains(get_resp, 'css/public.css')
        self.assertNotContains(get_resp, 'multition.css')
        self.assertContains(get_resp, 'accounts.js')

        # Submitting email dispatches branded reset link
        mail.outbox.clear()
        post_resp = self.client.post(reverse('accounts:password_reset'), {'email': self.user.email})
        self.assertRedirects(post_resp, reverse('accounts:password_reset_done'))
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn('Password Reset', mail.outbox[0].subject)
        self.assertIn('/workspace/password-reset/', mail.outbox[0].body)

        # test_smtp management command verifies backend and sends test email
        mail.outbox.clear()
        out = StringIO()
        call_command('test_smtp', 'verify@multitionhealth.com', stdout=out)
        self.assertIn('[OK] Test email dispatched to verify@multitionhealth.com', out.getvalue())
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn('SMTP Verification Test', mail.outbox[0].subject)


class ClientIpTests(TestCase):
    """The caller controls the left of X-Forwarded-For, so only the part our own proxies add is believed."""

    def ip(self, forwarded=None, remote='10.0.0.1', proxies=1):
        meta = {'REMOTE_ADDR': remote}
        if forwarded is not None:
            meta['HTTP_X_FORWARDED_FOR'] = forwarded
        with override_settings(TRUSTED_PROXY_COUNT=proxies):
            return get_client_ip(RequestFactory().get('/', **meta))

    def test_reads_from_the_right(self):
        for forwarded, proxies, expected in (
            ('203.0.113.9', 1, '203.0.113.9'),
            ('1.1.1.1, 203.0.113.9', 1, '203.0.113.9'),
            ('1.1.1.1, 203.0.113.9, 172.64.0.1', 2, '203.0.113.9'),
            ('1.1.1.1,2001:DB8::1', 1, '2001:db8::1'),
            ('1.1.1.1', 0, '10.0.0.1'),
            ('203.0.113.9', 2, '10.0.0.1'),
            (None, 1, '10.0.0.1'),
            ('', 1, '10.0.0.1'),
            ('1.1.1.1, not-an-address', 1, '10.0.0.1'),
            ('fe80::1%eth0', 1, '10.0.0.1'),
        ):
            with self.subTest(forwarded=forwarded, proxies=proxies):
                self.assertEqual(self.ip(forwarded, proxies=proxies), expected)

    def test_unknown_address_is_none(self):
        self.assertIsNone(get_client_ip(None))
        self.assertIsNone(self.ip(remote=''))

    def test_publishing_rate_limit_cannot_be_dodged_with_a_made_up_address(self):
        requests = [
            RequestFactory().get('/', HTTP_X_FORWARDED_FOR=f'198.51.100.{n}, 203.0.113.9') for n in range(3)
        ]
        self.assertEqual(len({_client_fingerprint(request) for request in requests}), 1)

    def test_api_throttle_uses_the_same_number_of_proxies(self):
        self.assertEqual(settings.REST_FRAMEWORK['NUM_PROXIES'], settings.TRUSTED_PROXY_COUNT)


class TrustedProxyCheckTests(SimpleTestCase):
    def test_warns_only_when_unset_or_blank_and_only_for_deploy_checks(self):
        for value in (None, '', '   '):
            with self.subTest(value=value), mock.patch.dict(os.environ, {}, clear=False):
                if value is None:
                    os.environ.pop('TRUSTED_PROXY_COUNT', None)
                else:
                    os.environ['TRUSTED_PROXY_COUNT'] = value

                messages = trusted_proxy_count_is_set(None)
                self.assertEqual([m.id for m in messages], ['accounts.W001'])
                self.assertIsInstance(messages[0], CheckWarning)

                normal_ids = {m.id for m in run_checks(tags=[Tags.security], include_deployment_checks=False)}
                deploy_ids = {m.id for m in run_checks(tags=[Tags.security], include_deployment_checks=True)}
                self.assertNotIn('accounts.W001', normal_ids)
                self.assertIn('accounts.W001', deploy_ids)

    def test_passes_when_set_explicitly(self):
        for value in ('0', '1', '2'):
            with self.subTest(value=value), mock.patch.dict(os.environ, {'TRUSTED_PROXY_COUNT': value}, clear=False):
                self.assertEqual(trusted_proxy_count_is_set(None), [])
                deploy_ids = {m.id for m in run_checks(tags=[Tags.security], include_deployment_checks=True)}
                self.assertNotIn('accounts.W001', deploy_ids)
