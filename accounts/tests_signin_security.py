"""Rules every sign-in page keeps: the second factor, attempt limits, and where a visitor is sent next."""

import re
import time
from unittest import mock

from django.core import mail, signing
from django.core.cache import cache
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from accounts.models import AuditEvent, Role, User, UserRoleAssignment
from accounts.signin import DEVICE_COOKIE
from accounts.totp import generate_base32_secret, generate_recovery_codes, get_totp_code
from multition.testing import make_user
from security_ops.models import SecurityIncident

PASSWORD = 'StrongPass!2026x'

PORTAL_LOGINS = {
    'workspace': '/workspace/login/',
    'publishing': '/publishing/login/',
    'internships': '/internships/login/',
}


def enrol(user, codes=0):
    plain, hashes = generate_recovery_codes(codes) if codes else ([], [])
    user.totp_secret = generate_base32_secret()
    user.mfa_enabled = True
    user.mfa_recovery_hashes = hashes
    user.save()
    return plain


# These tests sign in many times, and the real password hash is slow on purpose.
@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class SigninCase(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def sign_in(self, portal, user, password=PASSWORD, *, REMOTE_ADDR='127.0.0.1', **extra):
        return self.client.post(
            PORTAL_LOGINS[portal], {'email': user.email, 'password': password, **extra}, REMOTE_ADDR=REMOTE_ADDR
        )


class SecondFactorTests(SigninCase):
    def test_every_portal_asks_for_the_second_factor(self):
        for portal, login_url in PORTAL_LOGINS.items():
            with self.subTest(portal=portal):
                self.client.cookies.clear()
                cache.clear()
                user = make_user()
                enrol(user)
                resp = self.sign_in(portal, user)
                self.assertRedirects(resp, f'{login_url}mfa/')
                self.assertFalse(AuditEvent.objects.filter(action='auth.login.mfa_verified', actor=user).exists())
                self.assertFalse(resp.wsgi_request.user.is_authenticated)

                resp = self.client.post(f'{login_url}mfa/', {'code': get_totp_code(user.totp_secret)})
                self.assertEqual(resp.status_code, 302)
                self.assertTrue(resp.wsgi_request.user.is_authenticated)

    def test_guesses_are_limited_for_the_account_and_not_only_for_one_browser(self):
        user = make_user()
        enrol(user, codes=1)
        for _ in range(3):
            self.client.cookies.clear()
            self.sign_in('workspace', user)
            for _ in range(2):
                self.client.post(reverse('accounts:mfa_verify'), {'code': '000000'})
        self.client.cookies.clear()
        self.sign_in('workspace', user)
        resp = self.client.post(reverse('accounts:mfa_verify'), {'code': get_totp_code(user.totp_secret)})
        self.assertEqual(resp.status_code, 429)
        self.assertFalse(resp.wsgi_request.user.is_authenticated)

    def test_a_code_works_only_once(self):
        user = make_user()
        enrol(user)
        now = 1_800_000_000
        with mock.patch('accounts.totp.time.time', return_value=now):
            code = get_totp_code(user.totp_secret, for_time=now)
            self.sign_in('workspace', user)
            self.assertEqual(self.client.post(reverse('accounts:mfa_verify'), {'code': code}).status_code, 302)
            self.client.cookies.clear()
            self.sign_in('workspace', user)
            resp = self.client.post(reverse('accounts:mfa_verify'), {'code': code})
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(resp.wsgi_request.user.is_authenticated)

    def test_the_second_step_expires(self):
        user = make_user()
        enrol(user)
        self.sign_in('workspace', user)
        session = self.client.session
        session['pending_mfa_at'] = session['pending_mfa_at'] - 3600
        session.save()
        resp = self.client.post(reverse('accounts:mfa_verify'), {'code': get_totp_code(user.totp_secret)})
        self.assertRedirects(resp, reverse('accounts:login'))

    def test_an_enrolled_authenticator_is_not_replaced_without_its_code(self):
        user = make_user()
        enrol(user)
        old_secret = user.totp_secret
        self.client.force_login(user)
        self.client.post(reverse('accounts:security'), {'action': 'start_totp'})
        pending = self.client.session.get('pending_totp_secret') or generate_base32_secret()
        self.client.post(
            reverse('accounts:security'), {'action': 'confirm_totp', 'totp_code': get_totp_code(pending)}
        )
        user.refresh_from_db()
        self.assertEqual(user.totp_secret, old_secret)

    def test_a_code_works_once_on_the_security_page_too(self):
        user = make_user()
        enrol(user)
        self.client.force_login(user)
        code = {'totp_code': get_totp_code(user.totp_secret)}
        self.client.post(reverse('accounts:security'), {'action': 'regenerate_recovery', **code})
        answer = self.client.post(reverse('accounts:security'), {'action': 'disable_mfa', **code}, follow=True)
        self.assertContains(answer, 'already used')
        user.refresh_from_db()
        self.assertTrue(user.has_totp_enrolled and user.mfa_recovery_hashes)

    def test_guesses_on_the_security_page_are_limited_too(self):
        user = make_user()
        enrol(user)
        self.client.force_login(user)
        for _ in range(6):
            self.client.post(reverse('accounts:security'), {'action': 'disable_mfa', 'totp_code': '000000'})
        self.client.post(
            reverse('accounts:security'), {'action': 'disable_mfa', 'totp_code': get_totp_code(user.totp_secret)}
        )
        user.refresh_from_db()
        self.assertTrue(user.has_totp_enrolled)


class AdminSigninTests(SigninCase):
    def test_the_admin_uses_the_workspace_sign_in(self):
        resp = self.client.get('/admin/', follow=True)
        self.assertTemplateUsed(resp, 'accounts/login.html')
        user = User.objects.create_superuser(email='chief@example.org', password=PASSWORD, full_name='Chief')
        resp = self.client.post(resp.redirect_chain[-1][0], {'email': user.email, 'password': PASSWORD, 'next': '/admin/'})
        self.assertRedirects(resp, '/admin/')

    def test_a_password_alone_does_not_open_the_admin_for_an_enrolled_account(self):
        user = User.objects.create_superuser(email='boss@example.org', password=PASSWORD, full_name='Boss')
        enrol(user)
        self.client.post('/admin/login/', {'username': user.email, 'password': PASSWORD, 'next': '/admin/'})
        self.assertNotEqual(self.client.get('/admin/').status_code, 200)

    @override_settings(SECURITY_ENFORCE_PRIVILEGED_MFA=True)
    def test_required_enrolment_covers_every_private_area(self):
        user = User.objects.create_superuser(email='boss2@example.org', password=PASSWORD, full_name='Boss')
        self.client.force_login(user)
        for path in ('/workspace/', '/admin/', '/partner-portal/', '/publishing/portal/author/', '/internships/portal/admin/'):
            with self.subTest(path=path):
                self.assertRedirects(self.client.get(path), '/workspace/security/', fetch_redirect_response=False)
        self.assertEqual(self.client.get('/api/v1/workspace/projects/').status_code, 403)
        self.assertEqual(self.client.get('/api/v1/health/').status_code, 200)


class PasswordAttemptTests(SigninCase):
    def test_every_portal_locks_after_repeated_wrong_passwords_and_records_them(self):
        for portal in PORTAL_LOGINS:
            with self.subTest(portal=portal):
                cache.clear()
                self.client.cookies.clear()
                user = make_user()
                for _ in range(5):
                    self.sign_in(portal, user, password='wrong')
                self.assertEqual(
                    AuditEvent.objects.filter(action='auth.login.failed', actor_email=user.email).count(), 5
                )
                resp = self.sign_in(portal, user)
                self.assertEqual(resp.status_code, 429)
                self.assertFalse(resp.wsgi_request.user.is_authenticated)

    def test_the_limit_is_shared_by_the_portals(self):
        user = make_user()
        for portal in ('workspace', 'publishing', 'internships', 'workspace', 'publishing'):
            self.sign_in(portal, user, password='wrong')
        self.assertEqual(self.sign_in('internships', user).status_code, 429)

    @override_settings(LOGIN_MAX_ATTEMPTS_PER_ADDRESS=8)
    def test_one_address_cannot_try_many_accounts_without_limit(self):
        for n in range(8):
            self.client.post('/workspace/login/', {'email': f'nobody{n}@example.org', 'password': 'wrong'})
        self.assertEqual(self.sign_in('workspace', make_user()).status_code, 429)

    @override_settings(LOGIN_MAX_ATTEMPTS_PER_ACCOUNT=6)
    def test_many_addresses_do_not_bring_more_guesses_at_one_account(self):
        user = make_user()
        for n in range(6):
            self.assertEqual(self.sign_in('workspace', user, 'wrong', REMOTE_ADDR=f'198.51.100.{n}').status_code, 200)
        self.assertEqual(self.sign_in('publishing', user, REMOTE_ADDR='203.0.113.9').status_code, 429)
        incident = SecurityIncident.objects.get()
        self.assertEqual(incident.actor_email, user.email)
        # Everybody else still signs in.
        self.assertEqual(self.sign_in('workspace', make_user(), REMOTE_ADDR='203.0.113.9').status_code, 302)

    @override_settings(LOGIN_MAX_ATTEMPTS_PER_ACCOUNT=6)
    def test_one_address_alone_cannot_lock_an_account_for_the_others(self):
        user = make_user()
        for _ in range(20):
            self.sign_in('workspace', user, 'wrong', REMOTE_ADDR='198.51.100.1')
        self.assertEqual(self.sign_in('workspace', user, REMOTE_ADDR='203.0.113.9').status_code, 302)

    def test_the_addresses_of_one_ipv6_network_count_together(self):
        user = make_user()
        for n in range(5):
            self.sign_in('workspace', user, 'wrong', REMOTE_ADDR=f'2001:db8:1:2::{n + 1}')
        self.assertEqual(self.sign_in('workspace', user, REMOTE_ADDR='2001:db8:1:2:a::9').status_code, 429)
        self.assertEqual(self.sign_in('workspace', user, REMOTE_ADDR='2001:db8:1:3::1').status_code, 302)

    @override_settings(LOGIN_MAX_ATTEMPTS_PER_ACCOUNT=3)
    def test_a_right_password_takes_back_only_its_own_attempt(self):
        user = make_user()
        for n in range(2):
            self.sign_in('workspace', user, 'wrong', REMOTE_ADDR=f'198.51.100.{n}')
        for n in range(3):
            self.client.cookies.clear()
            self.assertEqual(self.sign_in('workspace', user, REMOTE_ADDR='203.0.113.9').status_code, 302)
        self.client.cookies.clear()
        self.sign_in('workspace', user, 'wrong', REMOTE_ADDR='198.51.100.7')
        self.assertEqual(self.sign_in('workspace', user, REMOTE_ADDR='203.0.113.9').status_code, 429)

    def test_a_wrong_password_and_an_unknown_account_give_the_same_answer(self):
        known = make_user('known@example.org')
        for portal, url in PORTAL_LOGINS.items():
            with self.subTest(portal=portal):
                cache.clear()
                for _ in range(7):
                    answers = []
                    for email in (known.email, 'other@example.org'):
                        self.client.cookies.clear()
                        page = self.client.post(url, {'email': email, 'password': 'wrong'})
                        text = page.content.decode().replace(email, '')
                        answers.append((page.status_code, sorted(page.cookies), re.sub(r'value="\w{64}"|nonce="[^"]*"', '', text)))
                    self.assertEqual(*answers)
                self.assertEqual(answers[0][0], 429)

    def test_a_long_or_odd_address_is_a_normal_failure(self):
        for email in ('a' * 400 + '@example.org', 'a\x00b@example.org'):
            for portal, url in PORTAL_LOGINS.items():
                with self.subTest(portal=portal, length=len(email)):
                    resp = self.client.post(url, {'email': email, 'password': 'wrong'})
                    self.assertLess(resp.status_code, 500)
        for event in AuditEvent.objects.all():
            self.assertLessEqual(len(event.actor_email), 254)
            self.assertNotIn('\x00', event.actor_email)


@override_settings(LOGIN_MAX_ATTEMPTS_PER_ACCOUNT=5)
class KnownDeviceTests(SigninCase):
    OWNER = {'REMOTE_ADDR': '203.0.113.9'}

    def setUp(self):
        super().setUp()
        self.user = make_user()

    def device_cookies(self):
        return {name: morsel.value for name, morsel in self.client.cookies.items() if name.startswith(DEVICE_COOKIE) and morsel.value}

    def leave(self):
        """Sign out in this browser, but keep the cookie of the device."""
        for name in [name for name in self.client.cookies if not name.startswith(DEVICE_COOKIE)]:
            del self.client.cookies[name]

    def lock(self, user=None):
        """Somebody types wrong passwords from many addresses."""
        stranger = Client()
        for n in range(6):
            answer = stranger.post(
                PORTAL_LOGINS['workspace'], {'email': (user or self.user).email, 'password': 'wrong'},
                REMOTE_ADDR=f'198.51.100.{n}',
            )
        self.assertEqual(answer.status_code, 429)

    def test_the_owner_still_gets_in_on_every_portal(self):
        for portal in PORTAL_LOGINS:
            with self.subTest(portal=portal):
                cache.clear()
                self.client.cookies.clear()
                self.sign_in(portal, self.user, **self.OWNER)
                self.leave()
                self.lock()
                answer = self.sign_in(portal, self.user, **self.OWNER)
                self.assertEqual(answer.status_code, 302)
                self.assertTrue(answer.wsgi_request.user.is_authenticated)
                self.client.cookies.clear()
                self.assertEqual(self.sign_in(portal, self.user, **self.OWNER).status_code, 429)

    def test_the_owner_gets_in_when_a_stranger_uses_up_the_shared_address(self):
        with override_settings(LOGIN_MAX_ATTEMPTS_PER_ADDRESS=30):
            self.sign_in('publishing', self.user)
            self.leave()
            stranger = Client()
            for n in range(31):
                answer = stranger.post(PORTAL_LOGINS['publishing'], {'email': f'x{n}@example.org', 'password': 'wrong'})
            self.assertEqual(answer.status_code, 429)
            self.assertEqual(self.sign_in('publishing', self.user).status_code, 302)

    def test_a_known_device_has_few_attempts_too(self):
        self.sign_in('workspace', self.user)
        self.leave()
        for _ in range(5):
            self.assertEqual(self.sign_in('workspace', self.user, 'wrong').status_code, 200)
        answer = self.sign_in('workspace', self.user)
        self.assertEqual(answer.status_code, 429)
        self.assertFalse(answer.wsgi_request.user.is_authenticated)

    def test_signing_in_again_brings_no_second_allowance(self):
        self.sign_in('workspace', self.user)
        first = self.device_cookies()
        self.leave()
        self.sign_in('publishing', self.user)
        second = self.device_cookies()
        for cookies in (first, second, first):
            self.leave()
            self.client.cookies.load(cookies)
            for _ in range(2):
                self.sign_in('workspace', self.user, 'wrong')
        self.assertEqual(self.sign_in('workspace', self.user).status_code, 429)

    def test_the_cookie_signs_nobody_in(self):
        enrol(self.user)
        self.sign_in('workspace', self.user)
        self.assertEqual(self.device_cookies(), {})  # Not before the second step.
        self.client.post(reverse('accounts:mfa_verify'), {'code': '000000'})
        self.assertEqual(self.device_cookies(), {})
        self.client.post(reverse('accounts:mfa_verify'), {'code': get_totp_code(self.user.totp_secret)})
        self.assertEqual(len(self.device_cookies()), 1)
        self.leave()
        self.assertRedirects(self.client.get('/workspace/'), '/workspace/login/?next=/workspace/')
        self.assertRedirects(self.client.get(reverse('accounts:mfa_verify')), '/workspace/login/')
        self.assertRedirects(self.sign_in('workspace', self.user), '/workspace/login/mfa/')
        self.assertNotEqual(self.client.get('/workspace/').status_code, 200)

    def test_a_new_password_makes_the_device_unknown(self):
        self.sign_in('workspace', self.user)
        self.leave()
        self.user.set_password('Another!Pass2026')
        self.user.save()
        self.lock()
        self.assertEqual(self.sign_in('workspace', self.user, 'Another!Pass2026').status_code, 429)

    def test_the_cookie_is_worth_nothing_for_another_account_or_when_it_was_changed_or_is_old(self):
        other = make_user()
        self.sign_in('workspace', other)
        [theirs] = self.device_cookies().values()
        self.client.cookies.clear()
        self.sign_in('workspace', self.user)
        [(name, own)] = self.device_cookies().items()
        self.lock()
        for value in (theirs, own[:-2], 'x', '', own.partition(':')[2]):
            with self.subTest(value=value):
                self.client.cookies.clear()
                self.client.cookies[name] = value
                self.assertEqual(self.sign_in('workspace', self.user).status_code, 429)
        self.client.cookies[name] = own
        self.assertEqual(self.sign_in('workspace', self.user).status_code, 302)

    def test_the_device_is_forgotten_after_ninety_days(self):
        with mock.patch('django.core.signing.time.time', return_value=time.time() - 91 * 86400):
            self.sign_in('workspace', self.user)
        self.assertEqual(len(self.device_cookies()), 1)
        self.leave()
        cache.clear()
        self.lock()
        self.assertEqual(self.sign_in('workspace', self.user).status_code, 429)

    def test_the_cookie_tells_nothing_and_no_script_reads_it(self):
        with override_settings(SESSION_COOKIE_SECURE=True):
            answer = self.sign_in('workspace', self.user)
        [(name, value)] = self.device_cookies().items()
        cookie = answer.cookies[name]
        self.assertTrue(cookie['httponly'] and cookie['secure'])
        self.assertEqual(cookie['samesite'], 'Strict')
        shown = str(signing.loads(value, salt=DEVICE_COOKIE))
        for secret in (self.user.email, str(self.user.pk), self.user.password):
            self.assertNotIn(secret, name + shown)

    def test_a_shared_computer_keeps_only_a_few(self):
        for _ in range(8):
            self.leave()
            newest = make_user()
            self.sign_in('workspace', newest)
        self.assertEqual(len(self.device_cookies()), 5)
        self.leave()
        self.lock(newest)
        self.assertEqual(self.sign_in('workspace', newest).status_code, 302)


class ConfirmPasswordTests(SigninCase):
    def test_an_open_session_cannot_guess_the_password(self):
        user = make_user(portal='publishing')
        self.client.force_login(user)
        pages = ('/publishing/portal/account/delete/', reverse('publishing:my_data'))
        for n in range(6):  # From many addresses and on both pages together.
            password = 'wrong' if n < 5 else PASSWORD
            resp = self.client.post(
                pages[n % 2], {'password': password, 'confirm': 'DELETE'}, REMOTE_ADDR=f'198.51.100.{n + 1}'
            )
            self.assertEqual(resp.status_code, 200 if n < 5 else 429)
        user.refresh_from_db()
        self.assertTrue(user.is_active)


class NextAddressTests(SigninCase):
    OUTSIDE = ('//example.net/x', '/\\example.net/x', 'https://example.net/x', '/\t/example.net/x')

    def test_a_visitor_is_only_sent_to_pages_of_this_site(self):
        for portal in PORTAL_LOGINS:
            for target in self.OUTSIDE:
                with self.subTest(portal=portal, target=target):
                    self.client.cookies.clear()
                    cache.clear()
                    resp = self.sign_in(portal, make_user(), next=target)
                    self.assertEqual(resp.status_code, 302)
                    self.assertNotIn('example.net', resp['Location'])

    def test_a_partner_is_only_sent_to_pages_of_this_site(self):
        role = Role.objects.create(
            slug='clinical-validation-partner', name='Partner', can_access_partner_portal=True
        )
        user = make_user()
        UserRoleAssignment.objects.create(user=user, role=role, assigned_by=user)
        resp = self.sign_in('workspace', user, next='/partner-portal/integrations/')
        self.assertEqual(resp['Location'], '/partner-portal/integrations/')

    def test_internship_registration_only_sends_to_pages_of_this_site(self):
        for n, target in enumerate(self.OUTSIDE):
            with self.subTest(target=target):
                self.client.cookies.clear()
                resp = self.client.post(
                    '/internships/register/',
                    {
                        'full_name': 'New Person',
                        'email': f'new{n}@example.org',
                        'password1': PASSWORD,
                        'password2': PASSWORD,
                        'next': target,
                    },
                )
                self.assertEqual(resp.status_code, 302, getattr(resp, 'context', None) and resp.context.get('form') and resp.context['form'].errors)
                self.assertNotIn('example.net', resp['Location'])


class InvitationAndResetTests(SigninCase):
    def test_a_deactivated_account_cannot_accept(self):
        user = User.objects.create_user(email='gone@example.org', full_name='Gone')
        token = user.generate_invitation()
        User.objects.filter(pk=user.pk).update(is_active=False)
        self.assertEqual(
            self.client.get(reverse('accounts:accept_invitation', kwargs={'token': token})).status_code, 404
        )

    def test_reset_emails_to_one_person_are_limited_and_the_answer_stays_the_same(self):
        user = make_user()
        for _ in range(12):
            resp = self.client.post(reverse('accounts:password_reset'), {'email': user.email})
            self.assertRedirects(resp, reverse('accounts:password_reset_done'))
        self.assertGreaterEqual(len(mail.outbox), 1)
        self.assertLessEqual(len(mail.outbox), 5)
