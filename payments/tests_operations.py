"""Receipts, refunds, reconciliation and the finance overview across all payment flows."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from unittest import mock

from django.core import mail
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import Role, UserRoleAssignment
from internships.models import InternshipApplication
from multition.testing import make_application, make_internship_setup, make_journal, make_manuscript, make_user
from payments import paystack as paystack_core
from payments.ledger import LedgerFilters, build_ledger
from payments.reconciliation import reconcile_pending_payments
from payments.refunds import refund_payment
from publishing.models import AuthorProfile, PublishingFeeInvoice
from research.models import FeeRule, ManuscriptSubmission, PaymentTransaction

LOCMEM = {'EMAIL_BACKEND': 'django.core.mail.backends.locmem.EmailBackend'}
LIVE = {**LOCMEM, 'PAYSTACK_SECRET_KEY': 'sk_test_live', 'PAYSTACK_WEBHOOK_SECRET': 'whsec'}
NO_KEYS = {**LOCMEM, 'PAYSTACK_SECRET_KEY': '', 'DEBUG': False, 'PAYSTACK_SANDBOX_ENABLED': False}


def charge(reference, amount_minor, currency='USD'):
    return paystack_core.ChargeEvent(
        event='charge.success', reference=reference, amount_minor=amount_minor, currency=currency, event_id=f'evt-{reference}'
    )


@override_settings(**NO_KEYS)
class ReceiptTests(TestCase):
    def test_publishing_invoice_payment_emails_receipt(self):
        author = make_user('author@uni.ac.ke')
        inv = PublishingFeeInvoice.objects.create(
            manuscript=make_manuscript(make_journal(), author), amount=Decimal('250.00'), paystack_reference='PUB-PAY-R1'
        )
        from publishing.services.payments import handle_charge_event

        with self.captureOnCommitCallbacks(execute=True):
            ok, _ = handle_charge_event(charge('PUB-PAY-R1', 25000))
        self.assertTrue(ok)
        receipt = [m for m in mail.outbox if 'Payment receipt' in m.subject]
        self.assertEqual(len(receipt), 1)
        self.assertIn('USD 250.00', receipt[0].body)
        self.assertIn(inv.invoice_number, receipt[0].body)
        self.assertIn(inv.manuscript.journal.title, receipt[0].body)

    def test_internship_fee_payment_emails_receipt(self):
        _, _, opp = make_internship_setup()
        app = make_application(opp, make_user('intern@uni.ac.ke'), paystack_reference='IMS-PAY-R1')
        from internships.services.payments import handle_charge_event

        with self.captureOnCommitCallbacks(execute=True):
            ok, _ = handle_charge_event(charge('IMS-PAY-R1', 1000))
        self.assertTrue(ok)
        self.assertTrue(any('Payment receipt' in m.subject and app.application_number in m.subject for m in mail.outbox))


class JournalOnPaymentsTests(TestCase):
    """Whoever pays, or looks up a payment, can see which journal it was for."""

    @classmethod
    def setUpTestData(cls):
        cls.author = make_user('author@uni.ac.ke')
        cls.journal = make_journal()
        cls.invoice = PublishingFeeInvoice.objects.create(
            manuscript=make_manuscript(cls.journal, cls.author), amount=Decimal('250.00')
        )

    @override_settings(PAYSTACK_SECRET_KEY='sk_test_only', PAYSTACK_CHARGE_CURRENCY='')
    def test_paystack_is_told_the_journal_but_never_the_title_of_the_paper(self):
        from publishing.services.payments import start_invoice_checkout

        with mock.patch.object(paystack_core, '_call', return_value={'status': True, 'data': {}}) as call:
            start_invoice_checkout(self.invoice, payer_email=self.author.email, callback_url='https://example.org/')
        sent = call.call_args.args[2]
        shown = {field['display_name']: field['value'] for field in sent['metadata']['custom_fields']}
        self.assertEqual(shown, {
            'Journal': self.journal.title,
            'Fee': self.invoice.get_fee_type_display(),
            'Paper number': self.invoice.manuscript.manuscript_number,
            'Invoice': self.invoice.invoice_number,
        })
        self.assertNotIn(self.invoice.manuscript.title, str(sent))
        self.assertEqual(paystack_core.resolve_kind(sent['reference']), 'publishing')

    def test_the_reference_carries_only_letters_and_digits_of_the_code(self):
        self.assertRegex(paystack_core.new_reference('publishing', 'mj/ai 1'), r'^PUB-PAY-MJAI1-\d{8}-[0-9A-F]{10}$')
        self.assertRegex(paystack_core.new_reference('publishing'), r'^PUB-PAY-\d{8}-[0-9A-F]{10}$')

    def test_the_ledger_can_be_searched_by_journal(self):
        reader = make_user('finance@uni.ac.ke')
        found = build_ledger(LedgerFilters(q=self.journal.title), reader)
        self.assertEqual([entry.reference for entry in found], [self.invoice.invoice_number])


class RefundPolicyTests(TestCase):
    def test_reason_required(self):
        self.assertFalse(refund_payment(reference='X', paid_via_paystack=False, reason='').ok)

    def test_offline_payment_records_manual_refund(self):
        out = refund_payment(reference='BANK-1', paid_via_paystack=False, reason='Duplicate')
        self.assertTrue(out.ok)
        self.assertEqual(out.mode, 'manual')
        self.assertTrue(out.refund_reference.startswith('MANUAL-RFD-'))

    @override_settings(**NO_KEYS)
    def test_paystack_payment_never_marked_refunded_without_paystack(self):
        out = refund_payment(reference='PUB-PAY-1', paid_via_paystack=True, reason='Withdrawn')
        self.assertFalse(out.ok)

    @override_settings(**LIVE)
    def test_paystack_payment_refunded_through_paystack(self):
        with mock.patch.object(paystack_core, '_call', return_value={'status': True, 'data': {'id': 987}}) as call:
            out = refund_payment(reference='PUB-PAY-1', paid_via_paystack=True, reason='Withdrawn')
        self.assertTrue(out.ok)
        self.assertEqual(out.refund_reference, '987')
        self.assertEqual(call.call_args.args[:2], ('POST', '/refund'))


@override_settings(**LIVE)
class AdminRefundFlowTests(TestCase):
    def setUp(self):
        self.admin = make_user('padmin@multitionhealth.com', is_superuser=True, is_staff=True)
        self.author = make_user('refundee@uni.ac.ke')
        ms = make_manuscript(make_journal('RFJ'), self.author)
        self.inv = PublishingFeeInvoice.objects.create(
            manuscript=ms,
            amount=Decimal('250.00'),
            status=PublishingFeeInvoice.Status.PAID,
            paystack_reference='PUB-PAY-PAID1',
            external_reference='PUB-PAY-PAID1',
            paid_at=timezone.now(),
        )
        AuthorProfile.objects.create(user=self.admin)
        self.client.force_login(self.admin)

    def test_refund_goes_to_paystack_and_notifies_author(self):
        with mock.patch.object(paystack_core, '_call', return_value={'status': True, 'data': {'id': 55}}):
            self.client.post(
                reverse('publishing:admin_dashboard'),
                {'action': 'refund_fee_invoice', 'invoice_id': self.inv.pk, 'refund_reason': 'Article withdrawn'},
            )
        self.inv.refresh_from_db()
        self.assertEqual(self.inv.status, PublishingFeeInvoice.Status.REFUNDED)
        self.assertIn('55', self.inv.refund_reason)
        self.assertTrue(any('Refund issued' in m.subject for m in mail.outbox))

    def test_failed_paystack_refund_leaves_invoice_paid(self):
        with mock.patch.object(paystack_core, '_call', return_value={'status': False, 'message': 'Insufficient balance'}):
            self.client.post(
                reverse('publishing:admin_dashboard'),
                {'action': 'refund_fee_invoice', 'invoice_id': self.inv.pk, 'refund_reason': 'Article withdrawn'},
            )
        self.inv.refresh_from_db()
        self.assertEqual(self.inv.status, PublishingFeeInvoice.Status.PAID)


@override_settings(**LIVE)
class ReconciliationTests(TestCase):
    def setUp(self):
        self.sub = ManuscriptSubmission.objects.create(
            submission_code='MS-REC-1', title='T', abstract='A', authors_text='B', corresponding_email='r@x.org'
        )

    def _tx(self, ref, minutes_old):
        tx = PaymentTransaction.objects.create(
            reference=ref,
            submission=self.sub,
            fee_type=FeeRule.FeeType.PUBLICATION_FEE,
            payer_email='r@x.org',
            amount_usd=Decimal('150.00'),
        )
        PaymentTransaction.objects.filter(pk=tx.pk).update(created_at=timezone.now() - timedelta(minutes=minutes_old))
        return tx

    def test_missed_webhook_is_settled_and_abandoned_checkout_expires(self):
        paid = self._tx('MLT-PAY-PAID', 30)
        abandoned = self._tx('MLT-PAY-GONE', 60 * 30)
        fresh = self._tx('MLT-PAY-FRESH', 2)

        def fake_call(method, path, payload=None):
            ref = path.rsplit('/', 1)[-1]
            status = 'success' if ref == 'MLT-PAY-PAID' else 'abandoned'
            return {'status': True, 'data': {'id': 1, 'status': status, 'amount': 15000, 'currency': 'USD', 'metadata': {}}}

        with mock.patch.object(paystack_core, '_call', side_effect=fake_call):
            summary = reconcile_pending_payments()
        for tx in (paid, abandoned, fresh):
            tx.refresh_from_db()
        self.assertEqual(paid.status, PaymentTransaction.Status.PAID)
        self.assertEqual(abandoned.status, PaymentTransaction.Status.EXPIRED)
        self.assertEqual(fresh.status, PaymentTransaction.Status.PENDING)
        self.assertEqual(summary.settled, 1)
        self.assertEqual(summary.expired, 1)

    @override_settings(**NO_KEYS)
    def test_without_live_key_only_expires(self):
        tx = self._tx('MLT-PAY-OLD', 60 * 30)
        with mock.patch.object(paystack_core, '_call') as call:
            summary = reconcile_pending_payments()
        call.assert_not_called()
        tx.refresh_from_db()
        self.assertEqual(tx.status, PaymentTransaction.Status.EXPIRED)
        self.assertEqual(summary.checked, 0)


class FinanceOverviewTests(TestCase):
    def setUp(self):
        self.finance = make_user('finance@multitionhealth.com')
        role, _ = Role.objects.get_or_create(slug='finance-test', defaults={'name': 'Finance Test', 'can_access_finance': True})
        UserRoleAssignment.objects.create(user=self.finance, role=role)
        self.author = make_user('=cmd@evil.org', full_name='Formula Author')
        ms = make_manuscript(make_journal('FIN'), self.author)
        PublishingFeeInvoice.objects.create(
            manuscript=ms, amount=Decimal('250.00'), status=PublishingFeeInvoice.Status.PAID, paid_at=timezone.now()
        )
        PublishingFeeInvoice.objects.create(manuscript=ms, amount=Decimal('100.00'))
        _, _, opp = make_internship_setup()
        make_application(
            opp, make_user('manual@uni.ac.ke'), fee_status=InternshipApplication.FeeStatus.PENDING_VERIFICATION, payment_reference='MPESA-QX1'
        )

    def test_requires_finance_permission(self):
        self.client.force_login(make_user('nobody@example.org'))
        self.assertIn(self.client.get(reverse('payments:finance_overview')).status_code, {302, 403})

    def test_totals_per_currency_and_action_queue(self):
        self.client.force_login(self.finance)
        resp = self.client.get(reverse('payments:finance_overview'))
        self.assertEqual(resp.status_code, 200)
        currency, amounts = resp.context['totals_rows'][0]
        self.assertEqual(currency, 'USD')
        self.assertEqual(amounts[0], Decimal('250.00'))  # paid
        self.assertEqual(amounts[1], Decimal('100.00'))  # outstanding
        self.assertEqual(len(resp.context['action_queue']), 1)
        self.assertContains(resp, 'MPESA-QX1')

    def test_csv_export_neutralizes_formulas(self):
        self.client.force_login(self.finance)
        resp = self.client.get(reverse('payments:finance_ledger_csv') + '?flow=publishing')
        body = resp.content.decode('utf-8-sig')
        self.assertIn("'=cmd@evil.org", body)
        self.assertNotIn(',=cmd@evil.org', body)
