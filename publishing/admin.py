from django.contrib import admin, messages
from django.urls import reverse
from django.utils.html import format_html

from accounts.access import allowed, can
from accounts.audit import log_audit_event
from accounts.scoped_admin import ScopedRecordAdmin
from publishing.access_rules import GRANT_EDITORS, GRANT_ROLES, HANDLE_PAPER, ISSUE_CERTIFICATES, MANAGE_FEES, OPEN_PAPER, PRODUCE_PAPER, RESOLVE_APPEAL, VIEW_FEES
from publishing.models import (
    AIDetectionReport,
    AuthorProfile,
    EditorialDecisionRecord,
    ExternalProviderConfig,
    IntegrityAllegationCase,
    Journal,
    JournalAuthorTemplate,
    Manuscript,
    ManuscriptAppeal,
    ManuscriptAuthor,
    ManuscriptStateTransition,
    ManuscriptVersion,
    PeerReview,
    PublicationRecord,
    PublicationVersionHistory,
    PublisherBrandTemplate,
    PublishingFeeInvoice,
    PublishingNotification,
    ReadingHelpUse,
    ResearchIntegrityCheck,
    ReviewerCertificate,
    ReviewerCertificateBatch,
    ReviewerCertificateCheck,
    SimilarityReport,
    SupplementaryFile,
    TemplateFormattingRule,
    VerificationReport,
)
from publishing.services.lifecycle import test_blank_template_against_rules
from publishing.services.reading_help import delete_answers_of_journal
from publishing.services.template_generator import generate_and_attach_template_files


class TemplateFormattingRuleInline(admin.StackedInline):
    model = TemplateFormattingRule
    can_delete = False
    extra = 0


class ManuscriptAuthorInline(admin.TabularInline):
    model = ManuscriptAuthor
    extra = 0


class JournalSettingsAdmin(admin.ModelAdmin):
    """Settings of a journal, for the people who run it. What is shared or new needs the role for the whole group."""

    journal_path = 'journal'
    # Changing these would bring a record under someone else, or into every journal.
    group_fields = ('journal',)

    def get_queryset(self, request):
        records = super().get_queryset(request)
        if can(request.user, GRANT_ROLES):
            return records
        return records.filter(**{f'{self.journal_path}__in': allowed(request.user, GRANT_EDITORS, Journal.objects.all())})

    def has_add_permission(self, request):
        return super().has_add_permission(request) and can(request.user, GRANT_ROLES)

    def has_delete_permission(self, request, obj=None):
        return super().has_delete_permission(request, obj) and can(request.user, GRANT_ROLES)

    def get_readonly_fields(self, request, obj=None):
        fields = tuple(super().get_readonly_fields(request, obj))
        return fields if can(request.user, GRANT_ROLES) else (*fields, *self.group_fields)


@admin.register(Journal)
class JournalAdmin(JournalSettingsAdmin):
    # The review model decides who learns the names, so somebody with a paper in the journal must not switch it.
    # The own web address is a name of the whole group.
    journal_path, group_fields = 'pk', ('division', 'review_model', 'subdomain')
    list_display = (
        'code',
        'title',
        'division',
        'review_model',
        'citation_style',
        'open_access_model',
        'license_name',
        'policy_version',
        'is_featured',
        'is_active',
        'takes_new_papers',
        'people',
    )
    list_filter = ('division', 'review_model', 'citation_style', 'open_access_model', 'ai_screening_enabled', 'is_active', 'is_featured')
    search_fields = ('code', 'title', 'issn_print', 'issn_electronic')
    prepopulated_fields = {'slug': ('title',)}

    def get_readonly_fields(self, request, obj=None):
        # Fees are set by two people on the fees page of finance. These old fields are kept as a record.
        return (*super().get_readonly_fields(request, obj), 'submission_fee', 'publication_fee_apc', 'fee_currency')

    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)
        if 'reading_help_enabled' not in form.changed_data:
            return
        if not obj.reading_help_enabled:
            delete_answers_of_journal(obj)
        log_audit_event(
            action='publishing.journal.reading_help_changed',
            resource_type='journal',
            resource_id=obj.code,
            request=request,
            metadata={'enabled': obj.reading_help_enabled},
        )

    @admin.display(description='Roles')
    def people(self, journal):
        url = reverse('admin:accounts_userroleassignment_changelist')
        return format_html('<a href="{}?place=journal:{}">People</a>', url, journal.pk)


@admin.register(JournalAuthorTemplate)
class JournalAuthorTemplateAdmin(JournalSettingsAdmin):
    group_fields = ('journal', 'is_universal')
    list_display = (
        'scope_code',
        'journal',
        'is_universal',
        'version_label',
        'title',
        'self_test_passed',
        'download_count',
        'is_active',
        'published_at',
    )
    list_filter = ('is_universal', 'journal', 'is_active', 'self_test_passed')
    search_fields = ('journal__title', 'version_label', 'title')
    readonly_fields = ('download_count', 'self_test_passed', 'self_test_checked_at', 'self_test_notes')
    inlines = [TemplateFormattingRuleInline]
    actions = ['regenerate_template_files', 'run_template_self_test']

    @admin.action(description='Regenerate downloadable DOCX & Guidelines PDF from Formatting Rules', permissions=['change'])
    def regenerate_template_files(self, request, queryset):
        count = 0
        for tpl in queryset:
            generate_and_attach_template_files(tpl, overwrite=True)
            count += 1
        self.message_user(
            request,
            f'Regenerated official DOCX & PDF guidelines for {count} template version(s).',
            messages.SUCCESS,
        )

    @admin.action(description='Run pre-activation blank template self-test against Formatting Rules', permissions=['change'])
    def run_template_self_test(self, request, queryset):
        passed_count = 0
        failed_count = 0
        for tpl in queryset:
            res = test_blank_template_against_rules(tpl)
            if res['passed']:
                passed_count += 1
            else:
                failed_count += 1
        level = messages.SUCCESS if failed_count == 0 else messages.WARNING
        self.message_user(
            request,
            f'Template self-test complete: {passed_count} passed, {failed_count} failed.',
            level,
        )


@admin.register(PublisherBrandTemplate)
class PublisherBrandTemplateAdmin(JournalSettingsAdmin):
    list_display = ('journal', 'name', 'publisher_name', 'primary_color_hex', 'accent_color_hex', 'layout_style', 'is_active')
    list_filter = ('journal', 'layout_style', 'banner_style', 'is_active')


@admin.register(ExternalProviderConfig)
class ExternalProviderConfigAdmin(admin.ModelAdmin):
    list_display = ('service_type', 'provider_name', 'is_enabled', 'api_key_env_var', 'connection_label', 'updated_at')
    list_filter = ('service_type', 'is_enabled')
    readonly_fields = ('connection_label', 'updated_at')

    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)
        log_audit_event(
            action='publishing.provider.changed',
            resource_type='external_provider',
            resource_id=obj.service_type,
            request=request,
            metadata={
                'changed': form.changed_data,
                'enabled': obj.is_enabled,
                'paid_project_confirmed': obj.paid_project_confirmed,
            },
        )


@admin.register(ReadingHelpUse)
class ReadingHelpUseAdmin(admin.ModelAdmin):
    """The costs. Only for superusers: in a small journal the numbers would tell an editor that a reviewer asked."""

    list_display = ('journal', 'month', 'calls', 'tokens_sent', 'tokens_received')
    list_filter = ('month',)
    list_select_related = ('journal',)

    def has_module_permission(self, request):
        return request.user.is_superuser

    def has_view_permission(self, request, obj=None):
        return request.user.is_active and request.user.is_superuser

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(AuthorProfile)
class AuthorProfileAdmin(admin.ModelAdmin):
    # The old role flags are not read any more, so they are not shown. Roles are under Accounts, Role grants.
    exclude = ('is_editor_in_chief', 'is_editor', 'is_reviewer', 'is_publisher')
    list_display = ('user', 'affiliation', 'country', 'orcid')
    list_filter = ('country',)
    search_fields = ('user__email', 'user__full_name', 'affiliation', 'orcid')
    list_select_related = ('user',)
    raw_id_fields = ('user',)


@admin.register(Manuscript)
class ManuscriptAdmin(ScopedRecordAdmin):
    view_action, change_action = OPEN_PAPER, HANDLE_PAPER
    list_display = ('manuscript_number', 'title', 'journal', 'article_type', 'submitting_author', 'status', 'current_version_number', 'updated_at')
    list_filter = ('journal', 'status', 'article_type', 'ai_use_disclosure_type')
    search_fields = ('manuscript_number', 'title', 'keywords', 'submitting_author__email')
    list_select_related = ('journal', 'submitting_author')
    raw_id_fields = ('submitting_author', 'assigned_editor', 'template_version')
    # A status changes only through the portal, where reviews, fees and the history are checked.
    readonly_fields = ('status', 'submitted_at', 'accepted_at', 'published_at')
    inlines = [ManuscriptAuthorInline]


@admin.register(ManuscriptVersion)
class ManuscriptVersionAdmin(ScopedRecordAdmin):
    view_action, change_action = OPEN_PAPER, HANDLE_PAPER
    list_display = ('manuscript', 'version_number', 'file_format', 'hidden_text_flagged', 'template_version', 'created_at')
    list_filter = ('file_format', 'hidden_text_flagged')
    list_select_related = ('manuscript', 'template_version')
    raw_id_fields = ('manuscript', 'template_version', 'uploaded_by')


@admin.register(VerificationReport)
class VerificationReportAdmin(ScopedRecordAdmin):
    view_action, change_action = OPEN_PAPER, HANDLE_PAPER
    list_display = (
        'manuscript_version',
        'compliance_score_pct',
        'check_coverage_pct',
        'overall_status',
        'passed_count',
        'warning_count',
        'failed_count',
        'blocking_failed_count',
        'not_verifiable_count',
        'created_at',
    )
    list_filter = ('overall_status', 'file_format_inspected')
    list_select_related = ('manuscript_version__manuscript',)
    raw_id_fields = ('manuscript_version', 'template_version', 'overridden_by')


@admin.register(AIDetectionReport)
class AIDetectionReportAdmin(ScopedRecordAdmin):
    view_action, change_action = OPEN_PAPER, HANDLE_PAPER
    list_display = ('manuscript_version', 'provider_name', 'connection_status', 'estimated_ai_score_pct', 'estimated_cost_usd', 'flagged_for_human_review', 'editorial_classification')
    list_filter = ('connection_status', 'flagged_for_human_review', 'editorial_classification')
    list_select_related = ('manuscript_version__manuscript',)
    raw_id_fields = ('manuscript_version', 'reviewed_by')


@admin.register(SimilarityReport)
class SimilarityReportAdmin(ScopedRecordAdmin):
    view_action, change_action = OPEN_PAPER, HANDLE_PAPER
    list_display = ('manuscript_version', 'provider_name', 'connection_status', 'overall_similarity_pct', 'estimated_cost_usd', 'flagged_for_human_review', 'editorial_assessment')
    list_filter = ('connection_status', 'flagged_for_human_review', 'editorial_assessment')
    list_select_related = ('manuscript_version__manuscript',)
    raw_id_fields = ('manuscript_version', 'reviewed_by')


@admin.register(ResearchIntegrityCheck)
class ResearchIntegrityCheckAdmin(ScopedRecordAdmin):
    view_action, change_action = HANDLE_PAPER, HANDLE_PAPER
    list_display = ('manuscript', 'completed_checks_count', 'updated_by', 'updated_at')
    list_select_related = ('manuscript', 'updated_by')
    raw_id_fields = ('manuscript', 'updated_by')


class CertificateRecordAdmin(ScopedRecordAdmin):
    """To look things up. Certificates are issued and revoked in the portal, where the rules are."""

    view_action = change_action = ISSUE_CERTIFICATES

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(ReviewerCertificate)
class ReviewerCertificateAdmin(CertificateRecordAdmin):
    list_display = ('certificate_number', 'reviewer_name', 'journal_title', 'year', 'status', 'issued_at')
    list_filter = ('status', 'year')
    search_fields = ('certificate_number', 'reviewer_name')


@admin.register(ReviewerCertificateBatch)
class ReviewerCertificateBatchAdmin(CertificateRecordAdmin):
    list_display = ('journal', 'year', 'created_by', 'created_at')
    list_select_related = ('journal', 'created_by')


@admin.register(ReviewerCertificateCheck)
class ReviewerCertificateCheckAdmin(CertificateRecordAdmin):
    list_display = ('queried_number', 'result_status', 'checked_at')
    list_filter = ('result_status',)


@admin.register(PeerReview)
class PeerReviewAdmin(ScopedRecordAdmin):
    view_action, change_action = HANDLE_PAPER, HANDLE_PAPER
    list_display = ('manuscript', 'reviewer', 'round_number', 'status', 'recommendation', 'due_date', 'completed_at')
    list_filter = ('status', 'recommendation', 'round_number')
    list_select_related = ('manuscript', 'reviewer')
    raw_id_fields = ('manuscript', 'manuscript_version', 'reviewer', 'assigned_by')
    # Only the reviewer finishes a review. Accepting a paper depends on the number of finished reviews.
    readonly_fields = (
        'status', 'recommendation', 'completed_at', 'accepted_at', 'coi_confirmed_none', 'coi_declaration_text',
        'comments_to_author', 'confidential_comments_to_editor', 'used_reading_help',
    )


@admin.register(EditorialDecisionRecord)
class EditorialDecisionRecordAdmin(ScopedRecordAdmin):
    view_action, change_action = HANDLE_PAPER, HANDLE_PAPER
    list_display = ('manuscript', 'editor', 'round_number', 'decision', 'created_at')
    list_filter = ('decision', 'round_number')
    list_select_related = ('manuscript', 'editor')
    raw_id_fields = ('manuscript', 'manuscript_version', 'editor')

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(ManuscriptStateTransition)
class ManuscriptStateTransitionAdmin(ScopedRecordAdmin):
    view_action, change_action = HANDLE_PAPER, HANDLE_PAPER
    list_display = ('manuscript', 'from_status', 'to_status', 'actor', 'created_at')
    list_filter = ('from_status', 'to_status')
    list_select_related = ('manuscript', 'actor')
    raw_id_fields = ('manuscript', 'manuscript_version', 'actor')

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(ManuscriptAppeal)
class ManuscriptAppealAdmin(ScopedRecordAdmin):
    view_action, change_action = HANDLE_PAPER, RESOLVE_APPEAL
    list_display = ('manuscript', 'submitted_by', 'status', 'handled_by', 'created_at', 'resolved_at')
    list_filter = ('status',)
    list_select_related = ('manuscript', 'submitted_by', 'handled_by')
    raw_id_fields = ('manuscript', 'submitted_by', 'handled_by')


@admin.register(IntegrityAllegationCase)
class IntegrityAllegationCaseAdmin(ScopedRecordAdmin):
    view_action, change_action = HANDLE_PAPER, HANDLE_PAPER
    list_display = ('case_number', 'manuscript', 'category', 'status', 'assigned_to', 'created_at', 'resolved_at')
    list_filter = ('category', 'status')
    search_fields = ('case_number', 'manuscript__manuscript_number', 'summary')
    list_select_related = ('manuscript', 'assigned_to')
    raw_id_fields = ('manuscript', 'opened_by', 'assigned_to')


@admin.register(PublicationRecord)
class PublicationRecordAdmin(ScopedRecordAdmin):
    view_action, change_action = PRODUCE_PAPER, PRODUCE_PAPER
    list_display = (
        'article_number',
        'manuscript',
        'journal',
        'volume',
        'issue',
        'doi_status',
        'author_proof_status',
        'download_count',
        'is_published',
        'notice_type',
        'publication_date',
    )
    list_filter = ('journal', 'doi_status', 'author_proof_status', 'is_published', 'notice_type')
    search_fields = ('article_number', 'doi', 'manuscript__title')
    # Publishing happens in the production studio, which checks the proof and the hold of the publishing office.
    readonly_fields = ('download_count', 'is_published', 'published_at')
    list_select_related = ('manuscript', 'journal')
    raw_id_fields = ('manuscript', 'brand_template', 'proof_approved_by')


@admin.register(PublicationVersionHistory)
class PublicationVersionHistoryAdmin(ScopedRecordAdmin):
    view_action, change_action = PRODUCE_PAPER, PRODUCE_PAPER
    list_display = ('publication', 'version_number', 'notice_type', 'archived_pdf_name', 'archived_by', 'created_at')
    list_filter = ('notice_type',)
    list_select_related = ('publication', 'archived_by')
    raw_id_fields = ('publication', 'archived_by')

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(PublishingFeeInvoice)
class PublishingFeeInvoiceAdmin(ScopedRecordAdmin):
    view_action, change_action = VIEW_FEES, MANAGE_FEES
    list_display = ('invoice_number', 'manuscript', 'fee_type', 'amount', 'currency', 'status', 'paid_at', 'created_at')
    list_filter = ('fee_type', 'status', 'currency')
    search_fields = ('invoice_number', 'manuscript__manuscript_number', 'external_reference', 'webhook_event_id')
    list_select_related = ('manuscript',)

    # Invoices change only on the publishing overview, which asks for reasons and writes the audit log.
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(SupplementaryFile)
class SupplementaryFileAdmin(ScopedRecordAdmin):
    view_action, change_action = OPEN_PAPER, HANDLE_PAPER
    list_display = ('title', 'manuscript', 'category', 'uploaded_at')
    list_filter = ('category',)
    list_select_related = ('manuscript',)
    raw_id_fields = ('manuscript', 'version')


@admin.register(PublishingNotification)
class PublishingNotificationAdmin(admin.ModelAdmin):
    list_display = ('event_type', 'recipient', 'subject', 'email_sent', 'is_read', 'created_at')
    list_filter = ('event_type', 'email_sent', 'is_read')
    list_select_related = ('recipient',)
    raw_id_fields = ('recipient', 'manuscript')

    # A message can quote a review or an invoice, and it belongs to its recipient, not to a journal.
    def has_module_permission(self, request):
        return request.user.is_superuser

    def has_view_permission(self, request, obj=None):
        return request.user.is_superuser

    def has_change_permission(self, request, obj=None):
        return request.user.is_superuser

    def has_add_permission(self, request):
        return request.user.is_superuser

    def has_delete_permission(self, request, obj=None):
        return request.user.is_superuser
