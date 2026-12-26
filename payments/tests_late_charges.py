"""A payment counts whichever checkout page it was made on, is booked once, and money nobody owes is written down."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from django.core import mail
from django.test import TestCase

from deployments import billing
from deployments.models import ClientDeployment, DeploymentInvoice
from internships.services import payments as internship_payments
from multition.testing import make_application, make_internship_setup, make_journal, make_manuscript, make_user
from payments.models import PaymentIssue
from payments.paystack import ChargeEvent
from publishing.models import PublishingFeeInvoice
from publishing.services import payments as publishing_payments


def charge(reference, minor, **metadata):
    return ChargeEvent(
        event='charge.success',
        reference=reference,
        amount_minor=minor,
        currency='USD',
        event_id=f'evt-{reference}',
        metadata=metadata,
    )


def on_the_list_of_finance():
    return list(PaymentIssue.objects.values_list('flow', 'kind', 'reference'))


class InternshipFeeTests(TestCase):
    def setUp(self):
        self.app = make_application(make_internship_setup()[-1], make_user(), paystack_reference='IMS-PAY-SECOND')

    def test_an_earlier_checkout_settles_the_fee_and_a_second_one_is_recorded(self):
        number = self.app.application_number
        ok, message = internship_payments.handle_charge_event(charge('IMS-PAY-FIRST', 1000, application_number=number))
        self.assertTrue(ok, message)
        self.app.refresh_from_db()
        self.assertEqual(self.app.fee_status, 'paid')
        self.assertEqual(self.app.payment_reference, 'IMS-PAY-FIRST')
        self.assertEqual(on_the_list_of_finance(), [])

        ok, _ = internship_payments.handle_charge_event(charge('IMS-PAY-SECOND', 1000, application_number=number))
        self.assertTrue(ok)
        self.app.refresh_from_db()
        self.assertEqual(self.app.payment_reference, 'IMS-PAY-FIRST')
        self.assertEqual(on_the_list_of_finance(), [('internships', 'duplicate', 'IMS-PAY-SECOND')])

    def test_an_earlier_checkout_must_still_cover_the_fee(self):
        ok, _ = internship_payments.handle_charge_event(
            charge('IMS-PAY-FIRST', 100, application_number=self.app.application_number)
        )
        self.assertFalse(ok)
        self.app.refresh_from_db()
        self.assertEqual(self.app.fee_status, 'unpaid')

    def test_a_charge_for_nothing_we_know_is_refused(self):
        self.assertFalse(internship_payments.handle_charge_event(charge('IMS-PAY-NOBODY', 1000))[0])


class PublishingFeeTests(TestCase):
    def test_an_earlier_checkout_settles_the_invoice_and_a_second_one_is_recorded(self):
        manuscript = make_manuscript(make_journal(), make_user())
        invoice = PublishingFeeInvoice.objects.create(
            manuscript=manuscript, amount=Decimal('50.00'), paystack_reference='PUB-SECOND'
        )
        ok, message = publishing_payments.handle_charge_event(
            charge('PUB-FIRST', 5000, invoice_number=invoice.invoice_number)
        )
        self.assertTrue(ok, message)
        invoice.refresh_from_db()
        self.assertEqual((invoice.status, invoice.external_reference), ('paid', 'PUB-FIRST'))

        ok, _ = publishing_payments.handle_charge_event(charge('PUB-SECOND', 5000, invoice_number=invoice.invoice_number))
        self.assertTrue(ok)
        self.assertEqual(on_the_list_of_finance(), [('publishing', 'duplicate', 'PUB-SECOND')])


class DeploymentInvoiceTests(TestCase):
    def setUp(self):
        deployment = ClientDeployment.objects.create(client_code='CLI-LATE-1', organization_name='Late Charge Clinic')
        self.invoice = DeploymentInvoice.objects.create(
            deployment=deployment,
            billing_period_start=date(2026, 1, 1),
            billing_period_end=date(2026, 1, 31),
            total_usd=Decimal('100.00'),
            total_currency_amount=Decimal('100.00'),
            currency='USD',
            status=DeploymentInvoice.Status.ISSUED,
            payment_reference='MHT-SECOND',
        )

    def test_an_earlier_checkout_settles_the_invoice_and_a_second_one_is_recorded(self):
        number = self.invoice.invoice_number
        ok, message = billing.handle_charge_event(charge('MHT-FIRST', 10000, invoice_number=number))
        self.assertTrue(ok, message)
        self.invoice.refresh_from_db()
        self.assertEqual((self.invoice.status, self.invoice.payment_reference), ('paid', 'MHT-FIRST'))

        self.assertTrue(billing.handle_charge_event(charge('MHT-SECOND', 10000, invoice_number=number))[0])
        self.assertEqual(on_the_list_of_finance(), [('deployments', 'duplicate', 'MHT-SECOND')])

    def test_two_callbacks_read_at_the_same_moment_settle_once(self):
        first = DeploymentInvoice.objects.get(pk=self.invoice.pk)
        second = DeploymentInvoice.objects.get(pk=self.invoice.pk)
        billing.mark_invoice_paid(first, payment_reference='MHT-A')
        sent = len(mail.outbox)
        billing.mark_invoice_paid(second, payment_reference='MHT-B')
        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.payment_reference, 'MHT-A')
        self.assertEqual(len(mail.outbox), sent)

    def test_a_void_invoice_stays_void_and_the_money_is_recorded(self):
        DeploymentInvoice.objects.filter(pk=self.invoice.pk).update(status=DeploymentInvoice.Status.VOID)
        ok, message = billing.handle_charge_event(charge('MHT-SECOND', 10000))
        self.assertTrue(ok, message)
        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.status, 'void')
        self.assertEqual(on_the_list_of_finance(), [('deployments', 'late', 'MHT-SECOND')])
