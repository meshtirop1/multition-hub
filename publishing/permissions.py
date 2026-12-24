"""Role-based access control helpers for the Academic Publishing & Verification Platform."""

from __future__ import annotations

from functools import wraps

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied

from publishing.models import AuthorProfile, Journal, Manuscript, PeerReview


def get_or_create_author_profile(user) -> AuthorProfile:
    profile, _ = AuthorProfile.objects.get_or_create(user=user)
    return profile


def is_publishing_admin(user) -> bool:
    if not user or not user.is_authenticated:
        return False
    return bool(user.is_superuser or user.is_staff or user.has_workspace_permission('can_manage_users'))


def is_publishing_editor_in_chief(user) -> bool:
    if is_publishing_admin(user):
        return True
    if not user or not user.is_authenticated:
        return False
    profile = getattr(user, 'publishing_profile', None)
    return bool(profile and profile.is_editor_in_chief)


def is_publishing_editor(user) -> bool:
    if is_publishing_admin(user) or is_publishing_editor_in_chief(user):
        return True
    if not user or not user.is_authenticated:
        return False
    if user.has_workspace_permission('can_manage_research'):
        return True
    profile = getattr(user, 'publishing_profile', None)
    return bool(profile and (profile.is_editor or profile.is_editor_in_chief))


def is_publishing_publisher(user) -> bool:
    if is_publishing_admin(user):
        return True
    if not user or not user.is_authenticated:
        return False
    if user.has_workspace_permission('can_approve_documents'):
        return True
    profile = getattr(user, 'publishing_profile', None)
    return bool(profile and profile.is_publisher)


def is_publishing_reviewer(user) -> bool:
    if is_publishing_admin(user) or is_publishing_editor(user):
        return True
    if not user or not user.is_authenticated:
        return False
    profile = getattr(user, 'publishing_profile', None)
    if profile and profile.is_reviewer:
        return True
    return PeerReview.objects.filter(reviewer=user).exists()


def is_manuscript_author(user, manuscript: Manuscript) -> bool:
    if not user or not user.is_authenticated:
        return False
    if manuscript.submitting_author_id == user.pk:
        return True
    if getattr(user, 'email', ''):
        return manuscript.authors.filter(email__iexact=user.email).exists()
    return False


def can_edit_manuscript_as_author(user, manuscript: Manuscript) -> bool:
    """Only the submitting author or designated corresponding author can edit drafts, upload revisions, or withdraw."""
    if not user or not user.is_authenticated:
        return False
    if manuscript.submitting_author_id == user.pk:
        return True
    if getattr(user, 'email', ''):
        return manuscript.authors.filter(email__iexact=user.email, is_corresponding=True).exists()
    return False


def has_editorial_conflict(user, manuscript: Manuscript) -> bool:
    """Return True if an editor/EiC is an author or co-author on this manuscript (COI barrier)."""
    if not user or not user.is_authenticated:
        return False
    return is_manuscript_author(user, manuscript)


def can_manage_manuscript_as_editor(user, manuscript: Manuscript) -> bool:
    """Editors and EiCs can manage manuscripts EXCEPT their own or co-authored papers."""
    if not is_publishing_editor(user):
        return False
    if has_editorial_conflict(user, manuscript) and not user.is_superuser:
        return False
    return True


def can_view_fee_records(user) -> bool:
    """Financial/fee records are strictly separated from editorial and peer-review roles."""
    if not user or not user.is_authenticated:
        return False
    return is_publishing_admin(user) or is_publishing_publisher(user)


def can_access_manuscript(user, manuscript: Manuscript) -> bool:
    if not user or not user.is_authenticated:
        return False
    if is_manuscript_author(user, manuscript):
        return True
    if is_publishing_admin(user) or is_publishing_publisher(user):
        return True
    if is_publishing_editor(user) and not has_editorial_conflict(user, manuscript):
        return True
    return PeerReview.objects.filter(manuscript=manuscript, reviewer=user).exists()


def is_double_blind_masked_for_user(user, manuscript: Manuscript) -> bool:
    """Return True if author identities MUST be hidden from this user (assigned reviewer under Double-Blind review)."""
    if manuscript.journal.review_model != Journal.ReviewModel.DOUBLE_BLIND:
        return False
    if is_publishing_admin(user) or is_publishing_publisher(user):
        return False
    if is_publishing_editor(user) and not has_editorial_conflict(user, manuscript):
        return False
    if is_manuscript_author(user, manuscript):
        return False
    return True


def require_publishing_role(check_fn, denied_message: str):
    def decorator(view_func):
        @login_required(login_url='/publishing/login/')
        @wraps(view_func)
        def _wrapped(request, *args, **kwargs):
            if not check_fn(request.user):
                raise PermissionDenied(denied_message)
            return view_func(request, *args, **kwargs)

        return _wrapped

    return decorator
