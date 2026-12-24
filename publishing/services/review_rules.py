"""
How many reviews a paper needs before it can be accepted.

A completed review is one that a person finished: it has the status completed, a completion date and a
recommendation, it declares no conflict of interest, and its writer is neither an author of the paper nor the
editor who decides. Who says "I am not an author" still is one here until an editor-in-chief agrees. Each reviewer counts once, whatever the round, so a revision does not need everybody again.
"""

from __future__ import annotations

from django.core.exceptions import ValidationError

from accounts.access import can
from publishing.models import Manuscript, PeerReview

MIN_REASON = 20


def completed_reviews(manuscript: Manuscript, *, deciding_editor=None) -> int:
    """The number of different people whose review counts."""
    from publishing.permissions import is_manuscript_author

    reviews = PeerReview.objects.filter(
        manuscript=manuscript, status=PeerReview.Status.COMPLETED, completed_at__isnull=False, coi_confirmed_none=True,
    ).exclude(recommendation=PeerReview.Recommendation.PENDING)
    if deciding_editor is not None and deciding_editor.pk:
        reviews = reviews.exclude(reviewer=deciding_editor)
    # A paper has a handful of reviewers, so asking the strict rule for each of them is cheap.
    reviewers = {review.reviewer_id: review.reviewer for review in reviews.select_related('reviewer')}
    return sum(not is_manuscript_author(person, manuscript) for person in reviewers.values())


def missing_reviews(manuscript: Manuscript, *, deciding_editor=None) -> int:
    done = completed_reviews(manuscript, deciding_editor=deciding_editor)
    return max(manuscript.journal.required_reviewers_count - done, 0)


def may_accept_without_reviews(person, manuscript: Manuscript) -> bool:
    """An editor-in-chief of the journal who did not write the paper. Being a superuser is not enough."""
    from publishing.access_rules import ACCEPT_WITHOUT_REVIEWS

    return can(person, ACCEPT_WITHOUT_REVIEWS, manuscript, superuser_counts=False)


def require_reviews(manuscript: Manuscript, *, actor, exception_reason: str = '') -> bool:
    """
    Refuse to accept a paper with too few completed reviews. Returns True when an exception was used.
    """
    missing = missing_reviews(manuscript, deciding_editor=actor)
    if not missing:
        return False
    needed = manuscript.journal.required_reviewers_count
    reason = (exception_reason or '').strip()
    if not reason:
        raise ValidationError(
            f'{manuscript.journal.title} needs {needed} completed reviews before a paper can be accepted. '
            f'This paper has {needed - missing}. Invite reviewers or wait for their reviews. You can still ask '
            'for a revision or reject the paper.'
        )
    if actor is None or not may_accept_without_reviews(actor, manuscript):
        raise ValidationError('Only an editor-in-chief of this journal can accept a paper with fewer reviews.')
    if len(reason) < MIN_REASON:
        raise ValidationError(f'Explain in at least {MIN_REASON} characters why fewer reviews are enough.')
    return True
