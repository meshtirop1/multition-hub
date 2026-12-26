"""The application fee: charged once, hidden from recruiters until it is settled, refunded when we cancel."""

from datetime import timedelta
from decimal import Decimal
from unittest import mock

from django.contrib.auth.models import Permission
from django.core import mail
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError, transaction
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.audit import events_visible_to, log_audit_event
from accounts.models import AuditEvent
from internships.models import (
    ApplicationDocument,
    InternshipApplication,
    InternshipNotification,
    InternshipOpportunity,
    InternshipProfile,
)
from internships.services import fees
from internships.services.payments import apply_discount_code, handle_charge_event
from internships.services.workflows import issue_internship_offer
from multition.testing import make_application, make_internship_setup, make_user
from payments.models import DiscountCode, FeeRule, PaymentIssue
from payments.paystack import ChargeEvent
from payments.tests_fee_rules import approved_rule, make_finance

Status = InternshipApplication.Status
FeeStatus = InternshipApplication.FeeStatus
KIND = FeeRule.Kind.INTERNSHIP_APPLICATION
LOCMEM = {'EMAIL_BACKEND': 'django.core.mail.backends.locmem.EmailBackend'}


def event(reference, minor, *, name='charge.success', currency='USD', **metadata):
    return ChargeEvent(
        event=name, reference=reference, amount_minor=minor, currency=currency, event_id=f'evt-{name}-{reference}-{minor}',
        metadata=metadata,
    )


@override_settings(**LOCMEM)
class ApplicationCase(TestCase):
    def setUp(self):
        _, self.programme, self.position = make_internship_setup()
        self.applicant = make_user(full_name='Hidden Applicant', email_verified_at=timezone.now())
        self.recruiter = make_user()
        InternshipProfile.objects.create(user=self.recruiter, is_recruitment_officer=True, is_coordinator=True)
        self.position.assigned_recruitment_officer = self.recruiter
        self.position.save()
        self.finance = make_finance()
        self.apply_url = reverse('internships:opportunity_apply', args=[self.position.slug])

    def send(self, person=None, **extra):
        person = person or self.applicant
        self.client.force_login(person)
        data = {
            'save_mode': 'submit', 'full_legal_name': person.full_name, 'email': person.email, 'institution': 'KU',
            'time_zone': 'Africa/Nairobi', 'technical_skills': 'Python', 'motivation_statement': 'I want to learn.',
            'preferred_category': 'hybrid',
            'cv_file': SimpleUploadedFile('cv.pdf', b'%PDF-1.4 cv', content_type='application/pdf'), **extra,
        }
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(self.apply_url, data)
        self.assertEqual(response.status_code, 302)
        return response

    def waiting(self, person=None):
        self.send(person)
        return InternshipApplication.objects.filter(applicant=person or self.applicant).latest('created_at')

    def pay(self, app, reference='IMS-PAY-1', minor=1000, **extra):
        InternshipApplication.objects.filter(pk=app.pk).update(paystack_reference=reference)
        with self.captureOnCommitCallbacks(execute=True):
            answer = handle_charge_event(event(reference, minor, **extra))
        app.refresh_from_db()
        return answer


class ChargingTests(ApplicationCase):
    def test_sending_charges_once_and_later_rules_do_not_touch_it(self):
        rule = approved_rule(KIND, self.programme, '25.00')
        app = self.waiting()
        self.assertEqual((app.status, app.fee_status), (Status.AWAITING_PAYMENT, FeeStatus.UNPAID))
        self.assertEqual((app.fee_amount, app.fee_charged_amount, app.fee_rule), (25, 25, rule))
        self.assertIsNone(app.submitted_at)
        self.assertTrue(AuditEvent.objects.filter(action='internships.fee.charged').exists())
        approved_rule(KIND, self.programme, '99.00')
        self.send()  # A second click.
        self.assertEqual(InternshipApplication.objects.count(), 1)
        app.refresh_from_db()
        self.assertEqual(app.fee_amount, Decimal('25.00'))

    def test_the_page_says_the_price_and_the_refund_rule_before_payment(self):
        approved_rule(KIND, self.programme, '25.00')
        self.client.force_login(self.applicant)
        page = self.client.get(self.apply_url)
        self.assertContains(page, 'USD 25.00')
        self.assertContains(page, 'refunded if you are not chosen')
        self.assertContains(page, 'We refund it if Multition cancels the position')
        app = self.waiting()
        page = self.client.get(reverse('internships:applicant_application_detail', args=[app.application_number]))
        self.assertContains(page, 'We refund it if Multition cancels the position')

    def test_the_database_refuses_two_waiting_applications(self):
        app = self.waiting()
        with self.assertRaises(IntegrityError), transaction.atomic():
            make_application(self.position, self.applicant, status=Status.AWAITING_PAYMENT)
        self.assertEqual(InternshipApplication.objects.get().pk, app.pk)

    def test_a_free_position_goes_to_recruiters_at_once_with_a_record(self):
        rule = approved_rule(KIND, self.position, '0.00')
        app = self.waiting()
        self.assertEqual((app.status, app.fee_status, app.fee_rule), (Status.SUBMITTED, FeeStatus.WAIVED, rule))
        self.assertTrue(app.fee_waiver_reason)
        self.assertTrue(InternshipNotification.objects.filter(recipient=self.recruiter).exists())

    def test_a_full_discount_hands_the_application_over(self):
        app = self.waiting()
        DiscountCode.objects.create(code='FREEINTERN', percent_off=100)
        self.assertTrue(apply_discount_code(app, 'FREEINTERN')[0])
        self.assertEqual((app.status, app.fee_status), (Status.SUBMITTED, FeeStatus.WAIVED))
        self.assertEqual(app.fee_charged_amount, Decimal('10.00'))

    def test_applying_again_is_covered_by_the_fee_already_paid(self):
        app = self.waiting()
        self.pay(app)
        app.status = Status.WITHDRAWN
        app.save()
        again = self.waiting()
        self.assertNotEqual(again.pk, app.pk)
        self.assertEqual((again.status, again.fee_status), (Status.SUBMITTED, FeeStatus.WAIVED))
        self.assertIn(app.application_number, again.fee_waiver_reason)


class HiddenFromRecruitersTests(ApplicationCase):
    def setUp(self):
        super().setUp()
        mail.outbox.clear()
        self.app = self.waiting()
        self.traces = (self.app.application_number, 'Hidden Applicant', self.applicant.email)

    def as_recruiter(self):
        # A clean browser: the messages shown to the applicant wait in a cookie.
        self.client.logout()
        self.client.force_login(self.recruiter)

    def assertHidden(self, response, where):
        body = response.content.decode(errors='ignore')
        for trace in self.traces:
            self.assertNotIn(trace, body, where)

    def test_no_message_reaches_the_recruiter(self):
        self.assertFalse(InternshipNotification.objects.filter(recipient=self.recruiter).exists())
        self.assertNotIn(self.recruiter.email, [address for message in mail.outbox for address in message.to])
        self.assertIn(self.applicant.email, [address for message in mail.outbox for address in message.to])

    def test_lists_filters_counts_and_exports(self):
        self.as_recruiter()
        dashboard = reverse('internships:recruitment_dashboard')
        for query in ({}, {'status': 'awaiting_payment'}, {'fee_status': 'unpaid'}, {'opportunity': self.position.pk}):
            page = self.client.get(dashboard, query)
            self.assertHidden(page, query)
            self.assertEqual([row.app_count for row in page.context['opportunities']], [0])
        self.assertNotContains(self.client.get(dashboard), 'Waiting for the application fee')
        page = self.client.get(reverse('internships:admin_dashboard'))
        self.assertHidden(page, 'coordinator dashboard')
        self.assertEqual(page.context['kpis']['total_applications'], 0)
        export = self.client.get(reverse('internships:admin_export', args=['applications', 'csv']))
        self.assertHidden(export, 'export')

    def test_addresses_and_documents(self):
        document = ApplicationDocument.objects.get(application=self.app)
        self.as_recruiter()
        for url in (
            reverse('internships:recruitment_application_review', args=[self.app.application_number]),
            reverse('internships:applicant_application_detail', args=[self.app.application_number]),
            reverse('internships:download_application_doc', args=[document.pk]),
        ):
            self.assertEqual(self.client.get(url).status_code, 404, url)
        self.client.force_login(self.applicant)
        self.assertEqual(
            self.client.get(reverse('internships:download_application_doc', args=[document.pk])).status_code, 200
        )

    def test_admin_pages(self):
        self.recruiter.is_staff = True
        self.recruiter.save()
        self.recruiter.user_permissions.set(Permission.objects.filter(content_type__app_label='internships'))
        self.as_recruiter()
        base = 'admin:internships_internshipapplication'
        self.assertHidden(self.client.get(reverse(f'{base}_changelist'), {'q': self.applicant.email[:-1]}), 'search')
        self.assertHidden(self.client.get(reverse(f'{base}_change', args=[self.app.pk]), follow=True), 'record')
        for model in ('applicationreview', 'interviewschedule', 'internshipoffer', 'internshipenrollment'):
            page = self.client.get(reverse(f'admin:internships_{model}_add'))
            self.assertEqual(page.status_code, 200)
            self.assertNotContains(page, self.app.application_number, msg_prefix=model)
        self.assertHidden(self.client.get(reverse('admin:internships_internshipnotification_changelist')), 'messages')
        url = reverse('admin:internships_internshipopportunity_delete', args=[self.position.pk])
        self.assertEqual(self.client.get(url).status_code, 403)

    def test_the_audit_log(self):
        self.assertTrue(events_visible_to(self.finance).filter(resource_id=self.app.application_number).exists())
        self.assertFalse(events_visible_to(self.recruiter).filter(resource_id=self.app.application_number).exists())
        self.pay(self.app)
        self.assertTrue(events_visible_to(self.recruiter).filter(resource_id=self.app.application_number).exists())

    def test_the_audit_log_hides_payment_events_of_waiting_applications(self):
        from payments.issues import record_issue

        DiscountCode.objects.create(code='HALFWAIT', percent_off=50)
        self.assertTrue(apply_discount_code(self.app, 'HALFWAIT')[0])
        record_issue(
            flow='internships', kind='mismatch', record=self.app.application_number, reference='IMS-PAY-BAD',
            amount=Decimal('1.00'), currency='USD', detail='Wrong amount',
        )
        log_audit_event(
            action='payments.refund.failed', resource_type='payment', resource_id=self.app.application_number,
            metadata={'flow': 'internships'},
        )
        payment_events = AuditEvent.objects.filter(
            action__in=('payments.discount_code.redeemed', 'payments.issue.recorded', 'payments.refund.failed')
        )
        self.assertEqual(payment_events.count(), 3)
        self.assertEqual(events_visible_to(self.finance).filter(pk__in=payment_events.values('pk')).count(), 3)
        self.assertEqual(events_visible_to(self.recruiter).filter(pk__in=payment_events.values('pk')).count(), 0)
        self.pay(self.app, minor=500)
        self.assertEqual(events_visible_to(self.recruiter).filter(pk__in=payment_events.values('pk')).count(), 3)

    def test_it_cannot_move_forward(self):
        self.as_recruiter()
        url = reverse('internships:recruitment_application_review', args=[self.app.application_number])
        self.assertEqual(self.client.post(url, {'action': 'update_pipeline_status', 'status': 'shortlisted'}).status_code, 404)
        self.app.status = Status.SHORTLISTED
        with self.assertRaises(ValidationError):
            self.app.save()
        self.app.refresh_from_db()
        with self.assertRaises(ValidationError):
            issue_internship_offer(
                application=self.app, department=self.position.department, supervisor=None, work_arrangement='remote',
                start_date=None, end_date=None, compensation_summary='', terms_and_conditions='',
                acceptance_deadline=None, issued_by=self.recruiter,
            )

    def test_a_withdrawn_unpaid_application_stays_hidden(self):
        self.client.force_login(self.applicant)
        self.client.post(
            reverse('internships:applicant_application_detail', args=[self.app.application_number]),
            {'action': 'withdraw_application'},
        )
        self.app.refresh_from_db()
        self.assertEqual(self.app.status, Status.WITHDRAWN)
        self.as_recruiter()
        self.assertHidden(self.client.get(reverse('internships:recruitment_dashboard')), 'withdrawn')

    def test_the_recruiter_gets_it_after_payment(self):
        self.assertTrue(self.pay(self.app)[0])
        self.assertEqual(self.app.status, Status.SUBMITTED)
        self.assertIsNotNone(self.app.submitted_at)
        self.assertEqual(
            InternshipNotification.objects.filter(recipient=self.recruiter, event_type='new_application_officer').count(), 1
        )
        self.as_recruiter()
        self.assertContains(self.client.get(reverse('internships:recruitment_dashboard')), self.app.application_number)

    def test_an_unpaid_application_from_before_stays_visible_and_moves_on(self):
        old = make_application(self.position, make_user())
        self.as_recruiter()
        self.assertContains(self.client.get(reverse('internships:recruitment_dashboard')), old.application_number)
        url = reverse('internships:recruitment_application_review', args=[old.application_number])
        self.client.post(url, {'action': 'update_pipeline_status', 'status': 'shortlisted'})
        old.refresh_from_db()
        self.assertEqual(old.status, Status.SHORTLISTED)


class ApplicationPaymentTests(ApplicationCase):
    def setUp(self):
        super().setUp()
        self.app = self.waiting()

    def issues(self):
        return list(PaymentIssue.objects.values_list('kind', 'reference'))

    def test_a_repeated_webhook_changes_nothing(self):
        self.pay(self.app)
        first = self.app.submitted_at
        self.assertTrue(self.pay(self.app)[0])
        self.assertEqual((self.app.submitted_at, self.issues()), (first, []))
        self.assertEqual((self.app.paid_amount, self.app.paid_currency), (Decimal('10.00'), 'USD'))

    def test_a_part_or_another_currency_keeps_it_waiting(self):
        self.assertFalse(self.pay(self.app, minor=500)[0])
        self.assertFalse(self.pay(self.app, reference='IMS-PAY-2', currency='XOF')[0])
        self.assertEqual(self.app.status, Status.AWAITING_PAYMENT)
        self.assertCountEqual(self.issues(), [('mismatch', 'IMS-PAY-1'), ('mismatch', 'IMS-PAY-2')])

    def test_the_first_of_two_checkouts_is_paid(self):
        number = self.app.application_number
        InternshipApplication.objects.update(paystack_reference='IMS-PAY-SECOND')
        ok, _ = handle_charge_event(event('IMS-PAY-FIRST', 1000, application_number=number))
        self.assertTrue(ok)
        handle_charge_event(event('IMS-PAY-SECOND', 1000))
        self.app.refresh_from_db()
        self.assertEqual(self.app.payment_reference, 'IMS-PAY-FIRST')
        self.assertEqual(self.issues(), [('duplicate', 'IMS-PAY-SECOND')])

    def test_a_payment_after_withdrawing_goes_to_finance(self):
        self.app.status = Status.WITHDRAWN
        self.app.save()
        self.assertTrue(self.pay(self.app)[0])
        self.assertEqual((self.app.status, self.app.fee_status), (Status.WITHDRAWN, FeeStatus.UNPAID))
        self.assertEqual(self.issues(), [('late', 'IMS-PAY-1')])

    def test_a_reference_typed_by_the_applicant_settles_nothing(self):
        self.client.force_login(self.applicant)
        url = reverse('internships:applicant_application_detail', args=[self.app.application_number])
        self.client.post(url, {'action': 'submit_payment_reference', 'payment_method': 'Bank', 'payment_reference': 'B-1'})
        self.app.refresh_from_db()
        self.assertEqual((self.app.status, self.app.fee_status), (Status.AWAITING_PAYMENT, FeeStatus.PENDING_VERIFICATION))

    @override_settings(IMS_FEE_WEBHOOK_SECRET='test-webhook-secret')
    def test_older_fee_webhook_recognises_known_payment_after_refund(self):
        import hashlib
        import hmac
        import json

        from internships.services.workflows import verify_and_record_application_fee_webhook

        def send(payload):
            body = json.dumps(payload).encode('utf-8')
            sig = hmac.new(b'test-webhook-secret', body, hashlib.sha256).hexdigest()
            return verify_and_record_application_fee_webhook(body, sig)

        first = send({
            'event_id': 'evt-1', 'application_number': self.app.application_number,
            'event_type': 'payment.succeeded', 'payment_reference': 'GW-REF-1',
            'amount': '10.00', 'currency': 'USD',
        })
        self.assertEqual((first['ok'], first['duplicate']), (True, False))
        refunded = send({
            'event_id': 'evt-2', 'application_number': self.app.application_number,
            'event_type': 'payment.refunded', 'payment_reference': 'GW-REF-1',
        })
        self.assertEqual((refunded['ok'], refunded['fee_status']), (True, FeeStatus.REFUNDED))
        replayed = send({
            'event_id': 'evt-3', 'application_number': self.app.application_number,
            'event_type': 'payment.succeeded', 'payment_reference': 'GW-REF-1',
            'amount': '10.00', 'currency': 'USD',
        })
        self.assertEqual((replayed['ok'], replayed['status_code'], replayed['duplicate']), (True, 200, True))
        self.assertEqual(self.issues(), [])
        other = send({
            'event_id': 'evt-4', 'application_number': self.app.application_number,
            'event_type': 'payment.succeeded', 'payment_reference': 'GW-REF-OTHER',
            'amount': '10.00', 'currency': 'USD',
        })
        self.assertEqual((other['ok'], other['status_code']), (False, 409))
        self.assertEqual(self.issues(), [('late', 'GW-REF-OTHER')])

    @override_settings(IMS_FEE_WEBHOOK_SECRET='test-webhook-secret')
    def test_older_fee_webhook_leaves_doubtful_messages_to_finance(self):
        import hashlib
        import hmac
        import json

        from internships.services.workflows import verify_and_record_application_fee_webhook

        def send(event_id, event_type, **extra):
            body = json.dumps({
                'event_id': event_id, 'application_number': self.app.application_number, 'event_type': event_type, **extra,
            }).encode('utf-8')
            answer = verify_and_record_application_fee_webhook(
                body, hmac.new(b'test-webhook-secret', body, hashlib.sha256).hexdigest()
            )
            self.app.refresh_from_db()
            return answer['ok'], self.app.fee_status

        paid = {'payment_reference': 'GW-1'}
        self.assertEqual(send('e1', 'payment.succeeded', **paid), (False, FeeStatus.UNPAID), 'No amount.')
        self.assertEqual(self.app.status, Status.AWAITING_PAYMENT)
        self.assertEqual(send('e2', 'payment.succeeded', amount='10.00', **paid), (True, FeeStatus.PAID))
        for event_id, extra in (
            ('e3', {'payment_reference': 'GW-2', 'amount': '10.00'}), ('e4', {}), ('e5', {**paid, 'amount': '4.00'}),
            ('e6', {**paid, 'amount': '6.00'}), ('e7', {**paid, 'amount': '10.00', 'currency': 'KES'}),
            ('e8', {**paid, 'amount': 'NaN'}), ('e8', {**paid, 'amount': 'NaN'}),
        ):
            with self.subTest(event_id):
                self.assertEqual(send(event_id, 'payment.refunded', **extra), (False, FeeStatus.PAID))
        self.assertCountEqual(self.issues(), [
            ('mismatch', 'GW-1'), ('refund_first', 'GW-2'), ('refund_first', 'e4'),
            *(('partly_refunded', event_id) for event_id in ('e5', 'e6', 'e7', 'e8')),
        ])
        self.assertEqual(send('e9', 'payment.refunded', amount='10.00', currency='USD', **paid), (True, FeeStatus.REFUNDED))


class FinanceTests(ApplicationCase):
    def setUp(self):
        super().setUp()
        self.app = self.waiting()
        self.url = reverse('payments:application_fees')

    def post(self, person, action, **extra):
        self.client.force_login(person)
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(self.url, {'action': action, 'application': self.app.application_number, **extra})
        self.app.refresh_from_db()
        return response

    def test_finance_confirms_a_transfer(self):
        self.client.force_login(self.finance)
        self.assertContains(self.client.get(self.url), self.app.application_number)
        self.post(self.finance, 'confirm', reference='BANK-77')
        self.assertEqual((self.app.status, self.app.fee_status), (Status.SUBMITTED, FeeStatus.PAID))
        self.assertEqual(self.app.fee_verified_by, self.finance)
        other = self.waiting(make_user(email_verified_at=timezone.now()))
        with self.assertRaises(ValidationError):
            fees.confirm_outside_payment(other, self.finance, reference='BANK-77')

    def test_a_waiver_needs_a_reason(self):
        self.post(self.finance, 'waive', reason='')
        self.assertEqual(self.app.status, Status.AWAITING_PAYMENT)
        self.post(self.finance, 'waive', reason='Hardship, letter seen')
        self.assertEqual((self.app.status, self.app.fee_status), (Status.SUBMITTED, FeeStatus.WAIVED))
        self.assertTrue(AuditEvent.objects.filter(action='internships.fee.waived', actor=self.finance).exists())

    def test_nobody_settles_their_own_fee(self):
        own = make_finance(email_verified_at=timezone.now())
        self.app = self.waiting(own)
        for action in ('confirm', 'waive'):
            self.assertEqual(self.post(own, action, reference='BANK-1', reason='I am worth it').status_code, 403)
        self.assertEqual(self.app.status, Status.AWAITING_PAYMENT)
        self.assertTrue(AuditEvent.objects.filter(action='internships.fee.own_waiver_blocked').exists())

    def test_a_recruiter_cannot_touch_the_fee(self):
        self.assertEqual(self.post(self.recruiter, 'waive', reason='Please let them in').status_code, 403)
        with self.assertRaises(PermissionDenied):
            fees.waive(self.app, self.recruiter, reason='Please let them in')

    def test_the_list_costs_the_same_for_many_rows(self):
        self.client.force_login(self.finance)
        self.client.get(self.url)
        with self.assertNumQueries(FuzzyCount(self, lambda: self.client.get(self.url))):
            self.client.get(self.url)


class FuzzyCount(int):
    """The number of queries of the page with one row, then ten rows are added."""

    def __new__(cls, case, call):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        with CaptureQueriesContext(connection, ) as queries:
            call()
        for _ in range(10):
            make_application(case.position, make_user(), status=Status.AWAITING_PAYMENT, submitted_at=None)
        return super().__new__(cls, len(queries))


class CancelledPositionTests(ApplicationCase):
    def cancel(self):
        self.client.force_login(self.recruiter)
        with mock.patch('internships.tasks.tell_applicants_position_cancelled.delay') as tell:
            from internships.tasks import tell_applicants_position_cancelled

            tell.side_effect = tell_applicants_position_cancelled
            with self.captureOnCommitCallbacks(execute=True):
                self.client.post(
                    reverse('internships:opportunity_edit', args=[self.position.slug]),
                    {'action': 'cancel_position', 'reason': 'The project lost its funding'},
                )
        self.position.refresh_from_db()

    def test_who_gets_a_refund(self):
        unpaid = self.waiting()
        paid = self.waiting(make_user(email_verified_at=timezone.now()))
        self.pay(paid, 'IMS-PAY-P')
        rejected = self.waiting(make_user(email_verified_at=timezone.now()))
        self.pay(rejected, 'IMS-PAY-R')
        rejected.status = Status.REJECTED
        rejected.save()
        self.cancel()
        self.assertEqual(self.position.status, InternshipOpportunity.Status.CANCELLED)
        due = PaymentIssue.objects.filter(kind='refund_due').values_list('record', flat=True)
        self.assertEqual(list(due), [paid.application_number])
        unpaid.refresh_from_db()
        self.assertFalse(unpaid.is_fee_payable)
        self.assertEqual(
            InternshipNotification.objects.filter(event_type='position_cancelled').count(), 2
        )
        # A payment that was on its way comes back as a case for finance.
        self.pay(unpaid, 'IMS-PAY-U')
        self.assertEqual(unpaid.fee_status, FeeStatus.UNPAID)
        self.assertTrue(PaymentIssue.objects.filter(kind='late', record=unpaid.application_number).exists())

        self.client.force_login(self.finance)
        url = reverse('payments:application_fees')
        self.assertContains(self.client.get(url, {'show': 'refund'}), paid.application_number)
        with mock.patch('internships.services.fees.refund_payment') as refund_payment:
            refund_payment.return_value = mock.Mock(ok=True, refund_reference='RFD-1', mode='paystack')
            for _ in range(2):
                self.client.post(url, {'action': 'refund', 'application': paid.application_number, 'reason': 'Cancelled'})
        self.assertEqual(refund_payment.call_count, 1)
        self.assertTrue(refund_payment.call_args.kwargs['paid_via_paystack'])
        paid.refresh_from_db()
        self.assertEqual(paid.fee_status, FeeStatus.REFUNDED)
        self.assertFalse(PaymentIssue.objects.filter(kind='refund_due', resolved_at__isnull=True).exists())

    def test_a_cancelled_position_is_final_and_not_public(self):
        self.cancel()
        self.assertEqual(self.client.get(reverse('internships:opportunities_list')).context['opportunities'], [])
        self.client.post(
            reverse('internships:recruitment_dashboard'),
            {'action': 'set_opportunity_status', 'opportunity_id': self.position.pk, 'status': 'published'},
        )
        self.position.refresh_from_db()
        self.assertEqual(self.position.status, InternshipOpportunity.Status.CANCELLED)
        self.client.logout()
        self.assertEqual(
            self.client.get(reverse('internships:opportunity_detail', args=[self.position.slug])).status_code, 404
        )

    def test_cancelling_needs_a_reason_and_is_not_in_the_status_list(self):
        self.client.force_login(self.recruiter)
        self.client.post(
            reverse('internships:opportunity_edit', args=[self.position.slug]), {'action': 'cancel_position', 'reason': ''}
        )
        self.client.post(
            reverse('internships:recruitment_dashboard'),
            {'action': 'set_opportunity_status', 'opportunity_id': self.position.pk, 'status': 'cancelled'},
        )
        self.position.refresh_from_db()
        self.assertEqual(self.position.status, InternshipOpportunity.Status.PUBLISHED)


class ReminderTests(ApplicationCase):
    def test_a_waiting_application_is_reminded_and_a_closed_one_is_not(self):
        from reminders.engine import internship_rules

        app = self.waiting()
        InternshipApplication.objects.filter(pk=app.pk).update(fee_charged_at=timezone.now() - timedelta(days=3))
        keys = lambda: [reminder.key for reminder in internship_rules(timezone.localdate())]  # noqa: E731
        self.assertEqual(keys(), [f'ims-fee:{app.pk}:d2'])
        InternshipOpportunity.objects.update(status='cancelled')
        self.assertEqual(keys(), [])


class WithdrawTests(ApplicationCase):
    def test_a_draft_cannot_be_withdrawn(self):
        draft = make_application(self.position, self.applicant, status=Status.DRAFT, submitted_at=None)
        url = reverse('internships:applicant_application_detail', args=[draft.application_number])
        self.client.force_login(self.applicant)
        page = self.client.get(url)
        self.assertNotContains(page, 'value="withdraw_application"')
        page = self.client.post(url, {'action': 'withdraw_application'}, follow=True)
        draft.refresh_from_db()
        self.assertEqual(draft.status, Status.DRAFT)
        self.assertContains(page, 'cannot be withdrawn')
        self.assertFalse(AuditEvent.objects.filter(
            action='internships.application.withdrawn', resource_id=draft.application_number
        ).exists())

    def test_withdrawing_checks_status_on_the_locked_row(self):
        from internships.services.workflows import withdraw_application

        app = make_application(self.position, self.applicant, status=Status.SUBMITTED)
        stale = InternshipApplication.objects.get(pk=app.pk)
        InternshipApplication.objects.filter(pk=app.pk).update(status=Status.ACCEPTED)
        self.assertFalse(withdraw_application(stale, actor=self.applicant))
        app.refresh_from_db()
        self.assertEqual(app.status, Status.ACCEPTED)
        self.assertFalse(AuditEvent.objects.filter(
            action='internships.application.withdrawn', resource_id=app.application_number
        ).exists())
