from django.contrib import admin

from ai_cloud.models import (
    Call,
    ContractMonth,
    GateDecision,
    ModelRelease,
    ReleaseContract,
    RuntimeCheck,
    UsageRecord,
)
from payments.admin import ReadOnlyAdmin


class RecordAdmin(ReadOnlyAdmin):
    """To look things up. Every step is taken on the workspace pages, where each gate has its own person."""

    def has_view_permission(self, request, obj=None):
        # The pages show each division only to its own people. This list would show all of them.
        return request.user.is_active and request.user.is_superuser

    def has_module_permission(self, request):
        return self.has_view_permission(request)


@admin.register(ModelRelease)
class ModelReleaseAdmin(RecordAdmin):
    list_display = ('package', 'label', 'stage', 'is_test', 'registered_by', 'registered_at')
    list_filter = ('stage', 'is_test')
    list_select_related = ('package', 'registered_by')
    search_fields = ('package__code', 'label', 'sha256')
    exclude = ('file',)


@admin.register(GateDecision)
class GateDecisionAdmin(RecordAdmin):
    list_display = ('created_at', 'release', 'gate', 'part', 'passed', 'person', 'role')
    list_filter = ('gate', 'part', 'passed')
    list_select_related = ('release__package', 'person')


@admin.register(RuntimeCheck)
class RuntimeCheckAdmin(RecordAdmin):
    list_display = ('checked_at', 'release', 'outcome', 'is_shut_in', 'library')
    list_filter = ('outcome', 'is_shut_in')
    list_select_related = ('release__package',)


@admin.register(ReleaseContract)
class ReleaseContractAdmin(RecordAdmin):
    list_display = ('deployment', 'release', 'status', 'first_day', 'last_day', 'proposed_by', 'decided_by')
    list_filter = ('status',)
    list_select_related = ('deployment', 'release__package', 'proposed_by', 'decided_by')
    search_fields = ('deployment__client_code',)


@admin.register(ContractMonth)
class ContractMonthAdmin(RecordAdmin):
    list_display = ('contract', 'month', 'held', 'used')
    list_select_related = ('contract__deployment', 'contract__release__package')


@admin.register(Call)
class CallAdmin(RecordAdmin):
    list_display = ('id', 'accepted_at', 'deployment', 'release', 'state', 'failure', 'attempt')
    list_filter = ('state', 'failure')
    list_select_related = ('deployment', 'release__package')
    exclude = ('input_mark',)


@admin.register(UsageRecord)
class UsageRecordAdmin(RecordAdmin):
    list_display = ('answered_at', 'deployment', 'release', 'month', 'duration_ms', 'is_test')
    list_select_related = ('deployment', 'release__package')
