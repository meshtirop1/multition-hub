"""Django Admin registration for the Multition Internship Management System (IMS)."""

from django.contrib import admin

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
    InternshipEnrollment,
    InternshipNotification,
    InternshipOffer,
    InternshipOpportunity,
    InternshipProfile,
    InternshipProgram,
    InternTask,
    InterviewSchedule,
    IssuedCertificate,
    LearningCompletion,
    LearningResource,
    LeaveRequest,
    MentoringSession,
    OnboardingRecord,
    OnboardingRequirement,
    ProjectMember,
    ProjectMilestone,
    SubmissionAttachment,
    SubmissionVersion,
    WeeklyReport,
    WorkSubmission,
    WorkspaceComment,
)


class ReceivedApplicationsMixin:
    """Lists and choices leave out applications that wait for their fee, like the recruitment pages do."""

    def get_queryset(self, request):
        waiting = InternshipApplication.objects.exclude(pk__in=InternshipApplication.objects.received())
        return super().get_queryset(request).exclude(application__in=waiting)

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == 'application':
            kwargs['queryset'] = InternshipApplication.objects.received()
        return super().formfield_for_foreignkey(db_field, request, **kwargs)


@admin.register(InternshipProfile)
class InternshipProfileAdmin(admin.ModelAdmin):
    list_display = (
        'user',
        'is_supervisor',
        'is_mentor',
        'is_recruitment_officer',
        'is_coordinator',
        'is_director',
        'is_alumni',
        'institution',
    )
    list_filter = ('is_supervisor', 'is_mentor', 'is_recruitment_officer', 'is_coordinator', 'is_director', 'is_alumni')
    search_fields = ('user__email', 'user__full_name', 'institution', 'skills_csv')


@admin.register(InternshipProgram)
class InternshipProgramAdmin(admin.ModelAdmin):
    list_display = ('code', 'name', 'division', 'department', 'default_category', 'default_application_fee', 'fee_currency', 'attendance_required', 'is_active')
    list_filter = ('division', 'default_category', 'attendance_required', 'is_active', 'department')
    search_fields = ('code', 'name')
    # Fees are set by two people on the fees page of finance. These old fields are kept as a record.
    readonly_fields = ('default_application_fee', 'fee_currency')


@admin.register(InternshipOpportunity)
class InternshipOpportunityAdmin(admin.ModelAdmin):
    list_display = (
        'reference_number',
        'title',
        'department',
        'category',
        'work_arrangement',
        'status',
        'visibility',
        'close_date',
    )
    list_filter = ('status', 'visibility', 'category', 'work_arrangement', 'department')
    search_fields = ('reference_number', 'title', 'technical_specialization', 'required_skills')
    prepopulated_fields = {'slug': ('title',)}

    def get_readonly_fields(self, request, obj=None):
        cancelled = obj is not None and obj.status == InternshipOpportunity.Status.CANCELLED
        fields = ('application_fee_amount', 'application_fee_currency')
        return (*fields, 'status') if cancelled else fields

    def formfield_for_choice_field(self, db_field, request, **kwargs):
        field = super().formfield_for_choice_field(db_field, request, **kwargs)
        if db_field.name == 'status':
            # Cancelling is done on the recruitment pages, which look after the fees that were paid.
            field.choices = [
                choice for choice in field.choices if choice[0] != InternshipOpportunity.Status.CANCELLED
            ]
        return field

    def has_delete_permission(self, request, obj=None):
        # The delete page would name applicants who still have to pay. Archive or cancel a position instead.
        return False


class ApplicationDocumentInline(admin.TabularInline):
    model = ApplicationDocument
    extra = 0
    can_delete = False

    def has_add_permission(self, request, obj=None):
        return False


@admin.register(InternshipApplication)
class InternshipApplicationAdmin(admin.ModelAdmin):
    list_display = (
        'application_number',
        'full_legal_name',
        'opportunity',
        'status',
        'fee_amount',
        'fee_currency',
        'fee_status',
        'payment_reference',
        'submitted_at',
    )
    list_filter = ('status', 'fee_status', 'opportunity__department', 'preferred_category')
    search_fields = ('application_number', 'full_legal_name', 'email', 'payment_reference')
    inlines = [ApplicationDocumentInline]
    # The stage changes on the recruitment pages and the fee on the finance pages, both with an audit entry.
    readonly_fields = (
        'opportunity', 'applicant', 'status', 'submitted_at', 'fee_amount', 'fee_currency', 'fee_status', 'fee_rule',
        'fee_charged_amount', 'fee_charged_at', 'paid_at', 'paid_amount', 'paid_currency', 'exchange_rate',
        'payment_method', 'payment_reference', 'paystack_reference', 'fee_webhook_event_id', 'fee_verified_by',
        'fee_waiver_reason',
    )

    def get_queryset(self, request):
        return super().get_queryset(request).filter(pk__in=InternshipApplication.objects.received())

    def has_add_permission(self, request):
        return False


@admin.register(ApplicationReview)
class ApplicationReviewAdmin(ReceivedApplicationsMixin, admin.ModelAdmin):
    list_display = ('application', 'reviewer', 'weighted_score', 'recommendation', 'updated_at')
    list_filter = ('recommendation',)


@admin.register(InterviewSchedule)
class InterviewScheduleAdmin(ReceivedApplicationsMixin, admin.ModelAdmin):
    list_display = ('application', 'interview_type', 'scheduled_at', 'applicant_response', 'score', 'outcome')
    list_filter = ('interview_type', 'applicant_response', 'outcome')


@admin.register(InternshipOffer)
class InternshipOfferAdmin(ReceivedApplicationsMixin, admin.ModelAdmin):
    list_display = ('offer_number', 'application', 'department', 'supervisor', 'status', 'acceptance_deadline', 'agreement_version')
    list_filter = ('status', 'department', 'work_arrangement')
    search_fields = ('offer_number', 'application__full_legal_name')


@admin.register(InternshipEnrollment)
class InternshipEnrollmentAdmin(ReceivedApplicationsMixin, admin.ModelAdmin):
    list_display = ('reference_number', 'intern', 'title', 'department', 'supervisor', 'category', 'status', 'start_date', 'expected_end_date')
    list_filter = ('status', 'category', 'department', 'attendance_enabled')
    search_fields = ('reference_number', 'title', 'intern__email', 'intern__full_name')


@admin.register(OnboardingRequirement)
class OnboardingRequirementAdmin(admin.ModelAdmin):
    list_display = ('title', 'program', 'requirement_type', 'is_mandatory', 'is_sensitive_identity_doc', 'display_order', 'is_active')
    list_filter = ('requirement_type', 'is_mandatory', 'is_sensitive_identity_doc', 'is_active')


@admin.register(OnboardingRecord)
class OnboardingRecordAdmin(admin.ModelAdmin):
    list_display = ('enrollment', 'requirement', 'is_completed', 'acknowledged_version', 'completed_at')
    list_filter = ('is_completed',)


class ProjectMemberInline(admin.TabularInline):
    model = ProjectMember
    extra = 0


class ProjectMilestoneInline(admin.TabularInline):
    model = ProjectMilestone
    extra = 0


@admin.register(InternProject)
class InternProjectAdmin(admin.ModelAdmin):
    list_display = ('reference_number', 'title', 'department', 'supervisor', 'priority', 'status', 'target_completion_date')
    list_filter = ('status', 'priority', 'department')
    search_fields = ('reference_number', 'title', 'required_technologies')
    inlines = [ProjectMemberInline, ProjectMilestoneInline]


@admin.register(InternTask)
class InternTaskAdmin(admin.ModelAdmin):
    list_display = ('task_code', 'title', 'project', 'assigned_enrollment', 'priority', 'status', 'due_date')
    list_filter = ('status', 'priority', 'project__department')
    search_fields = ('task_code', 'title')


class SubmissionVersionInline(admin.TabularInline):
    model = SubmissionVersion
    extra = 0
    readonly_fields = ('version_number', 'submitted_by', 'submitted_at')


@admin.register(WorkSubmission)
class WorkSubmissionAdmin(admin.ModelAdmin):
    list_display = ('submission_code', 'title', 'enrollment', 'project', 'current_version_number', 'status', 'updated_at')
    list_filter = ('status', 'project__department')
    search_fields = ('submission_code', 'title')
    inlines = [SubmissionVersionInline]


@admin.register(SubmissionAttachment)
class SubmissionAttachmentAdmin(admin.ModelAdmin):
    list_display = ('original_filename', 'version', 'file_size_bytes', 'uploaded_at')


@admin.register(WeeklyReport)
class WeeklyReportAdmin(admin.ModelAdmin):
    list_display = ('enrollment', 'period_start', 'period_end', 'hours_worked', 'status', 'reviewed_by')
    list_filter = ('status',)


@admin.register(AttendanceRecord)
class AttendanceRecordAdmin(admin.ModelAdmin):
    list_display = ('enrollment', 'work_date', 'check_in', 'check_out', 'hours_logged', 'status', 'supervisor_approved')
    list_filter = ('status', 'supervisor_approved')


@admin.register(LeaveRequest)
class LeaveRequestAdmin(admin.ModelAdmin):
    list_display = ('enrollment', 'start_date', 'end_date', 'status', 'reviewed_by')
    list_filter = ('status',)


@admin.register(LearningResource)
class LearningResourceAdmin(admin.ModelAdmin):
    list_display = ('title', 'resource_type', 'program', 'project', 'skill_tag', 'is_mandatory')
    list_filter = ('resource_type', 'is_mandatory')


@admin.register(LearningCompletion)
class LearningCompletionAdmin(admin.ModelAdmin):
    list_display = ('enrollment', 'resource', 'is_completed', 'assessment_score', 'completed_at')
    list_filter = ('is_completed',)


@admin.register(EvaluationCriterion)
class EvaluationCriterionAdmin(admin.ModelAdmin):
    list_display = ('name', 'program', 'weight', 'max_score', 'display_order', 'is_active')
    list_filter = ('is_active', 'program')


@admin.register(InternEvaluation)
class InternEvaluationAdmin(admin.ModelAdmin):
    list_display = ('enrollment', 'evaluation_type', 'evaluator', 'overall_score', 'recommend_completion', 'created_at')
    list_filter = ('evaluation_type', 'recommend_completion')


@admin.register(MentoringSession)
class MentoringSessionAdmin(admin.ModelAdmin):
    list_display = ('enrollment', 'project', 'host', 'topic', 'session_date')


@admin.register(WorkspaceComment)
class WorkspaceCommentAdmin(admin.ModelAdmin):
    list_display = ('channel_type', 'author', 'project', 'task', 'created_at')
    list_filter = ('channel_type',)


@admin.register(InternshipNotification)
class InternshipNotificationAdmin(admin.ModelAdmin):
    list_display = ('recipient', 'event_type', 'subject', 'is_read', 'created_at')
    list_filter = ('event_type', 'is_read')

    def get_queryset(self, request):
        # Messages about fees would tell a recruiter who has not paid yet.
        messages = super().get_queryset(request)
        return messages if request.user.is_superuser else messages.exclude(event_type__startswith='application_fee')


@admin.register(CertificateTemplate)
class CertificateTemplateAdmin(admin.ModelAdmin):
    list_display = ('name', 'organization_name', 'director_name', 'is_default', 'is_active', 'updated_at')
    list_filter = ('is_default', 'is_active')


@admin.register(IssuedCertificate)
class IssuedCertificateAdmin(admin.ModelAdmin):
    """To look things up. Certificates are issued and revoked in the portal, where the rules are."""

    list_display = ('certificate_number', 'recipient_full_name', 'certificate_type', 'version_number', 'status', 'issued_at')
    list_filter = ('status', 'certificate_type')
    search_fields = ('certificate_number', 'recipient_full_name', 'internship_or_project_title')

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(CertificateVerificationLog)
class CertificateVerificationLogAdmin(admin.ModelAdmin):
    list_display = ('queried_number', 'result_status', 'ip_address', 'verified_at')
    list_filter = ('result_status',)
