"""Discount codes: free and partial discounts on every paid flow, and every limit a code can carry."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from unittest import mock

from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import AuditEvent
from deployments.billing import apply_discount_code as apply_partner_discount
from deployments.models import ClientDeployment, DeploymentInvoice, InvoiceLineItem
from internships.models import InternshipApplication
from multition.testing import make_application, make_internship_setup, make_journal, make_manuscript, make_user
from payments import discounts
from payments.models import DiscountCode, DiscountRedemption
from publishing.models import PublishingFeeInvoice
from research.models import FeeRule, ManuscriptSubmission, PaymentTransaction
from research.paystack import get_payable_fee_amount, is_fee_satisfied

LIVE = {'PAYSTACK_SECRET_KEY': 'sk_test_live', 'PAYSTACK_CHARGE_CURRENCY': '', 'EMAIL_BACKEND': 'django.core.mail.backends.locmem.EmailBackend'}


class CodeRulesTests(TestCase):
    def setUp(self):
        cache.clear()
        self.opp = make_internship_setup()[2]
        self.applicant = make_user()
        self.app = make_application(self.opp, self.applicant)

    def apply(self, raw, app=None, request=None):
        from internships.services.payments import apply_discount_code

        app = app or self.app
        ok, msg = apply_discount_code(app, raw, request=request)
        app.refresh_from_db()
        return ok, msg

    def test_codes_are_case_insensitive_and_generated_when_blank(self):
        code = DiscountCode.objects.create(code=' imkhgy ')
        self.assertEqual(code.code, 'IMKHGY')
        self.assertEqual(len(DiscountCode.objects.create().code), 8)
        ok, _ = self.apply('ImKhGy')
        self.assertTrue(ok)

    def test_full_code_waives_the_internship_fee(self):
        DiscountCode.objects.create(code='FREEINTERN', percent_off=100)
        ok, msg = self.apply('FREEINTERN')
        self.assertTrue(ok, msg)
        self.assertEqual(self.app.fee_status, InternshipApplication.FeeStatus.WAIVED)
        self.assertEqual(self.app.fee_amount, Decimal('0.00'))
        self.assertTrue(self.app.is_fee_cleared)
        self.assertIn('FREEINTERN', self.app.fee_waiver_reason)
        self.assertEqual(DiscountCode.objects.get(code='FREEINTERN').times_used, 1)

    def test_partial_code_lowers_the_amount_sent_to_paystack(self):
        from internships.services.payments import start_application_fee_checkout

        DiscountCode.objects.create(code='HALF', percent_off=50)
        ok, _ = self.apply('HALF')
        self.assertTrue(ok)
        self.assertEqual(self.app.fee_amount, Decimal('5.00'))
        self.assertEqual(self.app.fee_status, InternshipApplication.FeeStatus.UNPAID)
        with override_settings(**LIVE), mock.patch('payments.paystack._call') as call:
            call.return_value = {'status': True, 'data': {'authorization_url': 'https://checkout.paystack.com/x'}}
            start_application_fee_checkout(self.app, callback_url='https://multition.com/x')
        self.assertEqual(call.call_args.args[2]['amount'], 500)

    def test_a_fee_takes_only_one_code(self):
        DiscountCode.objects.create(code='TENOFF', percent_off=10)
        DiscountCode.objects.create(code='TWENTYOFF', percent_off=20)
        self.assertTrue(self.apply('TENOFF')[0])
        ok, msg = self.apply('TWENTYOFF')
        self.assertFalse(ok)
        self.assertIn('already been applied', msg)
        self.assertEqual(self.app.fee_amount, Decimal('9.00'))

    def test_max_uses(self):
        DiscountCode.objects.create(code='ONCE', percent_off=100, max_uses=1, one_use_per_person=False)
        self.assertTrue(self.apply('ONCE')[0])
        other = make_application(self.opp, make_user())
        ok, msg = self.apply('ONCE', app=other)
        self.assertFalse(ok)
        self.assertIn('maximum number of times', msg)

    def test_expiry_and_start_date(self):
        DiscountCode.objects.create(code='OLD', valid_until=timezone.now() - timedelta(days=1))
        DiscountCode.objects.create(code='SOON', valid_from=timezone.now() + timedelta(days=1))
        self.assertIn('expired', self.apply('OLD')[1])
        self.assertIn('not active yet', self.apply('SOON')[1])
        self.assertEqual(self.app.fee_status, InternshipApplication.FeeStatus.UNPAID)

    def test_one_use_per_person(self):
        DiscountCode.objects.create(code='PERPERSON', percent_off=100)
        self.assertTrue(self.apply('PERPERSON')[0])
        second = make_application(make_internship_setup()[2], self.applicant)
        ok, msg = self.apply('PERPERSON', app=second)
        self.assertFalse(ok)
        self.assertIn('already used', msg)

    def test_code_limited_to_one_internship(self):
        DiscountCode.objects.create(code='ONLYTHIS', internship_opportunity=self.opp)
        other_app = make_application(make_internship_setup()[2], make_user())
        self.assertEqual(self.apply('ONLYTHIS', app=other_app)[1], discounts.NOT_VALID)
        self.assertTrue(self.apply('ONLYTHIS')[0])

    def test_code_limited_to_another_fee_type_is_refused(self):
        DiscountCode.objects.create(code='JOURNALS', applies_to=DiscountCode.AppliesTo.PUBLISHING_INVOICE)
        self.assertEqual(self.apply('JOURNALS')[1], discounts.NOT_VALID)

    def test_inactive_and_unknown_codes_are_refused(self):
        DiscountCode.objects.create(code='PAUSED', is_active=False)
        self.assertEqual(self.apply('PAUSED')[1], discounts.NOT_VALID)
        self.assertEqual(self.apply('NOPE')[1], discounts.NOT_VALID)

    def test_guessing_is_rate_limited(self):
        DiscountCode.objects.create(code='REALCODE')
        request = mock.Mock(user=self.applicant, META={})
        for _ in range(discounts.MAX_FAILED_ATTEMPTS):
            self.apply('WRONG', request=request)
        ok, msg = self.apply('REALCODE', request=request)
        self.assertFalse(ok)
        self.assertIn('Too many', msg)

    def test_model_validation(self):
        bad = DiscountCode(code='no spaces!', percent_off=50)
        with self.assertRaises(ValidationError):
            bad.full_clean()
        mismatch = DiscountCode(code='MISMATCH', applies_to=DiscountCode.AppliesTo.PARTNER_INVOICE, internship_opportunity=self.opp)
        with self.assertRaises(ValidationError):
            mismatch.full_clean()
        with self.assertRaises(ValidationError):
            DiscountCode(code='TOOMUCH', percent_off=101).full_clean()

    def test_applicant_page_applies_a_code(self):
        DiscountCode.objects.create(code='PAGECODE', percent_off=100)
        url = reverse('internships:applicant_application_detail', kwargs={'application_number': self.app.application_number})
        self.client.force_login(self.applicant)
        self.assertContains(self.client.get(url), 'Have a discount code?')
        self.client.post(url, {'action': 'apply_discount_code', 'discount_code': 'pagecode'})
        self.app.refresh_from_db()
        self.assertEqual(self.app.fee_status, InternshipApplication.FeeStatus.WAIVED)
        redemption = DiscountRedemption.objects.get()
        self.assertEqual((redemption.original_amount, redemption.final_amount), (Decimal('10.00'), Decimal('0.00')))

    def test_someone_else_cannot_apply_a_code_to_my_application(self):
        DiscountCode.objects.create(code='NOTYOURS', percent_off=100)
        url = reverse('internships:applicant_application_detail', kwargs={'application_number': self.app.application_number})
        self.client.force_login(make_user())
        response = self.client.post(url, {'action': 'apply_discount_code', 'discount_code': 'NOTYOURS'})
        self.assertEqual(response.status_code, 403)
        self.assertFalse(DiscountRedemption.objects.exists())

    def test_releasing_a_discount_code_frees_the_use_and_is_idempotent(self):
        code = DiscountCode.objects.create(code='REUSE1', percent_off=20, max_uses=1, one_use_per_person=True)
        discounts.redeem(
            raw_code='REUSE1',
            scope=DiscountCode.AppliesTo.SERVICE_INVOICE,
            target_key='service_invoice:SRV-INV-1',
            target_label='Invoice 1',
            amount=Decimal('100.00'),
            currency='USD',
            payer_email=self.applicant.email,
            payer_user=self.applicant,
        )
        code.refresh_from_db()
        self.assertEqual(code.times_used, 1)
        self.assertTrue(discounts.release('service_invoice:SRV-INV-1', actor=self.applicant))
        self.assertFalse(discounts.release('service_invoice:SRV-INV-1', actor=self.applicant))
        code.refresh_from_db()
        self.assertEqual(code.times_used, 0)
        self.assertFalse(DiscountRedemption.objects.exists())
        self.assertTrue(AuditEvent.objects.filter(action='payments.discount_code.released', metadata__code='REUSE1').exists())
        redemption = discounts.redeem(
            raw_code='REUSE1',
            scope=DiscountCode.AppliesTo.SERVICE_INVOICE,
            target_key='service_invoice:SRV-INV-2',
            target_label='Invoice 2',
            amount=Decimal('100.00'),
            currency='USD',
            payer_email=self.applicant.email,
            payer_user=self.applicant,
        )
        self.assertEqual(redemption.final_amount, Decimal('80.00'))


class ResearchFeeDiscountTests(TestCase):
    def setUp(self):
        cache.clear()
        self.author = make_user()
        FeeRule.objects.create(name='Abstract fee', fee_type=FeeRule.FeeType.ABSTRACT_SUBMISSION, amount_usd=Decimal('20.00'))
        FeeRule.objects.create(name='APC', fee_type=FeeRule.FeeType.PUBLICATION_FEE, amount_usd=Decimal('150.00'))
        self.sub = ManuscriptSubmission.objects.create(
            submission_code='MS-2026-DISC1',
            title='Discounted Study',
            abstract='Abstract.',
            authors_text='Author',
            corresponding_author=self.author,
            corresponding_email=self.author.email,
            status=ManuscriptSubmission.Status.FEE_PENDING,
        )
        self.url = self.sub.get_checkout_url()

    def test_full_code_waives_abstract_fee_and_releases_the_submission(self):
        DiscountCode.objects.create(code='ABSFREE', applies_to=DiscountCode.AppliesTo.RESEARCH_ABSTRACT)
        self.client.post(self.url, {'action': 'apply_discount_code', 'fee_type': 'abstract_submission', 'discount_code': 'absfree'})
        self.sub.refresh_from_db()
        self.assertEqual(self.sub.status, ManuscriptSubmission.Status.SUBMITTED)
        self.assertTrue(is_fee_satisfied(self.sub, FeeRule.FeeType.ABSTRACT_SUBMISSION))
        tx = PaymentTransaction.objects.get()
        self.assertEqual(tx.status, PaymentTransaction.Status.WAIVED)
        self.assertIn('ABSFREE', tx.waiver_reason)
        # An abstract-only code does not touch the publication fee.
        self.assertFalse(is_fee_satisfied(self.sub, FeeRule.FeeType.PUBLICATION_FEE))

    @override_settings(**LIVE)
    def test_partial_code_lowers_the_publication_checkout(self):
        DiscountCode.objects.create(code='APC40', percent_off=40)
        self.client.post(self.url, {'action': 'apply_discount_code', 'fee_type': 'publication_fee', 'discount_code': 'APC40'})
        self.assertEqual(get_payable_fee_amount(self.sub, FeeRule.FeeType.PUBLICATION_FEE), Decimal('90.00'))
        self.assertContains(self.client.get(self.url), 'Pay $90.00 USD via Paystack')
        with mock.patch('payments.paystack._call') as call:
            call.return_value = {'status': True, 'data': {'authorization_url': 'https://checkout.paystack.com/x'}}
            self.client.post(self.url, {'action': 'init_paystack', 'fee_type': 'publication_fee'})
        self.assertEqual(call.call_args.args[2]['amount'], 9000)
        self.assertEqual(PaymentTransaction.objects.get().amount_usd, Decimal('90.00'))


@override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend')
class InvoiceDiscountTests(TestCase):
    def setUp(self):
        cache.clear()
        self.author = make_user()
        self.journal = make_journal()
        self.ms = make_manuscript(self.journal, self.author)
        self.invoice = PublishingFeeInvoice.objects.create(manuscript=self.ms, amount=Decimal('200.00'))
        self.url = reverse('publishing:manuscript_detail', kwargs={'manuscript_number': self.ms.manuscript_number})
        self.client.force_login(self.author)

    def post_code(self, raw):
        self.client.post(self.url, {'action': 'apply_discount_code', 'invoice_id': self.invoice.pk, 'discount_code': raw})
        self.invoice.refresh_from_db()

    def test_partial_code_lowers_a_journal_invoice(self):
        DiscountCode.objects.create(code='JOURNAL25', percent_off=25, journal=self.journal)
        self.post_code('JOURNAL25')
        self.assertEqual(self.invoice.amount, Decimal('150.00'))
        self.assertEqual(self.invoice.status, PublishingFeeInvoice.Status.UNPAID)
        self.assertContains(self.client.get(self.url), 'JOURNAL25')

    def test_full_code_waives_a_journal_invoice(self):
        DiscountCode.objects.create(code='APCFREE', applies_to=DiscountCode.AppliesTo.PUBLISHING_INVOICE)
        self.post_code('APCFREE')
        self.assertEqual(self.invoice.status, PublishingFeeInvoice.Status.WAIVED)
        self.assertEqual(self.invoice.amount, Decimal('0.00'))

    def test_code_for_another_journal_is_refused(self):
        DiscountCode.objects.create(code='OTHERJ', journal=make_journal('OTHJ'))
        self.post_code('OTHERJ')
        self.assertEqual(self.invoice.amount, Decimal('200.00'))

    def _partner_invoice(self, currency=DeploymentInvoice.Currency.USD):
        dep = ClientDeployment.objects.create(
            client_code='CLI-DISC',
            organization_name='Discount Hospital',
            client_type=ClientDeployment.ClientType.HOSPITAL,
            delivery_mode=ClientDeployment.DeliveryMode.HOSTED_CLOUD,
            commercial_model=ClientDeployment.CommercialModel.RENT_SUBSCRIPTION,
        )
        today = timezone.localdate()
        total_usd = Decimal('1000.00')
        inv = DeploymentInvoice.objects.create(
            deployment=dep,
            billing_period_start=today,
            billing_period_end=today,
            currency=currency,
            subtotal_usd=total_usd,
            total_usd=total_usd,
            total_currency_amount=total_usd * (Decimal('129') if currency == 'KES' else 1),
            status=DeploymentInvoice.Status.ISSUED,
        )
        InvoiceLineItem.objects.create(invoice=inv, category='subscription', description='Rent', amount_usd=total_usd)
        return inv

    def test_partial_code_on_a_partner_invoice_adds_a_discount_line(self):
        inv = self._partner_invoice(currency=DeploymentInvoice.Currency.KES)
        DiscountCode.objects.create(code='PARTNER20', percent_off=20, client_deployment=inv.deployment)
        ok, msg = apply_partner_discount(inv, 'partner20', payer_user=self.author)
        self.assertTrue(ok, msg)
        inv.refresh_from_db()
        self.assertEqual(inv.total_usd, Decimal('800.00'))
        self.assertEqual(inv.total_currency_amount, Decimal('103200.00'))
        self.assertEqual(inv.status, DeploymentInvoice.Status.ISSUED)
        line = inv.line_items.get(category=InvoiceLineItem.Category.DISCOUNT)
        self.assertEqual(line.amount_usd, Decimal('-200.00'))
        self.assertEqual(inv.receipt_sha256, inv.compute_receipt_hash())
        self.assertEqual(DiscountRedemption.objects.get().final_amount, Decimal('103200.00'))

    def test_full_code_settles_a_partner_invoice(self):
        inv = self._partner_invoice()
        DiscountCode.objects.create(code='PARTNERFREE', applies_to=DiscountCode.AppliesTo.PARTNER_INVOICE)
        ok, _ = apply_partner_discount(inv, 'PARTNERFREE', payer_user=self.author)
        self.assertTrue(ok)
        inv.refresh_from_db()
        self.assertEqual(inv.status, DeploymentInvoice.Status.PAID)
        self.assertEqual(inv.payment_method, 'discount_code')
        self.assertEqual(inv.total_currency_amount, Decimal('0.00'))
