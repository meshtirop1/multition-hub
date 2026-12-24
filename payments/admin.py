from django.contrib import admin

from payments.models import DiscountCode, DiscountRedemption, FeeRule, PaymentIssue
from publishing.access_rules import never_learns_who_paid


class ReadOnlyAdmin(admin.ModelAdmin):
    """For records that are changed only on the finance pages, where every rule and the audit log apply."""

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(FeeRule)
class FeeRuleAdmin(ReadOnlyAdmin):
    list_display = ('kind', 'target', 'amount', 'currency', 'state_label', 'starts_at', 'ends_at', 'carried_over')
    list_filter = ('kind', 'status', 'carried_over')
    list_select_related = ('programme', 'opportunity', 'journal')


@admin.register(PaymentIssue)
class PaymentIssueAdmin(ReadOnlyAdmin):
    list_display = ('created_at', 'flow', 'kind', 'record', 'reference', 'amount', 'currency', 'resolved_at')
    list_filter = ('flow', 'kind')
    search_fields = ('record', 'reference')

    def has_view_permission(self, request, obj=None):
        # Every row may be about a paper that an editor handles, and only the finance page checks that.
        return request.user.is_superuser


class PayersHiddenFromEditors:
    def get_queryset(self, request):
        used = super().get_queryset(request)
        if never_learns_who_paid(request.user):
            used = used.exclude(applies_to=DiscountCode.AppliesTo.PUBLISHING_INVOICE)
        return used


class DiscountRedemptionInline(PayersHiddenFromEditors, admin.TabularInline):
    model = DiscountRedemption
    extra = 0
    can_delete = False
    fields = ('created_at', 'target_label', 'payer_email', 'percent_off', 'original_amount', 'final_amount', 'currency')
    readonly_fields = fields

    def has_add_permission(self, request, obj=None):
        return False


@admin.register(DiscountCode)
class DiscountCodeAdmin(admin.ModelAdmin):
    list_display = ('code', 'percent_off', 'applies_to', 'uses', 'valid_until', 'is_active', 'description')
    list_filter = ('is_active', 'applies_to')
    search_fields = ('code', 'description')
    readonly_fields = ('times_used', 'created_by', 'created_at', 'updated_at')
    fieldsets = (
        (None, {'fields': ('code', 'description', 'percent_off', 'is_active')}),
        ('Which fees', {
            'fields': ('applies_to', 'internship_opportunity', 'research_call', 'journal', 'client_deployment'),
            'description': 'Optionally limit the code to one internship, research call, journal or partner deployment.',
        }),
        ('Limits', {'fields': ('max_uses', 'one_use_per_person', 'valid_from', 'valid_until')}),
        ('History', {'fields': ('times_used', 'created_by', 'created_at', 'updated_at')}),
    )
    inlines = [DiscountRedemptionInline]

    @admin.display(description='Used')
    def uses(self, obj):
        return f'{obj.times_used} / {obj.max_uses}' if obj.max_uses is not None else f'{obj.times_used} / unlimited'

    def save_model(self, request, obj, form, change):
        if not change and not obj.created_by_id:
            obj.created_by = request.user
        super().save_model(request, obj, form, change)

    def has_delete_permission(self, request, obj=None):
        # Used codes are kept for the payment record; deactivate them instead.
        if obj is not None and obj.redemptions.exists():
            return False
        return super().has_delete_permission(request, obj)


@admin.register(DiscountRedemption)
class DiscountRedemptionAdmin(PayersHiddenFromEditors, admin.ModelAdmin):
    list_display = ('created_at', 'code', 'target_label', 'payer_email', 'percent_off', 'original_amount', 'final_amount', 'currency')
    list_filter = ('applies_to',)
    search_fields = ('code__code', 'target_key', 'target_label', 'payer_email')
    readonly_fields = [f.name for f in DiscountRedemption._meta.fields]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
