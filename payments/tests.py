"""
Tests for the shared Paystack layer and the research fee checkout.

Covers the security fixes made to payments:
- Sandbox settlement only exists in local development (DEBUG on, no live key).
- The research author checkout page requires the secret link, the author's own account or research staff.
- Every credit is checked against the owed amount and currency, through one signed webhook.
- Live return callbacks settle only after server-to-server verification.
"""

from __future__ import annotations

import hashlib
import hmac
import json
from decimal import Decimal
from unittest import mock

from django.core import mail
from django.test import TestCase, override_settings
from django.urls import reverse

from accounts.models import User
from payments import paystack as paystack_core
from research.models import FeeRule, ManuscriptSubmission, PaymentTransaction

WEBHOOK_URL = '/api/v1/research/payments/paystack/webhook/'
WEBHOOK_SECRET = 'test-paystack-webhook-secret'

NO_KEYS = {'PAYSTACK_SECRET_KEY': '', 'PAYSTACK_WEBHOOK_SECRET': WEBHOOK_SECRET}
LOCAL_SANDBOX = {**NO_KEYS, 'DEBUG': True, 'PAYSTACK_SANDBOX_ENABLED': True}
PRODUCTION_WITHOUT_KEYS = {**NO_KEYS, 'DEBUG': False, 'PAYSTACK_SANDBOX_ENABLED': False}
LIVE = {'PAYSTACK_SECRET_KEY': 'sk_test_live_mode_key', 'PAYSTACK_WEBHOOK_SECRET': WEBHOOK_SECRET}


def signed_post(client, payload: dict):
    body = json.dumps(payload).encode('utf-8')
    sig = hmac.new(WEBHOOK_SECRET.encode('utf-8'), body, hashlib.sha512).hexdigest()
    return client.post(WEBHOOK_URL, data=body, content_type='application/json', HTTP_X_PAYSTACK_SIGNATURE=sig)


class PaymentModeTests(TestCase):
    @override_settings(**PRODUCTION_WITHOUT_KEYS)
    def test_production_without_keys_has_no_sandbox(self):
        self.assertFalse(paystack_core.sandbox_enabled())
        self.assertEqual(paystack_core.payment_mode(), 'unavailable')
        self.assertEqual(
            paystack_core.initialize_checkout(
                kind='research', reference='MLT-PAY-X', email='a@b.co', amount=Decimal('10'), currency='USD'
            )['mode'],
            'unavailable',
        )
        ok, _ = paystack_core.simulate_sandbox_success('MLT-PAY-X', Decimal('10'), 'USD')
        self.assertFalse(ok)

    @override_settings(**{**NO_KEYS, 'DEBUG': False, 'PAYSTACK_SANDBOX_ENABLED': True})
    def test_sandbox_flag_alone_is_not_enough_without_debug(self):
        self.assertFalse(paystack_core.sandbox_enabled())

    @override_settings(**{**LIVE, 'DEBUG': True, 'PAYSTACK_SANDBOX_ENABLED': True})
    def test_live_key_disables_sandbox(self):
        self.assertFalse(paystack_core.sandbox_enabled())
        self.assertEqual(paystack_core.payment_mode(), 'live')

    @override_settings(**LOCAL_SANDBOX)
    def test_local_development_sandbox(self):
        self.assertTrue(paystack_core.sandbox_enabled())
        self.assertEqual(paystack_core.payment_mode(), 'sandbox')

    @override_settings(**PRODUCTION_WITHOUT_KEYS)
    def test_verify_never_reports_success_without_live_key(self):
        self.assertFalse(paystack_core.verify_transaction('MLT-PAY-ANY')['verified'])

    def test_routing_by_metadata_then_prefix(self):
        self.assertEqual(paystack_core.resolve_kind('ANYTHING', {'kind': 'publishing'}), 'publishing')
        self.assertEqual(paystack_core.resolve_kind('IMS-PAY-20261201-AB', {}), 'internships')
        self.assertEqual(paystack_core.resolve_kind('MHT-INV-PAY-20261201-AB', {}), 'deployments')
        self.assertEqual(paystack_core.resolve_kind('MLT-PAY-20261201-AB', {}), 'research')
        self.assertEqual(paystack_core.resolve_kind('SOMEONE-ELSE-123', {}), '')

    def test_refund_payload_uses_transaction_reference(self):
        event = paystack_core.event_from_webhook(
            {'event': 'refund.processed', 'data': {'id': 77, 'transaction_reference': 'MLT-PAY-R1', 'amount': 500, 'currency': 'USD'}}
        )
        self.assertEqual(event.reference, 'MLT-PAY-R1')
        self.assertEqual(event.event, 'refund.processed')


class ResearchCheckoutAccessAndPaymentTests(TestCase):
    def setUp(self):
        self.author = User.objects.create_user(email='author@uni.ac.ke', password='StrongPass!2026x', full_name='Author One')
        self.stranger = User.objects.create_user(email='stranger@example.org', password='StrongPass!2026x', full_name='Stranger')
        self.staff = User.objects.create_superuser(email='staff@multitionhealth.com', password='StrongPass!2026x', full_name='Staff')
        FeeRule.objects.create(name='Default APC', fee_type=FeeRule.FeeType.PUBLICATION_FEE, amount_usd=Decimal('150.00'))
        self.sub = ManuscriptSubmission.objects.create(
            submission_code='MS-2026-PAY1',
            title='Payment Security Study',
            abstract='Abstract.',
            authors_text='Author One',
            corresponding_author=self.author,
            corresponding_email=self.author.email,
            status=ManuscriptSubmission.Status.APPROVED,
        )
        self.plain_url = reverse('research_public:submission_checkout', kwargs={'code': self.sub.submission_code})
        self.private_url = self.sub.get_checkout_url()

    def _pending_tx(self, reference='MLT-PAY-20261201-AAAA1', amount=Decimal('150.00')):
        return PaymentTransaction.objects.create(
            reference=reference,
            submission=self.sub,
            fee_type=FeeRule.FeeType.PUBLICATION_FEE,
            payer_email=self.author.email,
            amount_usd=amount,
            currency='USD',
        )

    def test_each_submission_gets_its_own_unguessable_token(self):
        other = ManuscriptSubmission.objects.create(
            submission_code='MS-2026-PAY2', title='Other', abstract='A', authors_text='B', corresponding_email='b@x.org'
        )
        self.assertGreaterEqual(len(self.sub.access_token), 32)
        self.assertNotEqual(self.sub.access_token, other.access_token)

    def test_checkout_requires_secret_link_author_or_staff(self):
        self.assertEqual(self.client.get(self.plain_url).status_code, 404)
        wrong = reverse(
            'research_public:submission_checkout_private',
            kwargs={'code': self.sub.submission_code, 'token': 'not-the-token'},
        )
        self.assertEqual(self.client.get(wrong).status_code, 404)
        self.assertEqual(self.client.get(self.private_url).status_code, 200)

        self.client.force_login(self.stranger)
        self.assertEqual(self.client.get(self.plain_url).status_code, 404)
        self.client.force_login(self.author)
        self.assertEqual(self.client.get(self.plain_url).status_code, 200)
        self.client.force_login(self.staff)
        self.assertEqual(self.client.get(self.plain_url).status_code, 200)

    def test_anonymous_visitor_cannot_start_payment_on_someone_elses_submission(self):
        resp = self.client.post(self.plain_url, {'action': 'init_paystack', 'fee_type': 'publication_fee'})
        self.assertEqual(resp.status_code, 404)
        self.assertFalse(PaymentTransaction.objects.exists())

    @override_settings(**PRODUCTION_WITHOUT_KEYS)
    def test_regression_sandbox_confirm_cannot_mark_fee_paid_in_production(self):
        """The original hole: an anonymous POST of sandbox_confirm_webhook marked a USD 150 fee paid."""
        tx = self._pending_tx()
        resp = self.client.post(self.private_url, {'action': 'sandbox_confirm_webhook', 'reference': tx.reference})
        self.assertEqual(resp.status_code, 404)
        tx.refresh_from_db()
        self.assertEqual(tx.status, PaymentTransaction.Status.PENDING)

    @override_settings(**PRODUCTION_WITHOUT_KEYS)
    def test_production_without_keys_shows_contact_notice_and_creates_nothing(self):
        page = self.client.get(self.private_url)
        self.assertContains(page, 'Online payment is not available yet')
        self.assertNotContains(page, 'Pay $150.00 USD via Paystack')
        self.assertNotContains(page, 'Simulate')
        self.client.post(self.private_url, {'action': 'init_paystack', 'fee_type': 'publication_fee'})
        self.assertFalse(PaymentTransaction.objects.exists())

    @override_settings(**LOCAL_SANDBOX)
    def test_local_sandbox_flow_still_works_for_development(self):
        self.client.post(self.private_url, {'action': 'init_paystack', 'fee_type': 'publication_fee'})
        tx = PaymentTransaction.objects.get(submission=self.sub)
        self.assertEqual(tx.status, PaymentTransaction.Status.PENDING)
        self.client.post(self.private_url, {'action': 'sandbox_confirm_webhook', 'reference': tx.reference})
        tx.refresh_from_db()
        self.assertEqual(tx.status, PaymentTransaction.Status.PAID)
        # Fee satisfied: a second checkout is refused.
        self.client.post(self.private_url, {'action': 'init_paystack', 'fee_type': 'publication_fee'})
        self.assertEqual(PaymentTransaction.objects.filter(submission=self.sub).count(), 1)

    @override_settings(**LOCAL_SANDBOX)
    def test_unknown_fee_type_is_rejected(self):
        self.client.post(self.private_url, {'action': 'init_paystack', 'fee_type': 'anything'})
        self.assertFalse(PaymentTransaction.objects.exists())

    @override_settings(**NO_KEYS, EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend')
    def test_public_submission_emails_private_link_and_redirects_to_it(self):
        resp = self.client.post(
            reverse('research_public:submit_manuscript'),
            {
                'title': 'Anonymous Abstract',
                'abstract': 'An abstract long enough for the form.',
                'keywords': 'ecg',
                'authors_text': 'Jane Doe',
                'corresponding_email': 'jane@uni.ac.ke',
                'field': 'Cardiometabolic AI',
                'coi_declaration': 'None declared.',
            },
        )
        self.assertEqual(resp.status_code, 302, getattr(resp, 'context', None) and resp.context['form'].errors)
        sub = ManuscriptSubmission.objects.get(title='Anonymous Abstract')
        self.assertEqual(resp['Location'], sub.get_checkout_url())
        self.assertTrue(any(sub.get_checkout_url() in m.body for m in mail.outbox))

    @override_settings(**NO_KEYS)
    def test_signed_webhook_checks_amount_currency_and_is_idempotent(self):
        tx = self._pending_tx()
        short = signed_post(
            self.client,
            {'event': 'charge.success', 'data': {'id': 1, 'reference': tx.reference, 'amount': 100, 'currency': 'USD'}},
        )
        self.assertEqual(short.status_code, 400)
        wrong_currency = signed_post(
            self.client,
            {'event': 'charge.success', 'data': {'id': 2, 'reference': tx.reference, 'amount': 15000, 'currency': 'KES'}},
        )
        self.assertEqual(wrong_currency.status_code, 400)
        missing_amount = signed_post(
            self.client,
            {'event': 'charge.success', 'data': {'id': 3, 'reference': tx.reference, 'currency': 'USD'}},
        )
        self.assertEqual(missing_amount.status_code, 400)
        tx.refresh_from_db()
        self.assertEqual(tx.status, PaymentTransaction.Status.PENDING)

        good = {'event': 'charge.success', 'data': {'id': 4, 'reference': tx.reference, 'amount': 15000, 'currency': 'USD'}}
        self.assertEqual(signed_post(self.client, good).status_code, 200)
        tx.refresh_from_db()
        self.assertEqual(tx.status, PaymentTransaction.Status.PAID)
        replay = signed_post(self.client, good)
        self.assertEqual(replay.status_code, 200)

        refund = signed_post(
            self.client,
            {'event': 'refund.processed', 'data': {'id': 9, 'transaction_reference': tx.reference, 'status': 'processed'}},
        )
        self.assertEqual(refund.status_code, 200)
        tx.refresh_from_db()
        self.assertEqual(tx.status, PaymentTransaction.Status.REFUNDED)

    @override_settings(**NO_KEYS)
    def test_bad_signature_and_foreign_references(self):
        body = json.dumps({'event': 'charge.success', 'data': {'reference': 'MLT-PAY-X'}}).encode()
        resp = self.client.post(WEBHOOK_URL, data=body, content_type='application/json', HTTP_X_PAYSTACK_SIGNATURE='bad')
        self.assertEqual(resp.status_code, 403)
        # A charge made for something outside this platform is acknowledged (no retry storm) and changes nothing.
        foreign = signed_post(
            self.client, {'event': 'charge.success', 'data': {'reference': 'SHOP-ORDER-1', 'amount': 1, 'currency': 'USD'}}
        )
        self.assertEqual(foreign.status_code, 200)

    @override_settings(**LIVE)
    def test_live_checkout_redirects_to_paystack_and_return_is_verified_server_side(self):
        captured = {}

        def fake_call(method, path, payload=None):
            if path == '/transaction/initialize':
                captured['init'] = payload
                return {
                    'status': True,
                    'data': {
                        'reference': payload['reference'],
                        'access_code': 'ac_123',
                        'authorization_url': 'https://checkout.paystack.com/ac_123',
                    },
                }
            if path.startswith('/transaction/verify/'):
                return {
                    'status': True,
                    'data': {
                        'id': 555,
                        'status': 'success',
                        'amount': captured['init']['amount'],
                        'currency': 'USD',
                        'metadata': captured['init']['metadata'],
                    },
                }
            raise AssertionError(f'unexpected Paystack call {path}')

        with mock.patch.object(paystack_core, '_call', side_effect=fake_call):
            resp = self.client.post(self.private_url, {'action': 'init_paystack', 'fee_type': 'publication_fee'})
            self.assertEqual(resp.status_code, 302)
            self.assertEqual(resp['Location'], 'https://checkout.paystack.com/ac_123')
            self.assertEqual(captured['init']['amount'], 15000)
            self.assertEqual(captured['init']['metadata']['kind'], 'research')
            self.assertTrue(captured['init']['callback_url'].endswith(self.private_url))

            tx = PaymentTransaction.objects.get(submission=self.sub)
            back = self.client.get(f'{self.private_url}?trxref={tx.reference}&reference={tx.reference}')
            self.assertEqual(back.status_code, 302)
        tx.refresh_from_db()
        self.assertEqual(tx.status, PaymentTransaction.Status.PAID)
        self.assertTrue(tx.verified_via_api)

    @override_settings(**LIVE)
    def test_live_return_with_unverified_payment_does_not_settle(self):
        tx = self._pending_tx()
        with mock.patch.object(
            paystack_core, '_call', return_value={'status': True, 'data': {'status': 'abandoned', 'amount': 15000, 'currency': 'USD'}}
        ):
            self.client.get(f'{self.private_url}?reference={tx.reference}')
        tx.refresh_from_db()
        self.assertEqual(tx.status, PaymentTransaction.Status.PENDING)

    @override_settings(**LIVE)
    def test_live_webhook_uses_verified_amount_not_payload_amount(self):
        tx = self._pending_tx()
        # Paystack's own record says only USD 1.00 was charged, whatever the webhook body claims.
        with mock.patch.object(
            paystack_core,
            '_call',
            return_value={'status': True, 'data': {'id': 1, 'status': 'success', 'amount': 100, 'currency': 'USD'}},
        ):
            resp = signed_post(
                self.client,
                {'event': 'charge.success', 'data': {'id': 1, 'reference': tx.reference, 'amount': 15000, 'currency': 'USD'}},
            )
        self.assertEqual(resp.status_code, 400)
        tx.refresh_from_db()
        self.assertEqual(tx.status, PaymentTransaction.Status.PENDING)


SIGNING_SECRET = 'whsec_test_signing_secret_value'


def paystack_signature(body: bytes, secret: str = SIGNING_SECRET, timestamp: int | None = None) -> str:
    import time as _time

    t = int(_time.time()) if timestamp is None else timestamp
    digest = hmac.new(secret.encode('utf-8'), f'{t}.'.encode() + body, hashlib.sha512).hexdigest()
    return f't={t},v1=whk_test:{digest}'


RESTRICTED = {
    'PAYSTACK_SECRET_KEY': 'rk_live_restricted_key',
    'PAYSTACK_WEBHOOK_SECRET': '',
    'PAYSTACK_WEBHOOK_SIGNING_SECRET': SIGNING_SECRET,
}


class PaystackSignatureHeaderTests(TestCase):
    """Accounts on restricted keys only send the timestamped Paystack-Signature header."""

    def _post(self, body: bytes, **headers):
        return self.client.post(WEBHOOK_URL, data=body, content_type='application/json', **headers)

    def _unknown_event(self) -> bytes:
        # A reference outside every Multition flow is acknowledged and ignored, so no API call is made.
        return json.dumps({'event': 'transfer.success', 'data': {'reference': 'OTHER-REF-1'}}).encode()

    @override_settings(**RESTRICTED)
    def test_valid_paystack_signature_is_accepted(self):
        body = self._unknown_event()
        resp = self._post(body, HTTP_PAYSTACK_SIGNATURE=paystack_signature(body))
        self.assertEqual(resp.status_code, 200)

    @override_settings(**RESTRICTED)
    def test_any_of_several_v1_signatures_may_match(self):
        body = self._unknown_event()
        good = paystack_signature(body)
        t = good.split(',')[0]
        header = f'{t},v1=whk_old:{"0" * 128},{good.split(",", 1)[1]}'
        self.assertEqual(self._post(body, HTTP_PAYSTACK_SIGNATURE=header).status_code, 200)

    @override_settings(**RESTRICTED)
    def test_stale_timestamp_is_rejected(self):
        import time as _time

        body = self._unknown_event()
        header = paystack_signature(body, timestamp=int(_time.time()) - 301)
        self.assertEqual(self._post(body, HTTP_PAYSTACK_SIGNATURE=header).status_code, 403)

    @override_settings(**RESTRICTED)
    def test_wrong_secret_or_tampered_body_is_rejected(self):
        body = self._unknown_event()
        self.assertEqual(
            self._post(body, HTTP_PAYSTACK_SIGNATURE=paystack_signature(body, secret='whsec_other')).status_code, 403
        )
        header = paystack_signature(body)
        self.assertEqual(self._post(body + b' ', HTTP_PAYSTACK_SIGNATURE=header).status_code, 403)

    @override_settings(**RESTRICTED)
    def test_restricted_key_is_never_used_for_the_legacy_header(self):
        body = self._unknown_event()
        forged = hmac.new(b'rk_live_restricted_key', body, hashlib.sha512).hexdigest()
        self.assertEqual(self._post(body, HTTP_X_PAYSTACK_SIGNATURE=forged).status_code, 403)

    @override_settings(PAYSTACK_SECRET_KEY='sk_live_secret_key', PAYSTACK_WEBHOOK_SECRET='', PAYSTACK_WEBHOOK_SIGNING_SECRET='')
    def test_legacy_header_still_works_with_a_secret_key(self):
        body = self._unknown_event()
        sig = hmac.new(b'sk_live_secret_key', body, hashlib.sha512).hexdigest()
        self.assertEqual(self._post(body, HTTP_X_PAYSTACK_SIGNATURE=sig).status_code, 200)


KES_CHARGING = {
    'PAYSTACK_SECRET_KEY': 'rk_live_restricted_key',
    'PAYSTACK_CHARGE_CURRENCY': 'KES',
    'PAYSTACK_FX_RATES': {'USD:KES': '129'},
}


class KesChargingTests(TestCase):
    """USD prices are charged as KES on a KES-settling Paystack account."""

    def _event(self, amount_minor, currency='KES', metadata=None):
        return paystack_core.ChargeEvent(
            event='charge.success', reference='IMS-PAY-1', amount_minor=amount_minor, currency=currency, metadata=metadata or {}
        )

    @override_settings(**KES_CHARGING)
    def test_checkout_charges_the_kes_equivalent_and_records_the_rate(self):
        with mock.patch.object(paystack_core, '_call', return_value={'status': True, 'data': {'reference': 'IMS-PAY-1'}}) as call:
            result = paystack_core.initialize_checkout(
                kind='internships', reference='IMS-PAY-1', email='a@b.co', amount=Decimal('10.00'), currency='USD'
            )
        payload = call.call_args.args[2]
        self.assertEqual(payload['currency'], 'KES')
        self.assertEqual(payload['amount'], 129000)
        self.assertEqual(payload['metadata']['priced_currency'], 'USD')
        self.assertEqual(payload['metadata']['fx_rate'], '129')
        self.assertEqual(result['currency'], 'KES')

    @override_settings(**KES_CHARGING)
    def test_converted_amount_rounds_up_to_a_whole_shilling(self):
        self.assertEqual(paystack_core.convert_amount(Decimal('10.01'), Decimal('129')), Decimal('1292'))

    @override_settings(**KES_CHARGING)
    def test_kes_payment_covering_the_usd_price_is_accepted(self):
        meta = {'priced_currency': 'USD', 'charge_currency': 'KES', 'fx_rate': '129'}
        self.assertTrue(paystack_core.amount_matches(self._event(129000, metadata=meta), Decimal('10'), 'USD')[0])
        # Without metadata (for example a reconciliation lookup) the configured rate applies.
        self.assertTrue(paystack_core.amount_matches(self._event(129000), Decimal('10'), 'USD')[0])

    @override_settings(**KES_CHARGING)
    def test_short_kes_payment_is_rejected(self):
        self.assertFalse(paystack_core.amount_matches(self._event(128999), Decimal('10'), 'USD')[0])

    @override_settings(**KES_CHARGING)
    def test_rate_kept_from_checkout_is_honoured_after_the_rate_changes(self):
        meta = {'priced_currency': 'USD', 'charge_currency': 'KES', 'fx_rate': '125'}
        self.assertTrue(paystack_core.amount_matches(self._event(125000, metadata=meta), Decimal('10'), 'USD')[0])

    @override_settings(**KES_CHARGING)
    def test_made_up_low_rate_in_metadata_is_rejected(self):
        meta = {'priced_currency': 'USD', 'charge_currency': 'KES', 'fx_rate': '1'}
        ok, why = paystack_core.amount_matches(self._event(1000, metadata=meta), Decimal('10'), 'USD')
        self.assertFalse(ok)
        self.assertIn('below the accepted floor', why)

    @override_settings(PAYSTACK_CHARGE_CURRENCY='', PAYSTACK_FX_RATES={'USD:KES': '129'})
    def test_kes_payment_is_a_mismatch_when_kes_charging_is_off(self):
        ok, why = paystack_core.amount_matches(self._event(129000), Decimal('10'), 'USD')
        self.assertFalse(ok)
        self.assertIn('Currency mismatch', why)

    @override_settings(PAYSTACK_SECRET_KEY='', PAYSTACK_CHARGE_CURRENCY='KES', DEBUG=True, PAYSTACK_SANDBOX_ENABLED=True)
    def test_sandbox_keeps_the_price_currency(self):
        result = paystack_core.initialize_checkout(
            kind='internships', reference='IMS-PAY-2', email='a@b.co', amount=Decimal('10'), currency='USD'
        )
        self.assertEqual(result['mode'], 'sandbox')
        self.assertEqual(result['currency'], 'USD')
