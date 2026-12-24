"""Daily reminder engine: stage-based chasing, de-duplication, dry runs, failure retry and deadline housekeeping."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from unittest import mock

from django.core import mail
from django.test import TestCase, override_settings
from django.utils import timezone

from accounts.role_services import end_grant
from internships.models import InternshipOffer
from multition.testing import grant, make_application, make_internship_setup, make_journal, make_manuscript, make_user
from publishing.models import Manuscript, PeerReview, PublishingFeeInvoice
from publishing.permissions import editors_to_tell
from reminders import engine
from reminders.engine import run_reminders
from reminders.models import ReminderLog
from security_ops.models import DataSubjectRequest

LOCMEM = {'EMAIL_BACKEND': 'django.core.mail.backends.locmem.EmailBackend', 'SITE_BASE_URL': 'https://example.test'}


@override_settings(**LOCMEM)
class ReminderEngineTests(TestCase):
    def setUp(self):
        self.author = make_user('author@uni.ac.ke')
        self.reviewer = make_user('reviewer@hospital.org')
        self.ms = make_manuscript(make_journal('REM'), self.author, status=Manuscript.Status.UNDER_REVIEW)

    def _age(self, model, pk, field, days):
        model.objects.filter(pk=pk).update(**{field: timezone.now() - timedelta(days=days)})

    def test_unanswered_review_invitation_chased_once_per_stage(self):
        review = PeerReview.objects.create(manuscript=self.ms, reviewer=self.reviewer)
        self._age(PeerReview, review.pk, 'assigned_at', 4)

        first = run_reminders()
        second = run_reminders()
        self.assertEqual(first.by_kind.get('review_invitation'), 1)
        self.assertEqual(second.sent, 0)
        self.assertGreaterEqual(second.skipped_already_sent, 1)
        self.assertEqual(len([m for m in mail.outbox if 'review invitation' in m.subject]), 1)

        self._age(PeerReview, review.pk, 'assigned_at', 8)  # next stage
        self.assertEqual(run_reminders().by_kind.get('review_invitation'), 1)

    def test_nobody_is_chased_about_a_paper_that_is_decided(self):
        PeerReview.objects.create(manuscript=self.ms, reviewer=self.reviewer)
        PeerReview.objects.create(
            manuscript=self.ms, reviewer=make_user(), status=PeerReview.Status.ACCEPTED,
            due_date=timezone.localdate() - timedelta(days=8),
        )
        PeerReview.objects.update(assigned_at=timezone.now() - timedelta(days=9))
        Manuscript.objects.update(status=Manuscript.Status.REJECTED)
        kinds = run_reminders().by_kind
        self.assertFalse([kind for kind in kinds if kind.startswith('review')], kinds)

    def test_overdue_review_alerts_editor_at_one_week(self):
        editor = make_user('editor@multitionhealth.com')
        role = grant(editor, 'publishing-editor', self.ms.journal)
        self.ms.assigned_editor = editor
        self.ms.save(update_fields=['assigned_editor'])
        review = PeerReview.objects.create(
            manuscript=self.ms,
            reviewer=self.reviewer,
            status=PeerReview.Status.ACCEPTED,
            due_date=timezone.localdate() - timedelta(days=8),
        )
        run_reminders()
        review.refresh_from_db()
        self.assertIsNotNone(review.reminder_sent_at)
        self.assertTrue(any('Overdue review' in m.subject and editor.email in m.to for m in mail.outbox))
        self.assertEqual(editors_to_tell(self.ms), [editor])
        end_grant(role)
        self.assertEqual(editors_to_tell(type(self.ms).objects.get(pk=self.ms.pk)), [])

    def test_unpaid_invoice_reminder_and_dry_run(self):
        inv = PublishingFeeInvoice.objects.create(manuscript=self.ms, amount=Decimal('250.00'))
        self._age(PublishingFeeInvoice, inv.pk, 'created_at', 4)
        dry = run_reminders(dry_run=True)
        self.assertEqual(len(mail.outbox), 0)
        self.assertFalse(ReminderLog.objects.exists())
        self.assertTrue(any(p['kind'] == 'publishing_invoice' for p in dry.planned))
        run_reminders()
        self.assertTrue(any(inv.invoice_number in m.subject for m in mail.outbox))

    def test_failed_delivery_is_retried_next_run(self):
        inv = PublishingFeeInvoice.objects.create(manuscript=self.ms, amount=Decimal('250.00'))
        self._age(PublishingFeeInvoice, inv.pk, 'created_at', 4)
        with mock.patch('publishing.services.notifications.notify_user', side_effect=RuntimeError('smtp down')):
            report = run_reminders()
        self.assertGreaterEqual(report.failed, 1)
        self.assertFalse(ReminderLog.objects.filter(kind='publishing_invoice').exists())
        self.assertEqual(run_reminders().by_kind.get('publishing_invoice'), 1)

    def test_lapsed_offer_expires_and_applicant_is_told(self):
        dept, _, opp = make_internship_setup()
        app = make_application(opp, make_user('offeree@uni.ac.ke'))
        offer = InternshipOffer.objects.create(
            application=app,
            department=dept,
            terms_and_conditions='Terms.',
            acceptance_deadline=timezone.localdate() - timedelta(days=1),
        )
        report = run_reminders()
        offer.refresh_from_db()
        self.assertEqual(offer.status, InternshipOffer.Status.EXPIRED)
        self.assertEqual(report.offers_expired, 1)
        self.assertTrue(any('has expired' in m.subject for m in mail.outbox))

    def test_overdue_partner_invoice_marked_and_chased(self):
        from deployments.models import ClientDeployment, DeploymentInvoice

        dep = ClientDeployment.objects.create(client_code='CLI-REM', organization_name='Rem Hospital', contact_email='ap@remhospital.org')
        inv = DeploymentInvoice.objects.create(
            deployment=dep,
            billing_period_start=timezone.localdate() - timedelta(days=40),
            billing_period_end=timezone.localdate() - timedelta(days=10),
            total_currency_amount=Decimal('500.00'),
            total_usd=Decimal('500.00'),
            due_date=timezone.localdate() - timedelta(days=2),
        )
        report = run_reminders()
        inv.refresh_from_db()
        self.assertEqual(inv.status, DeploymentInvoice.Status.OVERDUE)
        self.assertEqual(report.invoices_marked_overdue, 1)
        self.assertTrue(any(inv.invoice_number in m.subject and 'ap@remhospital.org' in m.to for m in mail.outbox))

    def test_privacy_requests_near_deadline_alert_privacy_inbox(self):
        DataSubjectRequest.objects.create(
            request_type=DataSubjectRequest.RequestType.ACCESS,
            subject_email='someone@example.org',
            due_at=timezone.now() - timedelta(days=1),
        )
        run_reminders()
        self.assertTrue(any('Privacy request' in m.subject and 'OVERDUE' in m.subject for m in mail.outbox))

    def test_absolute_links_use_site_base_url(self):
        self.assertEqual(engine.absolute_url('/x/'), 'https://example.test/x/')
