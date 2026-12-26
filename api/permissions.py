from rest_framework import permissions

from accounts.portals import WORKSPACE, can_sign_in


class HasWorkspacePermission(permissions.BasePermission):
    """Checks a specific RBAC boolean permission on the authenticated user."""

    required_permission: str | None = None

    def has_permission(self, request, view):
        if not request.user or not request.user.is_authenticated:
            return False
        perm = getattr(view, 'required_workspace_permission', self.required_permission)
        if not perm:
            return True
        return request.user.has_workspace_permission(perm)


class IsWorkspaceStaff(permissions.BasePermission):
    """
    The internal API belongs to the staff workspace. Accounts of the public portals and outside partners do
    not use it, whichever way they signed in.
    """

    def has_permission(self, request, view):
        user = request.user
        if not user or not user.is_authenticated:
            return False
        return user.is_superuser or (can_sign_in(user, WORKSPACE) and not user.is_partner_only)


class HasInternalRole(IsWorkspaceStaff):
    """An account without a workspace role, for example somebody hired only to label data, gets no company records."""

    def has_permission(self, request, view):
        if not super().has_permission(request, view):
            return False
        return request.user.is_superuser or request.user.active_roles.exists()


class CanAccessResearch(HasWorkspacePermission):
    required_permission = 'can_access_research'


class CanViewAuditLogs(HasWorkspacePermission):
    required_permission = 'can_view_audit_logs'


class CanManageRecruitment(HasWorkspacePermission):
    required_permission = 'can_manage_recruitment'


class CanAccessFinance(HasWorkspacePermission):
    required_permission = 'can_access_finance'


class CanAccessPartnerPortal(permissions.BasePermission):
    """Allows external clinical validation partners or internal research leads/admins."""

    def has_permission(self, request, view):
        if not request.user or not request.user.is_authenticated:
            return False
        return (
            request.user.is_superuser
            or request.user.has_workspace_permission('can_access_partner_portal')
            or request.user.has_workspace_permission('can_manage_research')
        )


