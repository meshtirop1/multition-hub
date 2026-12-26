from django.contrib import admin

from payments.admin import ReadOnlyAdmin
from workspace.models import (
    ActionItem,
    Announcement,
    Applicant,
    BudgetCategory,
    Decision,
    Department,
    Document,
    DocumentVersion,
    Employee,
    ExpenseRecord,
    Meeting,
    Milestone,
    Notification,
    Project,
    ProjectMember,
    Task,
    TaskComment,
)


@admin.register(Department)
class DepartmentAdmin(admin.ModelAdmin):
    list_display = ('code', 'name', 'division', 'manager', 'cost_center')
    list_filter = ('division',)
    search_fields = ('code', 'name')


@admin.register(Employee)
class EmployeeAdmin(admin.ModelAdmin):
    list_display = ('employee_number', 'full_name', 'department', 'title', 'employment_status', 'onboarding_completed')
    list_filter = ('department', 'employment_status', 'onboarding_completed')
    search_fields = ('employee_number', 'full_name', 'title', 'user__email')


class ProjectMemberInline(admin.TabularInline):
    model = ProjectMember
    extra = 0


class MilestoneInline(admin.TabularInline):
    model = Milestone
    extra = 0


@admin.register(Project)
class ProjectAdmin(admin.ModelAdmin):
    list_display = ('code', 'name', 'owner', 'department', 'status', 'priority', 'target_end_date')
    list_filter = ('status', 'priority', 'department')
    search_fields = ('code', 'name', 'objective')
    inlines = [ProjectMemberInline, MilestoneInline]


@admin.register(Task)
class TaskAdmin(admin.ModelAdmin):
    list_display = ('title', 'project', 'assignee', 'priority', 'status', 'due_date')
    list_filter = ('status', 'priority', 'project')
    search_fields = ('title', 'description', 'project__code')


class DocumentVersionInline(admin.TabularInline):
    model = DocumentVersion
    extra = 0
    readonly_fields = ('sha256_checksum', 'created_at')


@admin.register(Document)
class DocumentAdmin(admin.ModelAdmin):
    list_display = ('title', 'folder', 'classification', 'status', 'owner', 'updated_at')
    list_filter = ('classification', 'status', 'folder')
    search_fields = ('title', 'folder', 'category', 'description')
    inlines = [DocumentVersionInline]


@admin.register(Announcement)
class AnnouncementAdmin(admin.ModelAdmin):
    list_display = ('title', 'author', 'is_pinned', 'created_at')
    list_filter = ('is_pinned',)


class DecisionInline(admin.TabularInline):
    model = Decision
    extra = 0


class ActionItemInline(admin.TabularInline):
    model = ActionItem
    extra = 0


@admin.register(Meeting)
class MeetingAdmin(admin.ModelAdmin):
    list_display = ('title', 'cadence', 'scheduled_for', 'chair', 'project')
    list_filter = ('cadence', 'scheduled_for')
    search_fields = ('title', 'agenda', 'notes')
    inlines = [DecisionInline, ActionItemInline]


@admin.register(Notification)
class NotificationAdmin(admin.ModelAdmin):
    list_display = ('created_at', 'recipient', 'category', 'title', 'is_read')
    list_filter = ('category', 'is_read')
    search_fields = ('recipient__email', 'title')


@admin.register(Applicant)
class ApplicantAdmin(admin.ModelAdmin):
    list_display = ('full_name', 'email', 'role', 'stage', 'retention_until', 'updated_at')
    list_filter = ('stage', 'role')
    search_fields = ('full_name', 'email', 'evaluation_notes')


@admin.register(BudgetCategory)
class BudgetCategoryAdmin(admin.ModelAdmin):
    list_display = ('code', 'name', 'fiscal_year', 'currency', 'planned_annual_amount')
    list_filter = ('fiscal_year', 'currency')
    search_fields = ('code', 'name')


@admin.register(ExpenseRecord)
class ExpenseRecordAdmin(ReadOnlyAdmin):
    # Sent, approved and paid on the finance page, where a second person has to approve.
    list_display = ('incurred_date', 'title', 'category', 'currency', 'amount', 'status', 'submitted_by', 'approved_by')
    list_filter = ('status', 'category', 'currency')
    search_fields = ('title', 'vendor', 'notes')


admin.site.register(TaskComment)
