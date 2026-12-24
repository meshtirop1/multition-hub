"""
Who may do what with papers: the publishing app's actions, roles and limits.

Questions are asked with ``can`` and ``allowed`` from ``accounts.access``. Two rules here beat every role:

- nobody handles, produces or bills a paper they wrote, not even a superuser
- someone who handles a paper as an editor does not see its fees until the decision is made

A paper that waits for its submission fee is still a draft, so editors do not see it either.
"""

from __future__ import annotations

from django.db.models import Q

from accounts.access import NOTHING, granted
from accounts.role_catalogue import DIVISION_MANAGER
from accounts.role_registry import (
    GROUP,
    extend_role,
    register_actions,
    register_place,
    register_role,
    register_subject,
)

OPEN_PAPER = 'publishing.open_paper'
HANDLE_PAPER = 'publishing.handle_paper'
RESOLVE_APPEAL = 'publishing.resolve_appeal'
ACCEPT_WITHOUT_REVIEWS = 'publishing.accept_without_reviews'
PRODUCE_PAPER = 'publishing.produce_paper'
VIEW_FEES = 'publishing.view_fees'
MANAGE_FEES = 'publishing.manage_fees'
VIEW_REPORTS = 'publishing.view_reports'
REVIEW_PAPERS = 'publishing.review_papers'
GRANT_ROLES = 'publishing.grant_roles'

EDITOR = 'publishing-editor'
EDITOR_IN_CHIEF = 'publishing-editor-in-chief'
PRODUCTION_EDITOR = 'publishing-production-editor'
REVIEWER = 'publishing-reviewer'
ADMINISTRATOR = 'publishing-administrator'


def written_by(person) -> Q:
    """Papers the person submitted, or is named on as an author."""
    from publishing.models import ManuscriptAuthor

    papers = Q(submitting_author=person)
    if person.email:
        papers |= Q(pk__in=ManuscriptAuthor.objects.filter(email__iexact=person.email).values('manuscript'))
    return papers


def reviewed_by(person) -> Q:
    """Papers the person is reviewing now. A finished or declined review opens nothing."""
    from publishing.models import PeerReview

    return Q(pk__in=PeerReview.objects.open().filter(reviewer=person).values('manuscript'))


def _paper_limits(person, action: str) -> Q | None:
    """Papers on which no role counts."""
    from publishing.models import Manuscript

    if action == VIEW_REPORTS:
        return None  # Totals only. They name no paper.
    limits = written_by(person)
    if action == PRODUCE_PAPER:
        limits |= ~Q(status__in=Manuscript.PRODUCTION_STATUSES)
    elif action in (VIEW_FEES, MANAGE_FEES):
        secret = _fees_kept_from_editor(person)
        if secret is not None:
            limits |= secret
    elif not person.is_superuser:
        # The author has not sent it yet, or withdrew it before it reached the journal.
        limits |= Q(status=Manuscript.Status.DRAFT) | Q(submission_held=True)
    return limits


def _fees_kept_from_editor(person) -> Q | None:
    """Papers this person still has to decide about as an editor, so their fees stay secret."""
    from publishing.models import Manuscript

    handled = NOTHING if person.is_superuser else granted(person, HANDLE_PAPER, Manuscript)
    if handled is NOTHING:
        return None
    return (Q(status__in=Manuscript.UNDECIDED) | Q(submission_held=True)) & handled


def invoices_hidden_from(person):
    """The invoices that pages outside this app, such as the ledger of finance, must leave out for this person."""
    from publishing.models import Manuscript, PublishingFeeInvoice

    secret = _fees_kept_from_editor(person)
    if secret is None:
        return PublishingFeeInvoice.objects.none()
    return PublishingFeeInvoice.objects.filter(manuscript__in=Manuscript.objects.filter(secret).order_by().values('pk'))


def _own_papers(person, action: str) -> Q | None:
    return written_by(person) | reviewed_by(person) if action == OPEN_PAPER else None


def register() -> None:
    from publishing import models

    register_place('journal', label='Journal', model=models.Journal, parent='division', parent_path='division')
    register_subject(models.Manuscript, place='journal', path='journal', limits=_paper_limits, own=_own_papers)
    for model in (
        models.EditorialDecisionRecord,
        models.IntegrityAllegationCase,
        models.ManuscriptAppeal,
        models.ManuscriptAuthor,
        models.ManuscriptStateTransition,
        models.ManuscriptVersion,
        models.PeerReview,
        models.PublicationRecord,
        models.PublishingFeeInvoice,
        models.ResearchIntegrityCheck,
        models.SupplementaryFile,
    ):
        register_subject(model, path='manuscript', same_as=models.Manuscript)
    for model in (models.VerificationReport, models.AIDetectionReport, models.SimilarityReport):
        register_subject(model, path='manuscript_version', same_as=models.ManuscriptVersion)
    register_subject(models.PublicationVersionHistory, path='publication', same_as=models.PublicationRecord)

    register_actions('publishing', {
        OPEN_PAPER: 'Read a paper with its files, reports and reviews.',
        HANDLE_PAPER: 'Work on a paper as an editor: checks, reviewers, integrity cases and the decision.',
        RESOLVE_APPEAL: 'Decide an appeal against a rejection.',
        ACCEPT_WITHOUT_REVIEWS: 'Accept a paper with fewer reviews than the journal asks for, with a written reason.',
        PRODUCE_PAPER: 'Typeset an accepted paper, send the proof, publish it and register its DOI.',
        VIEW_FEES: 'See the invoices of a paper.',
        MANAGE_FEES: 'Issue, waive and refund the invoices of a paper.',
        VIEW_REPORTS: 'See the publishing totals of a journal.',
        REVIEW_PAPERS: 'Belong to the reviewers of a journal. Opens no paper: an invitation does that.',
        GRANT_ROLES: 'Grant and end the roles of a journal.',
    })
    everywhere = ('journal', 'division', GROUP)
    register_role(
        EDITOR,
        name='Handling editor',
        description='Assesses papers, invites reviewers and records decisions. Never sees fees or their own paper.',
        places=everywhere,
        actions=(OPEN_PAPER, HANDLE_PAPER),
        grant_action=GRANT_ROLES,
    )
    register_role(
        EDITOR_IN_CHIEF,
        name='Editor-in-chief',
        description=(
            'Everything a handling editor does, plus appeals, the roles of the journal and, with a written reason, '
            'accepting a paper with fewer reviews.'
        ),
        places=everywhere,
        actions=(OPEN_PAPER, HANDLE_PAPER, RESOLVE_APPEAL, ACCEPT_WITHOUT_REVIEWS, GRANT_ROLES),
        grant_action=GRANT_ROLES,
    )
    register_role(
        PRODUCTION_EDITOR,
        name='Production editor',
        description='Typesets accepted papers, sends proofs and publishes. Cannot change a decision or see fees.',
        places=everywhere,
        actions=(OPEN_PAPER, PRODUCE_PAPER),
        grant_action=GRANT_ROLES,
    )
    register_role(
        REVIEWER,
        name='Journal reviewer',
        description='Belongs to the reviewers of the journal. Each paper opens only through its own invitation.',
        places=everywhere,
        actions=(REVIEW_PAPERS,),
        grant_action=GRANT_ROLES,
    )
    register_role(
        ADMINISTRATOR,
        name='Publishing administrator',
        description='Sees totals, manages invoices and grants roles. Opens no papers.',
        places=everywhere,
        actions=(VIEW_REPORTS, VIEW_FEES, MANAGE_FEES, GRANT_ROLES),
        grant_action=GRANT_ROLES,
    )
    extend_role(DIVISION_MANAGER, (VIEW_REPORTS, GRANT_ROLES))
