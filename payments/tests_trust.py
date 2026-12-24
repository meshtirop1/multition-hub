"""What a payer can write into a payment is not believed, and refunds are added up."""

import json
from decimal import Decimal
from unittest import mock

from django.test import TestCase, override_settings

from payments import paystack
from payments.models import PaymentRefund
from payments.refunds import total_refunded, was_refunded

LIVE = {
    'PAYSTACK_SECRET_KEY': 'sk_test_live', 'PAYSTACK_CHARGE_CURRENCY': 'KES', 'PAYSTACK_FX_RATES': {'USD:KES': '129'},
}


def message(name, reference, minor, event_id='', **extra):
    return paystack.ChargeEvent(
        event=name, reference=reference, amount_minor=minor, currency='USD', event_id=event_id, **extra
    )


class MetadataTests(TestCase):
    """Anybody can start a payment with the public key and choose its metadata."""

    def sent_by_us(self, reference='PUB-PAY-1'):
        with override_settings(**LIVE), mock.patch.object(
            paystack, '_call', return_value={'status': True, 'data': {'reference': reference}}
        ) as call:
            paystack.initialize_checkout(
                kind='publishing', reference=reference, email='payer@example.org', amount=Decimal('10'), currency='USD',
                metadata={'invoice_number': 'INV-1'}, details={'Journal': 'Sample journal'},
            )
        return json.loads(json.dumps(call.call_args.args[2]['metadata']))

    def test_what_we_sent_with_a_checkout_is_believed(self):
        ours = paystack.trusted_metadata('PUB-PAY-1', self.sent_by_us())
        self.assertEqual((ours['kind'], ours['invoice_number'], ours['fx_rate']), ('publishing', 'INV-1', '129'))

    def test_anything_a_payer_changed_is_not(self):
        real = self.sent_by_us()
        for changed in (
            {'kind': 'publishing', 'invoice_number': 'INV-1', 'fx_rate': '117'},
            {**real, 'invoice_number': 'INV-2'},
            {**real, 'fx_rate': '117'},
            {**real, 'signature': ''},
            {**real, 'signed_names': 'kind'},
            {name: value for name, value in real.items() if name != 'signed_names'},
            '', None, [],
        ):
            with self.subTest(changed=changed):
                self.assertEqual(paystack.trusted_metadata('PUB-PAY-1', changed), {})
        self.assertEqual(paystack.trusted_metadata('PUB-PAY-OTHER', real), {})  # Copied to another payment.

    def test_entries_added_by_somebody_else_are_left_out(self):
        ours = paystack.trusted_metadata('PUB-PAY-1', {**self.sent_by_us(), 'application_number': 'APP-1'})
        self.assertNotIn('application_number', ours)

    def test_a_webhook_with_made_up_metadata_keeps_none_of_it(self):
        event = paystack.event_from_webhook({'event': 'charge.success', 'data': {
            'reference': 'X-1', 'amount': 117000, 'currency': 'KES', 'metadata': {
                'kind': 'publishing', 'invoice_number': 'INV-1', 'priced_currency': 'USD', 'charge_currency': 'KES',
                'fx_rate': '117',
            },
        }})
        self.assertEqual(event.metadata, {})
        self.assertEqual(paystack.resolve_kind(event.reference, event.metadata), '')
        with override_settings(**LIVE):
            self.assertFalse(paystack.amount_matches(event, Decimal('10'), 'USD')[0])


class RefundTotalTests(TestCase):
    def test_parts_add_up_and_a_repeated_message_counts_once(self):
        first = message('refund.processed', 'PUB-PAY-1', 4000, 'refund:1:processed')
        self.assertEqual([total_refunded(first), total_refunded(first)], [4000, 4000])
        charge = message('charge.success', 'PUB-PAY-1', 10000)
        self.assertFalse(was_refunded(charge))
        self.assertEqual(total_refunded(message('refund.processed', 'PUB-PAY-1', 6000, 'refund:2:processed')), 10000)
        self.assertTrue(was_refunded(charge))
        self.assertFalse(was_refunded(message('charge.success', 'PUB-PAY-2', 10000)))
        self.assertEqual(PaymentRefund.objects.count(), 2)

    def test_a_refund_without_an_amount_is_all_of_it(self):
        self.assertIsNone(total_refunded(message('refund.processed', 'PUB-PAY-1', None, 'refund:1:processed')))
        self.assertTrue(was_refunded(message('charge.success', 'PUB-PAY-1', 10000)))

    def test_no_flow_counts_a_payment_that_already_went_back(self):
        for reference in ('PUB-PAY-1', 'IMS-PAY-1', 'MLT-PAY-1', 'SRV-PAY-1'):
            with self.subTest(reference=reference), mock.patch.object(paystack, '_handler_for') as handler:
                handler.return_value.return_value = (True, '')
                paystack.dispatch(message('refund.processed', reference, 5000, f'refund:{reference}:processed'))
                handler.reset_mock()
                ok, text, _ = paystack.dispatch(message('charge.success', reference, 5000))
                self.assertTrue(ok)
                self.assertIn('already refunded', text)
                handler.assert_not_called()
