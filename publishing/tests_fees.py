"""Paper fees: charged once, a hold until they are settled, and enough reviews before a paper is accepted."""

from decimal import Decimal
from unittest import mock

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.audit import events_visible_to
from accounts.models import AuditEvent
from multition.testing import grant, make_journal, make_manuscript, make_publication, make_user
from payments.fee_rules import close
from payments.issues import record_issue
from payments.models import FeeRule, PaymentIssue
from payments.paystack import ChargeEvent
from payments.tests_fee_rules import approved_rule, make_finance
from publishing.access_rules import ADMINISTRATOR, EDITOR, EDITOR_IN_CHIEF, PRODUCTION_EDITOR
from publishing.models import (
    Manuscript,
    ManuscriptAuthor,
    ManuscriptVersion,
    PeerReview,
    PublicationRecord,
    PublishingFeeInvoice,
)
from publishing.services import fees, review_rules
from publishing.services.lifecycle import transition_manuscript_status
from publishing.services.payments import apply_discount_code, handle_charge_event

S = Manuscript.Status
Invoice = PublishingFeeInvoice
SUBMISSION, PUBLICATION = FeeRule.Kind.PAPER_SUBMISSION, FeeRule.Kind.PAPER_PUBLICATION


def event(reference, minor, *, name='charge.success', currency='USD', **metadata):
    return ChargeEvent(
        event=name, reference=reference, amount_minor=minor, currency=currency, event_id=f'evt-{name}-{reference}-{minor}',
        metadata=metadata,
    )


def finish_review(paper, reviewer=None, **extra):
    values = {
        'status': PeerReview.Status.COMPLETED, 'completed_at': timezone.now(), 'coi_confirmed_none': True,
        'recommendation': PeerReview.Recommendation.ACCEPT, **extra,
    }
    return PeerReview.objects.create(manuscript=paper, reviewer=reviewer or make_user(), **values)


class PaperCase(TestCase):
    def setUp(self):
        self.journal = make_journal()
        self.author, self.chief, self.editor = make_user(), make_user(), make_user()
        grant(self.chief, EDITOR_IN_CHIEF, self.journal)
        grant(self.editor, EDITOR, self.journal)
        self.finance = make_finance()

    def paper(self, status=S.UNDER_REVIEW, **extra):
        return make_manuscript(self.journal, self.author, status=status, submitted_at=timezone.now(), **extra)

    def accepted(self):
        paper = self.paper()
        finish_review(paper)
        finish_review(paper)
        transition_manuscript_status(paper, S.ACCEPTED, actor=self.chief)
        return paper


class PublicationFeeTests(PaperCase):
    def setUp(self):
        super().setUp()
        self.rule = approved_rule(PUBLICATION, self.journal, '250.00')

    def test_acceptance_charges_once_and_later_rules_do_not_touch_it(self):
        with self.captureOnCommitCallbacks(execute=True):
            paper = self.accepted()
        invoice = paper.fee_invoices.get()
        self.assertEqual((invoice.amount, invoice.charged_amount, invoice.fee_rule), (250, 250, self.rule))
        self.assertTrue(AuditEvent.objects.filter(action='publishing.fee.charged').exists())
        approved_rule(PUBLICATION, self.journal, '900.00')
        fees.charge_publication(paper)
        invoice.refresh_from_db()
        self.assertEqual(paper.fee_invoices.count(), 1)
        self.assertEqual(invoice.amount, Decimal('250.00'))

    def test_the_database_refuses_a_second_invoice_for_the_same_fee(self):
        invoice = self.accepted().fee_invoices.get()
        with self.assertRaises(IntegrityError), transaction.atomic():
            Invoice.objects.create(manuscript=invoice.manuscript, amount=1, charge_key=invoice.charge_key)
        # The loser of a race gets the first invoice back.
        with mock.patch('publishing.services.fees.live_invoice', return_value=None), mock.patch(
            'django.db.models.query.QuerySet.count', return_value=0
        ):
            again, created = fees._create_once(invoice.manuscript, invoice.fee_type, fees.journal_fees(self.journal).publication)
        self.assertEqual((again.pk, created), (invoice.pk, False))

    def test_every_way_to_publish_waits_for_the_fee(self):
        paper = self.accepted()
        for state in (S.IN_PRODUCTION, S.PROOF_REVIEW):
            transition_manuscript_status(paper, state)
        with self.assertRaisesMessage(ValidationError, fees.PUBLICATION_HOLD):
            transition_manuscript_status(paper, S.PUBLISHED)
        with self.assertRaisesMessage(ValidationError, fees.PUBLICATION_HOLD):
            make_publication(paper)  # Creates a published record.
        record = PublicationRecord.objects.create(manuscript=paper, journal=self.journal, article_number='A1')
        record.is_published = True
        with self.assertRaisesMessage(ValidationError, fees.PUBLICATION_HOLD):
            record.save()
        fees.waive(paper.fee_invoices.get(), reason='Agreed with the author', actor=self.finance)
        record.save()
        paper.refresh_from_db()
        transition_manuscript_status(paper, S.PUBLISHED)

    def test_the_studio_refuses_without_saying_why(self):
        producer = make_user()
        grant(producer, PRODUCTION_EDITOR, self.journal)
        paper = self.accepted()
        PublicationRecord.objects.create(
            manuscript=paper, journal=self.journal, article_number='A2', author_proof_status='approved'
        )
        self.client.force_login(producer)
        url = reverse('publishing:production_manage', args=[paper.manuscript_number])
        page = self.client.post(url, {'action': 'publish_official'}, follow=True)
        self.assertContains(page, fees.PUBLICATION_HOLD)
        for word in ('250.00', 'Unpaid', 'unpaid', paper.fee_invoices.get().invoice_number):
            self.assertNotContains(page, word)
        self.assertFalse(PublicationRecord.objects.get(manuscript=paper).is_published)
        self.assertTrue(AuditEvent.objects.filter(action='publishing.fee.publication_blocked').exists())

    def test_a_hold_that_appears_before_the_publish_transaction_shows_a_message_not_an_error(self):
        producer = make_user()
        grant(producer, PRODUCTION_EDITOR, self.journal)
        paper = self.accepted()
        fees.record_outside_payment(paper.fee_invoices.get(), reference='BANK-PUB-1', actor=self.finance)
        PublicationRecord.objects.create(
            manuscript=paper, journal=self.journal, article_number='A3', author_proof_status='approved'
        )

        def refund_during_pdf(pub_record, *_args, **_kwargs):
            Invoice.objects.filter(manuscript=paper, fee_type=Invoice.FeeType.PUBLICATION_APC).update(
                status=Invoice.Status.REFUNDED
            )

        self.client.force_login(producer)
        url = reverse('publishing:production_manage', args=[paper.manuscript_number])
        with mock.patch('publishing.portal_views.finalize_official_publication_pdf', side_effect=refund_during_pdf), \
                mock.patch('publishing.services.fees.publication_is_held', wraps=fees.publication_is_held) as held:
            page = self.client.post(url, {'action': 'publish_official'}, follow=True)
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, fees.PUBLICATION_HOLD)
        self.assertTrue(any(call.kwargs.get('lock') is True for call in held.call_args_list))
        self.assertFalse(PublicationRecord.objects.get(manuscript=paper).is_published)
        paper.refresh_from_db()
        self.assertNotEqual(paper.status, S.PUBLISHED)
        self.assertTrue(AuditEvent.objects.filter(
            action='publishing.fee.publication_blocked', resource_id=paper.manuscript_number
        ).exists())

    def test_publication_fee_uses_the_rule_at_the_moment_of_acceptance(self):
        from datetime import timedelta

        accepted_at = timezone.now() - timedelta(days=5)
        older = self.rule
        FeeRule.objects.filter(pk=older.pk).update(
            starts_at=accepted_at - timedelta(days=10),
            ends_at=accepted_at + timedelta(days=1),
        )
        approved_rule(PUBLICATION, self.journal, '900.00')
        paper = self.paper(status=S.ACCEPTED, accepted_at=accepted_at)
        invoice = fees.charge_publication(paper, actor=self.chief)
        self.assertEqual((invoice.amount, invoice.fee_rule), (Decimal('250.00'), older))

    def test_issue_by_hand_refuses_negative_amounts_and_currencies_without_rate(self):
        paper = self.accepted()
        paper.fee_invoices.all().delete()
        with self.assertRaises(ValidationError):
            fees.issue_by_hand(
                paper, fee_type=Invoice.FeeType.PUBLICATION_APC, amount=Decimal('-10.00'), currency='USD',
                actor=self.finance,
            )
        with override_settings(PAYSTACK_CHARGE_CURRENCY='KES', PAYSTACK_FX_RATES={'USD:KES': '129'}):
            with self.assertRaises(ValidationError):
                fees.issue_by_hand(
                    paper, fee_type=Invoice.FeeType.PUBLICATION_APC, amount=Decimal('50.00'), currency='EUR',
                    actor=self.finance,
                )
            created = fees.issue_by_hand(
                paper, fee_type=Invoice.FeeType.PUBLICATION_APC, amount=Decimal('50.00'), currency='usd',
                actor=self.finance,
            )
        self.assertEqual((created.amount, created.currency), (Decimal('50.00'), 'USD'))

    def test_a_free_rule_leaves_a_settled_record_and_holds_nothing(self):
        approved_rule(PUBLICATION, self.journal, '0.00')
        paper = self.accepted()
        self.assertEqual(paper.fee_invoices.get().status, Invoice.Status.WAIVED)
        self.assertFalse(fees.publication_is_held(paper))

    def test_no_rule_charges_nothing(self):
        close(self.rule, self.finance, reason='Free for now')
        paper = self.accepted()
        self.assertFalse(paper.fee_invoices.exists())
        self.assertFalse(fees.publication_is_held(paper))

    def test_papers_and_invoices_from_before_fee_rules_go_on_as_they_were(self):
        paper = self.paper(status=S.PROOF_REVIEW, set_fees_apply=False)
        Invoice.objects.create(manuscript=paper, amount=Decimal('99.00'))
        self.assertFalse(fees.publication_is_held(paper))
        transition_manuscript_status(paper, S.PUBLISHED)
        waiting = self.paper(set_fees_apply=False)
        finish_review(waiting)
        finish_review(waiting)
        transition_manuscript_status(waiting, S.ACCEPTED, actor=self.chief)
        self.assertFalse(waiting.fee_invoices.exists())

    def test_a_rejected_paper_pays_no_publication_fee(self):
        paper = self.paper()
        transition_manuscript_status(paper, S.REJECTED, actor=self.chief)
        self.assertFalse(paper.fee_invoices.exists())
        with self.assertRaises(ValidationError):
            fees.issue_by_hand(
                paper, fee_type=Invoice.FeeType.PUBLICATION_APC, amount=Decimal('10'), currency='USD', actor=self.finance
            )

    def test_a_waiver_needs_a_reason_and_another_person(self):
        invoice = self.accepted().fee_invoices.get()
        with self.assertRaises(ValidationError):
            fees.waive(invoice, reason='', actor=self.finance)
        with self.assertRaises(PermissionDenied):
            fees.waive(invoice, reason='I would like that', actor=self.author)
        fees.waive(invoice, reason='Hardship waiver', actor=self.finance)
        self.assertTrue(AuditEvent.objects.filter(action='publishing.fee.waived', actor=self.finance).exists())


class PaperPaymentTests(PaperCase):
    def setUp(self):
        super().setUp()
        approved_rule(PUBLICATION, self.journal, '100.00')
        self.paper_ = self.accepted()
        self.invoice = self.paper_.fee_invoices.get()
        self.invoice.paystack_reference = 'PUB-PAY-1'
        self.invoice.save()

    def issues(self):
        return list(PaymentIssue.objects.values_list('kind', 'reference'))

    def test_payment_and_a_repeated_webhook(self):
        self.assertTrue(handle_charge_event(event('PUB-PAY-1', 10000))[0])
        self.assertTrue(handle_charge_event(event('PUB-PAY-1', 10000))[0])
        self.invoice.refresh_from_db()
        self.assertEqual(
            (self.invoice.status, self.invoice.paid_amount, self.invoice.paid_currency), ('paid', Decimal('100.00'), 'USD')
        )
        self.assertEqual(self.issues(), [])
        self.assertFalse(fees.publication_is_held(self.paper_))

    def test_a_part_or_another_currency_does_not_settle_the_fee(self):
        self.assertFalse(handle_charge_event(event('PUB-PAY-1', 4000))[0])
        self.assertFalse(handle_charge_event(event('PUB-PAY-1', 10000, currency='XOF'))[0])
        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.status, 'unpaid')
        self.assertTrue(fees.publication_is_held(self.paper_))
        self.assertEqual(self.issues(), [('mismatch', 'PUB-PAY-1')])

    @override_settings(PAYSTACK_CHARGE_CURRENCY='KES', PAYSTACK_FX_RATES={'USD:KES': '130'})
    def test_the_exchange_rate_of_the_checkout_is_saved(self):
        charge = event(
            'PUB-PAY-1', 1290000, currency='KES', priced_currency='USD', charge_currency='KES', fx_rate='129.00'
        )
        with mock.patch('payments.paystack.fx_rate', return_value=Decimal('130')):
            self.assertTrue(handle_charge_event(charge)[0])
        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.exchange_rate, Decimal('129'))
        self.assertEqual((self.invoice.paid_amount, self.invoice.paid_currency), (Decimal('12900.00'), 'KES'))

    def test_a_second_payment_and_too_much_money_go_to_finance(self):
        handle_charge_event(event('PUB-PAY-1', 12500))
        ok, _ = handle_charge_event(event('PUB-PAY-0', 10000, invoice_number=self.invoice.invoice_number))
        self.assertTrue(ok)
        self.assertCountEqual(self.issues(), [('overpaid', 'PUB-PAY-1'), ('duplicate', 'PUB-PAY-0')])
        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.external_reference, 'PUB-PAY-1')

    def test_a_late_payment_of_a_waived_invoice_goes_to_finance(self):
        fees.waive(self.invoice, reason='Hardship waiver', actor=self.finance)
        self.assertTrue(handle_charge_event(event('PUB-PAY-1', 10000))[0])
        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.status, 'waived')
        self.assertEqual(self.issues(), [('late', 'PUB-PAY-1')])

    def test_a_second_payment_stays_open_until_all_of_it_went_back(self):
        handle_charge_event(event('PUB-PAY-1', 10000))
        handle_charge_event(event('PUB-PAY-0', 10000, invoice_number=self.invoice.invoice_number))
        still_open = PaymentIssue.objects.filter(kind='duplicate', resolved_at__isnull=True)
        for minor, left in ((3000, True), (7000, False)):
            handle_charge_event(event(
                'PUB-PAY-0', minor, name='refund.processed', invoice_number=self.invoice.invoice_number,
            ))
            self.assertEqual(still_open.exists(), left)
        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.status, 'paid')

    def test_a_payment_for_an_invoice_settled_without_a_reference_is_reported(self):
        PublishingFeeInvoice.objects.filter(pk=self.invoice.pk).update(status='paid')
        self.assertTrue(handle_charge_event(event('PUB-PAY-1', 10000))[0])
        self.assertEqual(self.issues(), [('duplicate', 'PUB-PAY-1')])

    def test_a_refund_after_publishing_leaves_the_article_public(self):
        handle_charge_event(event('PUB-PAY-1', 10000))
        make_publication(self.paper_)
        handle_charge_event(event('PUB-PAY-1', 5000, name='refund.processed'))
        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.status, 'paid')  # Only a part came back.
        handle_charge_event(event('PUB-PAY-1', 5000, name='refund.processed'))  # The same message again.
        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.status, 'paid')
        handle_charge_event(event('PUB-PAY-1', 4999, name='refund.processed'))
        handle_charge_event(event('PUB-PAY-1', 1, name='refund.processed'))
        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.status, 'refunded')
        self.assertFalse(PaymentIssue.objects.filter(kind='partly_refunded', resolved_at__isnull=True).exists())
        self.assertTrue(PublicationRecord.objects.get(manuscript=self.paper_).is_published)

    def test_a_refund_before_publishing_puts_the_paper_on_hold_again(self):
        handle_charge_event(event('PUB-PAY-1', 10000))
        handle_charge_event(event('PUB-PAY-1', 10000, name='refund.processed'))
        self.assertTrue(fees.publication_is_held(self.paper_))

    def test_a_refund_that_arrives_before_the_payment(self):
        handle_charge_event(event('PUB-PAY-1', 10000, name='refund.processed'))
        handle_charge_event(event('PUB-PAY-1', 10000))
        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.status, 'unpaid')

    def test_two_refund_clicks_send_the_money_back_once(self):
        handle_charge_event(event('PUB-PAY-1', 10000))
        with mock.patch('publishing.services.fees.refund_payment') as refund_payment:
            refund_payment.return_value = mock.Mock(ok=True, refund_reference='RFD-1', mode='paystack')
            fees.refund(self.invoice, reason='Asked by the author', actor=self.finance)
            with self.assertRaises(ValidationError):
                fees.refund(self.invoice, reason='Asked by the author', actor=self.finance)
        self.assertEqual(refund_payment.call_count, 1)

    def test_a_full_discount_settles_the_invoice(self):
        from payments.models import DiscountCode

        DiscountCode.objects.create(code='FREEPAPER', percent_off=100)
        ok, message = apply_discount_code(self.invoice, 'FREEPAPER', payer_user=self.author)
        self.assertTrue(ok, message)
        self.assertFalse(fees.publication_is_held(self.paper_))
        self.invoice.refresh_from_db()
        self.assertEqual((self.invoice.status, self.invoice.charged_amount), ('waived', Decimal('100.00')))

    def test_older_fee_webhook_recognises_known_payment_after_refund(self):
        import hashlib
        import hmac
        import json

        from publishing.services.lifecycle import verify_and_record_fee_webhook

        secret = 'test-publishing-webhook-secret'

        def send(payload):
            body = json.dumps(payload).encode('utf-8')
            sig = hmac.new(secret.encode('utf-8'), body, hashlib.sha256).hexdigest()
            return verify_and_record_fee_webhook(body, sig, secret)

        invoice, dup, _ = send({
            'event_id': 'pub-evt-1', 'invoice_number': self.invoice.invoice_number,
            'event_type': 'payment.succeeded', 'external_reference': 'EXT-REF-1',
            'amount': '100.00', 'currency': 'USD',
        })
        self.assertEqual((invoice.pk, dup), (self.invoice.pk, False))
        invoice, dup, _ = send({
            'event_id': 'pub-evt-2', 'invoice_number': self.invoice.invoice_number,
            'event_type': 'payment.refunded', 'external_reference': 'EXT-REF-1',
            'refund_reason': 'Requested',
        })
        self.assertEqual((invoice.status, dup), (Invoice.Status.REFUNDED, False))
        invoice, dup, _ = send({
            'event_id': 'pub-evt-3', 'invoice_number': self.invoice.invoice_number,
            'event_type': 'payment.succeeded', 'external_reference': 'EXT-REF-1',
            'amount': '100.00', 'currency': 'USD',
        })
        self.assertEqual((invoice.pk, dup, invoice.status), (self.invoice.pk, True, Invoice.Status.REFUNDED))
        self.assertEqual(self.issues(), [])
        invoice, dup, _ = send({
            'event_id': 'pub-evt-4', 'invoice_number': self.invoice.invoice_number,
            'event_type': 'payment.succeeded', 'external_reference': 'EXT-REF-OTHER',
            'amount': '100.00', 'currency': 'USD',
        })
        self.assertEqual((invoice, dup), (None, False))
        self.assertEqual(self.issues(), [('late', 'EXT-REF-OTHER')])

    def test_older_fee_webhook_leaves_doubtful_messages_to_finance(self):
        import hashlib
        import hmac
        import json

        from publishing.services.lifecycle import verify_and_record_fee_webhook

        def send(event_id, event_type, **extra):
            body = json.dumps({
                'event_id': event_id, 'invoice_number': self.invoice.invoice_number, 'event_type': event_type, **extra,
            }).encode('utf-8')
            invoice, _, _ = verify_and_record_fee_webhook(body, hmac.new(b'key', body, hashlib.sha256).hexdigest(), 'key')
            self.invoice.refresh_from_db()
            return invoice is not None, self.invoice.status

        paid = {'external_reference': 'EXT-1'}
        self.assertEqual(send('e1', 'payment.succeeded', **paid), (False, Invoice.Status.UNPAID), 'No amount.')
        self.assertEqual(send('e2', 'payment.succeeded', amount='100.00', **paid), (True, Invoice.Status.PAID))
        for event_id, extra in (
            ('e3', {'external_reference': 'EXT-2', 'amount': '100.00'}), ('e4', {}), ('e5', {**paid, 'amount': '40.00'}),
            ('e6', {**paid, 'amount': '60.00'}),
        ):
            with self.subTest(event_id):
                self.assertEqual(send(event_id, 'payment.refunded', **extra), (False, Invoice.Status.PAID))
        self.assertCountEqual(self.issues(), [
            ('mismatch', 'EXT-1'), ('refund_first', 'EXT-2'), ('refund_first', 'e4'), ('partly_refunded', 'e5'),
            ('partly_refunded', 'e6'),
        ])
        self.assertEqual(send('e7', 'refunded', amount='100.00', **paid), (True, Invoice.Status.REFUNDED))

    def test_older_fee_webhook_compares_a_refund_with_what_was_paid_in_another_currency(self):
        from payments.settlement import Fee, why_not_refunded

        fee = Fee('publishing', 'INV-1', 'paid', Decimal('100'), 'USD', 'REF', Decimal('12900'), 'KES')
        for amount, currency, whole in (
            ('12900', 'KES', True), ('12900', '', True), ('100', 'USD', True), ('100', 'KES', False), ('100', '', False),
            (None, '', True),
        ):
            with self.subTest(amount=amount, currency=currency):
                why = why_not_refunded(fee, reference='REF', event_id='e', amount=amount, currency=currency)
                self.assertEqual(not why, whole)


class SubmissionFeeTests(PaperCase):
    def setUp(self):
        super().setUp()
        self.rule = approved_rule(SUBMISSION, self.journal, '15.00')

    def held(self):
        paper = make_manuscript(self.journal, self.author, status=S.DRAFT, submission_held=True, submitted_at=timezone.now())
        ManuscriptVersion.objects.create(manuscript=paper, version_number=1, manuscript_file='x.docx')
        invoice = fees.charge_submission(paper, fees.journal_fees(self.journal).submission, actor=self.author)
        return paper, invoice

    def test_editors_do_not_see_a_waiting_paper(self):
        from accounts.access import allowed
        from publishing.access_rules import HANDLE_PAPER

        paper, _ = self.held()
        for person in (self.chief, self.editor):
            self.assertNotIn(paper, allowed(person, HANDLE_PAPER, Manuscript.objects.all()))
            self.client.force_login(person)
            self.assertNotContains(self.client.get(reverse('publishing:editorial_desk')), paper.manuscript_number)
            url = reverse('publishing:editorial_manage', args=[paper.manuscript_number])
            self.assertIn(self.client.get(url).status_code, (403, 404))

    def test_the_checks_start_when_the_fee_is_paid(self):
        paper, invoice = self.held()
        with self.assertRaises(ValidationError):
            transition_manuscript_status(paper, S.SUBMITTED, actor=self.author)
        invoice.paystack_reference = 'PUB-PAY-S'
        invoice.save()
        with mock.patch('publishing.services.fees._start_checks') as start, self.captureOnCommitCallbacks(execute=True):
            handle_charge_event(event('PUB-PAY-S', 1500))
            handle_charge_event(event('PUB-PAY-S', 1500))
        self.assertEqual(start.call_count, 1)
        paper.refresh_from_db()
        self.assertEqual((paper.status, paper.submission_held), (S.SUBMITTED, False))
        self.assertEqual(paper.versions.get().created_at, paper.submitted_at)

    def test_a_waiver_releases_the_paper_too(self):
        paper, invoice = self.held()
        fees.waive(invoice, reason='Hardship waiver', actor=self.finance)
        paper.refresh_from_db()
        self.assertEqual(paper.status, S.SUBMITTED)

    def test_withdrawing_a_waiting_paper_cancels_the_invoice(self):
        paper, invoice = self.held()
        transition_manuscript_status(paper, S.WITHDRAWN, actor=self.author)
        invoice.refresh_from_db()
        self.assertEqual(invoice.status, Invoice.Status.VOID)

    def test_withdrawing_a_waiting_paper_gives_its_discount_code_back(self):
        from payments.models import DiscountCode

        code = DiscountCode.objects.create(code='PAPER25', percent_off=25, max_uses=1, one_use_per_person=True)
        paper, invoice = self.held()
        self.assertTrue(apply_discount_code(invoice, 'PAPER25', payer_user=self.author)[0])
        code.refresh_from_db()
        self.assertEqual(code.times_used, 1)
        transition_manuscript_status(paper, S.WITHDRAWN, actor=self.author)
        code.refresh_from_db()
        self.assertEqual(code.times_used, 0)
        self.assertFalse(events_visible_to(self.editor).filter(action='payments.discount_code.released').exists())
        self.assertTrue(events_visible_to(self.finance).filter(action='payments.discount_code.released').exists())
        _paper2, invoice2 = self.held()
        self.assertTrue(apply_discount_code(invoice2, 'PAPER25', payer_user=self.author)[0])

    def test_sending_twice_makes_one_invoice(self):
        paper, invoice = self.held()
        self.assertEqual(fees.charge_submission(paper, fees.journal_fees(self.journal).submission, actor=self.author), invoice)
        self.assertEqual(paper.fee_invoices.count(), 1)

    def test_the_author_sees_the_fee_first_and_pays_on_the_page_of_the_paper(self):
        self.client.force_login(self.author)
        self.assertContains(self.client.get(reverse('publishing:submit_manuscript')), 'USD 15.00 to send a paper')
        paper, invoice = self.held()
        page = self.client.get(reverse('publishing:manuscript_detail', args=[paper.manuscript_number]))
        self.assertContains(page, 'Waiting for the submission fee')
        self.assertContains(page, invoice.invoice_number)
        self.assertContains(self.client.get(reverse('publishing:author_dashboard')), 'Waiting for the submission fee')

    def test_the_journal_page_shows_the_real_fees(self):
        url = reverse('publishing:journal_detail', args=[self.journal.slug])
        page = self.client.get(url)
        self.assertContains(page, 'Submission fee: USD 15.00')
        self.assertNotContains(page, 'No submission or publication fee is set')
        close(self.rule, self.finance, reason='Free for now')
        self.assertContains(self.client.get(url), 'No submission or publication fee is set')


class EditorInFinanceTests(PaperCase):
    """Someone who is an editor and works in finance does not learn who paid for a paper they still handle."""

    def setUp(self):
        super().setUp()
        self.both = make_finance()
        grant(self.both, EDITOR, self.journal)
        grant(self.both, ADMINISTRATOR, self.journal)
        self.open, self.done = self.paper(), self.paper(status=S.ACCEPTED)
        for paper in (self.open, self.done):
            paper.invoice = Invoice.objects.create(manuscript=paper, amount=Decimal('99.00'))
            PaymentIssue.objects.create(
                flow='publishing', kind='late', record=paper.invoice.invoice_number, reference=f'REF-{paper.pk}',
                amount=99, currency='USD', detail='Paid late',
            )

    def test_every_finance_page(self):
        traces = (self.open.invoice.invoice_number, self.open.manuscript_number, f'REF-{self.open.pk}', self.author.email)
        for name in ('fee_rules', 'application_fees', 'issues', 'finance_overview', 'finance_ledger_csv'):
            self.client.force_login(self.both)
            page = self.client.get(reverse(f'payments:{name}'))
            self.assertEqual(page.status_code, 200, name)
            for trace in traces if name not in ('finance_overview', 'finance_ledger_csv') else traces[:3]:
                self.assertNotIn(trace, page.content.decode(), name)
        page = self.client.get(reverse('payments:issues'))
        self.assertContains(page, 'papers you still work on are left out')
        self.assertContains(page, self.done.invoice.invoice_number)
        self.client.force_login(self.finance)
        self.assertContains(self.client.get(reverse('payments:issues')), self.open.invoice.invoice_number)

    def test_the_audit_log_for_the_editor_and_for_a_reviewer(self):
        issue = record_issue(
            flow='publishing', kind='overpaid', record=self.open.invoice.invoice_number, reference='REF-2', amount=1,
            currency='USD',
        )
        reviewer = make_user()
        finish_review(self.open, reviewer)
        events = AuditEvent.objects.filter(action='payments.issue.recorded', resource_id=str(issue.pk))
        for person, sees in ((self.both, False), (reviewer, False), (self.finance, True)):
            self.assertEqual(events_visible_to(person).filter(pk__in=events.values('pk')).exists(), sees)

    def test_the_waiver_page_and_closing_a_case(self):
        self.client.force_login(self.both)
        url = reverse('publishing:admin_dashboard')
        page = self.client.get(url)
        self.assertNotContains(page, self.open.invoice.invoice_number)
        self.assertContains(page, self.done.invoice.invoice_number)
        for action in ('waive_fee_invoice', 'record_fee_payment', 'refund_fee_invoice'):
            data = {'action': action, 'invoice_id': self.open.invoice.pk, 'waiver_reason': 'A good reason',
                    'payment_reference': 'B-1', 'refund_reason': 'A good reason'}
            self.assertEqual(self.client.post(url, data).status_code, 404, action)
        case = PaymentIssue.objects.get(record=self.open.invoice.invoice_number)
        answer = self.client.post(reverse('payments:issues'), {'issue': case.pk, 'resolution': 'Done'})
        self.assertEqual(answer.status_code, 404)


class EnoughReviewsTests(PaperCase):
    REASON = 'The second reviewer fell ill and the first review is thorough.'

    def decide(self, paper, decision='accept', person=None, **extra):
        self.client.force_login(person or self.editor)
        url = reverse('publishing:editorial_manage', args=[paper.manuscript_number])
        data = {
            'action': 'record_decision', 'decision': decision, 'decision_letter': 'Letter', 'seen_status': paper.status,
        }
        response = self.client.post(url, {**data, **extra}, follow=True)
        paper.refresh_from_db()
        return response

    def test_accepting_needs_the_number_of_reviews_of_the_journal(self):
        paper = self.paper()
        finish_review(paper)
        page = self.decide(paper)
        self.assertEqual(paper.status, S.UNDER_REVIEW)
        self.assertContains(page, 'needs 2 completed reviews')
        self.assertFalse(paper.editorial_decisions.exists())
        finish_review(paper)
        self.decide(paper)
        self.assertEqual(paper.status, S.ACCEPTED)

    def test_what_does_not_count(self):
        paper = self.paper()
        same = make_user()
        finish_review(paper, same)
        finish_review(paper, same, round_number=2)
        finish_review(paper, status=PeerReview.Status.ACCEPTED, completed_at=None)
        finish_review(paper, recommendation=PeerReview.Recommendation.PENDING)
        finish_review(paper, coi_confirmed_none=False)
        finish_review(paper, self.author)
        co_author = make_user('co@example.org')
        ManuscriptAuthor.objects.create(
            manuscript=paper, order=1, full_name='Co', affiliation='X', city='Y', country='Z', email='CO@example.org'
        )
        finish_review(paper, co_author)
        finish_review(paper, self.editor)
        self.assertEqual(review_rules.completed_reviews(paper, deciding_editor=self.editor), 1)

    def test_someone_who_denies_being_an_author_counts_only_when_a_chief_agrees(self):
        paper, reviewer = self.paper(), make_user()
        row = ManuscriptAuthor.objects.create(
            manuscript=paper, order=1, full_name='Listed', affiliation='X', city='Y', country='Z', email=reviewer.email
        )
        finish_review(paper, reviewer)
        self.assertEqual(review_rules.completed_reviews(paper), 0)
        row.denied_at = timezone.now()
        row.save()
        self.assertEqual(review_rules.completed_reviews(paper), 0)
        row.denial_accepted_at = timezone.now()
        row.save()
        self.assertEqual(review_rules.completed_reviews(paper), 1)

    def test_a_page_opened_before_the_decision_records_nothing(self):
        paper = self.paper()
        self.decide(paper, seen_status=S.EDITORIAL_ASSESSMENT, decision='reject')
        self.assertEqual(paper.status, S.UNDER_REVIEW)
        self.assertFalse(paper.editorial_decisions.exists())

    def test_a_desk_rejection_needs_no_review(self):
        paper = self.paper(status=S.EDITORIAL_ASSESSMENT)
        self.decide(paper, 'desk_reject')
        self.assertEqual(paper.status, S.REJECTED)

    def test_an_exception_needs_the_chief_a_reason_and_leaves_a_trace(self):
        paper = self.paper()
        self.decide(paper, review_exception_reason=self.REASON)
        self.assertEqual(paper.status, S.UNDER_REVIEW)
        self.decide(paper, person=self.chief, review_exception_reason='Too short')
        self.assertEqual(paper.status, S.UNDER_REVIEW)
        self.decide(paper, person=self.chief, review_exception_reason=self.REASON)
        self.assertEqual(paper.status, S.ACCEPTED)
        self.assertEqual(paper.editorial_decisions.get().review_exception_reason, self.REASON)
        self.assertTrue(
            AuditEvent.objects.filter(action='publishing.editorial.accepted_with_fewer_reviews', actor=self.chief).exists()
        )

    def test_a_chief_who_wrote_the_paper_and_a_bare_superuser_get_no_exception(self):
        paper = self.paper()
        boss = make_user(is_superuser=True, is_staff=True)
        self.assertFalse(review_rules.may_accept_without_reviews(boss, paper))
        ManuscriptAuthor.objects.create(
            manuscript=paper, order=1, full_name='Chief', affiliation='X', city='Y', country='Z', email=self.chief.email
        )
        self.assertFalse(review_rules.may_accept_without_reviews(self.chief, paper))
        with self.assertRaises(ValidationError):
            transition_manuscript_status(paper, S.ACCEPTED, actor=boss, review_exception_reason=self.REASON)
