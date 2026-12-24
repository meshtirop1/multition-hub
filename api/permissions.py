from rest_framework import permissions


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


