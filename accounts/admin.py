from django import forms
from django.contrib import admin, messages
from django.contrib.auth.admin import GroupAdmin as BaseGroupAdmin
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin
from django.contrib.auth.models import Group
from django.db import transaction
from django.urls import reverse
from django.utils.html import format_html

from accounts.admin_guard import AccountGuard
from accounts.audit import events_visible_to, log_audit_event
from accounts import role_admin  # noqa: F401  registers the page for role grants
from accounts.invitations import send_invitation
from accounts.models import AuditEvent, Role, User, UserRoleAssignment
from accounts.role_registry import roles

SUPER_ADMINISTRATOR = 'super-administrator'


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
class UserAdmin(AccountGuard, BaseUserAdmin):
    list_display = ('email', 'full_name', 'is_active', 'is_staff', 'mfa_enabled', 'last_login')
    list_filter = ('is_active', 'is_staff', 'is_superuser', 'mfa_enabled')
    search_fields = ('email', 'full_name')
    ordering = ('email',)
    inlines = [UserRoleAssignmentInline]
    readonly_fields = ('grant_a_role',)
    actions = ('send_new_invitation',)

    @admin.display(description='Roles')
    def grant_a_role(self, user):
        if not user.pk:
            return ''
        return format_html('<a href="{}?person={}">Grant a role</a>', reverse('admin:accounts_userroleassignment_add'), user.pk)

    @admin.action(description='Send a new invitation to people who never chose a password', permissions=['change'])
    def send_new_invitation(self, request, queryset):
        sent = 0
        for user in queryset:
            # The permission above is for accounts in general. This one may have rights that this person must not touch.
            if not user.can_be_invited_again or not self.has_change_permission(request, user):
                continue
            names = user.role_assignments.not_ended().values_list('role__name', flat=True)
            with transaction.atomic():
                log_audit_event(action='user.invited_again', resource_type='user', resource_id=str(user.pk), request=request)
                mailed = send_invitation(request, user, ', '.join(names) or 'Member')
                transaction.set_rollback(not mailed)  # The link they already have keeps working.
            sent += mailed
        messages.info(request, f'{sent} of {len(queryset)} invitations sent.')

    def save_model(self, request, obj, form, change):
        if change and 'email' in form.changed_data:
            obj.email_verified_at = None  # A confirmed address opens papers, so a new one is confirmed again.
        super().save_model(request, obj, form, change)

    fieldsets = (
        (None, {'fields': ('email', 'password')}),
        ('Profile & MFA', {'fields': ('full_name', 'mfa_enabled', 'mfa_enrolled_at')}),
        ('Invitation', {'fields': ('invited_at', 'invitation_accepted_at')}),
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


class SuperuserChanges:
    """
    What a role or group opens counts for everybody who has it, so only superusers change that.

    With Django's permission for it, staff could otherwise add a right to their own role that they do not hold.
    """

    def has_add_permission(self, request):
        return request.user.is_superuser and super().has_add_permission(request)

    def has_change_permission(self, request, obj=None):
        return request.user.is_superuser and super().has_change_permission(request, obj)

    def has_delete_permission(self, request, obj=None):
        return request.user.is_superuser and super().has_delete_permission(request, obj)


admin.site.unregister(Group)


@admin.register(Group)
class GroupAdmin(SuperuserChanges, BaseGroupAdmin):
    pass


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

    def clean(self):
        data = super().clean()
        slug = self.instance.slug or data.get('slug')
        if data.get('can_restore_backups') and slug != SUPER_ADMINISTRATOR:
            self.add_error('can_restore_backups', 'Only the super administrator restores backups.')
        return data


@admin.register(Role)
class RoleAdmin(SuperuserChanges, admin.ModelAdmin):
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
        'can_restore_backups',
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
