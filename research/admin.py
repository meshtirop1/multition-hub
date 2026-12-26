from django.contrib import admin

from payments.admin import ReadOnlyAdmin
from payments.fee_rules import is_finance
from research.models import (
    AnalysisSession,
    AssistantQueryLog,
    Biosample,
    DataAccessRequest,
    Dataset,
    DatasetFile,
    EditorialDecision,
    EvaluationReport,
    ExperimentRun,
    FeeRule,
    KnowledgeArticle,
    LabNotebookEntry,
    LiteratureReference,
    ManuscriptSubmission,
    ModelMonitoringSnapshot,
    ModelVersion,
    PartnerOrganization,
    PartnerReviewNote,
    PartnerStudyAccess,
    PaymentTransaction,
    PeerReviewAssignment,
    Publication,
    ReferenceDataAsset,
    ResearchCall,
    ResearcherApplication,
    ResearcherProfile,
    ResearchGrant,
    ResearchStudy,
    WorkflowPipeline,
    WorkflowRun,
)
from research.release_rules import fixed_fields, was_approved


@admin.register(ResearchStudy)
class ResearchStudyAdmin(admin.ModelAdmin):
    list_display = ('study_id', 'title', 'division', 'product_line', 'principal_investigator', 'status', 'is_public')
    list_filter = ('division', 'status', 'is_public', 'product_line')
    search_fields = ('study_id', 'title', 'objective')


@admin.register(Dataset)
class DatasetAdmin(admin.ModelAdmin):
    list_display = (
        'dataset_id',
        'name',
        'modality',
        'file_format',
        'storage_tier',
        'access_class',
        'deidentified_confirmed',
        'irb_ethics_verified',
    )
    list_filter = ('access_class', 'storage_tier', 'file_format', 'deidentified_confirmed')
    search_fields = ('dataset_id', 'name', 'source', 'modality', 'tags')


@admin.register(DatasetFile)
class DatasetFileAdmin(admin.ModelAdmin):
    list_display = ('filename', 'dataset', 'file_format', 'storage_tier', 'qc_status', 'size_bytes')
    list_filter = ('file_format', 'storage_tier', 'qc_status')
    search_fields = ('filename', 'checksum_sha256', 'dataset__dataset_id')


@admin.register(ReferenceDataAsset)
class ReferenceDataAssetAdmin(admin.ModelAdmin):
    list_display = ('asset_id', 'name', 'version', 'category', 'organism')
    list_filter = ('category',)
    search_fields = ('asset_id', 'name', 'organism')


@admin.register(ExperimentRun)
class ExperimentRunAdmin(admin.ModelAdmin):
    list_display = ('run_id', 'study', 'dataset', 'dataset_version', 'random_seed', 'status', 'created_at')
    list_filter = ('status', 'study')
    search_fields = ('run_id', 'code_commit', 'study__study_id')


class EvaluationReportInline(admin.TabularInline):
    model = EvaluationReport
    extra = 0
    readonly_fields = ('reviewer', 'signed_off_at')  # Signed on the page of the model.

    def has_change_permission(self, request, obj=None):
        return super().has_change_permission(request, obj) and not (obj and was_approved(obj))

    def has_delete_permission(self, request, obj=None):
        return super().has_delete_permission(request, obj) and not (obj and was_approved(obj))


class MonitoringSnapshotInline(admin.TabularInline):
    model = ModelMonitoringSnapshot
    extra = 0


@admin.register(ModelVersion)
class ModelVersionAdmin(admin.ModelAdmin):
    list_display = (
        'model_id',
        'version',
        'model_family',
        'architecture',
        'release_state',
        'leakage_check_passed',
        'approved_by',
    )
    list_filter = ('release_state', 'model_family', 'leakage_check_passed')
    search_fields = ('model_id', 'architecture', 'artifact_checksum')
    # Written by the approval and the leakage check on the page of the model.
    readonly_fields = (
        'approved_by', 'approved_at', 'leakage_check_passed', 'leakage_checked_by', 'leakage_checked_at',
    )
    inlines = [EvaluationReportInline, MonitoringSnapshotInline]

    def get_readonly_fields(self, request, obj=None):
        fixed = fixed_fields(obj) if obj else ()
        return [*self.readonly_fields, *(name for name in fixed if name not in self.readonly_fields)]

    def has_delete_permission(self, request, obj=None):
        return super().has_delete_permission(request, obj) and not (obj and was_approved(obj))

    def get_deleted_objects(self, objs, request):
        shown, counts, missing, protected = super().get_deleted_objects(objs, request)
        return shown, counts, missing, [*protected, *(str(version) for version in objs if was_approved(version))]


@admin.register(Publication)
class PublicationAdmin(admin.ModelAdmin):
    list_display = ('title', 'venue', 'submission_status', 'published_date', 'is_public')
    list_filter = ('submission_status', 'is_public')
    search_fields = ('title', 'authors', 'doi', 'venue')


@admin.register(PartnerOrganization)
class PartnerOrganizationAdmin(admin.ModelAdmin):
    list_display = ('name', 'institution_type', 'country', 'dua_reference', 'is_active')
    list_filter = ('institution_type', 'is_active')
    search_fields = ('name', 'dua_reference', 'ethics_reference')


@admin.register(PartnerStudyAccess)
class PartnerStudyAccessAdmin(admin.ModelAdmin):
    list_display = ('partner_user', 'organization', 'study', 'access_role', 'is_active', 'expires_at')
    list_filter = ('access_role', 'is_active', 'organization')
    search_fields = ('partner_user__email', 'study__study_id', 'organization__name')


@admin.register(PartnerReviewNote)
class PartnerReviewNoteAdmin(admin.ModelAdmin):
    list_display = ('summary', 'study', 'category', 'severity', 'author', 'created_at')
    list_filter = ('category', 'severity')
    search_fields = ('summary', 'details', 'study__study_id')


@admin.register(ResearcherProfile)
class ResearcherProfileAdmin(admin.ModelAdmin):
    list_display = ('user', 'orcid', 'affiliation', 'track', 'is_verified_reviewer')
    list_filter = ('track', 'is_verified_reviewer')
    search_fields = ('user__email', 'user__full_name', 'orcid', 'affiliation', 'expertise_tags')


@admin.register(DataAccessRequest)
class DataAccessRequestAdmin(ReadOnlyAdmin):
    # Asked for and decided on the page of the requests, where nobody approves their own.
    # Deleting stays possible, because a study or account that is deleted takes its requests along.
    has_delete_permission = admin.ModelAdmin.has_delete_permission
    list_display = ('request_code', 'dataset', 'study', 'requester', 'status', 'expires_at', 'reviewed_by')
    list_filter = ('status', 'dua_verified', 'ethics_verified')
    search_fields = ('request_code', 'dataset__dataset_id', 'requester__email')


@admin.register(Biosample)
class BiosampleAdmin(admin.ModelAdmin):
    list_display = ('sample_id', 'barcode', 'study', 'tissue_source', 'freezer_location', 'biosafety_level', 'consent_verified')
    list_filter = ('biosafety_level', 'biosafety_flagged', 'consent_verified')
    search_fields = ('sample_id', 'barcode', 'tissue_source', 'freezer_location')


@admin.register(LabNotebookEntry)
class LabNotebookEntryAdmin(admin.ModelAdmin):
    list_display = ('entry_id', 'title', 'study', 'template_type', 'version', 'author', 'signed_by', 'signed_at')
    list_filter = ('template_type',)
    search_fields = ('entry_id', 'title', 'content_hash_sha256')


@admin.register(WorkflowPipeline)
class WorkflowPipelineAdmin(admin.ModelAdmin):
    list_display = ('pipeline_id', 'name', 'version', 'engine', 'category', 'est_cost_usd_per_run', 'is_curated')
    list_filter = ('engine', 'category', 'is_curated')
    search_fields = ('pipeline_id', 'name', 'container_image_digest')


@admin.register(WorkflowRun)
class WorkflowRunAdmin(admin.ModelAdmin):
    list_display = ('run_id', 'pipeline', 'study', 'queue_name', 'status', 'cpu_hours', 'gpu_hours', 'est_cost_usd')
    list_filter = ('status', 'queue_name', 'priority')
    search_fields = ('run_id', 'pipeline__pipeline_id', 'study__study_id')


@admin.register(AnalysisSession)
class AnalysisSessionAdmin(admin.ModelAdmin):
    list_display = ('session_id', 'tool', 'study', 'user', 'cpu_cores', 'memory_gb', 'gpu_enabled', 'status')
    list_filter = ('tool', 'status', 'gpu_enabled')
    search_fields = ('session_id', 'user__email', 'study__study_id')


@admin.register(KnowledgeArticle)
class KnowledgeArticleAdmin(admin.ModelAdmin):
    list_display = ('title', 'category', 'version', 'author', 'updated_at')
    list_filter = ('category',)
    search_fields = ('title', 'tags', 'body')


@admin.register(LiteratureReference)
class LiteratureReferenceAdmin(admin.ModelAdmin):
    list_display = ('title', 'journal', 'year', 'pmid', 'doi')
    list_filter = ('year',)
    search_fields = ('title', 'authors', 'pmid', 'doi', 'tags')


@admin.register(AssistantQueryLog)
class AssistantQueryLogAdmin(admin.ModelAdmin):
    list_display = ('user', 'query_text', 'flagged_inaccurate', 'created_at')
    list_filter = ('flagged_inaccurate',)
    search_fields = ('user__email', 'query_text')


@admin.register(ResearchGrant)
class ResearchGrantAdmin(admin.ModelAdmin):
    list_display = ('grant_code', 'title', 'funder', 'total_budget_usd', 'compute_spend_usd', 'compute_quota_usd', 'status')
    list_filter = ('status', 'funder')
    search_fields = ('grant_code', 'title', 'funder', 'billing_code')


@admin.register(ResearchCall)
class ResearchCallAdmin(admin.ModelAdmin):
    list_display = ('title', 'call_type', 'field', 'journal', 'deadline', 'is_open')
    list_filter = ('call_type', 'is_open', 'review_mode')
    list_select_related = ('journal',)
    search_fields = ('title', 'field')


@admin.register(ResearcherApplication)
class ResearcherApplicationAdmin(admin.ModelAdmin):
    list_display = ('full_name', 'email', 'affiliation', 'call', 'stage', 'screener_score')
    list_filter = ('stage', 'call')
    search_fields = ('full_name', 'email', 'orcid', 'affiliation')


class SeenBySuperusersOnly(ReadOnlyAdmin):
    """Read only: the admin does not know who wrote, reviews or decides about a paper."""

    def has_view_permission(self, request, obj=None):
        return request.user.is_superuser


@admin.register(ManuscriptSubmission)
class ManuscriptSubmissionAdmin(admin.ModelAdmin):
    # Everything that a decision, a payment or a notice changes goes through the desk, where the rules are checked.
    readonly_fields = (
        'submission_code', 'call', 'corresponding_author', 'corresponding_email', 'authors_text', 'status', 'doi', 'approved_at',
        'published_at', 'notice_type', 'notice_text',
    )

    def has_view_permission(self, request, obj=None):
        return request.user.is_superuser

    def has_change_permission(self, request, obj=None):
        # A paper that moved to a journal is changed there.
        return request.user.is_superuser and not (obj and obj.article)

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    list_display = ('submission_code', 'title', 'field', 'status', 'revision_round', 'doi', 'notice_type', 'published_at')
    list_filter = ('status', 'review_mode', 'notice_type', 'copyediting_status')
    search_fields = ('submission_code', 'title', 'authors_text', 'doi', 'keywords')


@admin.register(PeerReviewAssignment)
class PeerReviewAssignmentAdmin(SeenBySuperusersOnly):
    list_display = ('submission', 'reviewer', 'round_number', 'recommendation', 'completed_at')
    list_filter = ('recommendation', 'round_number')
    search_fields = ('submission__submission_code', 'reviewer__email')


@admin.register(EditorialDecision)
class EditorialDecisionAdmin(SeenBySuperusersOnly):
    list_display = ('submission', 'editor', 'round_number', 'decision', 'created_at')
    list_filter = ('decision',)
    readonly_fields = ('submission', 'editor', 'round_number', 'decision', 'rationale', 'created_at')


@admin.register(FeeRule)
class FeeRuleAdmin(admin.ModelAdmin):
    def has_module_permission(self, request):
        return is_finance(request.user) and super().has_module_permission(request)

    def has_view_permission(self, request, obj=None):
        return is_finance(request.user) and super().has_view_permission(request, obj)

    def has_add_permission(self, request):
        return is_finance(request.user) and super().has_add_permission(request)

    def has_change_permission(self, request, obj=None):
        return is_finance(request.user) and super().has_change_permission(request, obj)

    list_display = ('name', 'fee_type', 'amount_usd', 'currency', 'call', 'is_active')
    list_filter = ('fee_type', 'is_active')


@admin.register(PaymentTransaction)
class PaymentTransactionAdmin(SeenBySuperusersOnly):
    list_display = ('reference', 'submission', 'fee_type', 'amount_usd', 'currency', 'status', 'verified_via_api', 'paid_at')
    list_filter = ('status', 'fee_type', 'verified_via_api')
    search_fields = ('reference', 'paystack_reference', 'payer_email', 'submission__submission_code')
