from django.contrib import admin, messages
from django.shortcuts import redirect

from deployments import package_rules
from deployments.forms import ClientContractForm, ModelPackageForm
from deployments.models import (
    ClientDeployment,
    DeploymentApiKey,
    DeploymentInvoice,
    InferenceJob,
    InvoiceLineItem,
    ModelLicenseCertificate,
    ModelPackage,
    RegisteredEdgeDevice,
)


@admin.register(ModelPackage)
class ModelPackageAdmin(admin.ModelAdmin):
    form = ModelPackageForm
    list_display = ('code', 'name', 'division', 'modality', 'release_tag', 'artifact_format', 'monthly_rent_usd', 'perpetual_buy_usd', 'oem_per_device_usd', 'is_for_sale', 'sale_allowed', 'is_active')
    list_filter = ('division', 'is_for_sale', 'modality', 'artifact_format', 'regulatory_stage', 'is_active')
    list_select_related = ('model_version', 'division')
    search_fields = ('code', 'name', 'slug')
    prepopulated_fields = {'slug': ('name',)}
    readonly_fields = ('why_not_for_sale',)

    def get_readonly_fields(self, request, obj=None):
        signed = tuple(package_rules.SIGNED) if obj and package_rules.is_signed(obj) else ()
        return (*self.readonly_fields, *signed)

    def get_prepopulated_fields(self, request, obj=None):
        return {} if obj else self.prepopulated_fields

    def save_model(self, request, obj, form, change):
        names = package_rules.changed_fields(obj)
        super().save_model(request, obj, form, change)
        package_rules.write_down_change(obj, names, request=request)

    @admin.display(boolean=True, description='Can be sold')
    def sale_allowed(self, obj):
        return obj.can_be_sold

    @admin.display(description='What stops a sale')
    def why_not_for_sale(self, obj):
        return ' '.join(obj.sale_blockers()) or 'Nothing. Tick "for sale" to sell this package.'


@admin.register(ClientDeployment)
class ClientDeploymentAdmin(admin.ModelAdmin):
    form = ClientContractForm
    list_display = ('client_code', 'organization_name', 'client_type', 'delivery_mode', 'commercial_model', 'status', 'monthly_call_quota')
    list_filter = ('client_type', 'delivery_mode', 'commercial_model', 'status')
    search_fields = ('client_code', 'organization_name', 'contact_email')
    filter_horizontal = ('licensed_packages',)


@admin.register(DeploymentApiKey)
class DeploymentApiKeyAdmin(admin.ModelAdmin):
    list_display = ('name', 'deployment', 'key_prefix', 'is_active', 'total_requests', 'last_used_at', 'expires_at')
    list_filter = ('is_active',)
    search_fields = ('name', 'key_prefix', 'deployment__organization_name')
    readonly_fields = ('key_prefix', 'key_hash', 'total_requests', 'last_used_at')


@admin.register(ModelLicenseCertificate)
class ModelLicenseCertificateAdmin(admin.ModelAdmin):
    """Look up and revoke licences. New ones are issued and signed on the client's workspace page."""

    list_display = ('license_key', 'deployment', 'package', 'license_type', 'max_seats_or_devices', 'issued_at', 'expires_at', 'revoked_at')
    list_filter = ('license_type', 'revoked_at')
    search_fields = ('license_key', 'deployment__organization_name', 'package__code', 'hardware_binding')
    # Everything the signature covers. To change the terms, revoke the licence and issue a new one.
    readonly_fields = (
        'license_key',
        'deployment',
        'package',
        'license_type',
        'hardware_binding',
        'max_seats_or_devices',
        'offline_grace_days',
        'issued_at',
        'expires_at',
        'payload_json',
        'signature_hex',
        'issued_by',
    )

    def add_view(self, request, form_url='', extra_context=None):
        self.message_user(
            request,
            'Licences are issued and signed in the workspace: open Deployments, choose the client, then use the '
            'licence form on that page.',
            messages.WARNING,
        )
        return redirect('admin:deployments_modellicensecertificate_changelist')


@admin.register(RegisteredEdgeDevice)
class RegisteredEdgeDeviceAdmin(admin.ModelAdmin):
    list_display = ('device_id', 'device_name', 'deployment', 'device_category', 'runtime_target', 'status', 'local_inference_count', 'last_heartbeat_at')
    list_filter = ('device_category', 'status', 'runtime_target')
    search_fields = ('device_id', 'device_name', 'hardware_fingerprint', 'deployment__organization_name')


class RiskFilter(admin.SimpleListFilter):
    """Only completed jobs: the others are stored as low, which is not a result."""

    title = 'risk'
    parameter_name = 'risk'

    def lookups(self, request, model_admin):
        return InferenceJob.RiskTier.choices

    def queryset(self, request, queryset):
        if self.value():
            return queryset.filter(status=InferenceJob.Status.COMPLETED, risk_tier=self.value())
        return queryset


@admin.register(InferenceJob)
class InferenceJobAdmin(admin.ModelAdmin):
    list_display = ('reference_code', 'deployment', 'package', 'status', 'risk', 'score', 'clinician_disposition', 'latency_ms', 'created_at')
    list_filter = ('status', RiskFilter, 'modality', 'clinician_disposition')
    search_fields = ('reference_code', 'external_study_ref', 'deployment__organization_name')
    # Only the analysis itself completes a job. Completed by hand, it would show the stored "low" as its result.
    readonly_fields = (
        'reference_code', 'status', 'risk_tier', 'risk_score', 'confidence_score',
        'input_fingerprint', 'clinical_report', 'fhir_diagnostic_report', 'latency_ms',
    )

    def has_add_permission(self, request):
        return False

    @admin.display(ordering='risk_score')
    def risk(self, obj):
        return obj.result['risk_tier']

    @admin.display(ordering='risk_score')
    def score(self, obj):
        return obj.result['risk_score']

    def get_fields(self, request, obj=None):
        hidden = () if obj is None or obj.has_result else obj.result
        return [name for name in super().get_fields(request, obj) if name not in hidden]


class InvoiceLineItemInline(admin.TabularInline):
    model = InvoiceLineItem
    extra = 0


@admin.register(DeploymentInvoice)
class DeploymentInvoiceAdmin(admin.ModelAdmin):
    list_display = (
        'invoice_number',
        'deployment',
        'billing_period_start',
        'billing_period_end',
        'currency',
        'total_currency_amount',
        'status',
        'due_date',
        'paid_at',
    )
    list_filter = ('status', 'currency', 'payment_method')
    search_fields = ('invoice_number', 'deployment__organization_name', 'deployment__client_code', 'payment_reference')
    readonly_fields = ('invoice_number', 'receipt_sha256')
    inlines = [InvoiceLineItemInline]

