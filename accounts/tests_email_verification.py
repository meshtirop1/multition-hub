"""Email verification for self-service sign-ups: tokens, gates that keep the user's work, and trusted defaults."""

from __future__ import annotations

from django.core import mail
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse

from accounts.email_verification import make_token, resolve_token
from accounts.models import User
from multition.testing import make_application, make_internship_setup, make_user

LOCMEM = {'EMAIL_BACKEND': 'django.core.mail.backends.locmem.EmailBackend'}


@override_settings(**LOCMEM)
class EmailVerificationTests(TestCase):
    def setUp(self):
        cache.clear()

    def test_trusted_creation_paths_are_verified_by_default(self):
        self.assertTrue(make_user().is_email_verified)
        self.assertTrue(User.objects.create_superuser(email='root@example.org', password='x' * 12).is_email_verified)
        self.assertFalse(User.objects.create_user(email='self@example.org', password='x' * 12, email_verified=False).is_email_verified)

    def test_internship_signup_is_unverified_and_emails_a_link(self):
        resp = self.client.post(
            reverse('internships:register'),
            {
                'full_name': 'New Applicant',
                'email': 'new.applicant@uni.ac.ke',
                'password1': 'Very-Strong-Pass-2026!',
                'password2': 'Very-Strong-Pass-2026!',
                'phone': '',
                'country': 'Kenya',
                'institution': 'UoN',
                'consent': 'on',
                'accept_terms': 'on',
                'privacy_consent': 'on',
            },
        )
        user = User.objects.filter(email='new.applicant@uni.ac.ke').first()
        if user is None:
            self.fail(f'Registration form rejected the test data: {resp.context["form"].errors if resp.context else resp.status_code}')
        self.assertFalse(user.is_email_verified)
        link_mail = [m for m in mail.outbox if 'Confirm your email address' in m.subject]
        self.assertEqual(len(link_mail), 1)
        self.assertIn('/account/verify-email/', link_mail[0].body)

    def test_verify_link_confirms_and_redirects_safely(self):
        user = User.objects.create_user(email='v@example.org', password='x' * 12, email_verified=False)
        url = reverse('account:verify_email', kwargs={'token': make_token(user)})
        resp = self.client.get(url + '?next=https://evil.example/steal')
        user.refresh_from_db()
        self.assertTrue(user.is_email_verified)
        self.assertNotIn('evil.example', resp['Location'])

    def test_bad_and_stale_tokens_are_rejected(self):
        user = User.objects.create_user(email='old@example.org', password='x' * 12, email_verified=False)
        token = make_token(user)
        self.assertEqual(self.client.get(reverse('account:verify_email', kwargs={'token': 'garbage'})).status_code, 400)
        user.email = 'changed@example.org'
        user.save(update_fields=['email'])
        self.assertEqual(resolve_token(token)[1], 'invalid')  # changing the address invalidates old links
        with override_settings(EMAIL_VERIFICATION_MAX_AGE_HOURS=0):
            user.email = 'old@example.org'
            user.save(update_fields=['email'])
            import time

            time.sleep(1.1)
            self.assertEqual(resolve_token(make_token(user))[1], 'expired')

    def test_unverified_applicant_cannot_pay_or_record_payment(self):
        applicant = User.objects.create_user(email='payer@uni.ac.ke', password='x' * 12, email_verified=False)
        _, _, opp = make_internship_setup()
        app = make_application(opp, applicant)
        self.client.force_login(applicant)
        url = reverse('internships:applicant_application_detail', kwargs={'application_number': app.application_number})
        self.client.post(url, {'action': 'submit_payment_reference', 'payment_method': 'M-Pesa', 'payment_reference': 'QX1'})
        app.refresh_from_db()
        self.assertEqual(app.payment_reference, '')
        self.assertTrue(any('Confirm your email address' in m.subject for m in mail.outbox))

    def test_banner_and_resend_for_unverified_user(self):
        user = User.objects.create_user(email='banner@example.org', password='x' * 12, email_verified=False)
        self.client.force_login(user)
        self.assertContains(self.client.get('/'), 'Confirm your email address')
        self.client.post(reverse('account:resend_verification'), {'next': '/'})
        self.client.post(reverse('account:resend_verification'), {'next': '/'})
        self.assertEqual(len([m for m in mail.outbox if 'Confirm your email address' in m.subject]), 1)  # throttled
