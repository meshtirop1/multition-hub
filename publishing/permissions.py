"""
Checks that depend on a person's part in one paper: author, corresponding author, blinded reviewer.

What a role allows is decided by ``accounts.access.can`` with the actions in ``publishing.access_rules``.
"""

from __future__ import annotations

from django.core.exceptions import PermissionDenied
from django.db.models import Q
from django.urls import reverse

from accounts.access import access_rule, can, can_anywhere, live_grants, role_holders
from accounts.audit import log_audit_event
from accounts.models import User
from accounts.permissions import enforce
from accounts.role_registry import GROUP, roles
from accounts.role_services import name_places
from publishing.access_rules import (
    HANDLE_PAPER,
    OPEN_PAPER,
    PRODUCE_PAPER,
    RESOLVE_APPEAL,
    REVIEW_PAPERS,
    VIEW_REPORTS,
    open_to_author,
    written_by,
)
from publishing.models import AuthorProfile, Journal, Manuscript, PeerReview
from publishing.services.notifications import notify_user


def get_or_create_author_profile(user) -> AuthorProfile:
    profile, _ = AuthorProfile.objects.get_or_create(user=user)
    return profile


def is_publishing_reviewer(user) -> bool:
    return can_anywhere(user, REVIEW_PAPERS) or PeerReview.objects.filter(reviewer=user).exists()


def _is_one_of(user, manuscript: Manuscript, papers) -> bool:
    if not user or not user.is_authenticated:
        return False
    return Manuscript.objects.filter(pk=manuscript.pk).filter(papers(user)).exists()


def is_manuscript_author(user, manuscript: Manuscript) -> bool:
    """For conflicts of interest: named on the paper, with or without a confirmed address."""
    return _is_one_of(user, manuscript, written_by)


def opens_as_author(user, manuscript: Manuscript) -> bool:
    """For access: the submitting author, or a named author whose address is confirmed."""
    return _is_one_of(user, manuscript, open_to_author)


def tell_about_denied_authorship(author_row) -> None:
    """The editors-in-chief hear when someone says they did not write a paper. Without any, the superusers do."""
    paper = author_row.manuscript

    def others(people):
        return [
            person for person in people
            if person.email.lower() != author_row.email.lower() and not is_manuscript_author(person, paper)
        ]

    for person in others(role_holders(RESOLVE_APPEAL, paper)) or others(
        User.objects.filter(is_active=True, is_superuser=True)
    ):
        notify_user(
            recipient=person,
            subject=f'Listed author says they did not write {paper.manuscript_number}',
            body=(
                f'{author_row.full_name} ({author_row.email}) is listed as an author of '
                f'{paper.manuscript_number} and says that this is wrong. Ask the submitting author about it. '
                + ('This person had confirmed the authorship before. ' if author_row.coauthor_confirmed else '')
                + 'It stays a conflict of interest until an editor-in-chief agrees on the page of the paper.'
            ),
            event_type='authorship_denied',
            manuscript=paper,
        )


def can_edit_manuscript_as_author(user, manuscript: Manuscript) -> bool:
    """Only the submitting author or designated corresponding author can edit drafts, upload revisions, or withdraw."""
    if not user or not user.is_authenticated:
        return False
    if manuscript.submitting_author_id == user.pk:
        return True
    if user.email and user.is_email_verified:
        return manuscript.authors.filter(
            email__iexact=user.email, is_corresponding=True, denied_at__isnull=True
        ).exists()
    return False


def author_names_visible(user) -> Q:
    """Papers whose authors this user may know: not double-blind, their own, or open to them by a role."""
    return (
        ~Q(journal__review_model=Journal.ReviewModel.DOUBLE_BLIND)
        | open_to_author(user)
        | access_rule(user, OPEN_PAPER, Manuscript, by_role_only=True)
    )


def is_double_blind_masked_for_user(user, manuscript: Manuscript) -> bool:
    """Return True if author identities MUST be hidden from this user (assigned reviewer under Double-Blind review)."""
    if manuscript.journal.review_model != Journal.ReviewModel.DOUBLE_BLIND:
        return False
    return not Manuscript.objects.filter(pk=manuscript.pk).filter(author_names_visible(user)).exists()


def enforce_paper(request, action: str, manuscript: Manuscript, message: str) -> None:
    """
    Every page and file of a paper starts here. Refusals and superuser visits are recorded.
    """
    enforce(
        request,
        action,
        manuscript,
        resource_type='manuscript',
        resource_id=manuscript.manuscript_number,
        message=message,
    )


def enforce_editor(request, manuscript: Manuscript) -> None:
    """The editorial page of one paper, with its own words for an editor who wrote the paper."""
    if can_anywhere(request.user, HANDLE_PAPER) and is_manuscript_author(request.user, manuscript):
        log_audit_event(
            action='publishing.editorial.coi_blocked',
            resource_type='manuscript',
            resource_id=manuscript.manuscript_number,
            request=request,
            metadata={'editor': request.user.email},
        )
        raise PermissionDenied(
            'Conflict of interest: nobody can manage a paper they wrote. Another editor of the journal handles it. '
            'If you are listed as an author by mistake, confirm your email address and open the paper from your '
            'author dashboard to say so.'
        )
    enforce_paper(request, HANDLE_PAPER, manuscript, 'You are not an editor of the journal this paper belongs to.')


def editors_to_tell(manuscript: Manuscript) -> list:
    """
    Who hears about news on a paper: its handling editor while they still have that role.

    If they have lost it, the editors of the journal who may handle the paper hear instead.
    """
    editor = manuscript.assigned_editor
    if editor is None:
        return []
    if can(editor, HANDLE_PAPER, manuscript):
        return [editor]
    return [person for person in role_holders(HANDLE_PAPER, manuscript) if can(person, HANDLE_PAPER, manuscript)]


def my_places(user) -> list[dict]:
    """The journals and divisions where this person has a publishing role, for the portal menu."""
    pages = (
        (HANDLE_PAPER, reverse('publishing:editorial_desk')),
        (PRODUCE_PAPER, reverse('publishing:production_studio')),
        (VIEW_REPORTS, reverse('publishing:admin_dashboard')),
        (REVIEW_PAPERS, reverse('publishing:reviewer_dashboard')),
    )
    entries = []
    for grant in name_places([grant for grant in live_grants(user) if grant.role.slug in roles]):
        spec = roles[grant.role.slug]
        page = next(((action, url) for action, url in pages if action in spec.actions), None)
        if page is None or (grant.scope_type != GROUP and grant.place is None):
            continue
        action, url = page
        if grant.scope_type == 'journal' and action in (HANDLE_PAPER, PRODUCE_PAPER):
            url = f'{url}?journal={grant.place.slug}'
        name = grant.place.code if grant.scope_type == 'journal' else grant.place_name
        entries.append({'role': spec.name, 'place': name, 'title': grant.place_name, 'url': url})
    return sorted(entries, key=lambda entry: (entry['place'], entry['role']))
