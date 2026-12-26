"""
Separate sign-in for each portal.

Multition runs three portals on one domain: the staff workspace (and partner portal), the
publishing portal and the internship portal. Each portal keeps its own session cookie, scoped to
its own URL prefix, so signing in to the publishing portal does not sign anyone in to the
internship portal or the workspace, and signing out of one leaves the others alone.

Every account also belongs to one portal (``User.portal``). An internship account cannot sign in
to the publishing portal and the reverse. Staff accounts (portal ``workspace``) may sign in to the
publishing and internship portals because editors, supervisors and coordinators are employees, but
they still sign in to each portal separately.
"""

from __future__ import annotations

from django.conf import settings

WORKSPACE = 'workspace'
PUBLISHING = 'publishing'
INTERNSHIPS = 'internships'

PORTAL_CHOICES = [
    (WORKSPACE, 'Staff workspace'),
    (PUBLISHING, 'Publishing portal'),
    (INTERNSHIPS, 'Internship portal'),
]

PORTAL_LABELS = dict(PORTAL_CHOICES)

# URL prefix that owns each portal session. Everything else uses the default (workspace) session.
PORTAL_PREFIXES = {
    PUBLISHING: '/publishing/',
    INTERNSHIPS: '/internships/',
}

PORTAL_LOGIN_URLS = {
    WORKSPACE: '/workspace/login/',
    PUBLISHING: '/publishing/login/',
    INTERNSHIPS: '/internships/login/',
}


# In the session: the portal whose sign-in page began it.
SESSION_PORTAL = '_portal'


def keep_session_in_portal(sender, request, user, **kwargs) -> None:
    """Runs at every sign-in. ``PortalAccountGuardMiddleware`` ends a session that turns up in another portal."""
    if portal := getattr(request, 'portal', None):
        request.session[SESSION_PORTAL] = portal


def portal_for_path(path: str) -> str:
    for portal, prefix in PORTAL_PREFIXES.items():
        if path.startswith(prefix):
            return portal
    return WORKSPACE


def session_cookie_name(portal: str) -> str:
    if portal == WORKSPACE:
        return settings.SESSION_COOKIE_NAME
    return getattr(settings, 'PORTAL_SESSION_COOKIE_NAMES', {}).get(portal, f'mlt_{portal}_session')


def session_cookie_path(portal: str) -> str:
    if portal == WORKSPACE:
        return settings.SESSION_COOKIE_PATH
    return PORTAL_PREFIXES[portal]


def all_session_cookie_names() -> list[str]:
    return [session_cookie_name(p) for p, _ in PORTAL_CHOICES]


def can_sign_in(user, portal: str) -> bool:
    """Whether ``user`` may hold a session in ``portal``."""
    if user is None or not user.is_active:
        return False
    home = getattr(user, 'portal', WORKSPACE) or WORKSPACE
    if home == portal:
        return True
    # Employees work across portals (editors, supervisors, coordinators), one sign-in per portal.
    return home == WORKSPACE and portal != WORKSPACE


def wrong_portal_message(user, portal: str) -> str:
    home = getattr(user, 'portal', WORKSPACE) or WORKSPACE
    if home == PUBLISHING:
        return (
            'This email is registered with the Multition Publishing portal. '
            'Sign in there, or register here with a different email address.'
        )
    if home == INTERNSHIPS:
        return (
            'This email is registered with the Multition Internship portal. '
            'Sign in there, or register here with a different email address.'
        )
    return 'This account cannot sign in here.'


def email_taken_message(existing_user, portal: str) -> str:
    """Registration error for an email that already has an account."""
    home = getattr(existing_user, 'portal', WORKSPACE) or WORKSPACE
    if home == portal:
        return 'An account with this email already exists. Please sign in instead.'
    if home == WORKSPACE:
        return 'This email belongs to a Multition staff account. Sign in with it instead of registering.'
    return (
        f'This email is already registered with the {PORTAL_LABELS[home]}. '
        'Each portal has its own accounts, so please register here with a different email address.'
    )
