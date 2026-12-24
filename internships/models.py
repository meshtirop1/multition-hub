"""Normalized data models for Multition Internship Recruitment, Management, Work Submission & Certification."""

from __future__ import annotations

import secrets
import uuid
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import IntegrityError, models, transaction
from django.urls import reverse
from django.utils import timezone
from django.utils.text import slugify

from divisions.visibility import DivisionRecordQuerySet, in_public_division, is_public_division
from multition.certificates.batches import CertificateBatchBase, CertificateBatchItemBase
from multition.certificates.numbers import new_intern_number
from multition.plain_text import refuse_control_characters
from workspace.models import Department


def _gen_ref(prefix: str, digits: int = 6) -> str:
    year = timezone.now().year
    token = secrets.token_hex(max(2, digits // 2)).upper()[:digits]
    return f'{prefix}-{year}-{token}'


class InternshipProfile(models.Model):
    """Role flags and personal/academic/alumni metadata attached to existing accounts.User (no duplicate accounts)."""

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='internship_profile',
    )
    # Operational IMS roles (backend-enforced)
    is_supervisor = models.BooleanField(default=False)
    is_mentor = models.BooleanField(default=False)
    is_recruitment_officer = models.BooleanField(default=False)
    is_coordinator = models.BooleanField(default=False)
    is_director = models.BooleanField(default=False)
    is_alumni = models.BooleanField(default=False)
    alumni_since = models.DateField(null=True, blank=True)

    # Personal & Academic profile
    phone = models.CharField(max_length=40, blank=True)
    country = models.CharField(max_length=100, blank=True)
    location = models.CharField(max_length=140, blank=True)
    time_zone = models.CharField(max_length=64, default='Africa/Nairobi')
    institution = models.CharField(max_length=180, blank=True)
    course_specialization = models.CharField(max_length=180, blank=True)
    academic_level = models.CharField(max_length=100, blank=True)
    graduation_status = models.CharField(max_length=100, blank=True)
    skills_csv = models.CharField(max_length=400, blank=True, help_text='Comma-separated technical and professional skills.')
    professional_interests = models.TextField(blank=True)
    portfolio_url = models.URLField(blank=True)
    github_url = models.URLField(blank=True)
    linkedin_url = models.URLField(blank=True)
    emergency_contact_name = models.CharField(max_length=140, blank=True)
    emergency_contact_phone = models.CharField(max_length=40, blank=True)
    bio = models.TextField(blank=True)
    public_slug = models.SlugField(
        max_length=90,
        unique=True,
        null=True,
        blank=True,
        help_text='Address of the public profile page. Created the first time the profile can be public.',
    )
    public_profile_enabled = models.BooleanField(
        default=True,
        help_text='Show a public intern page (and list it for search engines) once the person is an accepted intern.',
    )
    supervisor_signature_file = models.FileField(
        upload_to='internships/signatures/supervisors/',
        blank=True,
        help_text='Optional PNG/JPG signature image used on internship certificates.',
    )
    job_title = models.CharField(max_length=140, blank=True, default='Internship Supervisor')
    email_notifications_enabled = models.BooleanField(default=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['user__email']

    def __str__(self):
        return f'IMS Profile: {self.user.full_name or self.user.email}'


class InternshipCategory(models.TextChoices):
    TIME_BASED = 'time_based', 'Time-Based Internship'
    PROJECT_BASED = 'project_based', 'Project-Based Internship'
    HYBRID = 'hybrid', 'Hybrid (Duration + Deliverables)'


class InternshipProgram(models.Model):
    """Configurable internship program/cohort governing completion rules, attendance, reporting, and default fees."""

    class ReportFrequency(models.TextChoices):
        WEEKLY = 'weekly', 'Weekly'
        BIWEEKLY = 'biweekly', 'Bi-Weekly'
        MONTHLY = 'monthly', 'Monthly'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    division = models.ForeignKey(
        'divisions.Division',
        on_delete=models.PROTECT,
        related_name='internship_programs',
    )
    code = models.CharField(max_length=32, unique=True)
    name = models.CharField(max_length=180)
    department = models.ForeignKey(
        Department,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='internship_programs',
    )
    description = models.TextField(blank=True)
    default_category = models.CharField(
        max_length=24,
        choices=InternshipCategory.choices,
        default=InternshipCategory.HYBRID,
    )
    attendance_required = models.BooleanField(
        default=False,
        help_text='Enable daily check-in/out attendance tracking (keep False for pure project-based programs).',
    )
    learning_module_enabled = models.BooleanField(default=True)
    reporting_frequency = models.CharField(
        max_length=16,
        choices=ReportFrequency.choices,
        default=ReportFrequency.WEEKLY,
    )
    required_reports_count = models.PositiveSmallIntegerField(default=2)
    minimum_evaluation_score = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal('70.00'))
    default_application_fee = models.DecimalField(
        max_digits=8,
        decimal_places=2,
        default=Decimal('10.00'),
        help_text='Standard internship application fee (default USD 10.00).',
    )
    fee_currency = models.CharField(max_length=8, default='USD')
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['name']

    def __str__(self):
        return f'{self.name} ({self.code})'


class InternshipOpportunityQuerySet(DivisionRecordQuerySet):
    division_path = 'program__division'

    def listed(self):
        """Positions in the public list, with those that are paused or closed."""
        hidden = [
            InternshipOpportunity.Status.DRAFT,
            InternshipOpportunity.Status.ARCHIVED,
            InternshipOpportunity.Status.CANCELLED,
        ]
        return self.in_public_division().filter(
            visibility=InternshipOpportunity.Visibility.PUBLIC
        ).exclude(status__in=hidden)

    def public(self):
        """Published positions, whatever their dates."""
        return self.listed().filter(status=InternshipOpportunity.Status.PUBLISHED)


class InternshipOpportunity(models.Model):
    """Published, private, or invitation-only internship opening."""

    class Status(models.TextChoices):
        DRAFT = 'draft', 'Draft'
        PUBLISHED = 'published', 'Published (Open)'
        PAUSED = 'paused', 'Paused'
        CLOSED = 'closed', 'Closed'
        ARCHIVED = 'archived', 'Archived'
        # Final. Set only by internships.services.fees.cancel_position, which looks after paid fees.
        CANCELLED = 'cancelled', 'Cancelled by Multition'

    class Visibility(models.TextChoices):
        PUBLIC = 'public', 'Public'
        PRIVATE = 'private', 'Private (Direct Link)'
        INVITATION_ONLY = 'invitation_only', 'Invitation Only'

    class WorkArrangement(models.TextChoices):
        REMOTE = 'remote', 'Remote'
        ONSITE = 'onsite', 'Onsite'
        HYBRID = 'hybrid', 'Hybrid'

    class CompensationType(models.TextChoices):
        PAID = 'paid', 'Paid'
        UNPAID = 'unpaid', 'Unpaid'
        STIPEND = 'stipend', 'Stipend-Based'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    reference_number = models.CharField(max_length=40, unique=True, editable=False)
    slug = models.SlugField(max_length=190, unique=True, blank=True)
    title = models.CharField(max_length=200)
    program = models.ForeignKey(
        InternshipProgram,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='opportunities',
    )
    department = models.ForeignKey(
        Department,
        on_delete=models.PROTECT,
        related_name='internship_opportunities',
    )
    category = models.CharField(
        max_length=24,
        choices=InternshipCategory.choices,
        default=InternshipCategory.HYBRID,
    )
    visibility = models.CharField(
        max_length=24,
        choices=Visibility.choices,
        default=Visibility.PUBLIC,
    )
    invitation_code = models.CharField(max_length=40, blank=True)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.DRAFT, db_index=True)

    description = models.TextField()
    objectives = models.TextField(blank=True)
    responsibilities = models.TextField(blank=True)
    expected_learning_outcomes = models.TextField(blank=True)
    required_skills = models.TextField(blank=True)
    technical_specialization = models.CharField(max_length=140, blank=True, db_index=True)
    academic_qualifications = models.TextField(blank=True)
    eligibility_requirements = models.TextField(blank=True)

    available_positions = models.PositiveSmallIntegerField(default=2)
    open_date = models.DateField(default=timezone.localdate)
    close_date = models.DateField(null=True, blank=True, db_index=True)
    expected_start_date = models.DateField(null=True, blank=True)
    expected_end_date = models.DateField(null=True, blank=True)
    duration_label = models.CharField(max_length=80, default='3 Months')

    work_arrangement = models.CharField(
        max_length=16,
        choices=WorkArrangement.choices,
        default=WorkArrangement.REMOTE,
        db_index=True,
    )
    location = models.CharField(max_length=140, default='Nairobi, Kenya / Remote')
    time_zone = models.CharField(max_length=64, default='Africa/Nairobi (EAT, UTC+3)')
    working_hours = models.CharField(max_length=120, blank=True, default='Flexible / Deliverable-Driven')
    compensation_type = models.CharField(
        max_length=16,
        choices=CompensationType.choices,
        default=CompensationType.STIPEND,
    )
    compensation_details = models.CharField(max_length=240, blank=True)

    # Application Fee ($10 USD default)
    application_fee_amount = models.DecimalField(
        max_digits=8,
        decimal_places=2,
        default=Decimal('10.00'),
        help_text='Non-refundable internship application processing fee (default USD 10.00).',
    )
    application_fee_currency = models.CharField(max_length=8, default='USD')

    required_documents_json = models.JSONField(
        default=list,
        blank=True,
        help_text='List of required document keys, e.g. ["cv", "cover_letter", "transcript"].',
    )
    selection_criteria_json = models.JSONField(
        default=list,
        blank=True,
        help_text='Weighted criteria: [{"name": "Relevant Skills", "weight": 30}, ...].',
    )
    interview_requirements = models.TextField(blank=True)
    allow_resubmission = models.BooleanField(default=False)

    assigned_recruitment_officer = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='recruiting_opportunities',
    )
    default_supervisor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='supervised_opportunities',
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='created_opportunities',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    objects = InternshipOpportunityQuerySet.as_manager()

    class Meta:
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['status', 'visibility', 'close_date'], name='ims_opp_pub_idx'),
        ]

    DEFAULT_CRITERIA = [
        {'name': 'Relevant Skills', 'weight': 25},
        {'name': 'Academic Background', 'weight': 15},
        {'name': 'Problem-Solving Ability', 'weight': 20},
        {'name': 'Communication & Motivation', 'weight': 15},
        {'name': 'Portfolio & Previous Experience', 'weight': 15},
        {'name': 'Availability & Alignment', 'weight': 10},
    ]

    def save(self, *args, **kwargs):
        if not self.reference_number:
            self.reference_number = _gen_ref('INT', 6)
        if not self.slug:
            base = slugify(self.title)[:150] or 'internship'
            cand = base
            counter = 1
            while InternshipOpportunity.objects.filter(slug=cand).exclude(pk=self.pk).exists():
                counter += 1
                cand = f'{base}-{counter}'
            self.slug = cand
        if not self.selection_criteria_json:
            self.selection_criteria_json = list(self.DEFAULT_CRITERIA)
        if not self.required_documents_json:
            self.required_documents_json = ['cv', 'cover_letter']
        super().save(*args, **kwargs)

    @property
    def is_in_public_division(self) -> bool:
        """A position has the division of its programme. Fetch ``program__division`` with lists."""
        return is_public_division(self.program.division if self.program else None)

    @property
    def is_accepting_applications(self) -> bool:
        if self.status != self.Status.PUBLISHED or not self.is_in_public_division:
            return False
        today = timezone.localdate()
        if self.open_date and today < self.open_date:
            return False
        if self.close_date and today > self.close_date:
            return False
        return True

    def get_absolute_url(self):
        return reverse('internships:opportunity_detail', kwargs={'slug': self.slug})

    def __str__(self):
        return f'{self.reference_number} - {self.title}'


class InternshipApplicationQuerySet(models.QuerySet):
    def received(self):
        """
        What recruiters may know about: applications that were sent and whose fee was settled, plus those that
        recruiters had before fees held applications back. Everything recruiters see starts from here.
        """
        Status = InternshipApplication.Status
        return self.exclude(status__in=[Status.DRAFT, Status.AWAITING_PAYMENT]).exclude(
            status=Status.WITHDRAWN, submitted_at__isnull=True
        )


class InternshipApplication(models.Model):
    """Complete applicant submission with 12-stage recruitment pipeline and application fee tracking."""

    class Status(models.TextChoices):
        DRAFT = 'draft', 'Draft'
        AWAITING_PAYMENT = 'awaiting_payment', 'Waiting for the application fee'
        SUBMITTED = 'submitted', 'Submitted'
        UNDER_REVIEW = 'under_review', 'Under Review'
        SHORTLISTED = 'shortlisted', 'Shortlisted'
        INTERVIEW_INVITED = 'interview_invited', 'Interview Invited'
        INTERVIEW_SCHEDULED = 'interview_scheduled', 'Interview Scheduled'
        INTERVIEW_COMPLETED = 'interview_completed', 'Interview Completed'
        SELECTION_PENDING = 'selection_pending', 'Selection Pending'
        ACCEPTED = 'accepted', 'Accepted'
        WAITLISTED = 'waitlisted', 'Waitlisted'
        REJECTED = 'rejected', 'Rejected'
        WITHDRAWN = 'withdrawn', 'Withdrawn'

    class FeeStatus(models.TextChoices):
        UNPAID = 'unpaid', 'Payment Required'
        PENDING_VERIFICATION = 'pending_verification', 'Payment Reference Submitted (Pending Verification)'
        PAID = 'paid', 'Paid & Verified'
        WAIVED = 'waived', 'Fee Waived'
        REFUNDED = 'refunded', 'Refunded'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    application_number = models.CharField(max_length=40, unique=True, editable=False)
    opportunity = models.ForeignKey(
        InternshipOpportunity,
        on_delete=models.PROTECT,
        related_name='applications',
    )
    applicant = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='internship_applications',
    )
    status = models.CharField(max_length=24, choices=Status.choices, default=Status.DRAFT, db_index=True)

    # Applicant details snapshot
    full_legal_name = models.CharField(max_length=180)
    email = models.EmailField()
    phone = models.CharField(max_length=40, blank=True)
    country = models.CharField(max_length=100, blank=True)
    location = models.CharField(max_length=140, blank=True)
    time_zone = models.CharField(max_length=64, default='Africa/Nairobi')
    educational_background = models.TextField(blank=True)
    institution = models.CharField(max_length=180, blank=True)
    course_specialization = models.CharField(max_length=180, blank=True)
    academic_level = models.CharField(max_length=100, blank=True)
    relevant_experience = models.TextField(blank=True)
    technical_skills = models.TextField(blank=True)
    professional_interests = models.TextField(blank=True)
    motivation_statement = models.TextField(blank=True)
    availability = models.CharField(max_length=160, blank=True)
    preferred_category = models.CharField(
        max_length=24,
        choices=InternshipCategory.choices,
        default=InternshipCategory.HYBRID,
    )
    portfolio_url = models.URLField(blank=True)
    github_url = models.URLField(blank=True)

    # Application Processing Fee (USD 10.00 default, configurable per opportunity)
    fee_amount = models.DecimalField(max_digits=8, decimal_places=2, default=Decimal('10.00'))
    fee_currency = models.CharField(max_length=8, default='USD')
    fee_status = models.CharField(
        max_length=24,
        choices=FeeStatus.choices,
        default=FeeStatus.UNPAID,
        db_index=True,
    )
    payment_method = models.CharField(
        max_length=64,
        blank=True,
        help_text='E.g. M-Pesa, Card/Stripe, PayPal, Bank Transfer, Fee Waiver.',
    )
    payment_reference = models.CharField(max_length=140, blank=True, db_index=True)
    paid_at = models.DateTimeField(null=True, blank=True)
    fee_verified_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='verified_internship_fees',
    )
    fee_waiver_reason = models.TextField(blank=True)
    # Written once, when the application is sent. Empty for applications sent before that was recorded.
    fee_rule = models.ForeignKey(
        'payments.FeeRule', on_delete=models.PROTECT, null=True, blank=True, related_name='applications'
    )
    fee_charged_amount = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    fee_charged_at = models.DateTimeField(null=True, blank=True)
    paid_amount = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    paid_currency = models.CharField(max_length=8, blank=True)
    exchange_rate = models.DecimalField(
        max_digits=18, decimal_places=8, null=True, blank=True,
        help_text='Units of the paid currency for one unit of the fee currency.',
    )
    fee_webhook_event_id = models.CharField(max_length=120, blank=True, db_index=True)
    paystack_reference = models.CharField(
        max_length=100,
        blank=True,
        db_index=True,
        help_text='Reference of the most recent Paystack checkout started by the applicant.',
    )

    # When recruiters received it. Empty while the application waits for its fee.
    submitted_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    objects = InternshipApplicationQuerySet.as_manager()

    class Meta:
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['opportunity', 'status'], name='ims_app_opp_status_idx'),
            models.Index(fields=['applicant', 'status'], name='ims_app_user_status_idx'),
        ]
        constraints = [
            # Two requests at the same moment cannot charge the same person twice for one position.
            models.UniqueConstraint(
                fields=['opportunity', 'applicant'],
                condition=models.Q(status='awaiting_payment'),
                name='ims_one_waiting_application',
            ),
        ]

    @classmethod
    def from_db(cls, db, field_names, values):
        instance = super().from_db(db, field_names, values)
        instance._status_in_db = instance.__dict__.get('status', '')
        return instance

    def refresh_from_db(self, *args, **kwargs):
        super().refresh_from_db(*args, **kwargs)
        self._status_in_db = self.__dict__.get('status', '')

    def save(self, *args, **kwargs):
        if not self.application_number:
            self.application_number = _gen_ref('APP', 6)
        self._refuse_unpaid()
        super().save(*args, **kwargs)
        self._status_in_db = self.__dict__.get('status', '')

    def _refuse_unpaid(self) -> None:
        """No code path hands an application to recruiters while its fee is open."""
        hidden = (self.Status.DRAFT, self.Status.AWAITING_PAYMENT)
        before, now = getattr(self, '_status_in_db', ''), self.__dict__.get('status', '')
        if before in hidden and now not in (*hidden, self.Status.WITHDRAWN) and not self.is_fee_cleared:
            raise ValidationError('This application waits for its fee, so it cannot move forward.')

    @property
    def is_received(self) -> bool:
        """The same rule as ``received`` on the queryset."""
        if self.status == self.Status.WITHDRAWN:
            return self.submitted_at is not None
        return self.status not in (self.Status.DRAFT, self.Status.AWAITING_PAYMENT)

    @property
    def is_open_but_not_owed(self) -> bool:
        """Closed before the fee was paid: there is a fee on paper, and nobody has to pay it."""
        open_states = (self.FeeStatus.UNPAID, self.FeeStatus.PENDING_VERIFICATION)
        return self.fee_status in open_states and not self.accepts_payment

    @property
    def is_fee_payable(self) -> bool:
        """Whether the applicant owes the fee now. A draft owes nothing yet."""
        return self.accepts_payment and self.status != self.Status.DRAFT

    @property
    def accepts_payment(self) -> bool:
        """
        Whether a payment that arrives settles the fee. That includes a draft: before fees held applications back,
        an applicant could start to pay for one. Nothing is taken for a closed application or a cancelled position.
        """
        return (
            not self.is_fee_cleared
            and self.fee_status in (self.FeeStatus.UNPAID, self.FeeStatus.PENDING_VERIFICATION)
            and self.status not in (self.Status.WITHDRAWN, self.Status.REJECTED)
            and self.opportunity.status != InternshipOpportunity.Status.CANCELLED
        )

    @property
    def average_review_score(self) -> Decimal | None:
        scores = list(self.reviews.values_list('weighted_score', flat=True))
        if not scores:
            return None
        return round(sum(scores) / Decimal(len(scores)), 2)

    @property
    def is_fee_cleared(self) -> bool:
        return self.fee_amount <= Decimal('0.00') or self.fee_status in {
            self.FeeStatus.PAID,
            self.FeeStatus.WAIVED,
        }

    def __str__(self):
        return f'{self.application_number} - {self.full_legal_name} ({self.opportunity.reference_number})'


class ApplicationDocument(models.Model):
    """Securely stored application attachments (CV, cover letter, transcripts, portfolio, supporting docs)."""

    class Category(models.TextChoices):
        CV = 'cv', 'CV / Resume'
        COVER_LETTER = 'cover_letter', 'Cover Letter'
        TRANSCRIPT = 'transcript', 'Academic Transcript'
        PORTFOLIO = 'portfolio', 'Portfolio Document'
        SUPPORTING = 'supporting', 'Additional Supporting Document'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    application = models.ForeignKey(
        InternshipApplication,
        on_delete=models.CASCADE,
        related_name='documents',
    )
    category = models.CharField(max_length=24, choices=Category.choices)
    title = models.CharField(max_length=180, blank=True)
    file = models.FileField(upload_to='internships/applications/documents/')
    original_filename = models.CharField(max_length=240, blank=True)
    file_size_bytes = models.PositiveIntegerField(default=0)
    uploaded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['category', '-uploaded_at']

    def __str__(self):
        return f'{self.get_category_display()} ({self.original_filename or self.pk})'


class ApplicationReview(models.Model):
    """Structured weighted scoring by one or more recruitment reviewers; private_notes strictly hidden from applicants."""

    class Recommendation(models.TextChoices):
        STRONG_YES = 'strong_yes', 'Strong Recommend'
        YES = 'yes', 'Recommend'
        NEUTRAL = 'neutral', 'Borderline / Waitlist'
        NO = 'no', 'Do Not Recommend'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    application = models.ForeignKey(
        InternshipApplication,
        on_delete=models.CASCADE,
        related_name='reviews',
    )
    reviewer = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='internship_application_reviews',
    )
    criteria_scores_json = models.JSONField(default=list, blank=True)
    weighted_score = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal('0.00'))
    recommendation = models.CharField(
        max_length=20,
        choices=Recommendation.choices,
        default=Recommendation.YES,
    )
    private_notes = models.TextField(blank=True, help_text='Strictly internal; never exposed to applicants.')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-updated_at']
        unique_together = [('application', 'reviewer')]

    def __str__(self):
        return f'Review {self.application.application_number} by {self.reviewer.email} ({self.weighted_score}%)'


class InterviewSchedule(models.Model):
    """Online or physical interview scheduling, applicant response, panel scoring, and private notes."""

    WITHHELD_FROM_EXPORT = frozenset({'questions_text', 'score', 'follow_up_actions'})
    WHY_WITHHELD = (
        'The questions, the score and the plans of the panel are left out, because they are part of an assessment and '
        'other people are asked the same questions.'
    )

    class InterviewType(models.TextChoices):
        ONLINE = 'online', 'Online Video Interview'
        PHYSICAL = 'physical', 'Physical / Onsite Interview'

    class ApplicantResponse(models.TextChoices):
        PENDING = 'pending', 'Awaiting Applicant Response'
        ACCEPTED = 'accepted', 'Confirmed by Applicant'
        RESCHEDULE_REQUESTED = 'reschedule_requested', 'Reschedule Requested'
        DECLINED = 'declined', 'Declined by Applicant'

    class Outcome(models.TextChoices):
        PENDING = 'pending', 'Pending Completion'
        RECOMMENDED = 'recommended', 'Recommended for Offer'
        HOLD = 'hold', 'Hold / Waitlist'
        NOT_RECOMMENDED = 'not_recommended', 'Not Recommended'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    application = models.ForeignKey(
        InternshipApplication,
        on_delete=models.CASCADE,
        related_name='interviews',
    )
    interview_type = models.CharField(max_length=16, choices=InterviewType.choices, default=InterviewType.ONLINE)
    scheduled_at = models.DateTimeField()
    time_zone = models.CharField(max_length=64, default='Africa/Nairobi')
    location_or_url = models.CharField(max_length=300)
    panel_members = models.ManyToManyField(
        settings.AUTH_USER_MODEL,
        blank=True,
        related_name='internship_interview_panels',
    )
    questions_text = models.TextField(blank=True)
    applicant_response = models.CharField(
        max_length=24,
        choices=ApplicantResponse.choices,
        default=ApplicantResponse.PENDING,
    )
    applicant_response_notes = models.TextField(blank=True)
    score = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    outcome = models.CharField(max_length=24, choices=Outcome.choices, default=Outcome.PENDING)
    private_notes = models.TextField(blank=True)
    follow_up_actions = models.TextField(blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='scheduled_internship_interviews',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-scheduled_at']

    def __str__(self):
        return f'Interview {self.application.application_number} @ {self.scheduled_at:%Y-%m-%d %H:%M}'


class InternshipOffer(models.Model):
    """Formal internship offer letter with PDF generation, acceptance deadline, and agreement version recording."""

    class Status(models.TextChoices):
        ISSUED = 'issued', 'Issued (Awaiting Response)'
        ACCEPTED = 'accepted', 'Accepted'
        DECLINED = 'declined', 'Declined'
        EXPIRED = 'expired', 'Expired'
        REVOKED = 'revoked', 'Revoked'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    offer_number = models.CharField(max_length=40, unique=True, editable=False)
    application = models.OneToOneField(
        InternshipApplication,
        on_delete=models.CASCADE,
        related_name='offer',
    )
    department = models.ForeignKey(Department, on_delete=models.PROTECT, related_name='internship_offers')
    supervisor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='offered_internships',
    )
    work_arrangement = models.CharField(
        max_length=16,
        choices=InternshipOpportunity.WorkArrangement.choices,
        default=InternshipOpportunity.WorkArrangement.REMOTE,
    )
    start_date = models.DateField(null=True, blank=True)
    end_date = models.DateField(null=True, blank=True)
    compensation_summary = models.CharField(max_length=240, blank=True)
    terms_and_conditions = models.TextField()
    agreement_version = models.CharField(max_length=32, default='IMS-AGR-2026.1')
    acceptance_deadline = models.DateField()
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.ISSUED, db_index=True)
    responded_at = models.DateTimeField(null=True, blank=True)
    decline_reason = models.TextField(blank=True)
    issued_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='issued_internship_offers',
    )
    offer_pdf_file = models.FileField(upload_to='internships/offers/', blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def save(self, *args, **kwargs):
        if not self.offer_number:
            self.offer_number = _gen_ref('OFF', 6)
        super().save(*args, **kwargs)

    def __str__(self):
        return f'{self.offer_number} ({self.application.full_legal_name})'


class InternshipEnrollmentQuerySet(DivisionRecordQuerySet):
    division_path = 'program__division'

    def public(self):
        """
        Accepted interns. One in a division that is not public counts only with a valid certificate, because a
        certificate can always be verified.
        """
        certificate = IssuedCertificate.objects.filter(
            enrollment=models.OuterRef('pk'), status=IssuedCertificate.Status.VALID
        )
        return self.accepted().filter(in_public_division(self.division_path) | models.Q(models.Exists(certificate)))

    def accepted(self):
        status = InternshipEnrollment.Status
        return self.filter(status__in=[
            status.ONBOARDING, status.ACTIVE, status.PAUSED, status.COMPLETION_REQUESTED, status.COMPLETED, status.ALUMNI,
        ])


class InternshipEnrollment(models.Model):
    """Active/completed/alumni internship record linked to existing accounts.User (no duplicate user account)."""

    WITHHELD_FROM_EXPORT = frozenset({'supervisor_recommendation_notes', 'completion_approval_notes'})
    WHY_WITHHELD = 'What staff wrote to each other about finishing the internship is left out, because it is part of an assessment.'

    class Status(models.TextChoices):
        ONBOARDING = 'onboarding', 'Onboarding in Progress'
        ACTIVE = 'active', 'Active Internship'
        PAUSED = 'paused', 'Paused'
        COMPLETION_REQUESTED = 'completion_requested', 'Completion Review Requested'
        COMPLETED = 'completed', 'Completed (Approved)'
        ALUMNI = 'alumni', 'Alumni'
        TERMINATED = 'terminated', 'Terminated'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    reference_number = models.CharField(max_length=40, unique=True, editable=False)
    intern = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='internship_enrollments',
    )
    application = models.OneToOneField(
        InternshipApplication,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='enrollment',
    )
    opportunity = models.ForeignKey(
        InternshipOpportunity,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='enrollments',
    )
    program = models.ForeignKey(
        InternshipProgram,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='enrollments',
    )
    title = models.CharField(max_length=200)
    department = models.ForeignKey(Department, on_delete=models.PROTECT, related_name='internship_enrollments')
    supervisor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='supervised_enrollments',
    )
    mentor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='mentored_enrollments',
    )
    category = models.CharField(
        max_length=24,
        choices=InternshipCategory.choices,
        default=InternshipCategory.HYBRID,
    )
    status = models.CharField(max_length=24, choices=Status.choices, default=Status.ONBOARDING, db_index=True)

    start_date = models.DateField(default=timezone.localdate)
    expected_end_date = models.DateField(null=True, blank=True)
    actual_end_date = models.DateField(null=True, blank=True)
    agreement_version_accepted = models.CharField(max_length=32, default='IMS-AGR-2026.1')
    attendance_enabled = models.BooleanField(default=False)
    learning_enabled = models.BooleanField(default=True)
    skills_acquired_csv = models.CharField(max_length=400, blank=True)

    # Completion approval workflow (Section 17)
    supervisor_completion_recommended = models.BooleanField(default=False)
    supervisor_recommendation_notes = models.TextField(blank=True)
    supervisor_recommended_at = models.DateTimeField(null=True, blank=True)
    completion_approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='approved_internship_completions',
    )
    completion_approved_at = models.DateTimeField(null=True, blank=True)
    completion_approval_notes = models.TextField(blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    objects = InternshipEnrollmentQuerySet.as_manager()

    class Meta:
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['status', 'department'], name='ims_enr_status_dept_idx'),
            models.Index(fields=['supervisor', 'status'], name='ims_enr_sup_status_idx'),
        ]

    def save(self, *args, **kwargs):
        if not self.reference_number:
            self.reference_number = _gen_ref('ENR', 6)
        super().save(*args, **kwargs)

    @property
    def is_onboarding_complete(self) -> bool:
        mandatory = self.onboarding_records.filter(requirement__is_mandatory=True)
        if not mandatory.exists():
            return True
        return not mandatory.filter(is_completed=False).exists()

    def evaluate_completion_readiness(self) -> dict:
        """Return explicit completion checklist enforcing Time-Based, Project-Based, or Hybrid rules."""
        today = timezone.localdate()
        items: list[dict] = []

        # 1. Onboarding mandatory items
        items.append({
            'key': 'onboarding',
            'label': 'Mandatory onboarding checklist & agreements completed',
            'passed': self.is_onboarding_complete,
            'detail': 'All mandatory onboarding requirements completed.' if self.is_onboarding_complete else 'Pending mandatory onboarding items.',
        })

        # 2. Duration check for Time-Based and Hybrid
        if self.category in {InternshipCategory.TIME_BASED, InternshipCategory.HYBRID}:
            dur_ok = True if not self.expected_end_date else (today >= self.expected_end_date)
            items.append({
                'key': 'duration',
                'label': 'Required internship duration satisfied',
                'passed': dur_ok,
                'detail': (
                    f'Target end date {self.expected_end_date} reached.'
                    if dur_ok and self.expected_end_date
                    else (
                        f'Target end date is {self.expected_end_date} (elapsed time alone does not auto-complete).'
                        if self.expected_end_date
                        else 'Flexible duration configured.'
                    )
                ),
            })

        # 3. Weekly/periodic reports check for Time-Based and Hybrid
        req_reports = self.program.required_reports_count if self.program else 1
        approved_reports = self.weekly_reports.filter(status=WeeklyReport.Status.APPROVED).count()
        if self.category in {InternshipCategory.TIME_BASED, InternshipCategory.HYBRID} and req_reports > 0:
            rep_ok = approved_reports >= req_reports
            items.append({
                'key': 'reports',
                'label': f'Approved periodic progress reports ({approved_reports}/{req_reports})',
                'passed': rep_ok,
                'detail': f'{approved_reports} of {req_reports} required reports approved by supervisor.',
            })

        # 4. Deliverables & Milestones for Project-Based and Hybrid (and mandatory tasks for Time-Based)
        assigned_tasks = self.assigned_tasks.exclude(status=InternTask.Status.CANCELLED)
        total_tasks = assigned_tasks.count()
        done_tasks = assigned_tasks.filter(status__in=[InternTask.Status.APPROVED, InternTask.Status.COMPLETED]).count()
        if self.category in {InternshipCategory.PROJECT_BASED, InternshipCategory.HYBRID}:
            member_projects = InternProject.objects.filter(members__enrollment=self).distinct()
            total_milestones = ProjectMilestone.objects.filter(project__in=member_projects).count()
            done_milestones = ProjectMilestone.objects.filter(project__in=member_projects, is_completed=True).count()
            approved_subs = self.work_submissions.filter(
                status__in=[WorkSubmission.Status.APPROVED, WorkSubmission.Status.APPROVED_WITH_COMMENTS]
            ).count()
            ms_ok = (total_milestones == 0) or (done_milestones >= total_milestones)
            items.append({
                'key': 'milestones',
                'label': f'Project milestones completed ({done_milestones}/{total_milestones})',
                'passed': ms_ok,
                'detail': f'{done_milestones} of {total_milestones} project milestones completed.',
            })
            sub_ok = approved_subs > 0 and (total_tasks == 0 or done_tasks >= total_tasks)
            items.append({
                'key': 'deliverables',
                'label': f'Approved work deliverables & assigned tasks ({done_tasks}/{total_tasks} tasks, {approved_subs} approved submissions)',
                'passed': sub_ok,
                'detail': (
                    'All assigned tasks and required project deliverables approved.'
                    if sub_ok
                    else 'At least one approved work submission and completion of all assigned tasks are required.'
                ),
            })
        else:
            tasks_ok = (total_tasks == 0) or (done_tasks >= total_tasks)
            items.append({
                'key': 'tasks',
                'label': f'Mandatory assigned tasks completed ({done_tasks}/{total_tasks})',
                'passed': tasks_ok,
                'detail': f'{done_tasks} of {total_tasks} assigned tasks approved/completed.',
            })

        # 5. Final evaluation completed
        min_score = self.program.minimum_evaluation_score if self.program else Decimal('60.00')
        final_eval = self.evaluations.filter(evaluation_type=InternEvaluation.EvaluationType.FINAL).first()
        eval_ok = bool(final_eval and final_eval.overall_score >= min_score)
        items.append({
            'key': 'final_evaluation',
            'label': f'Final supervisor evaluation completed (minimum {min_score}%)',
            'passed': eval_ok,
            'detail': (
                f'Final evaluation recorded: {final_eval.overall_score}%.'
                if final_eval
                else 'Final evaluation not yet recorded.'
            ),
        })

        # 6. Supervisor recommendation recorded
        items.append({
            'key': 'supervisor_recommendation',
            'label': 'Supervisor completion recommendation recorded',
            'passed': bool(self.supervisor_completion_recommended),
            'detail': (
                'Supervisor recommended completion.'
                if self.supervisor_completion_recommended
                else 'Awaiting supervisor completion recommendation.'
            ),
        })

        passed_count = sum(1 for item in items if item['passed'])
        progress_pct = round((passed_count / len(items)) * 100) if items else 0
        return {
            'all_met': all(item['passed'] for item in items),
            'passed_count': passed_count,
            'total_count': len(items),
            'progress_pct': progress_pct,
            'items': items,
        }

    def __str__(self):
        return f'{self.reference_number} - {self.intern.full_name or self.intern.email} ({self.title})'


class OnboardingRequirement(models.Model):
    """Admin-configurable onboarding checklist items and mandatory policy/agreement acknowledgments."""

    class RequirementType(models.TextChoices):
        PROFILE_CONFIRM = 'profile_confirm', 'Profile / Education Confirmation'
        AGREEMENT = 'agreement', 'Policy / Legal Agreement'
        IDENTITY_DOCUMENT = 'identity_document', 'Sensitive Identity / Verification Document'
        ORIENTATION = 'orientation', 'Orientation / Setup Step'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    program = models.ForeignKey(
        InternshipProgram,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='onboarding_requirements',
        help_text='Leave blank to apply globally to all internship programs.',
    )
    code = models.SlugField(max_length=64)
    title = models.CharField(max_length=180)
    requirement_type = models.CharField(
        max_length=24,
        choices=RequirementType.choices,
        default=RequirementType.AGREEMENT,
    )
    description = models.TextField(blank=True)
    agreement_text = models.TextField(blank=True)
    agreement_version = models.CharField(max_length=32, default='2026.1')
    is_mandatory = models.BooleanField(default=True)
    is_sensitive_identity_doc = models.BooleanField(
        default=False,
        help_text='If true, uploaded files are strictly restricted to HR/Coordinators/Admins (hidden from supervisors and other interns).',
    )
    display_order = models.PositiveSmallIntegerField(default=10)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['display_order', 'title']

    def __str__(self):
        return f'{self.title} ({"Mandatory" if self.is_mandatory else "Optional"})'


class OnboardingRecord(models.Model):
    """Per-intern tracking of each onboarding item, signed agreement version, and optional confidential document."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    enrollment = models.ForeignKey(
        InternshipEnrollment,
        on_delete=models.CASCADE,
        related_name='onboarding_records',
    )
    requirement = models.ForeignKey(
        OnboardingRequirement,
        on_delete=models.PROTECT,
        related_name='records',
    )
    is_completed = models.BooleanField(default=False)
    acknowledged_version = models.CharField(max_length=32, blank=True)
    notes = models.TextField(blank=True)
    document_file = models.FileField(upload_to='internships/onboarding/confidential/', blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    verified_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='verified_onboarding_records',
    )

    class Meta:
        ordering = ['requirement__display_order', 'requirement__title']
        unique_together = [('enrollment', 'requirement')]

    def __str__(self):
        return f'{self.enrollment.reference_number} - {self.requirement.title}'


class InternProject(models.Model):
    """Internship project workspace supporting solo or team assignments with milestones and individual accountability."""

    class Status(models.TextChoices):
        PLANNED = 'planned', 'Planned'
        NOT_STARTED = 'not_started', 'Not Started'
        IN_PROGRESS = 'in_progress', 'In Progress'
        UNDER_REVIEW = 'under_review', 'Under Review'
        REVISION_REQUIRED = 'revision_required', 'Revision Required'
        COMPLETED = 'completed', 'Completed'
        ON_HOLD = 'on_hold', 'On Hold'
        CANCELLED = 'cancelled', 'Cancelled'

    class Priority(models.TextChoices):
        LOW = 'low', 'Low'
        MEDIUM = 'medium', 'Medium'
        HIGH = 'high', 'High'
        CRITICAL = 'critical', 'Critical'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    reference_number = models.CharField(max_length=40, unique=True, editable=False)
    title = models.CharField(max_length=200)
    description = models.TextField()
    objectives = models.TextField(blank=True)
    expected_outcomes = models.TextField(blank=True)
    department = models.ForeignKey(Department, on_delete=models.PROTECT, related_name='intern_projects')
    supervisor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='supervised_intern_projects',
    )
    mentor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='mentored_intern_projects',
    )
    start_date = models.DateField(default=timezone.localdate)
    target_completion_date = models.DateField(null=True, blank=True)
    category = models.CharField(max_length=100, default='Clinical AI & Software Engineering')
    priority = models.CharField(max_length=16, choices=Priority.choices, default=Priority.MEDIUM)
    required_technologies = models.CharField(max_length=320, blank=True)
    completion_criteria = models.TextField(blank=True)
    instructions_file = models.FileField(upload_to='internships/projects/instructions/', blank=True)
    status = models.CharField(max_length=24, choices=Status.choices, default=Status.IN_PROGRESS, db_index=True)
    final_evaluation_notes = models.TextField(blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='created_intern_projects',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']

    def save(self, *args, **kwargs):
        if not self.reference_number:
            self.reference_number = _gen_ref('PRJ', 6)
        super().save(*args, **kwargs)

    @property
    def completion_percentage(self) -> int:
        ms = self.milestones.all()
        if ms.exists():
            total = ms.count()
            done = ms.filter(is_completed=True).count()
            return round((done / total) * 100)
        tasks = self.tasks.exclude(status=InternTask.Status.CANCELLED)
        if tasks.exists():
            done = tasks.filter(status__in=[InternTask.Status.APPROVED, InternTask.Status.COMPLETED]).count()
            return round((done / tasks.count()) * 100)
        return 100 if self.status == self.Status.COMPLETED else 0

    def __str__(self):
        return f'{self.reference_number} - {self.title}'


class ProjectMember(models.Model):
    """Links individual interns to a project with explicit responsibilities and accountability."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey(InternProject, on_delete=models.CASCADE, related_name='members')
    enrollment = models.ForeignKey(
        InternshipEnrollment,
        on_delete=models.CASCADE,
        related_name='project_memberships',
    )
    role_title = models.CharField(max_length=120, default='Intern Contributor')
    assigned_responsibilities = models.TextField(blank=True)
    contribution_summary = models.TextField(blank=True)
    joined_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = [('project', 'enrollment')]
        ordering = ['joined_at']

    def __str__(self):
        return f'{self.enrollment.intern.email} on {self.project.reference_number}'


class ProjectMilestone(models.Model):
    """Key deliverable milestone inside an InternProject."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey(InternProject, on_delete=models.CASCADE, related_name='milestones')
    title = models.CharField(max_length=180)
    description = models.TextField(blank=True)
    deliverable_description = models.TextField(blank=True)
    due_date = models.DateField(null=True, blank=True)
    weight_pct = models.PositiveSmallIntegerField(default=25)
    is_completed = models.BooleanField(default=False)
    completed_at = models.DateTimeField(null=True, blank=True)
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='approved_intern_milestones',
    )

    class Meta:
        ordering = ['due_date', 'title']

    def __str__(self):
        return f'{self.project.reference_number}: {self.title}'


class InternTask(models.Model):
    """Assigned task inside a project with subtasks, dependencies, recurrence, and full status workflow."""

    WITHHELD_FROM_EXPORT = frozenset({'supporting_file'})
    WHY_WITHHELD = 'Files that staff added to explain a task are left out, because they are material of the organization.'

    class Status(models.TextChoices):
        ASSIGNED = 'assigned', 'Assigned'
        ACCEPTED = 'accepted', 'Accepted'
        IN_PROGRESS = 'in_progress', 'In Progress'
        SUBMITTED = 'submitted', 'Submitted'
        UNDER_REVIEW = 'under_review', 'Under Review'
        REVISION_REQUIRED = 'revision_required', 'Revision Required'
        APPROVED = 'approved', 'Approved'
        REJECTED = 'rejected', 'Rejected'
        COMPLETED = 'completed', 'Completed'
        CANCELLED = 'cancelled', 'Cancelled'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    task_code = models.CharField(max_length=40, unique=True, editable=False)
    project = models.ForeignKey(InternProject, on_delete=models.CASCADE, related_name='tasks')
    milestone = models.ForeignKey(
        ProjectMilestone,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='tasks',
    )
    parent_task = models.ForeignKey(
        'self',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='subtasks',
    )
    depends_on = models.ForeignKey(
        'self',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='dependent_tasks',
    )
    assigned_enrollment = models.ForeignKey(
        InternshipEnrollment,
        on_delete=models.CASCADE,
        related_name='assigned_tasks',
    )
    title = models.CharField(max_length=200)
    description = models.TextField()
    instructions = models.TextField(blank=True)
    required_deliverables = models.TextField(blank=True)
    acceptance_criteria = models.TextField(blank=True)
    supporting_file = models.FileField(upload_to='internships/tasks/resources/', blank=True)
    priority = models.CharField(
        max_length=16,
        choices=InternProject.Priority.choices,
        default=InternProject.Priority.MEDIUM,
    )
    estimated_hours = models.DecimalField(max_digits=6, decimal_places=1, null=True, blank=True)
    is_recurring = models.BooleanField(default=False)
    recurrence_rule = models.CharField(max_length=80, blank=True)
    start_date = models.DateField(default=timezone.localdate)
    due_date = models.DateField(null=True, blank=True, db_index=True)
    status = models.CharField(max_length=24, choices=Status.choices, default=Status.ASSIGNED, db_index=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='created_intern_tasks',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['due_date', '-created_at']
        indexes = [
            models.Index(fields=['assigned_enrollment', 'status'], name='ims_task_enr_status_idx'),
        ]

    def save(self, *args, **kwargs):
        if not self.task_code:
            self.task_code = _gen_ref('TSK', 6)
        super().save(*args, **kwargs)

    @property
    def is_overdue(self) -> bool:
        if not self.due_date:
            return False
        if self.status in {self.Status.APPROVED, self.Status.COMPLETED, self.Status.CANCELLED}:
            return False
        return timezone.localdate() > self.due_date

    def __str__(self):
        return f'{self.task_code} - {self.title}'


class WorkSubmission(models.Model):
    """Parent work submission record linking an intern's deliverable to a project/task/milestone."""

    class Status(models.TextChoices):
        SUBMITTED = 'submitted', 'Submitted'
        UNDER_REVIEW = 'under_review', 'Under Review'
        APPROVED = 'approved', 'Approved'
        APPROVED_WITH_COMMENTS = 'approved_with_comments', 'Approved with Comments'
        REVISION_REQUIRED = 'revision_required', 'Revision Required'
        REJECTED = 'rejected', 'Rejected'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    submission_code = models.CharField(max_length=40, unique=True, editable=False)
    enrollment = models.ForeignKey(
        InternshipEnrollment,
        on_delete=models.CASCADE,
        related_name='work_submissions',
    )
    project = models.ForeignKey(InternProject, on_delete=models.CASCADE, related_name='work_submissions')
    task = models.ForeignKey(
        InternTask,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='work_submissions',
    )
    milestone = models.ForeignKey(
        ProjectMilestone,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='work_submissions',
    )
    title = models.CharField(max_length=200)
    current_version_number = models.PositiveSmallIntegerField(default=1)
    status = models.CharField(max_length=24, choices=Status.choices, default=Status.SUBMITTED, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-updated_at']

    def save(self, *args, **kwargs):
        if not self.submission_code:
            self.submission_code = _gen_ref('SUB', 6)
        super().save(*args, **kwargs)

    @property
    def latest_version(self) -> SubmissionVersion | None:
        return self.versions.order_by('-version_number').first()

    def __str__(self):
        return f'{self.submission_code} - {self.title} (v{self.current_version_number})'


class SubmissionVersion(models.Model):
    """Immutable versioned work submission record; previous versions are never overwritten or deleted."""

    class Decision(models.TextChoices):
        PENDING = 'pending', 'Pending Review'
        APPROVED = 'approved', 'Approved'
        APPROVED_WITH_COMMENTS = 'approved_with_comments', 'Approved with Comments'
        REVISION_REQUIRED = 'revision_required', 'Revision Required'
        REJECTED = 'rejected', 'Rejected'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    submission = models.ForeignKey(WorkSubmission, on_delete=models.CASCADE, related_name='versions')
    version_number = models.PositiveSmallIntegerField(default=1)
    submitted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='intern_submission_versions',
    )
    description = models.TextField()
    repository_url = models.URLField(blank=True)
    demo_video_url = models.URLField(blank=True)
    external_links = models.TextField(blank=True)
    intern_comments = models.TextField(blank=True)
    contribution_declaration = models.TextField(blank=True)
    submitted_at = models.DateTimeField(auto_now_add=True)

    # Supervisor review fields
    decision = models.CharField(max_length=24, choices=Decision.choices, default=Decision.PENDING)
    score = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    feedback_to_intern = models.TextField(blank=True)
    private_reviewer_notes = models.TextField(
        blank=True,
        help_text='Confidential supervisor/mentor evaluation notes; never shown to the intern.',
    )
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='reviewed_intern_submissions',
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-version_number']
        unique_together = [('submission', 'version_number')]

    def delete(self, *args, **kwargs):
        raise ValidationError('Submission versions are immutable audit records and cannot be deleted.')

    def __str__(self):
        return f'{self.submission.submission_code} v{self.version_number} ({self.decision})'


class SubmissionAttachment(models.Model):
    """Uploaded files attached to a specific SubmissionVersion with optional file-level supervisor comment."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    version = models.ForeignKey(SubmissionVersion, on_delete=models.CASCADE, related_name='attachments')
    file = models.FileField(upload_to='internships/submissions/files/')
    original_filename = models.CharField(max_length=240)
    file_size_bytes = models.PositiveIntegerField(default=0)
    supervisor_file_comment = models.TextField(blank=True)
    uploaded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['uploaded_at']

    def __str__(self):
        return f'{self.original_filename} ({self.version})'


class WeeklyReport(models.Model):
    """Weekly or periodic progress report submitted by intern and reviewed by supervisor."""

    class Status(models.TextChoices):
        SUBMITTED = 'submitted', 'Submitted'
        APPROVED = 'approved', 'Approved'
        CORRECTION_REQUIRED = 'correction_required', 'Correction Required'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    enrollment = models.ForeignKey(
        InternshipEnrollment,
        on_delete=models.CASCADE,
        related_name='weekly_reports',
    )
    period_start = models.DateField()
    period_end = models.DateField()
    tasks_completed = models.TextField()
    tasks_in_progress = models.TextField(blank=True)
    work_submitted_summary = models.TextField(blank=True)
    skills_learned = models.TextField(blank=True)
    challenges_encountered = models.TextField(blank=True)
    solutions_attempted = models.TextField(blank=True)
    hours_worked = models.DecimalField(max_digits=5, decimal_places=1, null=True, blank=True)
    work_links = models.TextField(blank=True)
    next_period_plans = models.TextField(blank=True)
    support_needed = models.TextField(blank=True)

    status = models.CharField(max_length=24, choices=Status.choices, default=Status.SUBMITTED, db_index=True)
    supervisor_feedback = models.TextField(blank=True)
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='reviewed_weekly_reports',
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-period_end', '-created_at']

    def __str__(self):
        return f'Report {self.enrollment.reference_number} ({self.period_start} to {self.period_end})'


class AttendanceRecord(models.Model):
    """Optional daily attendance log enabled only for programs/enrollments that require attendance."""

    class Status(models.TextChoices):
        PRESENT = 'present', 'Present'
        REMOTE_ACTIVITY = 'remote_activity', 'Remote Participation Evidence'
        ABSENT = 'absent', 'Absent'
        EXCUSED = 'excused', 'Excused / Approved Leave'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    enrollment = models.ForeignKey(
        InternshipEnrollment,
        on_delete=models.CASCADE,
        related_name='attendance_records',
    )
    work_date = models.DateField(default=timezone.localdate)
    check_in = models.TimeField(null=True, blank=True)
    check_out = models.TimeField(null=True, blank=True)
    hours_logged = models.DecimalField(max_digits=4, decimal_places=1, default=Decimal('0.0'))
    status = models.CharField(max_length=24, choices=Status.choices, default=Status.PRESENT)
    notes = models.TextField(blank=True)
    supervisor_approved = models.BooleanField(default=False)
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='approved_intern_attendance',
    )

    class Meta:
        ordering = ['-work_date']
        unique_together = [('enrollment', 'work_date')]

    def __str__(self):
        return f'{self.enrollment.reference_number} {self.work_date} ({self.status})'


class LeaveRequest(models.Model):
    """Intern leave request with supervisor approval."""

    class Status(models.TextChoices):
        PENDING = 'pending', 'Pending Approval'
        APPROVED = 'approved', 'Approved'
        REJECTED = 'rejected', 'Rejected'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    enrollment = models.ForeignKey(
        InternshipEnrollment,
        on_delete=models.CASCADE,
        related_name='leave_requests',
    )
    start_date = models.DateField()
    end_date = models.DateField()
    reason = models.TextField()
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.PENDING)
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='reviewed_intern_leaves',
    )
    decision_notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f'Leave {self.enrollment.reference_number} ({self.start_date} to {self.end_date})'


class LearningResource(models.Model):
    """Assigned training resources: readings, documents, videos, tutorials, courses, exercises, or quizzes."""

    class ResourceType(models.TextChoices):
        READING = 'reading', 'Reading Material'
        DOCUMENT = 'document', 'Document / Handbook'
        VIDEO = 'video', 'Video Lecture'
        TUTORIAL = 'tutorial', 'Hands-On Tutorial'
        COURSE = 'course', 'Online Course'
        EXERCISE = 'exercise', 'Technical Exercise'
        QUIZ = 'quiz', 'Assessment / Quiz'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    program = models.ForeignKey(
        InternshipProgram,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='learning_resources',
    )
    project = models.ForeignKey(
        InternProject,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='learning_resources',
    )
    title = models.CharField(max_length=200)
    resource_type = models.CharField(max_length=20, choices=ResourceType.choices, default=ResourceType.TUTORIAL)
    description = models.TextField(blank=True)
    external_url = models.URLField(blank=True)
    resource_file = models.FileField(upload_to='internships/learning/resources/', blank=True)
    skill_tag = models.CharField(max_length=120, blank=True)
    is_mandatory = models.BooleanField(default=False)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='created_learning_resources',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.title} ({self.get_resource_type_display()})'


class LearningCompletion(models.Model):
    """Tracks intern completion, assessment score, and skills acquired per learning resource."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    enrollment = models.ForeignKey(
        InternshipEnrollment,
        on_delete=models.CASCADE,
        related_name='learning_completions',
    )
    resource = models.ForeignKey(LearningResource, on_delete=models.CASCADE, related_name='completions')
    is_completed = models.BooleanField(default=False)
    assessment_score = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    skills_gained = models.CharField(max_length=240, blank=True)
    supervisor_feedback = models.TextField(blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        unique_together = [('enrollment', 'resource')]

    def __str__(self):
        return f'{self.enrollment.reference_number} - {self.resource.title}'


class EvaluationCriterion(models.Model):
    """Admin-configurable weighted performance evaluation criteria."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    program = models.ForeignKey(
        InternshipProgram,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='evaluation_criteria',
    )
    name = models.CharField(max_length=120)
    description = models.TextField(blank=True)
    weight = models.PositiveSmallIntegerField(default=10)
    max_score = models.PositiveSmallIntegerField(default=100)
    is_active = models.BooleanField(default=True)
    display_order = models.PositiveSmallIntegerField(default=10)

    class Meta:
        ordering = ['display_order', 'name']

    def __str__(self):
        return f'{self.name} (weight {self.weight})'


class InternEvaluation(models.Model):
    """Structured initial, periodic, midterm, milestone, final, self, or mentor evaluation."""

    class EvaluationType(models.TextChoices):
        INITIAL = 'initial', 'Initial Assessment'
        PERIODIC = 'periodic', 'Periodic Assessment'
        MIDTERM = 'midterm', 'Midterm Evaluation'
        MILESTONE = 'milestone', 'Milestone Evaluation'
        FINAL = 'final', 'Final Evaluation'
        SELF_ASSESSMENT = 'self_assessment', 'Intern Self-Assessment'
        MENTOR_FEEDBACK = 'mentor_feedback', 'Mentor Feedback'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    enrollment = models.ForeignKey(
        InternshipEnrollment,
        on_delete=models.CASCADE,
        related_name='evaluations',
    )
    evaluator = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='authored_intern_evaluations',
    )
    evaluation_type = models.CharField(max_length=24, choices=EvaluationType.choices, default=EvaluationType.FINAL)
    criteria_scores_json = models.JSONField(default=list, blank=True)
    overall_score = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal('0.00'))
    strengths = models.TextField(blank=True)
    areas_for_improvement = models.TextField(blank=True)
    feedback_to_intern = models.TextField(blank=True)
    private_notes = models.TextField(blank=True, help_text='Internal notes hidden from intern.')
    recommend_completion = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.get_evaluation_type_display()} for {self.enrollment.reference_number} ({self.overall_score}%)'


class MentoringSession(models.Model):
    """Recorded supervisor/mentor meetings, coaching sessions, and action items."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    enrollment = models.ForeignKey(
        InternshipEnrollment,
        on_delete=models.CASCADE,
        related_name='mentoring_sessions',
    )
    project = models.ForeignKey(
        InternProject,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='mentoring_sessions',
    )
    host = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='hosted_mentoring_sessions',
    )
    session_date = models.DateTimeField(default=timezone.now)
    topic = models.CharField(max_length=200)
    summary = models.TextField()
    action_items = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-session_date']

    def __str__(self):
        return f'{self.topic} ({self.enrollment.reference_number})'


class WorkspaceComment(models.Model):
    """A comment in a project or on a task. Messages between an intern and the supervisor are in the ``chat`` app."""

    class ChannelType(models.TextChoices):
        PROJECT = 'project', 'Project Discussion'
        TASK = 'task', 'Task Comment'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    channel_type = models.CharField(max_length=20, choices=ChannelType.choices, default=ChannelType.PROJECT)
    enrollment = models.ForeignKey(
        InternshipEnrollment,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='messages',
    )
    project = models.ForeignKey(
        InternProject,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='comments',
    )
    task = models.ForeignKey(
        InternTask,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='comments',
    )
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='internship_comments',
    )
    body = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['created_at']

    def __str__(self):
        return f'{self.channel_type} by {self.author.email}'


class InternshipNotification(models.Model):
    """Centralized in-platform + email notification log with optional deduplication key."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    recipient = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='internship_notifications',
    )
    event_type = models.CharField(max_length=64, db_index=True)
    subject = models.CharField(max_length=220)
    body = models.TextField()
    target_url = models.CharField(max_length=300, blank=True)
    dedup_key = models.CharField(max_length=140, blank=True, db_index=True)
    is_read = models.BooleanField(default=False, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.event_type} -> {self.recipient.email}'


class CertificateTemplate(models.Model):
    """Administrator-configurable A4 landscape certificate template with organization branding & signatories."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=160)
    organization_name = models.CharField(
        max_length=180, default='Multition Health Tech', validators=[refuse_control_characters]
    )
    organization_subtitle = models.CharField(
        max_length=200,
        validators=[refuse_control_characters],
        default='Clinical AI Research, Digital Health & Engineering Fellowship Program',
    )
    logo_file = models.FileField(upload_to='internships/certificates/logos/', blank=True)
    primary_color_hex = models.CharField(max_length=16, default='#102D43')
    accent_color_hex = models.CharField(max_length=16, default='#159A9C')
    gold_color_hex = models.CharField(max_length=16, default='#B8933F')
    heading_font = models.CharField(max_length=64, default='Helvetica-Bold')
    body_font = models.CharField(max_length=64, default='Times-Roman')
    body_wording_template = models.TextField(
        default=(
            'This certifies that {recipient_name} has satisfactorily completed the {internship_title} '
            'in the {department_name} department from {start_date} to {completion_date}, having fulfilled '
            'all required technical deliverables, supervision reviews, and formal evaluation standards.'
        )
    )
    director_name = models.CharField(max_length=160, default='Tirop Meshack', validators=[refuse_control_characters])
    director_title = models.CharField(
        max_length=160, default='Director, Multition Health Tech', validators=[refuse_control_characters]
    )
    director_signature_file = models.FileField(upload_to='internships/certificates/signatures/', blank=True)
    default_supervisor_title = models.CharField(max_length=160, default='Internship Supervisor')
    is_default = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-is_default', 'name']

    def __str__(self):
        return self.name


class IssuedCertificate(models.Model):
    """Official A4 landscape branded PDF certificate with QR verification, versioning, revocation, and reissuance."""

    class CertificateType(models.TextChoices):
        COMPLETION = 'completion', 'Certificate of Completion'
        EXCELLENCE = 'excellence', 'Certificate of Excellence'
        PARTICIPATION = 'participation', 'Certificate of Participation'
        ACHIEVEMENT = 'achievement', 'Certificate of Achievement'
        TRAINING = 'training', 'Certificate of Training'

    class Status(models.TextChoices):
        VALID = 'valid', 'Valid & Active'
        REVOKED = 'revoked', 'Revoked'
        SUPERSEDED = 'superseded', 'Superseded by Reissued Version'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    certificate_number = models.CharField(max_length=48, unique=True, db_index=True, editable=False)
    enrollment = models.ForeignKey(
        InternshipEnrollment,
        on_delete=models.PROTECT,
        related_name='certificates',
    )
    template = models.ForeignKey(
        CertificateTemplate,
        on_delete=models.PROTECT,
        related_name='issued_certificates',
    )
    certificate_type = models.CharField(
        max_length=24,
        choices=CertificateType.choices,
        default=CertificateType.COMPLETION,
    )
    version_number = models.PositiveSmallIntegerField(default=1)
    recipient_full_name = models.CharField(max_length=180)
    internship_or_project_title = models.CharField(max_length=240)
    department_name = models.CharField(max_length=160)
    start_date = models.DateField()
    completion_date = models.DateField()

    # Dual mandatory signatures (Supervisor + Director)
    supervisor_name = models.CharField(max_length=160)
    supervisor_title = models.CharField(max_length=160, default='Internship Supervisor')
    director_name = models.CharField(max_length=160)
    director_title = models.CharField(max_length=160, default='Director, Multition Health Tech')

    status = models.CharField(max_length=16, choices=Status.choices, default=Status.VALID, db_index=True)
    revocation_reason = models.TextField(blank=True)
    revoked_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='revoked_internship_certificates',
    )
    revoked_at = models.DateTimeField(null=True, blank=True)
    correction_request_notes = models.TextField(blank=True)

    pdf_file = models.FileField(upload_to='internships/certificates/issued/', blank=True)
    pdf_sha256 = models.CharField(max_length=64, blank=True)
    issued_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='authorized_internship_certificates',
    )
    issued_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-issued_at']

    def save(self, *args, **kwargs):
        if self.certificate_number:
            return super().save(*args, **kwargs)
        for tries_left in (2, 1, 0):
            self.certificate_number = new_intern_number()
            try:
                with transaction.atomic():
                    return super().save(*args, **kwargs)
            except IntegrityError:
                taken = IssuedCertificate.objects.filter(certificate_number=self.certificate_number).exists()
                self.certificate_number = ''
                if not (taken and tries_left):
                    raise

    @property
    def can_be_downloaded(self) -> bool:
        """The file of a revoked or replaced certificate looks valid, so nobody gets it any more."""
        return self.status == self.Status.VALID and bool(self.pdf_file)

    def get_verification_url(self) -> str:
        return reverse('internships:verify_certificate_detail', kwargs={'certificate_number': self.certificate_number})

    def __str__(self):
        return f'{self.certificate_number} - {self.recipient_full_name} ({self.get_status_display()})'


class CertificateVerificationLog(models.Model):
    """Audit record of public online/QR certificate verification checks."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    certificate = models.ForeignKey(
        IssuedCertificate,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='verification_logs',
    )
    queried_number = models.CharField(max_length=64, db_index=True)
    result_status = models.CharField(max_length=24)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    verified_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-verified_at']

    def __str__(self):
        return f'Verify {self.queried_number} -> {self.result_status}'


class CertificateBatch(CertificateBatchBase):
    """Certificates issued to many interns in one go."""

    certificate_type = models.CharField(max_length=24, choices=IssuedCertificate.CertificateType.choices)
    template = models.ForeignKey(CertificateTemplate, on_delete=models.PROTECT, related_name='+')
    replace_valid = models.BooleanField(
        default=False, help_text='Also issue to people who have a valid certificate. The old one is then superseded.'
    )

    class Meta(CertificateBatchBase.Meta):
        verbose_name_plural = 'certificate batches'

    def __str__(self):
        return f'{self.get_certificate_type_display()}, {self.created_at:%Y-%m-%d %H:%M}'


class CertificateBatchItem(CertificateBatchItemBase):
    batch = models.ForeignKey(CertificateBatch, on_delete=models.CASCADE, related_name='items')
    enrollment = models.ForeignKey(InternshipEnrollment, on_delete=models.PROTECT, related_name='certificate_batch_items')
    certificate = models.OneToOneField(
        IssuedCertificate, on_delete=models.SET_NULL, null=True, blank=True, related_name='batch_item'
    )

    class Meta:
        constraints = [models.UniqueConstraint(fields=['batch', 'enrollment'], name='ims_cert_batch_once')]
