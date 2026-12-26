"""Money that arrived twice, too late or too much, refunds that did not finish, and codes on fees nobody owes any more."""

from datetime import timedelta
from decimal import Decimal
from unittest import mock

from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from deployments import billing
from deployments.models import DeploymentInvoice, InvoiceLineItem
from internships.models import InternshipApplication
from internships.services.fees import cancel_position
from internships.services.payments import apply_discount_code as apply_internship_code
from internships.services.workflows import withdraw_application
from multition.testing import make_application, make_internship_setup, make_journal, make_manuscript, make_user
from payments import paystack
from payments.models import DiscountCode, DiscountRedemption, PaymentCheckout, PaymentIssue
from payments.reconciliation import _pending_references, reconcile_pending_payments
from payments.tests_refund_order import make_partner_invoice, message
from publishing.models import PublishingFeeInvoice
from publishing.services import fees as journal_fees
from publishing.services import payments as journal_payments
from research import paystack as research_payments
from research.models import FeeRule, ManuscriptSubmission, PaymentTransaction

Kind = PaymentIssue.Kind
PUBLICATION = FeeRule.FeeType.PUBLICATION_FEE
LIVE = {'PAYSTACK_SECRET_KEY': 'sk_test_live', 'PAYSTACK_CHARGE_CURRENCY': ''}


def issues(**rule):
    """Every issue as kind, payment and whether it still waits for somebody."""
    return {
        (issue.kind, issue.reference, issue.resolved_at is None) for issue in PaymentIssue.objects.filter(**rule)
    }


class JournalInvoiceTests(TestCase):
    def setUp(self):
        self.invoice = PublishingFeeInvoice.objects.create(
            manuscript=make_manuscript(make_journal(), make_user('payer@example.org')), amount=Decimal('100'), currency='USD',
        )
        for reference in ('P-1', 'P-2'):
            PaymentCheckout.record_attempt(flow='publishing', record=self.invoice.invoice_number, reference=reference)

    def send(self, name, reference, minor, event_id='', currency='USD'):
        answer = journal_payments.handle_charge_event(message(name, reference, minor, event_id, currency))
        self.invoice.refresh_from_db()
        return answer

    def test_a_refund_that_fails_after_it_was_accepted_reaches_finance_again(self):
        self.send('charge.success', 'P-1', 10000)
        self.send('refund.failed', 'P-1', 10000, 'f1')
        boss = make_user(is_superuser=True, is_staff=True)
        accepted = mock.Mock(ok=True, refund_reference='RF-2', mode='paystack')
        with mock.patch('publishing.services.fees.refund_payment', return_value=accepted):
            journal_fees.refund(self.invoice, reason='The paper was withdrawn.', actor=boss)
        self.assertEqual(issues(), {(Kind.REFUND_DUE, 'P-1', False)})
        self.send('refund.failed', 'P-1', 10000, 'f2')
        issue = PaymentIssue.objects.get()
        self.assertEqual((issue.resolved_at, issue.resolved_by, issue.resolution), (None, None, ''))
        self.send('refund.processed', 'P-1', 10000, 'r1')
        self.assertEqual((self.invoice.status, issues()), ('refunded', {(Kind.REFUND_DUE, 'P-1', False)}))

    def test_the_extra_money_goes_back_and_the_invoice_stays_paid(self):
        self.send('charge.success', 'P-1', 15000)
        self.assertEqual(PaymentIssue.objects.get().amount, Decimal('50'))
        self.send('refund.processed', 'P-1', 2000, 'r1')
        self.assertEqual(issues(), {(Kind.OVERPAID, 'P-1', True)})
        for _ in range(2):  # Paystack repeats its messages.
            self.send('refund.processed', 'P-1', 3000, 'r2')
        self.assertEqual((self.invoice.status, issues()), ('paid', {(Kind.OVERPAID, 'P-1', False)}))
        self.send('refund.processed', 'P-1', 1000, 'r3')  # Now a part of the fee itself.
        self.assertEqual(
            (self.invoice.status, issues()),
            ('paid', {(Kind.OVERPAID, 'P-1', False), (Kind.PARTLY_REFUNDED, 'P-1', True)}),
        )
        self.send('refund.processed', 'P-1', 9000, 'r4')
        self.assertEqual(self.invoice.status, 'refunded')
        self.assertFalse(PaymentIssue.objects.filter(resolved_at__isnull=True).exists())

    def test_a_second_payment_whose_refund_fails_stays_with_finance(self):
        self.send('charge.success', 'P-1', 10000)
        self.send('charge.success', 'P-2', 10000)
        self.send('refund.failed', 'P-2', 10000)
        self.assertEqual(issues(), {(Kind.DUPLICATE, 'P-2', True), (Kind.REFUND_DUE, 'P-2', True)})
        # The first payment goes back. That says nothing about the second.
        self.send('refund.processed', 'P-1', 10000, 'r1')
        self.assertEqual(self.invoice.status, 'refunded')
        self.assertEqual(issues(), {(Kind.DUPLICATE, 'P-2', True), (Kind.REFUND_DUE, 'P-2', True)})
        self.send('refund.processed', 'P-2', 10000, 'r2')
        self.assertFalse(PaymentIssue.objects.filter(resolved_at__isnull=True).exists())

    def test_a_refund_in_another_currency_does_not_close_the_case(self):
        self.send('charge.success', 'P-1', 10000)
        self.send('charge.success', 'P-2', 10000)
        self.send('refund.processed', 'P-2', 10000, 'r1', 'KES')
        self.assertEqual(issues(), {(Kind.DUPLICATE, 'P-2', True)})


class ResearchFeeTests(TestCase):
    def setUp(self):
        cache.clear()
        FeeRule.objects.create(name='Publication', fee_type=PUBLICATION, amount_usd=Decimal('100'))
        self.paper = ManuscriptSubmission.objects.create(
            submission_code='MS-LOOSE-1', title='T', abstract='A', authors_text='B', corresponding_email='r@example.org'
        )
        self.first, self.second = (self.checkout(reference) for reference in ('MLT-PAY-1', 'MLT-PAY-2'))

    def checkout(self, reference, **values):
        return PaymentTransaction.objects.create(
            reference=reference, submission=self.paper, fee_type=PUBLICATION, payer_email='r@example.org',
            amount_usd=Decimal('100'), **values,
        )

    def send(self, name, reference, minor, event_id=''):
        return research_payments.handle_charge_event(message(name, reference, minor, event_id))

    def statuses(self):
        return [PaymentTransaction.objects.get(pk=payment.pk).status for payment in (self.first, self.second)]

    def test_a_second_payment_goes_to_finance_and_back(self):
        self.send('charge.success', 'MLT-PAY-1', 10000, 'c1')
        self.assertTrue(self.send('charge.success', 'MLT-PAY-2', 10000, 'c2')[0])
        self.assertEqual(self.statuses(), ['paid', 'pending'])
        self.assertEqual(issues(), {(Kind.DUPLICATE, 'MLT-PAY-2', True)})
        self.send('refund.processed', 'MLT-PAY-2', 10000, 'r2')
        self.assertEqual((self.statuses()[0], issues()), ('paid', {(Kind.DUPLICATE, 'MLT-PAY-2', False)}))

    def test_paid_after_a_code_made_it_free(self):
        DiscountCode.objects.create(code='ALLFREE')
        self.assertTrue(research_payments.apply_discount_code(self.paper, PUBLICATION, 'ALLFREE')[0])
        self.send('charge.success', 'MLT-PAY-1', 10000)
        self.assertEqual((self.statuses()[0], issues()), ('pending', {(Kind.LATE, 'MLT-PAY-1', True)}))

    def test_no_code_for_a_fee_that_was_paid_meanwhile(self):
        DiscountCode.objects.create(code='ALLFREE')
        self.send('charge.success', 'MLT-PAY-1', 10000)
        self.assertFalse(research_payments.apply_discount_code(self.paper, PUBLICATION, 'ALLFREE')[0])
        self.assertFalse(DiscountRedemption.objects.exists())

    def test_the_other_fee_of_the_paper_is_another_fee(self):
        PaymentTransaction.objects.filter(pk=self.second.pk).update(fee_type=FeeRule.FeeType.ABSTRACT_SUBMISSION)
        self.send('charge.success', 'MLT-PAY-1', 10000, 'c1')
        self.send('charge.success', 'MLT-PAY-2', 10000, 'c2')
        self.assertEqual((self.statuses(), issues()), (['paid', 'paid'], set()))

    def test_it_can_be_paid_again_after_a_refund(self):
        self.send('charge.success', 'MLT-PAY-1', 10000, 'c1')
        self.send('refund.processed', 'MLT-PAY-1', 10000, 'r1')
        self.send('charge.success', 'MLT-PAY-2', 10000, 'c2')
        self.assertEqual((self.statuses(), issues()), (['refunded', 'paid'], set()))

    def due(self):
        return issues(kind=Kind.REFUND_DUE)

    def test_a_refund_at_paystack_stays_with_finance_until_it_is_confirmed(self):
        self.send('charge.success', 'MLT-PAY-1', 10000, 'c1')
        self.send('refund.failed', 'MLT-PAY-1', 10000, 'f1')
        self.assertEqual(self.due(), {(Kind.REFUND_DUE, 'MLT-PAY-1', True)})
        self.first.refresh_from_db()
        with (
            mock.patch.object(paystack, 'live_enabled', return_value=True),
            mock.patch.object(paystack, 'refund_transaction', return_value={'ok': True, 'refund_reference': 'R1'}),
        ):
            self.assertTrue(research_payments.issue_paystack_refund(self.first, 'Withdrawn')[0])
        self.assertEqual((self.statuses()[0], self.due()), ('refunded', {(Kind.REFUND_DUE, 'MLT-PAY-1', True)}))
        self.send('refund.failed', 'MLT-PAY-1', 10000, 'f2')
        self.assertEqual(self.due(), {(Kind.REFUND_DUE, 'MLT-PAY-1', True)})
        self.send('refund.processed', 'MLT-PAY-1', 10000, 'r1')
        self.assertEqual((self.statuses()[0], self.due()), ('refunded', {(Kind.REFUND_DUE, 'MLT-PAY-1', False)}))

    def test_a_refund_by_hand_closes_only_its_own_line(self):
        person = make_user()
        self.send('charge.success', 'MLT-PAY-1', 10000, 'c1')
        self.send('charge.success', 'MLT-PAY-2', 10000, 'c2')
        for reference in ('MLT-PAY-1', 'MLT-PAY-2'):
            self.send('refund.failed', reference, 10000)
        self.first.refresh_from_db()
        with mock.patch.object(paystack, 'live_enabled', return_value=False):
            self.assertTrue(research_payments.issue_paystack_refund(self.first, 'Bank transfer', actor=person)[0])
        self.assertEqual(self.due(), {(Kind.REFUND_DUE, 'MLT-PAY-1', False), (Kind.REFUND_DUE, 'MLT-PAY-2', True)})
        self.assertEqual(PaymentIssue.objects.get(kind=Kind.REFUND_DUE, reference='MLT-PAY-1').resolved_by, person)

    def test_too_much_too_little_and_a_failed_refund_reach_finance(self):
        self.assertFalse(self.send('charge.success', 'MLT-PAY-1', 9000)[0])
        self.send('charge.success', 'MLT-PAY-2', 12000)
        self.send('refund.failed', 'MLT-PAY-2', 12000)
        self.assertEqual(issues(), {
            (Kind.MISMATCH, 'MLT-PAY-1', True), (Kind.OVERPAID, 'MLT-PAY-2', True), (Kind.REFUND_DUE, 'MLT-PAY-2', True),
        })


class AskPaystackAgainTests(TestCase):
    """The messages of Paystack got lost, so we ask."""

    def setUp(self):
        self.invoice = PublishingFeeInvoice.objects.create(
            manuscript=make_manuscript(make_journal(), make_user('payer@example.org')), amount=Decimal('100'), currency='USD',
        )
        PaymentCheckout.record_attempt(flow='publishing', record=self.invoice.invoice_number, reference='PUB-PAY-1')
        PaymentCheckout.objects.update(started_at=timezone.now() - timedelta(hours=1))

    def run_with(self, status):
        body = {'status': True, 'data': {'id': 7, 'status': status, 'amount': 10000, 'currency': 'USD', 'metadata': {}}}
        with override_settings(**LIVE), mock.patch.object(paystack, '_call', return_value=body):
            return reconcile_pending_payments()

    def test_a_payment_for_a_cancelled_invoice_is_found(self):
        PublishingFeeInvoice.objects.update(status='void')
        self.run_with('abandoned')
        self.assertEqual((issues(), _pending_references(timezone.now())), (set(), ['PUB-PAY-1']))
        self.run_with('success')
        self.assertEqual(issues(), {(Kind.LATE, 'PUB-PAY-1', True)})
        self.assertEqual(_pending_references(timezone.now()), [])

    @override_settings(PAYMENT_RECONCILE_BATCH_SIZE=1)
    def test_a_research_checkout_expires_only_after_we_asked(self):
        paper = ManuscriptSubmission.objects.create(
            submission_code='MS-ASK', title='T', abstract='A', authors_text='B', corresponding_email='r@example.org'
        )
        for number in (1, 2):
            PaymentTransaction.objects.create(
                reference=f'MLT-PAY-{number}', submission=paper, fee_type=PUBLICATION, payer_email='r@example.org',
                amount_usd=Decimal('100'),
            )
            PaymentTransaction.objects.filter(reference=f'MLT-PAY-{number}').update(
                created_at=timezone.now() - timedelta(days=3, hours=-number)
            )

        def statuses():
            return list(PaymentTransaction.objects.order_by('reference').values_list('status', flat=True))

        self.run_with('abandoned')
        self.assertEqual(statuses(), ['expired', 'pending'])
        self.run_with('abandoned')
        self.assertEqual(statuses(), ['expired', 'expired'])


class PartnerInvoiceTests(TestCase):
    def setUp(self):
        cache.clear()
        self.invoice = make_partner_invoice()
        InvoiceLineItem.objects.create(
            invoice=self.invoice, category='subscription', description='Rent', amount_usd=Decimal('100')
        )
        self.finance = make_user('finance@example.org', is_superuser=True, is_staff=True)

    def test_a_code_does_not_change_an_invoice_that_was_paid_meanwhile(self):
        DiscountCode.objects.create(code='HALF', percent_off=50)
        old_copy = DeploymentInvoice.objects.get(pk=self.invoice.pk)
        billing.mark_invoice_paid(self.invoice, payment_reference='BANK-1')
        self.assertFalse(billing.apply_discount_code(old_copy, 'HALF', payer_user=self.finance)[0])
        self.assertEqual((old_copy.status, old_copy.total_usd), ('paid', Decimal('100')))
        self.assertFalse(DiscountRedemption.objects.exists())

    def test_a_cancelled_invoice_gives_its_code_back(self):
        code = DiscountCode.objects.create(code='HALF', percent_off=50, max_uses=1)
        self.assertTrue(billing.apply_discount_code(self.invoice, 'HALF', payer_user=self.finance)[0])
        self.client.force_login(self.finance)
        url = reverse('deployments:invoice_detail', args=[self.invoice.pk])
        self.client.post(url, {'action': 'void_invoice'})
        self.client.post(url, {'action': 'mark_paid', 'payment_reference': 'BANK-1'})
        self.invoice.refresh_from_db()
        code.refresh_from_db()
        self.assertEqual((self.invoice.status, code.times_used), ('void', 0))

    def test_opening_the_payment_page_does_not_change_a_paid_invoice(self):
        old_copy = DeploymentInvoice.objects.get(pk=self.invoice.pk)

        def paid_meanwhile(**sent):
            billing.mark_invoice_paid(self.invoice, payment_reference='BANK-1', payment_method='wire_eft')
            return {'mode': 'live', 'reference': sent['reference']}

        with mock.patch.object(paystack, 'initialize_checkout', side_effect=paid_meanwhile):
            started = billing.initialize_invoice_paystack_checkout(old_copy)
        self.invoice.refresh_from_db()
        self.assertEqual((self.invoice.payment_reference, self.invoice.payment_method), ('BANK-1', 'wire_eft'))
        # When that page is paid all the same, finance hears about it.
        self.assertTrue(PaymentCheckout.objects.filter(reference=started['reference']).exists())


class InternshipCodeTests(TestCase):
    def setUp(self):
        cache.clear()
        _, _, self.position = make_internship_setup()
        self.applicant = make_user(email_verified_at=timezone.now())
        self.code = DiscountCode.objects.create(code='HALF', percent_off=50, max_uses=1)
        self.app = make_application(self.position, self.applicant)
        InternshipApplication.objects.update(
            status=InternshipApplication.Status.AWAITING_PAYMENT, fee_status=InternshipApplication.FeeStatus.UNPAID,
            fee_amount=Decimal('10'), fee_currency='USD',
        )
        self.app.refresh_from_db()
        self.assertTrue(apply_internship_code(self.app, 'HALF')[0])

    def used(self):
        self.code.refresh_from_db()
        return self.code.times_used

    def test_withdrawing_gives_the_code_back(self):
        self.assertEqual(self.used(), 1)
        self.assertTrue(withdraw_application(self.app, actor=self.applicant))
        self.assertEqual(self.used(), 0)

    def test_a_cancelled_position_gives_the_code_back(self):
        with mock.patch('internships.tasks.tell_applicants_position_cancelled.delay'):
            cancel_position(self.position, make_user(), reason='The project lost its funding')
        self.assertEqual(self.used(), 0)

    def test_a_paid_fee_keeps_its_code(self):
        InternshipApplication.objects.update(
            fee_status=InternshipApplication.FeeStatus.PAID, status=InternshipApplication.Status.SUBMITTED
        )
        self.assertTrue(withdraw_application(self.app, actor=self.applicant))
        self.assertEqual(self.used(), 1)
