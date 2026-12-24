from django.contrib import admin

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
    list_display = ('code', 'name', 'modality', 'release_tag', 'artifact_format', 'monthly_rent_usd', 'perpetual_buy_usd', 'oem_per_device_usd', 'is_active')
    list_filter = ('modality', 'artifact_format', 'regulatory_stage', 'is_active')
    search_fields = ('code', 'name', 'slug')
    prepopulated_fields = {'slug': ('name',)}


@admin.register(ClientDeployment)
class ClientDeploymentAdmin(admin.ModelAdmin):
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
    list_display = ('license_key', 'deployment', 'package', 'license_type', 'max_seats_or_devices', 'issued_at', 'expires_at', 'revoked_at')
    list_filter = ('license_type', 'revoked_at')
    search_fields = ('license_key', 'deployment__organization_name', 'package__code', 'hardware_binding')
    readonly_fields = ('payload_json', 'signature_hex')


@admin.register(RegisteredEdgeDevice)
class RegisteredEdgeDeviceAdmin(admin.ModelAdmin):
    list_display = ('device_id', 'device_name', 'deployment', 'device_category', 'runtime_target', 'status', 'local_inference_count', 'last_heartbeat_at')
    list_filter = ('device_category', 'status', 'runtime_target')
    search_fields = ('device_id', 'device_name', 'hardware_fingerprint', 'deployment__organization_name')


@admin.register(InferenceJob)
class InferenceJobAdmin(admin.ModelAdmin):
    list_display = ('reference_code', 'deployment', 'package', 'status', 'risk_tier', 'risk_score', 'clinician_disposition', 'latency_ms', 'created_at')
    list_filter = ('status', 'risk_tier', 'modality', 'clinician_disposition')
    search_fields = ('reference_code', 'external_study_ref', 'deployment__organization_name')
    readonly_fields = ('reference_code', 'input_fingerprint', 'clinical_report', 'fhir_diagnostic_report', 'latency_ms')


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

