"""Invoices line by line, and every way a payment can arrive."""

from datetime import timedelta
from decimal import Decimal
from unittest import mock

from django.core import mail
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import AuditEvent, Role, UserRoleAssignment
from multition.testing import make_user
from payments import paystack
from payments.discounts import DiscountError
from payments.issues import issues_for, record_issue
from payments.ledger import LedgerFilters, build_ledger
from payments.models import DiscountCode, PaymentIssue
from payments.reconciliation import _pending_references
from services import invoicing, projects
from services.models import Milestone, ServiceCheckout, ServiceInvoice, ServiceRequest
from services.states import StepRefused
from services.testing import ServicesTestCase, milestone

LIVE = {'PAYSTACK_SECRET_KEY': 'sk_test_for_tests_only', 'PAYSTACK_CHARGE_CURRENCY': 'KES', 'PAYSTACK_FX_RATES': {'USD:KES': '129'}}


class InvoiceTestCase(ServicesTestCase):
    def invoice(self, amount: str = '100.00') -> ServiceInvoice:
        engagement = self.project(milestones=[milestone(amount=amount), milestone('Rest', '1.00')])
        return projects.accept_delivery(self.delivered(engagement), by=self.owner)

    def code(self, percent: int, **extra) -> DiscountCode:
        return DiscountCode.objects.create(code=f'SAVE{percent}', percent_off=percent, **extra)

    def checkout(self, invoice, reference='SRV-PAY-1'):
        return ServiceCheckout.objects.create(invoice=invoice, reference=reference, amount=invoice.total)

    def pay(self, reference='SRV-PAY-1', amount=10000, currency='USD', event='charge.success', **extra):
        return paystack.dispatch(paystack.ChargeEvent(
            event=event, reference=reference, amount_minor=amount, currency=currency, **extra
        ))

    def assertAddsUp(self, invoice):
        invoice.refresh_from_db()
        self.assertEqual(sum((line.amount for line in invoice.lines.all()), Decimal('0.00')), invoice.total)


class LinesTests(InvoiceTestCase):
    def test_the_invoice_repeats_the_agreed_milestone(self):
        invoice = self.invoice('1234.56')
        line = invoice.lines.get()
        self.assertEqual((line.kind, line.description, line.amount), (
            'milestone', 'Milestone 1: First part', Decimal('1234.56'),
        ))
        self.assertEqual((invoice.billed_to, invoice.currency), ('Client One', 'USD'))
        self.assertEqual((invoice.due_on - timezone.localdate()).days, 14)
        self.assertAddsUp(invoice)

    def test_all_invoices_of_a_project_add_up_to_the_agreed_price(self):
        engagement = self.project(milestones=[milestone(amount=a) for a in ('33.33', '33.33', '33.34')])
        for position in (1, 2, 3):
            projects.accept_delivery(self.delivered(engagement, position), by=self.owner)
        total = sum(invoice.total for invoice in engagement.invoices.all())
        self.assertEqual(total, Decimal('100.00'))
        self.assertEqual(total, engagement.total)

    def test_nothing_else_is_billed(self):
        engagement = self.project(milestones=[milestone(amount='0.00'), milestone(amount='5.00')])
        self.assertIsNone(projects.accept_delivery(self.delivered(engagement), by=self.owner))
        delivery = self.delivered(engagement, 2)
        self.assertFalse(ServiceInvoice.objects.exists())
        with self.assertRaises(StepRefused):
            invoicing.raise_invoice(delivery.milestone, by=self.manager)
        projects.accept_delivery(delivery, by=self.owner)
        with self.assertRaises(StepRefused):
            invoicing.raise_invoice(Milestone.objects.get(pk=delivery.milestone_id), by=self.manager)

    def test_a_discount_is_a_line_and_rounds_like_every_other_fee(self):
        self.code(15)
        invoice = self.invoice('33.33')
        invoicing.apply_discount(invoice, 'save15', by=self.owner)
        self.assertEqual([line.amount for line in invoice.lines.all()], [Decimal('33.33'), Decimal('-5.00')])
        invoice.refresh_from_db()
        # 28.3305 is rounded half up to the cent, by the shared rule.
        self.assertEqual(invoice.total, Decimal('28.33'))
        self.assertAddsUp(invoice)
        with self.assertRaises(DiscountError):
            invoicing.apply_discount(invoice, 'save15', by=self.owner)
        self.assertEqual(invoice.lines.count(), 2)

    def test_a_full_discount_leaves_nothing_to_pay(self):
        self.code(100, applies_to=DiscountCode.AppliesTo.SERVICE_INVOICE)
        invoice = self.invoice()
        invoicing.apply_discount(invoice, 'SAVE100', by=self.owner)
        self.assertAddsUp(invoice)
        self.assertEqual((invoice.status, invoice.total), ('waived', Decimal('0.00')))
        with self.assertRaises(StepRefused):
            invoicing.start_checkout(invoice, by=self.owner, callback_url='')

    def test_a_code_for_another_kind_of_fee_is_refused(self):
        self.code(10, applies_to=DiscountCode.AppliesTo.PUBLISHING_INVOICE)
        invoice = self.invoice()
        with self.assertRaises(DiscountError):
            invoicing.apply_discount(invoice, 'SAVE10', by=self.owner)
        self.assertEqual(invoice.lines.count(), 1)


class PaymentTests(InvoiceTestCase):
    def test_a_payment_settles_the_invoice_once(self):
        invoice = self.invoice()
        self.checkout(invoice)
        with self.captureOnCommitCallbacks(execute=True):
            self.assertTrue(self.pay()[0])
        sent = len(mail.outbox)
        self.assertTrue(self.pay()[0])
        invoice.refresh_from_db()
        self.assertEqual((invoice.status, invoice.payment_reference), ('paid', 'SRV-PAY-1'))
        self.assertEqual((invoice.paid_amount, invoice.paid_currency), (Decimal('100.00'), 'USD'))
        self.assertEqual(AuditEvent.objects.filter(action='services.invoice_paid').count(), 1)
        self.assertEqual(len(mail.outbox), sent)
        self.assertFalse(any('100.00' in message.body or 'USD' in message.body for message in mail.outbox))

    def test_too_little_or_the_wrong_currency_settles_nothing(self):
        invoice = self.invoice()
        self.checkout(invoice)
        self.assertFalse(self.pay(amount=9999)[0])
        self.assertFalse(self.pay(currency='EUR')[0])
        invoice.refresh_from_db()
        self.assertEqual(invoice.status, 'issued')
        event = AuditEvent.objects.get(action='services.payment_mismatch')
        self.assertIn('Amount mismatch', event.metadata['why'])

    def test_the_client_is_told_not_to_pay_a_payment_that_does_not_match_again(self):
        self.code(10)
        invoice = self.invoice()
        self.checkout(invoice)
        self.client.force_login(self.owner)
        address = reverse('partner_portal:service_invoice', kwargs={'pk': invoice.pk})
        back = reverse('partner_portal:service_invoice_verify', kwargs={'pk': invoice.pk})
        paid = {'verified': True, 'amount_minor': 9999, 'currency': 'USD', 'id': 1}
        with mock.patch('payments.paystack.verify_transaction', return_value=paid), \
                self.captureOnCommitCallbacks(execute=True):
            page = self.client.get(back, {'reference': 'SRV-PAY-1'}, follow=True)
        self.assertContains(page, invoicing.UNMATCHED, count=1)
        self.assertNotContains(page, 'minor units')
        told = [message for message in mail.outbox if message.to == [self.owner.email]][-1]
        self.assertIn('Please do not pay again', told.body)
        self.assertNotIn('99.99', told.body)
        # It stays on the page, there is no way to pay, and a form from an older tab is refused.
        page = self.client.get(address)
        self.assertContains(page, invoicing.UNMATCHED, count=1)
        self.assertNotContains(page, 'value="pay"')
        self.assertNotContains(page, 'discount_code')
        for data in ({'step': 'pay'}, {'step': 'discount', 'discount_code': 'SAVE10'}):
            self.assertContains(self.client.post(address, data, follow=True), 'Please do not pay again')
        self.assertEqual((invoice.lines.count(), invoice.checkouts.count()), (1, 1))
        self.client.force_login(self.finance)
        self.assertContains(
            self.client.get(reverse('services:invoice', kwargs={'pk': invoice.pk})), 'does not match this invoice'
        )
        entry = build_ledger(LedgerFilters(flow='services'), self.superuser)[0]
        self.assertEqual((entry.status, entry.status_detail), ('needs_review', 'Payment does not match'))

    def test_the_client_can_pay_again_when_all_of_it_went_back(self):
        invoice = self.invoice()
        checkout = self.checkout(invoice)
        self.pay(amount=9999)
        self.pay(event='refund.processed', amount=5000)
        checkout.refresh_from_db()
        self.assertEqual(checkout.unmatched_minor, 9999)
        self.pay(event='refund.processed', amount=9999)
        self.pay(amount=9999)  # Paystack repeats an old message.
        self.assertFalse(ServiceInvoice.objects.get(pk=invoice.pk).has_unmatched_payment)
        self.checkout(invoice, 'SRV-PAY-2')
        self.assertTrue(self.pay('SRV-PAY-2')[0])

    def test_finance_can_settle_a_payment_that_does_not_match(self):
        invoice = self.invoice()
        self.checkout(invoice)
        self.pay(amount=9999)
        invoicing.record_bank_payment(invoice, bank_reference='SRV-PAY-1', by=self.finance)
        self.assertEqual(build_ledger(LedgerFilters(flow='services'), self.superuser)[0].status, 'paid')

    def test_a_discount_after_the_payment_page_was_opened(self):
        """The first tab still asks for the old price. The invoice is paid, and nobody misses the difference."""
        self.code(10)
        invoice = self.invoice()
        self.checkout(invoice)
        invoicing.apply_discount(invoice, 'SAVE10', by=self.owner)
        done, words, _known = self.pay()
        self.assertTrue(done)
        self.assertIn('told about the difference', words)
        self.pay()
        invoice.refresh_from_db()
        self.assertEqual((invoice.status, invoice.total, invoice.paid_amount), ('paid', Decimal('90.00'), Decimal('100.00')))
        event = AuditEvent.objects.get(action='services.overpaid')
        self.assertEqual(event.metadata['difference'], '10.00')
        self.client.force_login(self.owner)
        page = self.client.get(reverse('partner_portal:service_invoice', kwargs={'pk': invoice.pk}))
        self.assertContains(page, 'USD 100.00')

    def test_an_unknown_reference_is_refused(self):
        self.assertFalse(self.pay('SRV-PAY-UNKNOWN')[0])

    def test_a_payment_from_an_older_tab_still_counts_and_a_second_one_is_reported(self):
        invoice = self.invoice()
        self.checkout(invoice, 'SRV-PAY-OLD')
        self.checkout(invoice, 'SRV-PAY-NEW')
        self.assertTrue(self.pay('SRV-PAY-OLD')[0])
        for _ in range(2):
            self.assertTrue(self.pay('SRV-PAY-NEW')[0])
        invoice.refresh_from_db()
        self.assertEqual(invoice.payment_reference, 'SRV-PAY-OLD')
        self.assertEqual(AuditEvent.objects.filter(action='services.unexpected_payment').count(), 1)
        self.pay('SRV-PAY-NEW', event='refund.processed')
        invoice.refresh_from_db()
        self.assertEqual(invoice.status, 'paid')

    def test_a_payment_for_a_cancelled_invoice_is_reported(self):
        invoice = self.invoice()
        self.checkout(invoice)
        invoicing.void_invoice(invoice, reason='Wrong address', by=self.finance)
        self.assertTrue(self.pay()[0])
        invoice.refresh_from_db()
        self.assertEqual(invoice.status, 'void')
        self.assertTrue(AuditEvent.objects.filter(action='services.unexpected_payment').exists())

    def test_refunds(self):
        invoice = self.invoice()
        self.checkout(invoice)
        self.pay()
        self.pay(event='refund.processed', amount=4000)
        invoice.refresh_from_db()
        self.assertEqual(invoice.status, 'paid')
        self.pay(event='refund.processed')
        invoice.refresh_from_db()
        self.assertEqual(invoice.status, 'refunded')

    def test_a_refund_that_arrives_before_the_payment(self):
        invoice = self.invoice()
        self.checkout(invoice)
        self.pay(event='refund.processed')
        self.assertTrue(self.pay()[0])
        invoice.refresh_from_db()
        self.assertEqual(invoice.status, 'issued')

    @override_settings(**LIVE)
    def test_a_price_in_dollars_charged_in_shillings(self):
        invoice = self.invoice()
        sent = {}

        def call(method, path, payload=None):
            sent.update(payload)
            return {'status': True, 'data': {
                'reference': payload['reference'], 'authorization_url': 'https://checkout.test/x', 'access_code': 'x',
            }}

        with mock.patch('payments.paystack._call', side_effect=call):
            result = invoicing.start_checkout(invoice, by=self.owner, callback_url='https://site.test/back')
        self.assertEqual((sent['amount'], sent['currency']), (1290000, 'KES'))
        self.assertTrue(result['reference'].startswith('SRV-PAY-'))
        self.assertTrue(self.pay(result['reference'], 1290000, 'KES', metadata=sent['metadata'])[0])
        invoice.refresh_from_db()
        self.assertEqual(
            (invoice.total, invoice.paid_amount, invoice.paid_currency, invoice.exchange_rate),
            (Decimal('100.00'), Decimal('12900.00'), 'KES', Decimal('129')),
        )
        self.assertIn('KES 12,900.00', invoicing.receipt_text(invoice))

    @override_settings(**LIVE)
    def test_paid_amount_holds_a_large_converted_amount(self):
        field = ServiceInvoice._meta.get_field('paid_amount')
        self.assertEqual((field.max_digits, field.decimal_places), (14, 2))
        invoice = self.invoice('900000000.00')
        self.checkout(invoice)
        self.assertTrue(self.pay(
            amount=11610000000000, currency='KES',
            metadata={'priced_currency': 'USD', 'charge_currency': 'KES', 'fx_rate': '129'},
        )[0])
        invoice.refresh_from_db()
        self.assertEqual(
            (invoice.status, invoice.paid_amount, invoice.paid_currency),
            ('paid', Decimal('116100000000.00'), 'KES'),
        )

    @override_settings(**LIVE)
    def test_nothing_is_kept_when_paystack_does_not_answer(self):
        invoice = self.invoice()
        with mock.patch('payments.paystack._call', side_effect=TimeoutError('slow')):
            self.assertEqual(invoicing.start_checkout(invoice, by=self.owner, callback_url='')['mode'], 'error')
        self.assertFalse(ServiceCheckout.objects.exists())

    def test_the_way_back_accepts_only_the_own_reference(self):
        invoice = self.invoice()
        self.checkout(invoice)
        self.client.force_login(self.owner)
        address = reverse('partner_portal:service_invoice_verify', kwargs={'pk': invoice.pk})
        with mock.patch('payments.paystack.confirm_reference', return_value=(True, 'Paid.')) as confirm:
            for reference in ('', 'SRV-PAY-OTHER'):
                self.client.get(address, {'reference': reference})
            confirm.assert_not_called()
            self.client.get(address, {'reference': 'SRV-PAY-1'})
            confirm.assert_called_once()

    def test_a_refund_that_did_not_finish_goes_to_finance(self):
        from payments.models import PaymentIssue

        self.checkout(self.invoice())
        self.pay()
        self.pay(event='refund.failed')
        due = PaymentIssue.objects.get(flow='services', kind='refund_due')
        self.assertIsNone(due.resolved_at)
        self.pay(event='refund.processed', event_id='refund:1')
        due.refresh_from_db()
        self.assertIsNotNone(due.resolved_at)

    def test_reconciliation_asks_about_unpaid_checkouts(self):
        invoice = self.invoice()
        self.checkout(invoice)
        ServiceCheckout.objects.update(started_at=timezone.now() - timedelta(hours=1))
        self.assertIn('SRV-PAY-1', _pending_references(timezone.now()))
        self.pay()
        self.assertNotIn('SRV-PAY-1', _pending_references(timezone.now()))


class FinanceTests(InvoiceTestCase):
    def test_bank_payment_and_cancelling_belong_to_finance(self):
        invoice = self.invoice()
        for person in (self.manager, self.coordinator, self.member, self.owner, self.other_manager):
            with self.subTest(person=person.email):
                with self.assertRaises(PermissionDenied):
                    invoicing.record_bank_payment(invoice, bank_reference='B1', by=person)
                with self.assertRaises(PermissionDenied):
                    invoicing.void_invoice(invoice, reason='x', by=person)
        invoicing.record_bank_payment(invoice, bank_reference='B1', by=self.finance)
        for step in (
            lambda: invoicing.record_bank_payment(invoice, bank_reference='B2', by=self.finance),
            lambda: invoicing.void_invoice(invoice, reason='x', by=self.finance),
            lambda: invoicing.reissue(invoice, by=self.finance),
        ):
            with self.assertRaises(StepRefused):
                step()
        self.assertIn('Bank transfer', invoicing.receipt_text(ServiceInvoice.objects.get(pk=invoice.pk)))

    def test_a_cancelled_invoice_can_be_replaced_once(self):
        old = self.invoice()
        invoicing.void_invoice(old, reason='Wrong name', by=self.finance)
        new = invoicing.reissue(old, by=self.finance)
        self.assertNotEqual(new.number, old.number)
        self.assertEqual(new.total, old.total)
        with self.assertRaises(StepRefused):
            invoicing.reissue(old, by=self.finance)

    def test_a_refunded_invoice_can_be_replaced_once(self):
        old = self.invoice()
        self.checkout(old)
        self.pay()
        self.pay(event='refund.processed')
        old.refresh_from_db()
        self.assertEqual(old.status, 'refunded')
        self.assertTrue(invoicing.may_reissue(old))
        self.client.force_login(self.finance)
        page = self.client.get(reverse('services:invoice', kwargs={'pk': old.pk}))
        self.assertContains(page, 'Make a new invoice for this milestone')
        new = invoicing.reissue(old, by=self.finance)
        self.assertNotEqual(new.number, old.number)
        self.assertEqual((new.status, new.total), ('issued', old.total))
        self.assertFalse(invoicing.may_reissue(old))
        with self.assertRaises(StepRefused):
            invoicing.reissue(old, by=self.finance)
        with self.assertRaises(IntegrityError), transaction.atomic():
            ServiceInvoice.objects.create(
                engagement=old.engagement, milestone=old.milestone, billed_to=old.billed_to,
                currency=old.currency, total=old.total, due_on=old.due_on,
            )

    def test_one_bank_reference_settles_only_one_invoice(self):
        engagement = self.project(milestones=[milestone('First', '100.00'), milestone('Second', '50.00')])
        first = projects.accept_delivery(self.delivered(engagement, 1), by=self.owner)
        second = projects.accept_delivery(self.delivered(engagement, 2), by=self.owner)
        with self.assertRaises(StepRefused):
            invoicing.record_bank_payment(first, bank_reference='   ', by=self.finance)
        invoicing.record_bank_payment(first, bank_reference='  BANK-REF-1  ', by=self.finance)
        first.refresh_from_db()
        self.assertEqual(first.payment_reference, 'BANK-REF-1')
        with self.assertRaisesMessage(StepRefused, 'already used'):
            invoicing.record_bank_payment(second, bank_reference='  bank-ref-1 ', by=self.finance)
        self.client.force_login(self.finance)
        page = self.client.post(
            reverse('services:invoice', kwargs={'pk': second.pk}),
            {'step': 'bank-payment', 'bank_reference': ' bank-ref-1 '},
        )
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'already used for another invoice')
        second.refresh_from_db()
        self.assertEqual(second.status, 'issued')
        with self.assertRaises(IntegrityError), transaction.atomic():
            ServiceInvoice.objects.filter(pk=second.pk).update(
                status=ServiceInvoice.Status.PAID,
                payment_method=ServiceInvoice.Method.BANK,
                payment_reference='bank-ref-1',
            )

    def test_cancelling_an_unpaid_invoice_gives_its_discount_code_back(self):
        code = self.code(20, max_uses=1, one_use_per_person=True)
        old = self.invoice('100.00')
        invoicing.apply_discount(old, code.code, by=self.owner)
        code.refresh_from_db()
        self.assertEqual(code.times_used, 1)
        invoicing.void_invoice(old, reason='Wrong name', by=self.finance)
        code.refresh_from_db()
        self.assertEqual(code.times_used, 0)
        new = invoicing.reissue(old, by=self.finance)
        invoicing.apply_discount(new, code.code, by=self.owner)
        new.refresh_from_db()
        self.assertEqual(new.total, Decimal('80.00'))

    def test_the_ledger_shows_service_invoices(self):
        invoice = self.invoice()
        entry = build_ledger(LedgerFilters(flow='services'), self.superuser)[0]
        self.assertEqual((entry.reference, entry.amount, entry.status), (invoice.number, invoice.total, 'outstanding'))
        self.checkout(invoice)
        self.pay()
        self.assertEqual(build_ledger(LedgerFilters(flow='services'), self.superuser)[0].status, 'paid')

    def test_the_ledger_hides_the_invoices_of_the_own_client(self):
        """Somebody of the group's finance who also acts for a client, or asked for the work, is not staff for it."""
        invoice = self.invoice()
        role = Role.objects.create(slug='group-finance', name='Group finance', can_access_finance=True)
        colleague = make_user('colleague@multition.example')
        reads = {colleague: True, self.owner: False, self.reviewer: False, self.other_owner: True}
        for person in reads:
            UserRoleAssignment.objects.create(user=person, role=role)
        ServiceRequest.objects.filter(pk=invoice.engagement.request_id).update(requester=self.reviewer)
        self.reviewer.role_assignments.filter(role__slug='client-reviewer').update(ends_at=timezone.now())
        for person, seen in reads.items():
            self.client.force_login(person)
            for name in ('payments:finance_overview', 'payments:finance_ledger_csv'):
                with self.subTest(person=person.email, page=name):
                    page = self.client.get(reverse(name))
                    self.assertEqual(page.status_code, 200)
                    self.assertEqual(invoice.number in page.content.decode(), seen)

    def test_a_role_in_a_division_opens_neither_the_ledger_nor_the_discounts(self):
        self.invoice()
        for person in (self.manager, self.coordinator, self.finance, self.other_manager, self.member, self.owner):
            for staff in (False, True):
                person.is_staff = staff
                person.save(update_fields=['is_staff'])
                self.client.force_login(person)
                for address in (
                    reverse('payments:finance_overview'), reverse('payments:finance_ledger_csv'),
                    reverse('admin:payments_discountcode_changelist'), reverse('admin:payments_discountcode_add'),
                    reverse('admin:payments_discountredemption_changelist'),
                ):
                    with self.subTest(person=person.email, staff=staff, address=address):
                        self.assertIn(self.client.get(address).status_code, (302, 403))

    def test_payment_needs_the_owner(self):
        invoice = self.invoice()
        for person in (self.reviewer, self.other_owner, self.finance, self.superuser):
            with self.subTest(person=person.email), self.assertRaises(PermissionDenied):
                invoicing.start_checkout(invoice, by=person, callback_url='')


class RefundOrderTests(InvoiceTestCase):
    """A refund can reach us before the payment it belongs to."""

    def test_a_partial_refund_before_the_payment_keeps_the_invoice_open(self):
        invoice = self.invoice()
        self.checkout(invoice)
        self.pay(amount=4000, event='refund.processed', event_id='refund:1')
        self.pay()
        invoice.refresh_from_db()
        self.assertEqual(invoice.status, ServiceInvoice.Status.ISSUED)
        self.assertEqual(PaymentIssue.objects.get().kind, PaymentIssue.Kind.REFUND_FIRST)

    def test_a_client_who_also_does_finance_does_not_see_their_own_case(self):
        invoice = self.invoice()
        record_issue(flow='services', kind=PaymentIssue.Kind.LATE, record=invoice.number, reference='SRV-PAY-1')
        self.assertEqual(issues_for(self.owner).count(), 0)
        self.assertEqual(issues_for(make_user('finance@example.org')).count(), 1)
