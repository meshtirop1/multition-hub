from functools import wraps

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied

from accounts.access import can, can_anywhere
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


def enforce(request, action: str, record, *, resource_type: str, resource_id: str, message: str) -> None:
    """
    Stop the request unless the signed-in user may do ``action`` to ``record``.

    A refusal is recorded. So is every time a superuser gets in only because they are a superuser.
    """
    if not can(request.user, action, record):
        log_audit_event(
            action=f'permission.denied.{action}',
            resource_type=resource_type,
            resource_id=resource_id,
            outcome=AuditEvent.Outcome.DENIED,
            request=request,
            metadata={'path': request.path},
        )
        raise PermissionDenied(message)
    if request.user.is_superuser and not can(request.user, action, record, superuser_counts=False):
        log_audit_event(
            action='superuser.opened',
            resource_type=resource_type,
            resource_id=resource_id,
            request=request,
            metadata={'path': request.path, 'action': action},
        )


def require_action(action: str, *, login_url: str, message: str):
    """
    For pages that belong to no single record: the user must be able to do ``action`` somewhere.

    The page itself must still show only what ``accounts.access.allowed`` returns.
    """

    def decorator(view_func):
        @login_required(login_url=login_url)
        @wraps(view_func)
        def _wrapped(request, *args, **kwargs):
            if not can_anywhere(request.user, action):
                raise PermissionDenied(message)
            return view_func(request, *args, **kwargs)

        return _wrapped

    return decorator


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
