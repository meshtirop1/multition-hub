from django.contrib import admin
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin

from accounts.models import AuditEvent, Role, User, UserRoleAssignment


class UserRoleAssignmentInline(admin.TabularInline):
    model = UserRoleAssignment
    fk_name = 'user'
    extra = 0
    fields = ('role', 'scope', 'assigned_by', 'assigned_at', 'revoked_at')
    readonly_fields = ('assigned_at',)


@admin.register(User)
class UserAdmin(BaseUserAdmin):
    list_display = ('email', 'full_name', 'is_active', 'is_staff', 'mfa_enabled', 'last_login')
    list_filter = ('is_active', 'is_staff', 'is_superuser', 'mfa_enabled')
    search_fields = ('email', 'full_name')
    ordering = ('email',)
    inlines = [UserRoleAssignmentInline]

    fieldsets = (
        (None, {'fields': ('email', 'password')}),
        ('Profile & MFA', {'fields': ('full_name', 'mfa_enabled', 'mfa_enrolled_at')}),
        ('Invitation', {'fields': ('invitation_token', 'invited_at', 'invitation_accepted_at')}),
        ('Permissions', {'fields': ('is_active', 'is_staff', 'is_superuser', 'groups', 'user_permissions')}),
        ('Timestamps', {'fields': ('last_login', 'date_joined')}),
    )
    add_fieldsets = (
        (
            None,
            {
                'classes': ('wide',),
                'fields': ('email', 'full_name', 'password1', 'password2', 'is_active', 'is_staff'),
            },
        ),
    )


@admin.register(Role)
class RoleAdmin(admin.ModelAdmin):
    list_display = (
        'name',
        'slug',
        'can_manage_users',
        'can_manage_projects',
        'can_approve_documents',
        'can_access_research',
        'can_manage_recruitment',
        'can_access_finance',
        'can_access_partner_portal',
        'can_view_audit_logs',
    )
    prepopulated_fields = {'slug': ('name',)}
    search_fields = ('name', 'description')


@admin.register(UserRoleAssignment)
class UserRoleAssignmentAdmin(admin.ModelAdmin):
    list_display = ('user', 'role', 'scope', 'assigned_by', 'assigned_at', 'revoked_at')
    list_filter = ('role', 'revoked_at')
    search_fields = ('user__email', 'user__full_name', 'scope')


@admin.register(AuditEvent)
class AuditEventAdmin(admin.ModelAdmin):
    list_display = ('created_at', 'action', 'actor_email', 'resource_type', 'resource_id', 'outcome', 'request_id')
    list_filter = ('outcome', 'resource_type', 'action')
    search_fields = ('actor_email', 'action', 'resource_id', 'request_id')
    readonly_fields = (
        'id',
        'actor',
        'actor_email',
        'action',
        'resource_type',
        'resource_id',
        'outcome',
        'request_id',
        'ip_address',
        'metadata',
        'created_at',
    )

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
