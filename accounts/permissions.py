from functools import wraps

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied

from accounts.audit import log_audit_event
from accounts.models import AuditEvent


def enforce_workspace_permission(request, perm_field: str, resource_type: str = 'workspace') -> None:
    """Refuse the request, and record the refusal, unless the signed-in user holds the permission."""
    if not request.user.has_workspace_permission(perm_field):
        log_audit_event(
            action=f'permission.denied.{perm_field}',
            resource_type=resource_type,
            outcome=AuditEvent.Outcome.DENIED,
            request=request,
            metadata={'path': request.path},
        )
        raise PermissionDenied('You do not have permission to access this resource.')


def require_workspace_permission(perm_field: str, resource_type: str = 'workspace'):
    """Server-side RBAC enforcement decorator with audit logging on denial."""

    def decorator(view_func):
        @login_required
        @wraps(view_func)
        def _wrapped(request, *args, **kwargs):
            enforce_workspace_permission(request, perm_field, resource_type)
            return view_func(request, *args, **kwargs)

        return _wrapped

    return decorator
