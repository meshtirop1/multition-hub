"""Refunds that arrive before the payment, second checkouts, and partner invoices that are paid back."""

from datetime import timedelta
from decimal import Decimal
from unittest import mock

from django.test import TestCase, override_settings
from django.utils import timezone

from deployments import billing
from deployments.models import ClientDeployment, DeploymentInvoice
from multition.testing import make_journal, make_manuscript, make_user
from payments import paystack
from payments.issues import issues_for, record_issue
from payments.models import PaymentCheckout, PaymentIssue, PaymentRefund
from payments.reconciliation import _pending_references
from payments.refunds import total_refunded, was_refunded
from publishing.models import PublishingFeeInvoice
from publishing.services.payments import start_invoice_checkout
from research.models import FeeRule, ManuscriptSubmission, PaymentTransaction, PeerReviewAssignment

Status = DeploymentInvoice.Status
Kind = PaymentIssue.Kind


def message(name, reference, minor, event_id='', currency='USD', **extra):
    return paystack.ChargeEvent(
        event=name, reference=reference, amount_minor=minor, currency=currency, event_id=event_id, **extra
    )


def make_partner_invoice(**values):
    deployment = ClientDeployment.objects.create(
        client_code='CLI-ORDER', organization_name='Sample Hospital', client_type=ClientDeployment.ClientType.HOSPITAL,
        delivery_mode=ClientDeployment.DeliveryMode.HOSTED_CLOUD,
        commercial_model=ClientDeployment.CommercialModel.RENT_SUBSCRIPTION,
    )
    today = timezone.localdate()
    return DeploymentInvoice.objects.create(**{
        'deployment': deployment, 'billing_period_start': today, 'billing_period_end': today, 'currency': 'USD',
        'subtotal_usd': Decimal('100'), 'total_usd': Decimal('100'), 'total_currency_amount': Decimal('100'),
        'status': Status.ISSUED, 'payment_reference': 'DEP-PAY-1', **values,
    })


class PartnerInvoiceTests(TestCase):
    def setUp(self):
        self.invoice = make_partner_invoice()

    def send(self, name, minor, event_id='', reference='DEP-PAY-1', **extra):
        ok, text = billing.handle_charge_event(message(name, reference, minor, event_id, **extra))
        self.invoice.refresh_from_db()
        return ok, text

    def issues(self):
        return list(PaymentIssue.objects.filter(flow='deployments').values_list('kind', flat=True))

    def test_a_full_refund_after_the_payment_closes_the_invoice(self):
        self.send('charge.success', 10000)
        self.assertEqual((self.invoice.status, self.invoice.paid_amount), (Status.PAID, Decimal('100')))
        self.assertTrue(self.send('refund.processed', 10000, 'r1')[0])
        self.assertEqual(self.invoice.status, Status.REFUNDED)
        self.assertEqual(self.invoice.receipt_sha256, self.invoice.compute_receipt_hash())
        self.assertTrue(self.send('charge.success', 10000)[0])  # Sent again.
        billing.mark_invoice_paid(self.invoice)
        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.status, Status.REFUNDED)

    def test_a_partial_refund_goes_to_finance(self):
        self.send('charge.success', 10000)
        self.send('refund.processed', 4000, 'r1')
        self.assertEqual((self.invoice.status, self.issues()), (Status.PAID, [Kind.PARTLY_REFUNDED]))
        self.send('refund.processed', 6000, 'r2')
        self.assertEqual(self.invoice.status, Status.REFUNDED)
        self.assertFalse(PaymentIssue.objects.filter(resolved_at__isnull=True).exists())

    def test_a_partial_refund_before_the_payment_keeps_the_invoice_open(self):
        self.send('refund.processed', 4000, 'r1')
        for _ in range(2):
            self.assertTrue(self.send('charge.success', 10000)[0])
        self.assertEqual((self.invoice.status, self.issues()), (Status.ISSUED, [Kind.REFUND_FIRST]))
        detail = PaymentIssue.objects.get().detail
        self.assertIn('USD 100.00', detail)
        self.assertIn('USD 40.00', detail)

    def test_a_second_payment_and_a_late_one_go_to_finance(self):
        self.send('charge.success', 10000)
        self.send('charge.success', 10000, reference='DEP-PAY-2', metadata={'invoice_number': self.invoice.invoice_number})
        self.assertEqual((self.invoice.payment_reference, self.issues()), ('DEP-PAY-1', [Kind.DUPLICATE]))
        DeploymentInvoice.objects.update(status=Status.VOID)
        self.send('charge.success', 10000, reference='DEP-PAY-3', metadata={'invoice_number': self.invoice.invoice_number})
        self.assertEqual(self.invoice.status, Status.VOID)
        self.assertIn(Kind.LATE, self.issues())


class ResearchPaymentTests(TestCase):
    def setUp(self):
        paper = ManuscriptSubmission.objects.create(
            submission_code='MS-ORDER-1', title='T', abstract='A', authors_text='B', corresponding_email='r@example.org'
        )
        self.payment = PaymentTransaction.objects.create(
            reference='MLT-PAY-1', submission=paper, fee_type=FeeRule.FeeType.PUBLICATION_FEE,
            payer_email='r@example.org', amount_usd=Decimal('100'),
        )

    def send(self, name, minor, event_id='', currency='KES', **extra):
        from research.paystack import handle_charge_event

        answer = handle_charge_event(message(name, 'MLT-PAY-1', minor, event_id, currency, **extra))
        self.payment.refresh_from_db()
        return answer

    @override_settings(PAYSTACK_SECRET_KEY='sk_test_x', PAYSTACK_CHARGE_CURRENCY='KES', PAYSTACK_FX_RATES={'USD:KES': '129'})
    def test_a_small_refund_in_the_paid_currency_is_not_a_full_one(self):
        self.send('charge.success', 1290000)
        self.assertEqual((self.payment.status, self.payment.paid_amount, self.payment.paid_currency), ('paid', Decimal('12900'), 'KES'))
        self.send('refund.processed', 10000, 'r1')
        self.assertEqual(self.payment.status, 'paid')
        self.assertEqual(PaymentIssue.objects.get().kind, Kind.PARTLY_REFUNDED)
        self.send('refund.processed', 1280000, 'r2')
        self.assertEqual(self.payment.status, 'refunded')

    def test_a_partial_refund_before_the_payment_settles_nothing(self):
        self.send('refund.processed', 4000, 'r1', 'USD')
        self.send('charge.success', 10000, '', 'USD')
        self.assertEqual(self.payment.status, 'pending')
        self.assertEqual(PaymentIssue.objects.get().kind, Kind.REFUND_FIRST)


    def test_a_reviewer_does_not_see_the_money_of_an_undecided_paper(self):
        reviewer, other = make_user('reviewer@example.org'), make_user('finance@example.org')
        paper = self.payment.submission
        PeerReviewAssignment.objects.create(submission=paper, reviewer=reviewer)
        record_issue(flow='research', kind=Kind.LATE, record=paper.submission_code, reference='MLT-PAY-1')
        self.assertEqual((issues_for(reviewer).count(), issues_for(other).count()), (0, 1))


class RefundCurrencyTests(TestCase):
    def test_amounts_of_two_currencies_are_never_added(self):
        self.assertEqual(total_refunded(message('refund.processed', 'P-1', 9000, 'r1', 'KES')), 9000)
        self.assertEqual(total_refunded(message('refund.processed', 'P-1', 1000, 'r2')), 1000)
        self.assertFalse(was_refunded(message('charge.success', 'P-1', 10000)))

    def test_an_old_refund_without_a_currency_is_not_guessed(self):
        PaymentRefund.objects.create(event_id='old', reference='P-1', amount_minor=10000)
        self.assertFalse(was_refunded(message('charge.success', 'P-1', 10000)))
        PaymentRefund.objects.create(event_id='all', reference='P-1', amount_minor=None)
        self.assertTrue(was_refunded(message('charge.success', 'P-1', 10000)))


class SecondCheckoutTests(TestCase):
    """Somebody opens the payment page twice and pays on the first one."""

    def setUp(self):
        self.invoice = PublishingFeeInvoice.objects.create(
            manuscript=make_manuscript(make_journal(), make_user('payer@example.org')), amount=Decimal('50'), currency='USD',
        )

    def start(self):
        with mock.patch.object(paystack, 'initialize_checkout', side_effect=lambda **sent: {
            'mode': 'live', 'reference': sent['reference'],
        }):
            return start_invoice_checkout(self.invoice, payer_email='a@example.org', callback_url='https://x.example/')['reference']

    def test_the_first_checkout_is_found_without_its_message(self):
        first, second = self.start(), self.start()
        self.assertNotEqual(first, second)
        PaymentCheckout.objects.update(started_at=timezone.now() - timedelta(minutes=30))
        self.assertIn(first, _pending_references(timezone.now()))
        from publishing.services.payments import handle_charge_event

        self.assertTrue(handle_charge_event(message('charge.success', first, 5000))[0])
        self.invoice.refresh_from_db()
        self.assertEqual((self.invoice.status, self.invoice.external_reference), ('paid', first))
        # The second page can still be paid, and that message can get lost as well.
        self.assertIn(second, _pending_references(timezone.now()))
        self.assertTrue(paystack.dispatch(message('charge.success', second, 5000))[0])
        self.assertEqual(
            list(PaymentIssue.objects.values_list('kind', 'reference', 'amount')), [('duplicate', second, Decimal('50'))],
        )
        self.assertNotIn(second, _pending_references(timezone.now()))

    def test_a_checkout_belongs_to_one_record_of_one_kind(self):
        first = self.start()
        number = self.invoice.invoice_number
        self.assertTrue(PaymentCheckout.matches(flow='publishing', records=[number], reference=first))
        for wrong in ({'flow': 'internships'}, {'records': ['INV-OTHER']}, {'records': []}, {'reference': ''}):
            with self.subTest(wrong):
                self.assertFalse(PaymentCheckout.matches(**{'flow': 'publishing', 'records': [number], 'reference': first, **wrong}))

    def test_an_old_partner_invoice_with_a_new_checkout_is_looked_at(self):
        invoice = make_partner_invoice(payment_reference='')
        DeploymentInvoice.objects.update(updated_at=timezone.now() - timedelta(days=3))
        with mock.patch.object(paystack, 'initialize_checkout', side_effect=lambda **sent: {
            'mode': 'live', 'reference': sent['reference'], 'access_code': 'a', 'authorization_url': 'https://x.example/',
        }):
            invoice.refresh_from_db()
            reference = billing.initialize_invoice_paystack_checkout(invoice)['reference']
        self.assertIn(reference, _pending_references(timezone.now() + timedelta(minutes=30)))
