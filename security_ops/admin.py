from django.contrib import admin

from security_ops.models import (
    AuditIntegrityRecord,
    BackupSnapshot,
    IPBlockRule,
    RecoveryDrillLog,
    SecurityIncident,
    VulnerabilityFinding,
    VulnerabilityScan,
)


@admin.register(AuditIntegrityRecord)
class AuditIntegrityRecordAdmin(admin.ModelAdmin):
    list_display = ('sequence', 'audit_event', 'record_hash', 'created_at')
    readonly_fields = ('sequence', 'audit_event', 'previous_hash', 'record_hash', 'created_at')

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(BackupSnapshot)
class BackupSnapshotAdmin(admin.ModelAdmin):
    list_display = ('label', 'trigger_source', 'status', 'encryption_algorithm', 'record_count', 'size_bytes', 'created_at')
    list_filter = ('status', 'trigger_source')
    search_fields = ('label', 'ciphertext_sha256')


@admin.register(RecoveryDrillLog)
class RecoveryDrillLogAdmin(admin.ModelAdmin):
    list_display = ('snapshot', 'operation', 'outcome', 'duration_ms', 'verified_objects', 'created_at')
    list_filter = ('operation', 'outcome')


@admin.register(VulnerabilityScan)
class VulnerabilityScanAdmin(admin.ModelAdmin):
    list_display = ('started_at', 'trigger', 'posture_score', 'critical_count', 'high_count', 'audit_chain_valid')
    list_filter = ('trigger', 'audit_chain_valid')


@admin.register(VulnerabilityFinding)
class VulnerabilityFindingAdmin(admin.ModelAdmin):
    list_display = ('rule_code', 'severity', 'status', 'category', 'title', 'created_at')
    list_filter = ('severity', 'status', 'category')
    search_fields = ('rule_code', 'title', 'affected_component')


@admin.register(SecurityIncident)
class SecurityIncidentAdmin(admin.ModelAdmin):
    list_display = ('created_at', 'severity', 'category', 'status', 'source_ip', 'blocked', 'title')
    list_filter = ('severity', 'category', 'status', 'blocked')
    search_fields = ('title', 'source_ip', 'actor_email')


@admin.register(IPBlockRule)
class IPBlockRuleAdmin(admin.ModelAdmin):
    list_display = ('ip_address', 'is_active', 'expires_at', 'reason', 'created_at')
    list_filter = ('is_active',)
    search_fields = ('ip_address', 'reason')
