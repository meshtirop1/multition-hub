from django import forms
from django.contrib import admin
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin
from django.urls import reverse
from django.utils.html import format_html

from accounts.audit import events_visible_to
from accounts import role_admin  # noqa: F401  registers the page for role grants
from accounts.models import AuditEvent, Role, User, UserRoleAssignment
from accounts.role_registry import roles


class UserRoleAssignmentInline(admin.TabularInline):
    model = UserRoleAssignment
    fk_name = 'user'
    extra = 0
    can_delete = False
    verbose_name_plural = 'Roles, now and before'
    fields = readonly_fields = ('role', 'scope', 'starts_at', 'ends_at', 'assigned_by', 'assigned_at', 'revoked_at')

    def get_queryset(self, request):
        return super().get_queryset(request).select_related('user', 'role', 'assigned_by')

    def has_add_permission(self, request, obj=None):
        return False  # Roles are granted on their own page, which checks who may do it.


@admin.register(User)
class UserAdmin(BaseUserAdmin):
    list_display = ('email', 'full_name', 'is_active', 'is_staff', 'mfa_enabled', 'last_login')
    list_filter = ('is_active', 'is_staff', 'is_superuser', 'mfa_enabled')
    search_fields = ('email', 'full_name')
    ordering = ('email',)
    inlines = [UserRoleAssignmentInline]
    readonly_fields = ('grant_a_role',)

    @admin.display(description='Roles')
    def grant_a_role(self, user):
        if not user.pk:
            return ''
        return format_html('<a href="{}?person={}">Grant a role</a>', reverse('admin:accounts_userroleassignment_add'), user.pk)

    def save_model(self, request, obj, form, change):
        if change and 'email' in form.changed_data:
            obj.email_verified_at = None  # A confirmed address opens papers, so a new one is confirmed again.
        super().save_model(request, obj, form, change)

    fieldsets = (
        (None, {'fields': ('email', 'password')}),
        ('Profile & MFA', {'fields': ('full_name', 'mfa_enabled', 'mfa_enrolled_at')}),
        ('Invitation', {'fields': ('invitation_token', 'invited_at', 'invitation_accepted_at')}),
        ('Permissions', {'fields': ('is_active', 'is_staff', 'is_superuser', 'grant_a_role', 'groups', 'user_permissions')}),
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


class WorkspaceRoleForm(forms.ModelForm):
    """Roles for a journal or division are written in code, so nobody can make one with the same slug here."""

    class Meta:
        model = Role
        fields = '__all__'

    def clean_slug(self):
        slug = self.cleaned_data['slug']
        if slug in roles:
            raise forms.ValidationError('This name belongs to a built-in role. Choose another one.')
        return slug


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
    form = WorkspaceRoleForm
    search_fields = ('name', 'description')

    def get_prepopulated_fields(self, request, obj=None):
        return {} if obj else {'slug': ('name',)}

    def get_readonly_fields(self, request, obj=None):
        # Code and grants know a role by its slug, so it never changes.
        return ('slug',) if obj else ()

    def has_change_permission(self, request, obj=None):
        # What a role for a journal or division allows is written in code. See docs/ROLES.md.
        return super().has_change_permission(request, obj) and (obj is None or obj.slug not in roles)

    def has_delete_permission(self, request, obj=None):
        return super().has_delete_permission(request, obj) and (obj is None or obj.slug not in roles)

    def get_actions(self, request):
        # Deleting many at once would not ask about each role.
        return {name: action for name, action in super().get_actions(request).items() if name != 'delete_selected'}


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

    def get_queryset(self, request):
        return super().get_queryset(request) & events_visible_to(request.user)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
