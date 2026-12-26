"""Who may give which workspace role to whom."""

from __future__ import annotations

from accounts.models import Role
from accounts.role_registry import roles

# What a workspace role can open. Every switch counts, also one that is added later.
SWITCHES = tuple(field.name for field in Role._meta.concrete_fields if field.name.startswith('can_'))
# The roles that come with an accepted researcher application. Every other role is given by a user manager.
ONBOARDING_ROLES = ('ai-engineer-data-scientist',)


def roles_with_only(*switches: str):
    """Workspace roles that open nothing but these parts. Roles for a place have their own rules."""
    return Role.objects.exclude(slug__in=roles).filter(**{switch: False for switch in SWITCHES if switch not in switches})


def roles_to_hand_out(by):
    """Nobody passes on what they do not have: a role may open only what is open to the person who gives it."""
    if by.is_superuser:
        return Role.objects.exclude(slug__in=roles)
    held = [switch for switch in SWITCHES if by.has_workspace_permission(switch)]
    return roles_with_only(*held)


def onboarding_roles():
    return roles_with_only('can_access_research').filter(slug__in=ONBOARDING_ROLES)


def may_hand_out(by, slug: str) -> bool:
    """User managers give what they have themselves. Who leads research gives the role of a new researcher."""
    if by.has_workspace_permission('can_manage_users'):
        return roles_to_hand_out(by).filter(slug=slug).exists()
    leads_research = by.has_workspace_permission('can_access_research') and by.has_workspace_permission('can_manage_research')
    return leads_research and onboarding_roles().filter(slug=slug).exists()


def is_protected(account) -> bool:
    """
    Whether this account has rights that others must not extend or take over.

    Any open role counts, also one that looks harmless here: it may open a journal or a study.
    """
    return account.is_privileged or account.role_assignments.not_ended().exists()
