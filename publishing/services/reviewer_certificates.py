"""
Certificates that thank a reviewer for the reviews of one year in one journal.

A certificate must never tell which paper somebody reviewed, or that a review is still running. Therefore:

- a review counts only once the paper is decided, and in the year of the last decision that ended its review. A paper
  that was opened again counts nowhere until it is decided again. So a year that is over can lose a paper, but never
  gets one, and a new certificate for that year is no news about a paper that was just decided
- only years that are over have certificates, and the certificate names the year, never a date of a review
- the number is "at least" so many, and never more than half of the papers that this person could have reviewed.
  Somebody who reviewed every paper would otherwise be known as the reviewer of each of them. Papers the person wrote
  or decided on are left out, because everybody can know that this person did not review them
- the person needs ``MIN_PAPERS`` such papers
- in the same way a paper counts only when ``MIN_REVIEWERS`` of the people with a certificate could have reviewed it,
  and at most half of them did. Its author would otherwise know who did
- a certificate that replaces another one has the number of the first one, so two of them compared tell nothing
- without the name of the reviewer the check page looks the same for everybody, see ``public_verify_certificate.html``
- there is no link from a certificate to a review, and no log or message names a paper
- who wrote a paper that the journal decided in that year sees and issues nothing for it, see ``access_rules``
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Exists, F, OuterRef, Subquery
from django.urls import reverse
from django.utils import timezone
from django.utils.html import escape

from accounts.access import allowed, can
from accounts.audit import log_audit_event
from accounts.models import User, UserRoleAssignment
from accounts.role_registry import GROUP
from multition.certificates import batches
from multition.certificates.drawing import Look, Page, Signatory, can_print, draw_certificate
from publishing.access_rules import EDITOR_IN_CHIEF, ISSUE_CERTIFICATES, years_with_own_papers
from publishing.models import (
    EditorialDecisionRecord,
    Journal,
    Manuscript,
    ManuscriptAuthor,
    ManuscriptStateTransition,
    ReviewerCertificate,
    ReviewerCertificateBatch,
    ReviewerCertificateBatchItem,
)
from publishing.services.notifications import notify_user
from publishing.services.review_rules import reviews_that_count
from reminders.engine import absolute_url

MIN_PAPERS = 5
MIN_REVIEWERS = 5
YEARS_BACK = 5
TOO_FEW = (
    f'A journal needs at least {MIN_PAPERS} decided papers and {MIN_REVIEWERS} reviewers in a year. With fewer, a '
    'certificate could show who reviewed which paper.'
)


@dataclass(frozen=True)
class YearOfReviews:
    """The reviews of one journal in one year. ``printed`` maps the id of a reviewer to the number we may print."""

    printed: dict = field(default_factory=dict)
    enough: bool = False


def years() -> range:
    """The years that are over, the last one first."""
    last = timezone.localdate().year - 1
    return range(last, last - YEARS_BACK, -1)


def reviews_of(journal, year: int) -> YearOfReviews:
    if year not in years():
        return YearOfReviews()
    reviewers_by_paper = _reviewers_by_paper(journal, year)
    shut_out = _shut_out(reviewers_by_paper)
    reviewers_by_paper = _without_clues(reviewers_by_paper, shut_out)
    done = Counter(person for reviewers in reviewers_by_paper.values() for person in reviewers)
    return YearOfReviews({
        person: min(number, _could_review(person, reviewers_by_paper, shut_out) // 2) for person, number in done.items()
    }, enough=bool(done))


def _reviewers_by_paper(journal, year: int) -> dict:
    """The papers whose review ended in this year, each with the people whose review counts."""
    decisions = EditorialDecisionRecord.objects.final().filter(manuscript=OuterRef('manuscript'))
    opened_again = ManuscriptStateTransition.objects.filter(
        manuscript=OuterRef('manuscript'), to_status__in=Manuscript.UNDECIDED, created_at__gt=OuterRef('decided_at')
    )
    pairs = (
        reviews_that_count()
        .filter(~Exists(decisions.filter(editor=OuterRef('reviewer'))), manuscript__journal=journal)
        .exclude(manuscript__status__in=Manuscript.UNDECIDED)
        .annotate(decided_at=Subquery(decisions.order_by('-created_at').values('created_at')[:1]))
        .filter(~Exists(opened_again), decided_at__year=year, completed_at__lte=F('decided_at'))
        .order_by()
        .values_list('manuscript', 'reviewer')
        .distinct()
    )
    reviewers = defaultdict(set)
    for paper, person in pairs:
        reviewers[paper].add(person)
    return dict(reviewers)


def _shut_out(reviewers_by_paper: dict) -> dict:
    """For each paper the reviewers of the year who cannot have reviewed it: they wrote it or decided on it."""
    papers, people = list(reviewers_by_paper), set().union(*reviewers_by_paper.values())
    by_address = {email.lower(): pk for pk, email in User.objects.filter(pk__in=people).values_list('pk', 'email')}
    named = ManuscriptAuthor.objects.filter(manuscript__in=papers, denial_accepted_at__isnull=True)
    shut_out = defaultdict(set)
    for paper, person in (
        *Manuscript.objects.filter(pk__in=papers).values_list('pk', 'submitting_author'),
        *EditorialDecisionRecord.objects.final().filter(manuscript__in=papers).values_list('manuscript', 'editor'),
        *((paper, by_address.get(email.lower())) for paper, email in named.values_list('manuscript', 'email')),
    ):
        if person in people:
            shut_out[paper].add(person)
    return shut_out


def _could_review(person, papers, shut_out: dict) -> int:
    return sum(person not in shut_out[paper] for paper in papers)


def _without_clues(reviewers_by_paper: dict, shut_out: dict) -> dict:
    """
    Leave out papers and people until nobody can tell who reviewed one paper. See the rules at the top.

    Whoever is left out makes the circle smaller for the others, so the rules are asked again until nothing changes.
    """
    while True:
        people = set().union(*reviewers_by_paper.values())
        papers = {}
        for paper, reviewers in reviewers_by_paper.items():
            could = len(people - shut_out[paper])
            if could >= MIN_REVIEWERS and len(reviewers) <= could // 2:
                papers[paper] = reviewers
        enough = {person for person in people if _could_review(person, papers, shut_out) >= MIN_PAPERS}
        papers = {paper: reviewers & enough for paper, reviewers in papers.items() if reviewers & enough}
        if papers == reviewers_by_paper:
            return papers
        reviewers_by_paper = papers


def _first_numbers(journal, year: int) -> dict:
    """The number on the first certificate of each person, also when it was revoked. Every later one repeats it."""
    return dict(
        ReviewerCertificate.objects.filter(journal=journal, year=year)
        .order_by('-issued_at').values_list('reviewer', 'review_count')
    )


def journals_of(issuer):
    return allowed(issuer, ISSUE_CERTIFICATES, Journal.objects.all()).order_by('title')


def require_issuer(issuer, journal, year: int) -> None:
    """The same rule as for a saved batch. Before there is one, it is asked with the journal and the year."""
    if not issuer.is_active or not can(issuer, ISSUE_CERTIFICATES, journal):
        raise ValidationError('You may not issue certificates for this journal.')
    if (journal.pk, year) in set(years_with_own_papers(issuer)):
        raise ValidationError(
            'This journal decided on a paper of yours in that year, so somebody else must issue these certificates.'
        )


def certificates_visible_to(issuer):
    return allowed(issuer, ISSUE_CERTIFICATES, ReviewerCertificate.objects.all())


def _reason_left_out(person, *, issuer, has_certificate: bool) -> str:
    if person.pk == issuer.pk:
        return 'This is you. Somebody else must issue your certificate.'
    if not person.is_active:
        return 'The account is closed.'
    if not person.full_name.strip():
        return 'There is no name in the account.'
    if not can_print(person.full_name):
        return 'The name has letters that we cannot print.'
    if has_certificate:
        return 'Has a certificate for this year already.'
    return ''


def reviewers_of(issuer, journal, year: int) -> list[dict]:
    """
    Everybody with a review that counts, with the printed number and the reason when there is no certificate.

    Who had a certificate for this year stays on the list, whatever happened to the papers since.
    """
    require_issuer(issuer, journal, year)
    numbers = {**reviews_of(journal, year).printed, **_first_numbers(journal, year)}
    if not numbers:
        raise ValidationError(TOO_FEW)
    have = set(ReviewerCertificate.objects.filter(
        journal=journal, year=year, status=ReviewerCertificate.Status.VALID
    ).values_list('reviewer', flat=True))
    return [
        {
            'person': person,
            'count': numbers[person.pk],
            'reason': _reason_left_out(person, issuer=issuer, has_certificate=person.pk in have),
        }
        for person in User.objects.filter(pk__in=numbers).order_by('full_name', 'email')
    ]


def chosen_reviewers(issuer, journal, year: int, ids) -> list[dict]:
    wanted = set(ids)
    batches.check_size(len(wanted))
    found = [row for row in reviewers_of(issuer, journal, year) if str(row['person'].pk) in wanted]
    if len(found) != len(wanted):
        raise ValidationError('Some of these people have no reviews that count. Choose again.')
    return found


@transaction.atomic
def start_batch(batch_id, ids, *, journal, year: int, by, request=None) -> ReviewerCertificateBatch:
    """
    Save the list and start the work. ``batch_id`` was made for the preview, so confirming twice starts one batch.
    """
    from publishing.tasks import issue_reviewer_certificate

    require_issuer(by, journal, year)
    batch, is_new = ReviewerCertificateBatch.objects.get_or_create(
        pk=batch_id, defaults={'journal': journal, 'year': year, 'created_by': by}
    )
    if not is_new:
        if batch.created_by_id != by.pk:
            raise ValidationError('This list was started already.')
        return batch
    rows = chosen_reviewers(by, journal, year, ids)
    if all(row['reason'] for row in rows):
        raise ValidationError('Nobody on this list can get a certificate.')
    Line = ReviewerCertificateBatchItem
    Line.objects.bulk_create([
        Line(
            batch=batch, reviewer=row['person'], message=row['reason'],
            status=Line.Status.LEFT_OUT if row['reason'] else Line.Status.WAITING,
            finished_at=batch.created_at if row['reason'] else None,
        )
        for row in rows
    ])
    log_audit_event(
        action='publishing.reviewer_certificate_batch.started',
        resource_type='reviewer_certificate_batch',
        resource_id=str(batch.pk),
        actor=by,
        request=request,
        # Without the number of people. It is lower when the one who issues is a reviewer too.
        metadata={'journal': journal.code, 'year': year},
    )
    batches.send(batch.items.all(), issue_reviewer_certificate)
    return batch


def try_again(batch: ReviewerCertificateBatch, *, by) -> None:
    """
    Only for the one who started the list, because the certificates are issued in that name. Somebody else on the list
    would otherwise issue their own.
    """
    from publishing.tasks import issue_reviewer_certificate

    if batch.created_by_id != by.pk:
        raise ValidationError('Only the person who started this list can try it again. You can start a new list.')
    batches.try_again(batch, issue_reviewer_certificate)


def issue_line(item: ReviewerCertificateBatchItem) -> ReviewerCertificate:
    return issue(item.reviewer_id, journal=item.batch.journal, year=item.batch.year, by=item.batch.created_by)


@transaction.atomic
def issue(reviewer_id, *, journal, year: int, by) -> ReviewerCertificate:
    """One certificate. Everything is checked again, because time has passed since the preview."""
    require_issuer(by, journal, year)
    # Two people who issue at the same moment take turns, so nobody ends up with two certificates.
    person = User.objects.select_for_update().get(pk=reviewer_id)
    count = _first_numbers(journal, year).get(person.pk) or reviews_of(journal, year).printed.get(person.pk)
    if not count:
        raise ValidationError('There are no reviews that count for this year.')
    has_certificate = ReviewerCertificate.objects.filter(
        journal=journal, year=year, reviewer=person, status=ReviewerCertificate.Status.VALID
    ).exists()
    if reason := _reason_left_out(person, issuer=by, has_certificate=has_certificate):
        raise ValidationError(reason)
    brand = journal.active_brand_template
    certificate = ReviewerCertificate.objects.create(
        journal=journal,
        reviewer=person,
        year=year,
        review_count=count,
        reviewer_name=person.full_name.strip(),
        journal_title=journal.title,
        publisher_name=brand.publisher_name if brand else 'Multition Academic Press',
        chief_name=_chief_of(journal, issuer=by, reviewer=person),
        issued_by=by,
    )
    _record('issued', certificate, actor=by)
    address = absolute_url(reverse('publishing:my_certificates'))
    _tell(
        certificate,
        subject=f'Your certificate as a reviewer of {journal.title}',
        body=(
            f'Dear {person.full_name},\n\nThank you for your peer reviews for {journal.title} in {year}. '
            'We made a certificate for you.\n\n'
            f'Read and download it here:\n{address}\n\n'
            'On the same page you choose whether the public check page shows your name.'
        ),
    )
    return certificate


@transaction.atomic
def revoke(certificate: ReviewerCertificate, *, reason: str, by, request=None) -> ReviewerCertificate:
    """The number stays known, and the check page says that the certificate was revoked."""
    if not can(by, ISSUE_CERTIFICATES, certificate):
        raise ValidationError('You may not revoke this certificate.')
    reason = (reason or '').strip()
    if len(reason) < 10:
        raise ValidationError('Say in at least 10 characters why the certificate is revoked.')
    certificate = ReviewerCertificate.objects.select_for_update().get(pk=certificate.pk)
    if certificate.status == ReviewerCertificate.Status.REVOKED:
        raise ValidationError('This certificate is revoked already.')
    certificate.status = ReviewerCertificate.Status.REVOKED
    certificate.revocation_reason, certificate.revoked_by, certificate.revoked_at = reason, by, timezone.now()
    certificate.save(update_fields=['status', 'revocation_reason', 'revoked_by', 'revoked_at'])
    _record('revoked', certificate, actor=by, request=request)
    _tell(
        certificate,
        subject=f'Your reviewer certificate of {certificate.journal_title} was revoked',
        body=(
            f'Your certificate for {certificate.year} is no longer valid.\n\nReason: {reason}\n\n'
            f'See your certificates here:\n{absolute_url(reverse("publishing:my_certificates"))}'
        ),
    )
    return certificate


def _record(what: str, certificate, *, actor, request=None) -> None:
    """Without the reviewer, the number or the reason, because more people read the log than may know the reviewers."""
    log_audit_event(
        action=f'publishing.reviewer_certificate.{what}',
        resource_type='reviewer_certificate',
        resource_id=str(certificate.pk),
        actor=actor,
        request=request,
        metadata={'journal': certificate.journal.code, 'year': certificate.year},
    )


def _tell(certificate, *, subject: str, body: str) -> None:
    transaction.on_commit(
        lambda: notify_user(certificate.reviewer, subject=subject, body=body, event_type='reviewer_certificate'),
        robust=True,
    )


def _chief_of(journal, *, issuer, reviewer) -> str:
    """The editor-in-chief nearest to the journal, or the one who issues. Nobody stands on their own certificate."""
    places = {('journal', str(journal.pk)): 0, ('division', str(journal.division_id)): 1}
    grants = [
        grant for grant in UserRoleAssignment.objects.live()
        .filter(role__slug=EDITOR_IN_CHIEF, user__is_active=True).exclude(user=reviewer).exclude(user__full_name='')
        .select_related('user')
        if grant.scope_type == GROUP or (grant.scope_type, str(grant.scope_id)) in places
    ]

    def distance(grant):
        return places.get((grant.scope_type, str(grant.scope_id)), 2), grant.user_id != issuer.pk, str(grant.user_id)

    return min(grants, key=distance).user.full_name if grants else ''


def pdf_of(certificate: ReviewerCertificate, *, brand=None) -> bytes:
    """Drawn when somebody asks, from what was saved on the day of issue. So a revoked one is gone at once."""
    if not certificate.can_be_printed:
        raise ValidationError('This certificate cannot be downloaded any more.')
    brand = brand or certificate.journal.active_brand_template
    colours = {
        'primary': brand.primary_color_hex, 'accent': brand.accent_color_hex, 'logo': brand.logo_file,
    } if brand else {}
    signatories = [Signatory(certificate.publisher_name, 'Publisher', in_ink=False)]
    if certificate.chief_name:
        signatories.insert(0, Signatory(certificate.chief_name, 'Editor-in-Chief', in_ink=False))
    return draw_certificate(Page(
        look=Look(
            organization_name=certificate.journal_title, organization_subtitle=certificate.publisher_name, **colours
        ),
        number=certificate.certificate_number,
        header=f'CERTIFICATE ID: {certificate.certificate_number}',
        heading='Certificate of Recognition',
        recipient=certificate.reviewer_name,
        body=(
            f'in recognition of <b>at least {number_of_reviews(certificate.review_count)}</b> completed for '
            f'<b>{escape(certificate.journal_title)}</b> in {certificate.year}. '
            'Careful and independent review keeps research honest. We thank you for your time and your judgement.'
        ),
        strip=(
            f'JOURNAL: {certificate.journal_title}   |   YEAR: {certificate.year}',
            f'Issued: {timezone.localtime(certificate.issued_at):%d %B %Y}',
        ),
        signatories=tuple(signatories),
        verify_url=absolute_url(certificate.get_check_url()),
    ))


def number_of_reviews(count: int) -> str:
    return f'{count} peer review{"" if count == 1 else "s"}'
