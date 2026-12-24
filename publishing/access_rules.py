"""
Who may do what with papers: the publishing app's actions, roles and limits.

Questions are asked with ``can`` and ``allowed`` from ``accounts.access``. These rules beat every role:

- nobody handles, produces or bills a paper they wrote, not even a superuser
- nobody handles a paper they review, and their other roles do not count on it before the decision
- someone who handles a paper as an editor does not see its fees until the decision is made

A paper that waits for its submission fee is still a draft, so editors do not see it either.
"""

from __future__ import annotations

from django.db.models import Q

from accounts.access import NOTHING, can_anywhere, granted
from accounts.audit import hide_events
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
GRANT_EDITORS = 'publishing.grant_editors'
GRANT_ROLES = 'publishing.grant_roles'
ISSUE_CERTIFICATES = 'publishing.issue_certificates'

EDITOR = 'publishing-editor'
EDITOR_IN_CHIEF = 'publishing-editor-in-chief'
PRODUCTION_EDITOR = 'publishing-production-editor'
REVIEWER = 'publishing-reviewer'
ADMINISTRATOR = 'publishing-administrator'


def _names(person, **still) -> Q:
    """Papers that name the person's address as an author."""
    from publishing.models import ManuscriptAuthor

    return Q(pk__in=ManuscriptAuthor.objects.filter(email__iexact=person.email, **still).values('manuscript'))


def written_by(person) -> Q:
    """
    Papers the person submitted, or is named on as an author. For conflicts of interest: being named is
    enough, until an editor-in-chief agrees that it was a mistake. What an author may open is ``open_to_author``.
    """
    papers = Q(submitting_author=person)
    return papers | _names(person, denial_accepted_at__isnull=True) if person.email else papers


def open_to_author(person) -> Q:
    """
    Papers the person may open as an author. A name on a paper counts once the address is confirmed, and no
    longer when they say it is not them.
    """
    papers = Q(submitting_author=person)
    return papers | _names(person, denied_at__isnull=True) if person.email and person.is_email_verified else papers


def on_review_by(person) -> Q:
    """Papers the person agreed to review or has reviewed. An invitation alone shuts nobody out."""
    from publishing.models import PeerReview

    return Q(pk__in=PeerReview.objects.filter(
        reviewer=person, status__in=(PeerReview.Status.ACCEPTED, PeerReview.Status.COMPLETED)
    ).values('manuscript'))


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
    if action in (HANDLE_PAPER, RESOLVE_APPEAL, ACCEPT_WITHOUT_REVIEWS):
        limits |= on_review_by(person)
    elif not person.is_superuser:
        limits |= Q(status__in=Manuscript.UNDECIDED) & on_review_by(person)
    if action == PRODUCE_PAPER:
        limits |= ~Q(status__in=Manuscript.PRODUCTION_STATUSES)
    elif action in (VIEW_FEES, MANAGE_FEES):
        limits |= fees_hidden_from(person)
    elif not person.is_superuser:
        # The author has not sent it yet, or withdrew it before it reached the journal.
        limits |= Q(status=Manuscript.Status.DRAFT) | Q(submission_held=True)
    return limits


def fees_hidden_from(person) -> Q:
    """
    Papers whose invoices the finance pages leave out: those the person still handles or reviews. A paper that
    waits for its submission fee, or was withdrawn while it waited, is one of them.
    """
    from publishing.models import Manuscript

    if person.is_superuser:
        return NOTHING
    secret = Q(status__in=Manuscript.UNDECIDED) | Q(submission_held=True)
    return secret & (granted(person, HANDLE_PAPER, Manuscript) | on_review_by(person) | reviewed_by(person))


def invoices_hidden_from(person):
    """The same as invoices, for lists that leave them out, such as the payments that need a look."""
    from publishing.models import Manuscript, PublishingFeeInvoice

    return PublishingFeeInvoice.objects.filter(
        manuscript__in=Manuscript.objects.filter(fees_hidden_from(person)).order_by().values('pk')
    )


def _events_about(papers, keys=()) -> Q:
    """Events that name one of the papers, or one of ``keys``, also in the address of a request that was stopped."""
    numbers = list(papers.values_list('manuscript_number', flat=True))
    names = [*numbers, *map(str, keys)]
    about = Q(resource_id__in=names) | Q(metadata__manuscript__in=numbers)
    for name in names:
        about |= Q(resource_type='http_request', resource_id__contains=f'/{name}/')
    return about


def _papers_with_secret_authors(person):
    """Papers this person reviews without knowing who wrote them."""
    from publishing.models import Manuscript, PeerReview
    from publishing.permissions import author_names_visible

    return Manuscript.objects.filter(
        pk__in=PeerReview.objects.filter(reviewer=person).values('manuscript')
    ).exclude(pk__in=Manuscript.objects.filter(author_names_visible(person)).values('pk'))


def hidden_incidents(person) -> Q:
    """A refused request on a journal page shows who was there: the reviewer of a paper, or its author."""
    from accounts.models import User
    from publishing.models import Manuscript, PeerReview

    reviews = PeerReview.objects.filter(manuscript__in=Manuscript.objects.filter(written_by(person)))
    people = User.objects.filter(
        Q(pk__in=reviews.values('reviewer')) | Q(pk__in=_papers_with_secret_authors(person).values('submitting_author'))
    ).exclude(pk=person.pk)
    return Q(request_path__startswith='/publishing/', actor_email__in=people.order_by().values('email'))


def hidden_audit_events(person) -> Q:
    """Events that would tell an author who reviews their paper, a reviewer who wrote it, or an editor who paid."""
    from publishing.models import (
        Manuscript,
        PeerReview,
        PublishingFeeInvoice,
        ReviewerCertificate,
        ReviewerCertificateBatch,
    )

    papers = Manuscript.objects.filter(written_by(person))
    reviews = PeerReview.objects.filter(manuscript__in=papers)
    # Whatever a reviewer did with the paper gives them away, also a page that refused them.
    hidden = _events_about(papers, reviews.values_list('pk', flat=True)) & (
        Q(action__startswith='publishing.review') | Q(actor__in=reviews.values('reviewer'))
    )
    # So does a certificate for the year in which the paper was decided: who issued it, who got none, who was refused.
    closed = _years_closed_for(person, ISSUE_CERTIFICATES)
    hidden |= Q(resource_type__startswith='reviewer_certificate', resource_id__in=[
        str(pk) for model in (ReviewerCertificate, ReviewerCertificateBatch)
        for pk in model.objects.filter(closed).order_by().values_list('pk', flat=True)
    ])
    # And whatever happened to a paper may name its author, also what the author did with a file or an invoice.
    masked = _papers_with_secret_authors(person)
    invoices = list(
        PublishingFeeInvoice.objects.filter(manuscript__in=masked).values_list('invoice_number', flat=True)
    )
    hidden |= ~Q(actor=person) & (
        _events_about(masked, invoices)
        | Q(metadata__record__in=invoices)
        | Q(metadata__target__in=[f'publishing_invoice:{number}' for number in invoices])
        | Q(action__startswith='publishing.', actor__in=masked.values('submitting_author'))
    )
    if not person.is_superuser:
        # Editors and authors never learn whether the reading help was used, or whether the author agreed to it.
        hidden |= ~Q(actor=person) & (
            Q(action='publishing.review.reading_help')
            | Q(action__startswith='publishing.reading_help.')
            | Q(resource_type='http_request', resource_id__contains='/reading-help/')
        )
    if never_learns_who_paid(person):
        hidden |= Q(action__startswith='publishing.fee') | Q(action__startswith='payments.issue')
        hidden |= Q(action__startswith='payments.refund')
        hidden |= Q(action__startswith='payments.discount_code.', metadata__target__startswith='publishing_invoice:')
        # A paper that never reached the journal, because its submission fee is or was open.
        hidden |= Q(resource_type='manuscript', resource_id__in=Manuscript.objects.filter(
            submission_held=True
        ).order_by().values('manuscript_number'))
    return hidden


def never_learns_who_paid(person) -> bool:
    """Editors decide without knowing who paid or got a waiver."""
    return can_anywhere(person, HANDLE_PAPER) and not person.is_superuser


def _own_papers(person, action: str) -> Q | None:
    return open_to_author(person) | reviewed_by(person) if action == OPEN_PAPER else None


def years_with_own_papers(person):
    """
    The journals and years in which a paper of this person was decided, as rows of journal and year.

    In those years nobody shows them who reviewed for the journal, because one of these people reviewed their paper.
    """
    from publishing.models import EditorialDecisionRecord, Manuscript

    return EditorialDecisionRecord.objects.final().filter(
        manuscript__in=Manuscript.objects.filter(written_by(person)).order_by().values('pk')
    ).order_by().values_list('manuscript__journal', 'created_at__year').distinct()


def _years_closed_for(person, action: str) -> Q:
    rule = NOTHING
    for journal, year in years_with_own_papers(person):
        rule |= Q(journal=journal, year=year)
    return rule


def _certificates_closed_for(person, action: str) -> Q:
    """Nobody issues or revokes their own certificate."""
    return Q(reviewer=person) | _years_closed_for(person, action)


def register() -> None:
    from publishing import models

    hide_events(hidden_audit_events)
    from security_ops.visibility import hide_incidents

    hide_incidents(hidden_incidents)
    register_place('journal', label='Journal', model=models.Journal, parent='division', parent_path='division')
    register_subject(models.Manuscript, place='journal', path='journal', limits=_paper_limits, own=_own_papers)
    for model in (
        models.EditorialDecisionRecord,
        models.IntegrityAllegationCase,
        models.ManuscriptAppeal,
        models.ManuscriptAuthor,
        models.ManuscriptStateTransition,
        models.ManuscriptVersion,
        models.MovedSubmission,
        models.PeerReview,
        models.PublicationRecord,
        models.PublishingFeeInvoice,
        models.ReadingHelpConsent,
        models.ResearchIntegrityCheck,
        models.SupplementaryFile,
    ):
        register_subject(model, path='manuscript', same_as=models.Manuscript)
    for model in (models.VerificationReport, models.AIDetectionReport, models.SimilarityReport):
        register_subject(model, path='manuscript_version', same_as=models.ManuscriptVersion)
    register_subject(models.ReadingHelp, path='manuscript_version', same_as=models.ManuscriptVersion)
    register_subject(models.ReadingHelpRequest, path='review', same_as=models.PeerReview)
    register_subject(models.ReadingHelpUse, place='journal', path='journal')
    register_subject(models.PublicationPicture, path='publication', same_as=models.PublicationRecord)
    register_subject(models.PublicationVersionHistory, path='publication', same_as=models.PublicationRecord)
    register_subject(models.ReviewerCertificate, place='journal', path='journal', limits=_certificates_closed_for)
    register_subject(models.ReviewerCertificateBatch, place='journal', path='journal', limits=_years_closed_for)
    register_subject(models.ReviewerCertificateCheck, path='certificate', same_as=models.ReviewerCertificate)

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
        GRANT_EDITORS: 'Appoint handling editors and reviewers of a journal, and change its settings.',
        GRANT_ROLES: 'Appoint editors-in-chief, production editors and administrators of a journal.',
        ISSUE_CERTIFICATES: 'Thank the reviewers of a journal with a certificate, and revoke one.',
    })
    everywhere = ('journal', 'division', GROUP)
    register_role(
        EDITOR,
        name='Handling editor',
        description='Assesses papers, invites reviewers and records decisions. Never sees fees or their own paper.',
        places=everywhere,
        actions=(OPEN_PAPER, HANDLE_PAPER),
        grant_action=GRANT_EDITORS,
    )
    register_role(
        EDITOR_IN_CHIEF,
        name='Editor-in-chief',
        description=(
            'Everything a handling editor does, plus appeals and, with a written reason, accepting a paper with fewer '
            'reviews. Appoints the editors and reviewers of the journal, and issues certificates to reviewers.'
        ),
        places=everywhere,
        actions=(OPEN_PAPER, HANDLE_PAPER, RESOLVE_APPEAL, ACCEPT_WITHOUT_REVIEWS, GRANT_EDITORS, ISSUE_CERTIFICATES),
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
        grant_action=GRANT_EDITORS,
    )
    register_role(
        ADMINISTRATOR,
        name='Publishing administrator',
        description='Sees totals, manages invoices, grants roles and issues certificates to reviewers. Opens no papers.',
        places=everywhere,
        actions=(VIEW_REPORTS, VIEW_FEES, MANAGE_FEES, GRANT_EDITORS, GRANT_ROLES, ISSUE_CERTIFICATES),
        grant_action=GRANT_ROLES,
    )
    extend_role(DIVISION_MANAGER, (VIEW_REPORTS, GRANT_EDITORS, GRANT_ROLES))
