"""Comprehensive end-to-end test suite for the Multition Internship Management System (IMS).

Covers all 23 verification workflows in Section 28 of the IMS specification plus:
- USD 10.00 internship application processing fee (draft, payment ref, officer verify/waive, HMAC-SHA256 webhook idempotency)
- Single unified User account transition (Applicant -> Intern -> Alumni)
- Strict backend RBAC & sensitive identity document isolation (supervisor 403)
- Immutable versioned work submissions (v1/v2 preserved, delete blocked, revision reason mandatory, private notes hidden)
- Time-Based, Project-Based (attendance disabled), and Hybrid completion gates
- Official A4 landscape PDF certificate with dual signatures & QR verification, revocation, and reissuance
- Admin CSV, OOXML XLSX, and PDF exports, SEO/noindex headers, and non-disruption of existing site routes
"""

from __future__ import annotations

import hashlib
import hmac
import io
import json
import tempfile
import zipfile
from datetime import timedelta
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from pypdf import PdfReader

from accounts.models import AuditEvent, User
from internships.models import (
    ApplicationDocument,
    ApplicationReview,
    AttendanceRecord,
    CertificateTemplate,
    CertificateVerificationLog,
    EvaluationCriterion,
    InternEvaluation,
    InternProject,
    InternshipApplication,
    InternshipCategory,
    InternshipEnrollment,
    InternshipOffer,
    InternshipOpportunity,
    InternshipProfile,
    InternshipProgram,
    InternTask,
    InterviewSchedule,
    IssuedCertificate,
    LearningCompletion,
    LearningResource,
    OnboardingRecord,
    OnboardingRequirement,
    ProjectMember,
    ProjectMilestone,
    SubmissionVersion,
    WeeklyReport,
    WorkSubmission,
)
from internships.services.workflows import approve_internship_completion, issue_official_certificate
from multition.testing import health_division
from workspace.models import Department


def _sample_pdf(name: str = 'sample.pdf', text: str = 'Multition Sample PDF') -> SimpleUploadedFile:
    """Create a minimal valid PDF byte payload for upload tests."""
    content = (
        b'%PDF-1.4\n'
        b'1 0 obj<< /Type /Catalog /Pages 2 0 R >>endobj\n'
        b'2 0 obj<< /Type /Pages /Kids [3 0 R] /Count 1 >>endobj\n'
        b'3 0 obj<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] >>endobj\n'
        b'xref\n0 4\n0000000000 65535 f \n'
        b'trailer<< /Size 4 /Root 1 0 R >>\nstartxref\n180\n%%EOF\n'
    ) + text.encode('utf-8')
    return SimpleUploadedFile(name, content, content_type='application/pdf')


class InternshipManagementSystemTests(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._media_tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls._override = override_settings(
            MEDIA_ROOT=cls._media_tmp.name,
            IMS_FEE_WEBHOOK_SECRET='test-ims-webhook-secret-2026',
            EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend',
        )
        cls._override.enable()

    @classmethod
    def tearDownClass(cls):
        cls._override.disable()
        cls._media_tmp.cleanup()
        super().tearDownClass()

    def setUp(self):
        self.dept = Department.objects.create(
            code='CLAI',
            name='Clinical AI & Software Engineering',
            description='Cardiology and metabolic AI engineering.',
        )
        self.program_hybrid = InternshipProgram.objects.create(
            division=health_division(),
            code='CLAI-HYB',
            name='Clinical AI Hybrid Fellowship',
            department=self.dept,
            default_category=InternshipCategory.HYBRID,
            default_application_fee=Decimal('10.00'),
            fee_currency='USD',
            attendance_required=True,
            required_reports_count=1,
            learning_module_enabled=True,
            minimum_evaluation_score=Decimal('70.00'),
        )
        self.program_project = InternshipProgram.objects.create(
            division=health_division(),
            code='META-PRJ',
            name='Metabolic Project-Based Track',
            department=self.dept,
            default_category=InternshipCategory.PROJECT_BASED,
            default_application_fee=Decimal('10.00'),
            fee_currency='USD',
            attendance_required=False,
            required_reports_count=1,
            learning_module_enabled=True,
            minimum_evaluation_score=Decimal('70.00'),
        )

        # Staff users representing all IMS roles on the unified accounts.User model
        self.director = User.objects.create_user(
            email='director@multitionhealth.com',
            password='DirectorPass2026!',
            full_name='Dr. Tirop Meshack',
            is_staff=True,
            is_superuser=True,
        )
        InternshipProfile.objects.create(
            user=self.director,
            is_director=True,
            is_coordinator=True,
            is_recruitment_officer=True,
            is_supervisor=True,
            job_title='Director of Research & Clinical Engineering',
        )

        self.recruiter = User.objects.create_user(
            email='recruiter@multitionhealth.com',
            password='RecruiterPass2026!',
            full_name='Amina Recruitment Officer',
        )
        InternshipProfile.objects.create(
            user=self.recruiter,
            is_recruitment_officer=True,
            job_title='Talent & Fellowship Recruitment Officer',
        )

        self.supervisor = User.objects.create_user(
            email='supervisor@multitionhealth.com',
            password='SupervisorPass2026!',
            full_name='Dr. Samuel Lead Supervisor',
        )
        InternshipProfile.objects.create(
            user=self.supervisor,
            is_supervisor=True,
            job_title='Principal Clinical AI Supervisor',
        )

        self.mentor = User.objects.create_user(
            email='mentor@multitionhealth.com',
            password='MentorPass2026!',
            full_name='Grace Technical Mentor',
        )
        InternshipProfile.objects.create(
            user=self.mentor,
            is_mentor=True,
            job_title='Senior ML Mentor',
        )

        self.other_intern_user = User.objects.create_user(
            email='other.intern@example.com',
            password='OtherInternPass2026!',
            full_name='Other Intern User',
        )
        InternshipProfile.objects.create(user=self.other_intern_user)

        # Mandatory onboarding items (including sensitive ID doc)
        self.req_code = OnboardingRequirement.objects.create(
            code='code-of-conduct',
            title='Internship Code of Conduct',
            requirement_type=OnboardingRequirement.RequirementType.AGREEMENT,
            agreement_version='v2.0',
            is_mandatory=True,
            is_sensitive_identity_doc=False,
            display_order=1,
        )
        self.req_id = OnboardingRequirement.objects.create(
            code='national-id-verification',
            title='National ID / Passport Verification',
            requirement_type=OnboardingRequirement.RequirementType.IDENTITY_DOCUMENT,
            agreement_version='v1.0',
            is_mandatory=True,
            is_sensitive_identity_doc=True,
            display_order=2,
        )

        # Evaluation criteria
        self.crit_tech = EvaluationCriterion.objects.create(
            name='Technical Execution & Code Quality',
            weight=60,
            display_order=1,
            is_active=True,
        )
        self.crit_comm = EvaluationCriterion.objects.create(
            name='Communication & Professionalism',
            weight=40,
            display_order=2,
            is_active=True,
        )

        # Default certificate template
        self.cert_template = CertificateTemplate.objects.create(
            name='Multition Official A4 Landscape Certificate',
            organization_name='Multition Health Tech',
            director_name='Dr. Tirop Meshack',
            director_title='Director of Research & Clinical Engineering',
            default_supervisor_title='Internship Supervisor',
            is_default=True,
            is_active=True,
        )

    # ------------------------------------------------------------------
    # Full Lifecycle End-to-End Test (Section 28 Requirements 1 - 21)
    # ------------------------------------------------------------------
    def test_application_fee_paystack_checkout_and_webhook_safeguards(self):
        from payments.tests import WEBHOOK_SECRET, signed_post

        applicant = User.objects.create_user(email='payer@student.ac.ke', password='StrongPass!2026x', full_name='Fee Payer')
        opp = InternshipOpportunity.objects.create(
            title='Paystack Fee Test Internship',
            program=self.program_hybrid,
            department=self.dept,
            category=InternshipCategory.HYBRID,
            status=InternshipOpportunity.Status.PUBLISHED,
            description='Fee flow test.',
            application_fee_amount=Decimal('10.00'),
        )
        app = InternshipApplication.objects.create(
            opportunity=opp,
            applicant=applicant,
            full_legal_name='Fee Payer',
            email=applicant.email,
            fee_amount=Decimal('10.00'),
            fee_currency='USD',
            status=InternshipApplication.Status.SUBMITTED,
        )
        url = reverse('internships:applicant_application_detail', kwargs={'application_number': app.application_number})
        self.client.force_login(applicant)

        # Production without keys: manual reference only, no simulated settlement.
        with override_settings(DEBUG=False, PAYSTACK_SANDBOX_ENABLED=False, PAYSTACK_SECRET_KEY=''):
            page = self.client.get(url)
            self.assertContains(page, 'Online payment is not available yet')
            self.assertNotContains(page, 'Pay USD 10.00 Online')
            self.assertEqual(self.client.post(url, {'action': 'sandbox_settle_fee'}).status_code, 404)
        app.refresh_from_db()
        self.assertEqual(app.fee_status, InternshipApplication.FeeStatus.UNPAID)

        # Local sandbox: online checkout then simulated success marks the fee PAID.
        with override_settings(DEBUG=True, PAYSTACK_SANDBOX_ENABLED=True, PAYSTACK_SECRET_KEY=''):
            self.assertContains(self.client.get(url), 'Pay USD 10.00 Online')
            self.client.post(url, {'action': 'pay_fee_online'})
            app.refresh_from_db()
            self.assertTrue(app.paystack_reference.startswith('IMS-PAY-'))
            self.client.post(url, {'action': 'sandbox_settle_fee'})
        app.refresh_from_db()
        self.assertEqual(app.fee_status, InternshipApplication.FeeStatus.PAID)
        self.assertEqual(app.payment_reference, app.paystack_reference)

        # Shared Paystack webhook: an underpaid charge on another application is refused.
        app2 = InternshipApplication.objects.create(
            opportunity=opp,
            applicant=applicant,
            full_legal_name='Fee Payer',
            email=applicant.email,
            fee_amount=Decimal('10.00'),
            fee_currency='USD',
            paystack_reference='IMS-PAY-20261201-UNDERPAID',
        )
        with override_settings(PAYSTACK_SECRET_KEY='', PAYSTACK_WEBHOOK_SECRET=WEBHOOK_SECRET):
            resp = signed_post(
                self.client,
                {'event': 'charge.success', 'data': {'id': 8, 'reference': app2.paystack_reference, 'amount': 100, 'currency': 'USD'}},
            )
        self.assertEqual(resp.status_code, 400)
        app2.refresh_from_db()
        self.assertEqual(app2.fee_status, InternshipApplication.FeeStatus.UNPAID)

        # Older signed fee webhook: underpayment, unknown events and refunds of unpaid fees are refused.
        def legacy(payload):
            body = json.dumps(payload).encode('utf-8')
            sig = hmac.new(b'test-ims-webhook-secret-2026', body, hashlib.sha256).hexdigest()
            return self.client.post(
                reverse('internships:application_fee_webhook'),
                data=body,
                content_type='application/json',
                HTTP_X_IMS_SIGNATURE=f'sha256={sig}',
            )

        base = {'application_number': app2.application_number}
        self.assertEqual(legacy({**base, 'event_id': 'e1', 'event_type': 'payment.succeeded', 'amount': '1.00'}).status_code, 400)
        self.assertEqual(legacy({**base, 'event_id': 'e2', 'event_type': 'payment.succeeded', 'currency': 'KES'}).status_code, 400)
        self.assertEqual(legacy({**base, 'event_id': 'e3', 'event_type': 'something.else'}).status_code, 400)
        self.assertEqual(legacy({**base, 'event_id': 'e4', 'event_type': 'refunded'}).status_code, 409)
        app2.refresh_from_db()
        self.assertEqual(app2.fee_status, InternshipApplication.FeeStatus.UNPAID)
        self.assertEqual(
            legacy({**base, 'event_id': 'e5', 'event_type': 'payment.succeeded', 'amount': '10.00', 'currency': 'USD'}).status_code,
            200,
        )
        app2.refresh_from_db()
        self.assertEqual(app2.fee_status, InternshipApplication.FeeStatus.PAID)

    def test_full_ims_lifecycle_application_to_verified_and_revoked_certificate(self):
        today = timezone.localdate()

        # 1. Recruitment officer creates and publishes an internship opportunity (USD 10.00 fee)
        self.client.force_login(self.recruiter)
        opp_resp = self.client.post(
            reverse('internships:opportunity_create'),
            data={
                'title': 'Cardiology AI Research Intern',
                'program': str(self.program_hybrid.pk),
                'department': str(self.dept.pk),
                'category': InternshipCategory.HYBRID,
                'visibility': InternshipOpportunity.Visibility.PUBLIC,
                'status': InternshipOpportunity.Status.PUBLISHED,
                'technical_specialization': 'ECG Signal Processing & Django',
                'description': 'Build clinical ECG classification pipelines and validation dashboards.',
                'objectives': 'Deliver validated ML artifacts.',
                'responsibilities': 'Develop models, write tests, document evaluations.',
                'expected_learning_outcomes': 'Production healthcare AI.',
                'required_skills': 'Python, Django, PyTorch',
                'academic_qualifications': 'BSc/MSc Computer Science or Biomedical Engineering',
                'eligibility_requirements': 'Strong Python fundamentals',
                'interview_requirements': 'Technical + panel interview',
                'available_positions': 2,
                'open_date': (today - timedelta(days=1)).isoformat(),
                'close_date': (today + timedelta(days=30)).isoformat(),
                'expected_start_date': (today + timedelta(days=5)).isoformat(),
                'expected_end_date': (today + timedelta(days=90)).isoformat(),
                'duration_label': '12 Weeks',
                'work_arrangement': InternshipOpportunity.WorkArrangement.REMOTE,
                'location': 'Nairobi / Remote',
                'time_zone': 'Africa/Nairobi',
                'working_hours': '35 hrs/week',
                'compensation_type': InternshipOpportunity.CompensationType.STIPEND,
                'compensation_details': 'Monthly research stipend',
                'application_fee_amount': '10.00',
                'application_fee_currency': 'USD',
                'assigned_recruitment_officer': str(self.recruiter.pk),
                'default_supervisor': str(self.supervisor.pk),
            },
        )
        self.assertEqual(opp_resp.status_code, 302)
        opportunity = InternshipOpportunity.objects.get(title='Cardiology AI Research Intern')
        self.assertEqual(opportunity.application_fee_amount, Decimal('10.00'))
        self.assertEqual(opportunity.application_fee_currency, 'USD')
        self.client.logout()

        # Public pages load cleanly and show USD 10.00 fee and zero <div> tags
        home_resp = self.client.get(reverse('internships:home'))
        self.assertEqual(home_resp.status_code, 200)
        self.assertNotContains(home_resp, '<div')
        self.assertContains(home_resp, 'Cardiology AI Research Intern')
        self.assertContains(home_resp, 'USD 10.00')

        list_resp = self.client.get(reverse('internships:opportunities_list'), {'q': 'Cardiology'})
        self.assertEqual(list_resp.status_code, 200)
        self.assertNotContains(list_resp, '<div')
        self.assertContains(list_resp, 'Cardiology AI Research Intern')

        detail_resp = self.client.get(reverse('internships:opportunity_detail', kwargs={'slug': opportunity.slug}))
        self.assertEqual(detail_resp.status_code, 200)
        self.assertContains(detail_resp, 'USD 10.00')

        # 2. Applicant registers (unified accounts.User), saves draft, submits application with CV + Cover Letter
        reg_resp = self.client.post(
            reverse('internships:register'),
            data={
                'full_name': 'Wanjiku Clinical Applicant',
                'email': 'wanjiku.applicant@example.com',
                'phone': '+254700111222',
                'country': 'Kenya',
                'institution': 'University of Nairobi',
                'password1': 'StrongApplicant2026!',
                'password2': 'StrongApplicant2026!',
            },
        )
        self.assertEqual(reg_resp.status_code, 302)
        applicant = User.objects.get(email='wanjiku.applicant@example.com')

        # Self-registered applicants must confirm their email before submitting; follow the emailed link.
        from accounts.email_verification import make_token

        self.assertFalse(applicant.is_email_verified)
        self.client.get(reverse('account:verify_email', kwargs={'token': make_token(applicant)}))
        applicant.refresh_from_db()
        self.assertTrue(applicant.is_email_verified)

        # Portal pages MUST carry strict noindex header
        dash_resp = self.client.get(reverse('internships:applicant_dashboard'))
        self.assertEqual(dash_resp.status_code, 200)
        self.assertEqual(dash_resp['X-Robots-Tag'], 'noindex, nofollow, noarchive, nosnippet')

        # Save draft first (CV not required for draft)
        draft_resp = self.client.post(
            reverse('internships:opportunity_apply', kwargs={'slug': opportunity.slug}),
            data={
                'save_mode': 'draft',
                'full_legal_name': 'Wanjiku Clinical Applicant',
                'email': 'wanjiku.applicant@example.com',
                'institution': 'University of Nairobi',
                'technical_skills': 'Python, Django, ECG',
            },
        )
        self.assertEqual(draft_resp.status_code, 302)
        draft_app = InternshipApplication.objects.get(applicant=applicant, opportunity=opportunity)
        self.assertEqual(draft_app.status, InternshipApplication.Status.DRAFT)

        # Block dangerous file extensions (.exe)
        bad_file = SimpleUploadedFile('malware.exe', b'MZ-fake-binary', content_type='application/octet-stream')
        bad_resp = self.client.post(
            reverse('internships:opportunity_apply', kwargs={'slug': opportunity.slug}),
            data={
                'save_mode': 'submit',
                'full_legal_name': 'Wanjiku Clinical Applicant',
                'email': 'wanjiku.applicant@example.com',
                'institution': 'University of Nairobi',
                'technical_skills': 'Python, Django, ECG',
                'motivation_statement': 'Passionate about cardiovascular diagnostics.',
                'cv_file': bad_file,
            },
        )
        self.assertEqual(bad_resp.status_code, 200)
        self.assertContains(bad_resp, 'blocked for security reasons')

        # Final submission with valid PDF CV + Cover Letter
        submit_resp = self.client.post(
            reverse('internships:opportunity_apply', kwargs={'slug': opportunity.slug}),
            data={
                'save_mode': 'submit',
                'full_legal_name': 'Wanjiku Clinical Applicant',
                'email': 'wanjiku.applicant@example.com',
                'phone': '+254700111222',
                'country': 'Kenya',
                'time_zone': 'Africa/Nairobi',
                'institution': 'University of Nairobi',
                'course_specialization': 'Biomedical Engineering',
                'academic_level': 'BSc Final Year',
                'technical_skills': 'Python, Django, PyTorch, ECG',
                'motivation_statement': 'Building reliable heart rhythm AI diagnostics.',
                'preferred_category': InternshipCategory.HYBRID,
                'cv_file': _sample_pdf('wanjiku_cv.pdf', 'CV'),
                'cover_letter_file': _sample_pdf('wanjiku_cover.pdf', 'Cover'),
            },
        )
        self.assertEqual(submit_resp.status_code, 302)
        app = InternshipApplication.objects.get(pk=draft_app.pk)
        # Recruiters receive it once the fee is settled, which the webhook below does.
        self.assertEqual(app.status, InternshipApplication.Status.AWAITING_PAYMENT)
        self.assertIsNone(app.submitted_at)
        self.assertEqual(app.fee_amount, Decimal('10.00'))
        self.assertEqual(app.fee_currency, 'USD')
        self.assertEqual(app.fee_status, InternshipApplication.FeeStatus.UNPAID)
        self.assertEqual(app.documents.count(), 2)

        # Duplicate application prevention
        dup_resp = self.client.get(reverse('internships:opportunity_apply', kwargs={'slug': opportunity.slug}))
        self.assertRedirects(
            dup_resp,
            reverse('internships:applicant_application_detail', kwargs={'application_number': app.application_number}),
        )

        # Applicant submits USD 10.00 payment reference -> moves to PENDING_VERIFICATION (never auto-PAID!)
        pay_ref_resp = self.client.post(
            reverse('internships:applicant_application_detail', kwargs={'application_number': app.application_number}),
            data={
                'action': 'submit_payment_reference',
                'payment_method': 'M-Pesa / Card',
                'payment_reference': 'TXN-USD10-9910',
            },
        )
        self.assertEqual(pay_ref_resp.status_code, 302)
        app.refresh_from_db()
        self.assertEqual(app.fee_status, InternshipApplication.FeeStatus.PENDING_VERIFICATION)
        self.assertEqual(app.payment_reference, 'TXN-USD10-9910')

        # Signed HMAC-SHA256 payment webhook marks fee PAID idempotently (unsigned/bad sig rejected 403)
        webhook_payload = json.dumps({
            'event_id': 'evt_usd10_0001',
            'application_number': app.application_number,
            'event_type': 'payment.succeeded',
            'payment_reference': 'GATEWAY-USD10-9910',
            'amount': '10.00',
            'payment_method': 'Stripe USD Checkout',
        }).encode('utf-8')
        bad_wh = self.client.post(
            reverse('internships:application_fee_webhook'),
            data=webhook_payload,
            content_type='application/json',
            HTTP_X_IMS_SIGNATURE='sha256=deadbeef',
        )
        self.assertEqual(bad_wh.status_code, 403)

        good_sig = hmac.new(b'test-ims-webhook-secret-2026', webhook_payload, hashlib.sha256).hexdigest()
        ok_wh = self.client.post(
            reverse('internships:application_fee_webhook'),
            data=webhook_payload,
            content_type='application/json',
            HTTP_X_IMS_SIGNATURE=f'sha256={good_sig}',
        )
        self.assertEqual(ok_wh.status_code, 200)
        self.assertEqual(ok_wh.json()['duplicate'], False)
        self.assertEqual(ok_wh.json()['fee_status'], InternshipApplication.FeeStatus.PAID)
        app.refresh_from_db()
        self.assertEqual(app.status, InternshipApplication.Status.SUBMITTED)
        self.assertIsNotNone(app.submitted_at)

        # Replaying same event_id is idempotent (duplicate=True)
        dup_wh = self.client.post(
            reverse('internships:application_fee_webhook'),
            data=webhook_payload,
            content_type='application/json',
            HTTP_X_IMS_SIGNATURE=good_sig,
        )
        self.assertEqual(dup_wh.status_code, 200)
        self.assertEqual(dup_wh.json()['duplicate'], True)

        # 3 & 4. Recruitment officer reviews with private notes, shortlists, and schedules interview
        self.client.force_login(self.recruiter)
        rev_url = reverse('internships:recruitment_application_review', kwargs={'application_number': app.application_number})
        self.client.post(
            rev_url,
            data={
                'action': 'save_review',
                'crit_score_0': '92',
                'crit_score_1': '88',
                'crit_score_2': '90',
                'crit_score_3': '85',
                'recommendation': ApplicationReview.Recommendation.STRONG_YES,
                'private_notes': 'CONFIDENTIAL_RECRUITER_ONLY_NOTE_XYZ',
            },
        )
        self.client.post(rev_url, data={'action': 'update_pipeline_status', 'status': InternshipApplication.Status.SHORTLISTED})
        app.refresh_from_db()
        self.assertEqual(app.status, InternshipApplication.Status.SHORTLISTED)

        # Schedule interview
        self.client.post(
            rev_url,
            data={
                'action': 'schedule_interview',
                'interview_type': InterviewSchedule.InterviewType.ONLINE,
                'scheduled_at': (timezone.now() + timedelta(days=2)).strftime('%Y-%m-%dT%H:%M'),
                'time_zone': 'Africa/Nairobi',
                'location_or_url': 'https://meet.multitionhealth.com/ims-tech-01',
                'panel_members': [str(self.recruiter.pk), str(self.supervisor.pk)],
                'questions_text': 'ECG feature extraction and Django ORM optimization.',
            },
        )
        iv = InterviewSchedule.objects.get(application=app)
        app.refresh_from_db()
        self.assertEqual(app.status, InternshipApplication.Status.INTERVIEW_INVITED)

        # Verify applicant portal shows interview invite and NEVER exposes private_notes!
        self.client.force_login(applicant)
        app_detail_resp = self.client.get(
            reverse('internships:applicant_application_detail', kwargs={'application_number': app.application_number})
        )
        self.assertEqual(app_detail_resp.status_code, 200)
        self.assertNotContains(app_detail_resp, 'CONFIDENTIAL_RECRUITER_ONLY_NOTE_XYZ')
        self.assertContains(app_detail_resp, 'meet.multitionhealth.com/ims-tech-01')

        # Applicant responds to interview invitation
        self.client.post(
            reverse('internships:applicant_application_detail', kwargs={'application_number': app.application_number}),
            data={
                'action': 'respond_interview',
                'interview_id': str(iv.pk),
                'applicant_response': InterviewSchedule.ApplicantResponse.ACCEPTED,
                'applicant_response_notes': 'Confirmed attendance.',
            },
        )
        iv.refresh_from_db()
        self.assertEqual(iv.applicant_response, InterviewSchedule.ApplicantResponse.ACCEPTED)

        # 5. Recruitment officer records interview outcome & issues formal PDF offer; applicant accepts -> Intern on SAME User
        self.client.force_login(self.recruiter)
        self.client.post(
            rev_url,
            data={
                'action': 'record_interview_outcome',
                'interview_id': str(iv.pk),
                'score': '91',
                'outcome': InterviewSchedule.Outcome.RECOMMENDED,
                'private_notes': 'Excellent clinical ML intuition.',
            },
        )
        self.client.post(
            rev_url,
            data={
                'action': 'issue_offer',
                'department': str(self.dept.pk),
                'supervisor': str(self.supervisor.pk),
                'work_arrangement': InternshipOpportunity.WorkArrangement.REMOTE,
                'start_date': today.isoformat(),
                'end_date': (today + timedelta(days=84)).isoformat(),
                'compensation_summary': 'Monthly research stipend',
                'terms_and_conditions': 'Standard Multition Health Tech internship terms.',
                'agreement_version': 'v2.0',
                'acceptance_deadline': (today + timedelta(days=7)).isoformat(),
            },
        )
        offer = InternshipOffer.objects.get(application=app)
        self.assertTrue(bool(offer.offer_pdf_file.name))

        # Applicant downloads offer PDF and accepts offer
        self.client.force_login(applicant)
        pdf_resp = self.client.get(reverse('internships:download_offer_pdf', kwargs={'offer_number': offer.offer_number}))
        self.assertEqual(pdf_resp.status_code, 200)
        self.assertTrue(b''.join(pdf_resp.streaming_content).startswith(b'%PDF'))

        accept_resp = self.client.post(
            reverse('internships:applicant_application_detail', kwargs={'application_number': app.application_number}),
            data={'action': 'accept_offer'},
        )
        self.assertEqual(accept_resp.status_code, 302)
        enrollment = InternshipEnrollment.objects.get(application=app)
        self.assertEqual(enrollment.intern_id, applicant.pk)
        # Verify NO duplicate User account was created
        self.assertEqual(User.objects.filter(email='wanjiku.applicant@example.com').count(), 1)
        self.assertEqual(enrollment.status, InternshipEnrollment.Status.ONBOARDING)
        self.assertEqual(enrollment.onboarding_records.count(), 2)

        # 6. Coordinator assigns supervisor & mentor
        self.client.force_login(self.director)
        self.client.post(
            reverse('internships:admin_dashboard'),
            data={
                'action': 'assign_supervisor_mentor',
                'enrollment_id': str(enrollment.pk),
                'department_id': str(self.dept.pk),
                'supervisor_id': str(self.supervisor.pk),
                'mentor_id': str(self.mentor.pk),
            },
        )
        enrollment.refresh_from_db()
        self.assertEqual(enrollment.supervisor_id, self.supervisor.pk)
        self.assertEqual(enrollment.mentor_id, self.mentor.pk)

        # 7. Intern completes mandatory onboarding (including sensitive ID doc) -> status moves ONBOARDING -> ACTIVE
        self.client.force_login(applicant)
        onb_url = reverse('internships:intern_onboarding', kwargs={'reference_number': enrollment.reference_number})
        rec_code = enrollment.onboarding_records.get(requirement=self.req_code)
        rec_id = enrollment.onboarding_records.get(requirement=self.req_id)

        self.client.post(onb_url, data={'record_id': str(rec_code.pk), 'notes': 'Accepted Code of Conduct v2.0'})
        enrollment.refresh_from_db()
        self.assertEqual(enrollment.status, InternshipEnrollment.Status.ONBOARDING)

        self.client.post(
            onb_url,
            data={
                'record_id': str(rec_id.pk),
                'notes': 'Passport uploaded',
                'document_file': _sample_pdf('passport_scan.pdf', 'Sensitive ID'),
            },
        )
        enrollment.refresh_from_db()
        self.assertEqual(enrollment.status, InternshipEnrollment.Status.ACTIVE)

        # Security check (Section 7 & 22): Sensitive ID doc downloadable by intern & coordinator, FORBIDDEN (403) for supervisor & other interns!
        id_dl_url = reverse('internships:download_onboarding_doc', kwargs={'record_id': rec_id.pk})
        self.assertEqual(self.client.get(id_dl_url).status_code, 200)

        self.client.force_login(self.director)
        self.assertEqual(self.client.get(id_dl_url).status_code, 200)

        self.client.force_login(self.supervisor)
        self.assertEqual(self.client.get(id_dl_url).status_code, 403)

        self.client.force_login(self.other_intern_user)
        self.assertEqual(self.client.get(id_dl_url).status_code, 403)

        # 8 & 9. Supervisor creates project, adds intern member, adds milestone, and assigns task
        self.client.force_login(self.supervisor)
        prj_resp = self.client.post(
            reverse('internships:supervisor_dashboard'),
            data={
                'action': 'create_project',
                'title': 'ECG Arrhythmia Classifier v2',
                'department': str(self.dept.pk),
                'supervisor': str(self.supervisor.pk),
                'mentor': str(self.mentor.pk),
                'category': InternshipCategory.HYBRID,
                'priority': InternProject.Priority.HIGH,
                'start_date': today.isoformat(),
                'target_completion_date': (today + timedelta(days=45)).isoformat(),
                'required_technologies': 'Python, PyTorch, Django',
                'description': 'Clinical ECG model validation pipeline.',
                'objectives': 'Achieve >92% sensitivity on validation cohort.',
                'expected_outcomes': 'Model artifact + validation report.',
                'completion_criteria': 'Approved deliverable + milestone sign-off.',
                'status': InternProject.Status.IN_PROGRESS,
            },
        )
        self.assertEqual(prj_resp.status_code, 302)
        project = InternProject.objects.get(title='ECG Arrhythmia Classifier v2')
        prj_url = reverse('internships:project_workspace', kwargs={'reference_number': project.reference_number})

        self.client.post(
            prj_url,
            data={
                'action': 'add_member',
                'enrollment_id': str(enrollment.pk),
                'role_title': 'Lead ML Intern',
                'assigned_responsibilities': 'Feature extraction and testing',
            },
        )
        self.assertTrue(ProjectMember.objects.filter(project=project, enrollment=enrollment).exists())

        self.client.post(
            prj_url,
            data={
                'action': 'add_milestone',
                'title': 'Milestone 1: Baseline Validation Report',
                'description': 'Deliver baseline metrics on synthetic ECG cohort.',
                'deliverable_description': 'PDF report + GitHub PR',
                'due_date': (today + timedelta(days=14)).isoformat(),
                'weight_pct': '100',
            },
        )
        milestone = ProjectMilestone.objects.get(project=project)

        self.client.post(
            prj_url,
            data={
                'action': 'create_task',
                'assigned_enrollment': str(enrollment.pk),
                'milestone': str(milestone.pk),
                'title': 'Build ECG Preprocessing & Metrics Script',
                'priority': InternProject.Priority.HIGH,
                'start_date': today.isoformat(),
                'due_date': (today + timedelta(days=10)).isoformat(),
                'estimated_hours': '16.0',
                'description': 'Implement bandpass filtering and sensitivity evaluation.',
                'instructions': 'Include unit tests and markdown summary.',
                'required_deliverables': 'PDF summary + GitHub PR link',
                'acceptance_criteria': 'Reproducible metrics with tests passing.',
            },
        )
        task = InternTask.objects.get(project=project)
        self.assertEqual(task.status, InternTask.Status.ASSIGNED)

        # Add a project learning resource too (Requirement 17)
        self.client.post(
            prj_url,
            data={
                'action': 'add_learning_resource',
                'title': 'Clinical ECG Data Privacy & Validation Guide',
                'resource_type': LearningResource.ResourceType.DOCUMENT,
                'description': 'Mandatory safety guide for clinical ML interns.',
                'external_url': 'https://multitionhealth.com/guidelines/ecg-safety',
                'skill_tag': 'Clinical AI Validation',
                'is_mandatory': 'on',
            },
        )
        learning_res = LearningResource.objects.get(project=project)

        # 10 & 11. Intern submits v1 work (file + repository URL)
        self.client.force_login(applicant)
        task_url = reverse('internships:task_detail', kwargs={'task_code': task.task_code})
        sub_resp = self.client.post(
            task_url,
            data={
                'action': 'submit_work',
                'title': 'ECG Baseline Validation Report',
                'description': 'Initial v1 baseline validation results.',
                'repository_url': 'https://github.com/meshtirop1/multition/pull/101',
                'intern_comments': 'Ready for initial review.',
                'contribution_declaration': '100% original work by Wanjiku.',
                'attachments': [_sample_pdf('ecg_report_v1.pdf', 'Version 1')],
            },
        )
        self.assertEqual(sub_resp.status_code, 302)
        submission = WorkSubmission.objects.get(task=task)
        v1 = submission.versions.get(version_number=1)
        self.assertEqual(submission.current_version_number, 1)
        self.assertEqual(v1.attachments.count(), 1)

        # 11. Supervisor attempts revision request WITHOUT reason -> blocked; then WITH reason + private notes -> succeeds
        self.client.force_login(self.supervisor)
        sub_url = reverse('internships:submission_detail', kwargs={'submission_code': submission.submission_code})
        self.client.post(
            sub_url,
            data={
                'action': 'review_version',
                'version_id': str(v1.pk),
                'decision': SubmissionVersion.Decision.REVISION_REQUIRED,
                'feedback_to_intern': '',
            },
        )
        v1.refresh_from_db()
        self.assertEqual(v1.decision, SubmissionVersion.Decision.PENDING)

        self.client.post(
            sub_url,
            data={
                'action': 'review_version',
                'version_id': str(v1.pk),
                'decision': SubmissionVersion.Decision.REVISION_REQUIRED,
                'feedback_to_intern': 'Please add confusion matrix and false-negative breakdown.',
                'private_reviewer_notes': 'INTERNAL_SUPERVISOR_PRIVATE_NOTE_999',
                'score': '78',
            },
        )
        submission.refresh_from_db()
        self.assertEqual(submission.status, WorkSubmission.Status.REVISION_REQUIRED)

        # Intern views submission -> sees feedback, NEVER sees private_reviewer_notes!
        self.client.force_login(applicant)
        intern_sub_page = self.client.get(sub_url)
        self.assertContains(intern_sub_page, 'confusion matrix and false-negative breakdown')
        self.assertNotContains(intern_sub_page, 'INTERNAL_SUPERVISOR_PRIVATE_NOTE_999')

        # 12 & 13. Intern uploads revised v2 -> BOTH v1 and v2 are preserved and v1 cannot be deleted
        self.client.post(
            sub_url,
            data={
                'action': 'submit_revision',
                'title': 'ECG Baseline Validation Report',
                'description': 'Added full confusion matrix and false-negative breakdown in v2.',
                'repository_url': 'https://github.com/meshtirop1/multition/pull/101',
                'intern_comments': 'All requested changes incorporated.',
                'attachments': [_sample_pdf('ecg_report_v2.pdf', 'Version 2')],
            },
        )
        submission.refresh_from_db()
        self.assertEqual(submission.current_version_number, 2)
        self.assertEqual(submission.versions.count(), 2)
        with self.assertRaises(ValidationError):
            v1.delete()

        # 14. Supervisor approves v2, completes milestone, and marks project completed
        self.client.force_login(self.supervisor)
        v2 = submission.versions.get(version_number=2)
        self.client.post(
            sub_url,
            data={
                'action': 'review_version',
                'version_id': str(v2.pk),
                'decision': SubmissionVersion.Decision.APPROVED,
                'feedback_to_intern': 'Excellent clinical validation rigor. Approved.',
                'score': '94',
            },
        )
        submission.refresh_from_db()
        task.refresh_from_db()
        self.assertEqual(submission.status, WorkSubmission.Status.APPROVED)
        self.assertEqual(task.status, InternTask.Status.APPROVED)

        self.client.post(prj_url, data={'action': 'toggle_milestone', 'milestone_id': str(milestone.pk)})
        milestone.refresh_from_db()
        self.assertTrue(milestone.is_completed)

        self.client.post(
            prj_url,
            data={
                'action': 'update_project_status',
                'status': InternProject.Status.COMPLETED,
                'final_evaluation_notes': 'All deliverables approved.',
            },
        )

        # 15 & 16. Intern submits weekly report, logs attendance (enabled on Hybrid), and completes learning resource
        self.client.force_login(applicant)
        self.client.post(
            reverse('internships:intern_reports', kwargs={'reference_number': enrollment.reference_number}),
            data={
                'period_start': (today - timedelta(days=6)).isoformat(),
                'period_end': today.isoformat(),
                'tasks_completed': 'Completed ECG preprocessing and v2 validation report.',
                'tasks_in_progress': 'Preparing final handover notes.',
                'work_submitted_summary': submission.submission_code,
                'skills_learned': 'Clinical sensitivity evaluation',
                'challenges_encountered': 'Baseline noise filtering',
                'solutions_attempted': 'Butterworth bandpass filter',
                'hours_worked': '36.0',
                'next_period_plans': 'Final evaluation review',
            },
        )
        report = WeeklyReport.objects.get(enrollment=enrollment)

        self.client.post(
            reverse('internships:intern_attendance', kwargs={'reference_number': enrollment.reference_number}),
            data={
                'action': 'log_attendance',
                'work_date': today.isoformat(),
                'check_in': '08:30',
                'check_out': '16:30',
                'hours_logged': '8.0',
                'status': AttendanceRecord.Status.PRESENT,
                'notes': 'Remote engineering session',
            },
        )
        self.assertEqual(AttendanceRecord.objects.filter(enrollment=enrollment).count(), 1)

        self.client.post(
            reverse('internships:intern_learning', kwargs={'reference_number': enrollment.reference_number}),
            data={
                'resource_id': str(learning_res.pk),
                'assessment_score': '95',
                'skills_gained': 'Clinical AI Validation',
            },
        )
        self.assertTrue(LearningCompletion.objects.filter(enrollment=enrollment, resource=learning_res, is_completed=True).exists())

        # Supervisor approves weekly report
        self.client.force_login(self.supervisor)
        sup_intern_url = reverse('internships:supervisor_intern_detail', kwargs={'reference_number': enrollment.reference_number})
        self.client.post(
            sup_intern_url,
            data={
                'action': 'review_weekly_report',
                'report_id': str(report.pk),
                'status': WeeklyReport.Status.APPROVED,
                'supervisor_feedback': 'Clear weekly progress.',
            },
        )
        report.refresh_from_db()
        self.assertEqual(report.status, WeeklyReport.Status.APPROVED)

        # 18 (Negative Gate): Completion approval & certificate issuance MUST BE BLOCKED before final evaluation & recommendation!
        with self.assertRaises(ValidationError):
            approve_internship_completion(enrollment=enrollment, approver=self.director)
        with self.assertRaises(ValidationError):
            issue_official_certificate(enrollment=enrollment, issued_by=self.director)

        # 17. Supervisor submits Final Evaluation with completion recommendation
        self.client.post(
            sup_intern_url,
            data={
                'action': 'record_evaluation',
                'evaluation_type': InternEvaluation.EvaluationType.FINAL,
                f'crit_{self.crit_tech.pk}': '95',
                f'crit_{self.crit_comm.pk}': '90',
                'strengths': 'Outstanding scientific rigor and code clarity.',
                'areas_for_improvement': 'Continue expanding clinical trial documentation.',
                'feedback_to_intern': 'Highly recommended for graduation and alumni fellowship.',
                'recommend_completion': 'on',
            },
        )
        enrollment.refresh_from_db()
        self.assertTrue(enrollment.supervisor_completion_recommended)
        self.assertEqual(enrollment.status, InternshipEnrollment.Status.COMPLETION_REQUESTED)

        # Verify Hybrid duration gate still blocks completion before expected_end_date is reached
        with self.assertRaises(ValidationError):
            approve_internship_completion(enrollment=enrollment, approver=self.director)

        # Advance cohort end date to today so all 6 Hybrid completion gates are satisfied
        enrollment.expected_end_date = today
        enrollment.save(update_fields=['expected_end_date'])

        # 18 (Positive): Director approves completion -> transitions to ALUMNI while preserving all historical records
        self.client.force_login(self.director)
        self.client.post(
            reverse('internships:admin_dashboard'),
            data={
                'action': 'approve_completion',
                'enrollment_id': str(enrollment.pk),
                'approval_notes': 'All hybrid fellowship requirements verified and approved.',
            },
        )
        enrollment.refresh_from_db()
        self.assertEqual(enrollment.status, InternshipEnrollment.Status.ALUMNI)
        self.assertTrue(enrollment.intern.internship_profile.is_alumni)
        self.assertEqual(enrollment.work_submissions.count(), 1)
        self.assertEqual(enrollment.weekly_reports.count(), 1)

        # 19. Director issues official A4 landscape PDF certificate with dual signatures & QR code
        self.client.post(
            reverse('internships:admin_dashboard'),
            data={
                'action': 'issue_certificate',
                'enrollment_id': str(enrollment.pk),
                'certificate_type': IssuedCertificate.CertificateType.COMPLETION,
                'template_id': str(self.cert_template.pk),
            },
        )
        cert = IssuedCertificate.objects.get(enrollment=enrollment)
        self.assertEqual(cert.status, IssuedCertificate.Status.VALID)
        self.assertTrue(bool(cert.pdf_file.name))
        self.assertEqual(len(cert.pdf_sha256), 64)

        # Inspect generated PDF using pypdf: verify A4 landscape dimensions (~842 x 595 pt) and dual signer names
        cert_dl = self.client.get(reverse('internships:download_certificate_pdf', kwargs={'certificate_number': cert.certificate_number}))
        self.assertEqual(cert_dl.status_code, 200)
        pdf_bytes = b''.join(cert_dl.streaming_content)
        reader = PdfReader(io.BytesIO(pdf_bytes))
        self.assertEqual(len(reader.pages), 1)
        page = reader.pages[0]
        self.assertGreater(float(page.mediabox.width), float(page.mediabox.height))
        self.assertAlmostEqual(float(page.mediabox.width), 841.89, delta=2.0)
        self.assertAlmostEqual(float(page.mediabox.height), 595.28, delta=2.0)
        extracted_text = page.extract_text()
        self.assertIn('Wanjiku Clinical Applicant', extracted_text)
        self.assertIn(cert.certificate_number, extracted_text)
        self.assertIn('Dr. Samuel Lead Supervisor', extracted_text)
        self.assertIn('Dr. Tirop Meshack', extracted_text)

        # 20. Public verification page confirms VALID certificate & logs CertificateVerificationLog
        self.client.logout()
        verify_url = reverse('internships:verify_certificate_detail', kwargs={'certificate_number': cert.certificate_number})
        ver_resp = self.client.get(verify_url)
        self.assertEqual(ver_resp.status_code, 200)
        self.assertNotContains(ver_resp, '<div')
        self.assertContains(ver_resp, 'This certificate is real and valid')
        self.assertContains(ver_resp, 'Wanjiku Clinical Applicant')
        self.assertTrue(
            CertificateVerificationLog.objects.filter(
                certificate=cert,
                queried_number=cert.certificate_number,
                result_status=IssuedCertificate.Status.VALID,
            ).exists()
        )

        # 21. Director revokes certificate -> public verification immediately reflects REVOKED, without the reason
        self.client.force_login(self.director)
        self.client.post(
            reverse('internships:admin_dashboard'),
            data={
                'action': 'revoke_certificate',
                'certificate_id': str(cert.pk),
                'revocation_reason': 'Name spelling correction requested by alumnus.',
            },
        )
        cert.refresh_from_db()
        self.assertEqual(cert.status, IssuedCertificate.Status.REVOKED)

        self.client.logout()
        revoked_resp = self.client.get(verify_url)
        self.assertEqual(revoked_resp.status_code, 200)
        self.assertContains(revoked_resp, 'This certificate was revoked')
        self.assertNotContains(revoked_resp, 'Name spelling correction requested by alumnus.')

        # Reissuance creates v2 VALID certificate and retains audit trail
        cert_v2 = issue_official_certificate(
            enrollment=enrollment,
            issued_by=self.director,
            certificate_type=IssuedCertificate.CertificateType.EXCELLENCE,
        )
        self.assertEqual(cert_v2.version_number, 2)
        self.assertEqual(cert_v2.status, IssuedCertificate.Status.VALID)
        self.assertTrue(AuditEvent.objects.filter(action='internships.certificate.issued').count() >= 2)
        self.assertTrue(AuditEvent.objects.filter(action='internships.certificate.revoked').exists())

    # ------------------------------------------------------------------
    # Project-Based Track: Attendance Disabled & Deliverable-Only Gate
    # ------------------------------------------------------------------
    def test_project_based_internship_disables_attendance_tracking(self):
        today = timezone.localdate()
        intern_user = User.objects.create_user(
            email='project.intern@example.com',
            password='ProjectIntern2026!',
            full_name='Brian Project Intern',
        )
        InternshipProfile.objects.create(user=intern_user)
        opp = InternshipOpportunity.objects.create(
            title='Diabetes Biomarker Deliverable Sprint',
            program=self.program_project,
            department=self.dept,
            category=InternshipCategory.PROJECT_BASED,
            status=InternshipOpportunity.Status.PUBLISHED,
            description='Pure project-based deliverable internship.',
            application_fee_amount=Decimal('10.00'),
        )
        enr = InternshipEnrollment.objects.create(
            intern=intern_user,
            opportunity=opp,
            program=self.program_project,
            title=opp.title,
            department=self.dept,
            supervisor=self.supervisor,
            category=InternshipCategory.PROJECT_BASED,
            status=InternshipEnrollment.Status.ACTIVE,
            start_date=today,
            attendance_enabled=False,
            learning_enabled=True,
        )

        self.client.force_login(intern_user)
        att_resp = self.client.get(reverse('internships:intern_attendance', kwargs={'reference_number': enr.reference_number}))
        # Redirects back to dashboard because attendance is disabled on Project-Based track
        self.assertRedirects(att_resp, reverse('internships:intern_dashboard'))

    # ------------------------------------------------------------------
    # Section 28 Requirement 22 & 23: Strict RBAC, Exports & Site Regression
    # ------------------------------------------------------------------
    def test_rbac_enforcement_exports_and_existing_site_integrity(self):
        # Unauthorized applicant gets 403 on recruitment, supervisor, and admin portals + exports
        self.client.force_login(self.other_intern_user)
        for url in [
            reverse('internships:recruitment_dashboard'),
            reverse('internships:opportunity_create'),
            reverse('internships:supervisor_dashboard'),
            reverse('internships:admin_dashboard'),
            reverse('internships:admin_export', kwargs={'dataset': 'enrollments', 'fmt': 'csv'}),
            reverse('internships:admin_export', kwargs={'dataset': 'applications', 'fmt': 'xlsx'}),
            reverse('internships:admin_export', kwargs={'dataset': 'certificates', 'fmt': 'pdf'}),
        ]:
            resp = self.client.get(url)
            self.assertEqual(resp.status_code, 403, f'Expected 403 for unauthorized access to {url}')

        # Supervisor gets 403 on recruitment & admin coordinator portals
        self.client.force_login(self.supervisor)
        self.assertEqual(self.client.get(reverse('internships:recruitment_dashboard')).status_code, 403)
        self.assertEqual(self.client.get(reverse('internships:admin_dashboard')).status_code, 403)

        # Director / Coordinator can export CSV, valid OOXML XLSX, and valid PDF reports
        self.client.force_login(self.director)
        csv_resp = self.client.get(reverse('internships:admin_export', kwargs={'dataset': 'applications', 'fmt': 'csv'}))
        self.assertEqual(csv_resp.status_code, 200)
        self.assertIn('text/csv', csv_resp['Content-Type'])

        xlsx_resp = self.client.get(reverse('internships:admin_export', kwargs={'dataset': 'enrollments', 'fmt': 'xlsx'}))
        self.assertEqual(xlsx_resp.status_code, 200)
        zf = zipfile.ZipFile(io.BytesIO(xlsx_resp.content))
        self.assertIn('xl/worksheets/sheet1.xml', zf.namelist())

        pdf_resp = self.client.get(reverse('internships:admin_export', kwargs={'dataset': 'certificates', 'fmt': 'pdf'}))
        self.assertEqual(pdf_resp.status_code, 200)
        self.assertTrue(pdf_resp.content.startswith(b'%PDF'))

        # Existing site routes (homepage, publishing, robots.txt, sitemap.xml) remain 100% functional
        self.client.logout()
        self.assertEqual(self.client.get('/').status_code, 200)
        self.assertEqual(self.client.get('/publishing/').status_code, 200)
        robots = self.client.get('/robots.txt')
        self.assertEqual(robots.status_code, 200)
        self.assertContains(robots, 'Disallow: /internships/portal/')
        self.assertEqual(self.client.get('/sitemap.xml').status_code, 200)


class InternshipSignOutTests(TestCase):
    def test_sign_out_requires_post(self):
        user = User.objects.create_user(email='signout@example.test', password='Sign-Out-Test-2026!', full_name='Sign Out')
        self.client.force_login(user)
        logout_url = reverse('internships:logout')

        # A plain link (GET), e.g. embedded by another site, must not end the session.
        self.client.get(logout_url)
        self.assertIn('_auth_user_id', self.client.session)

        self.client.post(logout_url)
        self.assertNotIn('_auth_user_id', self.client.session)
