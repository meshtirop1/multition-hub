"""
Who may do what to accounts in the admin.

Django's permission to change users is meant for help desk work: names, addresses, blocked accounts. It
must not be a way to more rights than the person already has, so for everyone but superusers the fields
that give rights are read-only and the accounts of people with extra rights cannot be opened for change.
"""

from accounts.role_rules import is_protected

RIGHTS_FIELDS = ('is_staff', 'is_superuser', 'groups', 'user_permissions')
# Whoever holds one of these can sign in as the account, so they are neither shown nor searchable.
SECRET_FIELDS = ('password', 'totp_secret', 'mfa_recovery_hashes', 'invitation_token')


class AccountGuard:
    def get_readonly_fields(self, request, obj=None):
        fields = tuple(super().get_readonly_fields(request, obj))
        return fields if request.user.is_superuser else (*fields, *RIGHTS_FIELDS)

    def get_fieldsets(self, request, obj=None):
        hidden = {'invitation_token'}
        return [
            (title, {**options, 'fields': tuple(f for f in options['fields'] if f not in hidden)})
            for title, options in super().get_fieldsets(request, obj)
        ]

    def _may_touch(self, request, obj) -> bool:
        if obj is None or request.user.is_superuser:
            return True
        return not is_protected(obj)

    def has_change_permission(self, request, obj=None):
        return super().has_change_permission(request, obj) and self._may_touch(request, obj)

    def has_delete_permission(self, request, obj=None):
        return super().has_delete_permission(request, obj) and self._may_touch(request, obj)

    def lookup_allowed(self, lookup, value, request):
        return not lookup.startswith(SECRET_FIELDS) and super().lookup_allowed(lookup, value, request)
