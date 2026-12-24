"""Admin lists that show only the records a person's roles cover. Django permissions still apply on top."""

from __future__ import annotations

from django.contrib import admin

from accounts.access import allowed, can
from accounts.audit import log_audit_event


class ScopedRecordAdmin(admin.ModelAdmin):
    """
    Set ``view_action`` and ``change_action``. The model must be registered with ``register_subject``.

    The admin is for work, so being the author of a record opens nothing here. Records are made by the portal
    pages, where the rules are, so only a superuser adds one by hand.
    """

    view_action = ''
    change_action = ''
    # The fields that decide whose record this is. Changing them would move it out of reach of the rules.
    place_fields: tuple[str, ...] = ()

    def _may(self, request, action, obj) -> bool:
        return obj is None or can(request.user, action, obj, by_role_only=True)

    def get_queryset(self, request):
        return allowed(request.user, self.view_action, super().get_queryset(request), by_role_only=True)

    def has_view_permission(self, request, obj=None):
        return super().has_view_permission(request, obj) and self._may(request, self.view_action, obj)

    def has_change_permission(self, request, obj=None):
        return super().has_change_permission(request, obj) and self._may(request, self.change_action, obj)

    def has_delete_permission(self, request, obj=None):
        return super().has_delete_permission(request, obj) and request.user.is_superuser and self._may(
            request, self.change_action, obj
        )

    def has_add_permission(self, request):
        return super().has_add_permission(request) and request.user.is_superuser

    def get_readonly_fields(self, request, obj=None):
        fields = tuple(super().get_readonly_fields(request, obj))
        if obj is not None and not request.user.is_superuser:
            fields += tuple(field for field in self.place_fields if field not in fields)
        return fields

    def render_change_form(self, request, context, add=False, change=False, form_url='', obj=None):
        if obj is not None and request.user.is_superuser:
            if not can(request.user, self.view_action, obj, by_role_only=True, superuser_counts=False):
                log_audit_event(
                    action='superuser.opened',
                    resource_type=self.model._meta.model_name,
                    resource_id=str(obj.pk),
                    request=request,
                    metadata={'path': request.path, 'action': self.view_action},
                )
        return super().render_change_form(request, context, add, change, form_url, obj)
