from django.contrib import admin

from ai_cloud.models import GateDecision, ModelRelease, RuntimeCheck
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
