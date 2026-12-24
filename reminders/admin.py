from django.contrib import admin

from reminders.models import ReminderLog


@admin.register(ReminderLog)
class ReminderLogAdmin(admin.ModelAdmin):
    list_display = ('kind', 'recipient_email', 'sent_at', 'key')
    list_filter = ('kind',)
    search_fields = ('key', 'recipient_email')
    readonly_fields = ('key', 'kind', 'recipient_email', 'sent_at')

    def has_add_permission(self, request):
        return False
