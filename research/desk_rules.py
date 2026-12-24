"""
Who may do what with a paper on the research desk.

Research papers have no list of accounts for their authors, only one text. So a person is compared with that text:
an account, an address or an ORCID iD that matches makes them an author. A name that only looks the same is not
proof, and the paper then needs a second person. The desk never guesses in silence.
"""

from __future__ import annotations

import re
import unicodedata

from django.core.exceptions import ValidationError
from django.db.models import Q

from accounts.audit import log_audit_event
from accounts.models import AuditEvent, User
from publishing.services.review_rules import MIN_REASON
from research.models import EditorialDecision, ManuscriptSubmission, PeerReviewAssignment

Status = ManuscriptSubmission.Status

REQUIRED_REVIEWS = 2
PROFILES = ('researcher_profile', 'publishing_profile')
# The stages an editor moves a paper through by hand. Everything else is the result of a decision or a payment.
WORKING_STATUSES = (Status.SUBMITTED, Status.SCREENING, Status.UNDER_REVIEW, Status.REVISION_REQUESTED)
# A published paper changes only through a public notice.
DECIDABLE_STATUSES = (*WORKING_STATUSES, Status.APPROVED, Status.REJECTED)

ORCID = re.compile(r'\d{4}-?\d{4}-?\d{4}-?\d{3}[\dx]', re.IGNORECASE)
EMAIL = re.compile(r'[^\s<>()\[\],;:"]+@[^\s<>()\[\],;:"]+\.[^\s<>()\[\],;:"]+')
TITLES = {'dr', 'prof', 'professor', 'mr', 'mrs', 'ms', 'miss', 'eng', 'phd', 'md', 'msc', 'bsc'}

OWN_PAPER = 'You are an author of this paper, so somebody else has to handle it. Your own page shows how far it is.'
SAME_NAME = (
    'Your name looks like one on the author list of this paper. Ask another research manager to handle it, '
    'also if you are a different person with the same name.'
)
NO_NAME = (
    'Your account has no full name, so we cannot check that you are not an author of this paper. '
    'Ask an administrator to add your name, or ask another research manager to handle the paper.'
)


def _words(text: str) -> list[str]:
    plain = unicodedata.normalize('NFKD', text or '')
    plain = ''.join(char for char in plain if not unicodedata.combining(char))
    return re.findall(r'[^\W\d_]+', plain.casefold())


def _name_words(full_name: str) -> list[str]:
    return [word for word in _words(full_name) if word not in TITLES]


def name_in_authors(full_name: str, authors: str) -> bool:
    """
    Whether two parts of the name stand close together in the author list, one of them perhaps as an initial.

    It says yes too often rather than too seldom: a wrong yes only costs a second person.
    """
    name = _name_words(full_name)
    listed = _words(EMAIL.sub(' ', authors or ''))
    if len(name) == 1:
        return name[0] in listed
    for place, word in enumerate(listed):
        if len(word) < 2 or word not in name:
            continue
        others = list(name)
        others.remove(word)
        near = listed[max(place - 2, 0):place] + listed[place + 1:place + 3]
        if any(other in near or other[0] in near for other in others):
            return True
    return False


def _orcids(text: str) -> set[str]:
    return {found.replace('-', '').casefold() for found in ORCID.findall(text or '')}


def _orcids_of(person) -> set[str]:
    # Only this column: check_research_move also runs on a database from before the newest migrations.
    profiles = (User.objects.filter(pk=person.pk).values_list(f'{name}__orcid', flat=True) for name in PROFILES)
    return _orcids(' '.join(orcid or '' for found in profiles for orcid in found))


def is_author(person, paper: ManuscriptSubmission) -> bool:
    """A certain match: the account, an address or an ORCID iD. The address counts whether it is confirmed or not."""
    if paper.corresponding_author_id and paper.corresponding_author_id == person.pk:
        return True
    addresses = {found.casefold().strip('.') for found in EMAIL.findall(paper.authors_text or '')}
    addresses.add((paper.corresponding_email or '').strip().casefold())
    if person.email and person.email.casefold() in addresses:
        return True
    named = _orcids(paper.authors_text)
    return bool(named and named & _orcids_of(person))


def conflict(person, paper: ManuscriptSubmission) -> str:
    """Why this person may not touch the paper, or an empty text. Being a superuser changes nothing."""
    if is_author(person, paper):
        return OWN_PAPER
    if not _name_words(person.full_name):
        return NO_NAME
    return SAME_NAME if name_in_authors(person.full_name, paper.authors_text) else ''


def own_hands(paper: ManuscriptSubmission) -> bool:
    """Whether somebody who may be an author has reviewed the paper or decided about it."""
    people = [decision.editor for decision in paper.editorial_decisions.select_related('editor')]
    people += [review.reviewer for review in paper.peer_reviews.select_related('reviewer')]
    return any(conflict(person, paper) for person in people)


def note_conflict(request, paper: ManuscriptSubmission, *, attempted: str) -> None:
    log_audit_event(
        action='research.manuscript.conflict_of_interest',
        resource_type='manuscript_submission',
        resource_id=str(paper.pk),
        outcome=AuditEvent.Outcome.DENIED,
        request=request,
        metadata={'code': paper.submission_code, 'attempted': attempted[:60]},
    )


def manages_research(person) -> bool:
    return person.has_workspace_permission('can_manage_research')


def visible_submissions(person):
    """
    The papers a person finds on the desk. Research managers see all of them, a reviewer sees the ones to review.
    A paper that waits for its submission fee is missing, because editors do not learn who has paid.
    """
    papers = ManuscriptSubmission.objects.exclude(status=Status.FEE_PENDING)
    if manages_research(person):
        return papers
    return papers.filter(pk__in=PeerReviewAssignment.objects.filter(reviewer=person).values('submission'))


def fees_hidden_from(person) -> Q:
    """Papers without a decision that the person reviews or has decided about before, seen from the paper."""
    undecided = Q(status__in=(Status.DRAFT, Status.FEE_PENDING, *WORKING_STATUSES))
    return undecided & (
        Q(pk__in=PeerReviewAssignment.objects.filter(reviewer=person).values('submission'))
        | Q(pk__in=EditorialDecision.objects.filter(editor=person).values('submission'))
    )


def completed_reviews(paper: ManuscriptSubmission, *, deciding_editor) -> int:
    """How many different people finished a review that counts. The same rule as in the journals."""
    reviews = (
        paper.peer_reviews.filter(completed_at__isnull=False, coi_declared_none=True)
        .exclude(recommendation=PeerReviewAssignment.Recommendation.PENDING)
        .exclude(reviewer=deciding_editor)
        .select_related('reviewer')
    )
    reviewers = {review.reviewer_id: review.reviewer for review in reviews}
    return sum(not conflict(person, paper) for person in reviewers.values())


def require_reviews(paper: ManuscriptSubmission, *, editor, exception_reason: str = '') -> int | None:
    """
    Refuse to accept a paper with too few reviews. Returns the number of reviews when an exception was used.
    The caller has already made sure that the editor is not an author.
    """
    done = completed_reviews(paper, deciding_editor=editor)
    if done >= REQUIRED_REVIEWS:
        return None
    reason = (exception_reason or '').strip()
    if not reason:
        raise ValidationError(
            f'A paper needs {REQUIRED_REVIEWS} completed reviews before it can be accepted. This paper has {done}. '
            'Your own review does not count. You can still ask for a revision or reject the paper.'
        )
    if len(reason) < MIN_REASON:
        raise ValidationError(f'Explain in at least {MIN_REASON} characters why fewer reviews are enough.')
    return done


def current_acceptance(paper: ManuscriptSubmission) -> EditorialDecision | None:
    """The decision that lets the paper be published: the last one, if it accepts and its editor is no author."""
    last = paper.editorial_decisions.select_related('editor').order_by('-created_at').first()
    if last is None or last.decision != EditorialDecision.Decision.ACCEPT:
        return None
    return None if conflict(last.editor, paper) else last
