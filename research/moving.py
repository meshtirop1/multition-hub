"""
Move published papers of the research desk into a journal, and back. See docs/MOVING_RESEARCH_PAPERS.md.

Only the two commands ``move_research_papers`` and ``undo_research_move`` use this. Nothing is made up: a paper
that lacks something the journal shows to its readers stays where it is, and the reason is given. The old record
is never changed. No mail is sent and no fee is started.
"""

from __future__ import annotations

import csv
import hashlib
import json
import re
from collections import defaultdict
from dataclasses import dataclass

from django.core.exceptions import ValidationError
from django.core.validators import URLValidator, validate_email
from django.db import transaction
from django.utils import timezone

from accounts.audit import log_audit_event
from publishing.models import (
    EditorialDecisionRecord,
    Journal,
    Manuscript,
    ManuscriptAuthor,
    MovedSubmission,
    PeerReview,
    PublicationRecord,
)
from publishing.seo import license_url
from research.desk_rules import EMAIL, ORCID, _orcids, _words, completed_reviews, current_acceptance, own_hands
from research.models import EditorialDecision, ManuscriptSubmission, PeerReviewAssignment

Status = ManuscriptSubmission.Status
Notice = ManuscriptSubmission.NoticeType

COLUMNS = ('paper', 'name', 'department', 'affiliation', 'city', 'country', 'email', 'orcid')
FIELDS = {'name': 'full_name', **{column: column for column in COLUMNS[2:]}}
NEEDED = ('name', 'affiliation', 'city', 'country', 'email')
WAITING = 'it is not finished on the research desk'
ORCID_FORM = re.compile(r'\d{4}-\d{4}-\d{4}-\d{3}[\dX]')
VERSION = re.compile(r'v?([1-9]\d?)(?:\.0)?', re.IGNORECASE)
DOI = re.compile(r'10\.\d{4,9}/\S+')


@dataclass(frozen=True)
class Target:
    """Where the papers go, and what a person has confirmed about them."""

    journal: Journal
    volume: str
    issue: str
    authors: dict
    excluded: frozenset = frozenset()
    registered_dois: frozenset = frozenset()


# ---------------------------------------------------------------------------
# The authors, read by a person
# ---------------------------------------------------------------------------


def read_authors(lines) -> dict[str, list[dict]]:
    """The authors file: a CSV with one line for each author, in the order of the paper."""
    reader = csv.DictReader(lines)
    missing = set(COLUMNS) - set(reader.fieldnames or ())
    if missing:
        raise ValidationError(f'The authors file has no column {", ".join(sorted(missing))}.')
    papers = defaultdict(list)
    for row in reader:
        author = {column: (row[column] or '').strip() for column in COLUMNS}
        if any(author.values()):
            papers[author.pop('paper')].append(author)
    return dict(papers)


def _has(text: str, value: str) -> bool:
    return set(_words(value)) <= set(_words(text))


def author_problems(paper: ManuscriptSubmission, authors: list[dict]) -> list[str]:
    """Compare what a person read with the old author text. Everybody in the text has to be there, and nobody else."""
    if not authors:
        return ['a person has to put its authors in the authors file']
    text, problems = paper.authors_text, []
    model = ManuscriptAuthor._meta
    for number, author in enumerate(authors, start=1):
        empty = [column for column in NEEDED if not author[column]]
        if empty:
            problems.append(f'author {number} has no {", ".join(empty)}')
        if any(len(author[column]) > model.get_field(field).max_length for column, field in FIELDS.items()):
            problems.append(f'something about author {number} is too long')
        if author['name'] and (not _words(author['name']) or not _has(text, author['name'])):
            problems.append(f'the name of author {number} is not in the old author text')
        if author['email']:
            try:
                validate_email(author['email'])
            except ValidationError:
                problems.append(f'the address of author {number} is not valid')
        if author['orcid'] and not ORCID_FORM.fullmatch(author['orcid']):
            problems.append(f'the ORCID iD of author {number} is not valid')
    given = [author['email'].casefold() for author in authors if author['email']]
    if len(set(given)) < len(given):
        problems.append('two authors have the same address')
    if not _addresses(text) <= set(given):
        problems.append('an address in the old author text is missing in the authors file')
    if not _orcids(text) <= _orcids(' '.join(author['orcid'] for author in authors)):
        problems.append('an ORCID iD in the old author text is missing in the authors file')
    if paper.corresponding_email.casefold() not in given:
        problems.append('the corresponding address belongs to none of the authors')
    return problems


def _addresses(text: str) -> set[str]:
    return {found.casefold().strip('.') for found in EMAIL.findall(text or '')}


def added_by_hand(paper: ManuscriptSubmission, authors: list[dict]) -> list[str]:
    """What a person added that the old record does not say, so that somebody can check it."""
    known = f'{paper.authors_text} {paper.corresponding_email}'
    return [
        f'author {number} {column}'
        for number, author in enumerate(authors, start=1)
        for column in COLUMNS[2:]
        if author[column] and not (
            author[column].casefold() in known.casefold() if column in ('email', 'orcid') else _has(known, author[column])
        )
    ]


def draft_lines(paper: ManuscriptSubmission) -> list[list[str]]:
    """Lines to start the authors file with. Only the name, the address and the ORCID iD are filled in."""
    rows = []
    for part in paper.author_list():
        address, orcid = EMAIL.search(part), ORCID.search(part)
        name = re.split(r'[,(<|]', part)[0].strip()
        rows.append([
            paper.submission_code, '' if '@' in name else name, '', '', '', '', address[0].strip('.') if address else '', orcid[0] if orcid else '',
        ])
    return rows


# ---------------------------------------------------------------------------
# What cannot move
# ---------------------------------------------------------------------------


def _licence(name: str) -> str:
    """CC-BY-4.0 and CC BY 4.0 International are the same licence."""
    return license_url(re.sub(r'-(?=\d)', ' ', re.sub(r'^cc-', 'cc ', (name or '').strip().lower())))


def _is_web_address(address: str) -> bool:
    try:
        URLValidator(schemes=['http', 'https'])(address)
    except ValidationError:
        return False
    return True


def _notice_fits(paper: ManuscriptSubmission) -> bool:
    if paper.notice_type == Notice.NONE:
        return paper.status == Status.PUBLISHED and not paper.notice_text.strip()
    wanted = {Notice.CORRECTION: Status.PUBLISHED, Notice.RETRACTION: Status.RETRACTED}
    return bool(paper.notice_text.strip()) and wanted.get(paper.notice_type) == paper.status


def why_not(paper: ManuscriptSubmission, target: Target) -> list[str]:
    """Every reason why this paper stays on the research desk. An empty list means that it can move."""
    if paper.submission_code in target.excluded:
        return ['you excluded it']
    if paper.status == Status.REJECTED:
        return ['it was rejected, so there is nothing to publish']
    if paper.status not in (Status.PUBLISHED, Status.RETRACTED):
        return [f'{WAITING} ({paper.get_status_display()})']
    journal, reasons = target.journal, []
    acceptance = current_acceptance(paper)
    if paper.published_at is None:
        reasons.append('it has no date of publication')
    if acceptance is None:
        reasons.append('its last decision is not an acceptance by an editor who is certainly not an author')
    else:
        done = completed_reviews(paper, deciding_editor=acceptance.editor)
        if done < journal.required_reviewers_count:
            reasons.append(f'it has {done} completed reviews and the journal asks for {journal.required_reviewers_count}')
        if paper.published_at and not paper.created_at <= acceptance.created_at <= paper.published_at:
            reasons.append('its dates of receipt, acceptance and publication contradict each other')
    if own_hands(paper):
        reasons.append('somebody who may be an author reviewed it or decided about it')
    if paper.review_mode != journal.review_model:
        reasons.append('it was reviewed in another way than the journal tells its readers')
    if not _licence(paper.license_spdx) or _licence(paper.license_spdx) != _licence(journal.license_name):
        reasons.append('its licence is not the one of the journal')
    if not _is_web_address(paper.pdf_url):
        reasons.append('it has no link to a PDF')
    if not _notice_fits(paper):
        reasons.append('its notice does not fit its status, or the journal has no such notice')
    if not VERSION.fullmatch(paper.version_label.strip()):
        reasons.append(f'the journal counts versions in whole numbers, and this one is called {paper.version_label!r}')
    if paper.public_doi:
        if paper.submission_code not in target.registered_dois:
            reasons.append('nobody has confirmed that its DOI is registered')
        elif not DOI.fullmatch(paper.public_doi):
            reasons.append('its DOI is not valid')
        elif PublicationRecord.objects.filter(doi__iexact=paper.public_doi).exists():
            reasons.append('another article has its DOI')
    if PublicationRecord.objects.filter(article_number=paper.submission_code).exists():
        reasons.append('another article has its code as a number')
    return reasons + author_problems(paper, target.authors.get(paper.submission_code, []))


# ---------------------------------------------------------------------------
# The move
# ---------------------------------------------------------------------------


class CannotMove(Exception):
    def __init__(self, reasons: list[str]):
        super().__init__('; '.join(reasons))
        self.reasons = reasons


def move(paper: ManuscriptSubmission, target: Target, *, person) -> MovedSubmission:
    """Copy one paper into the journal. All of it or nothing."""
    with transaction.atomic():
        paper = ManuscriptSubmission.objects.select_for_update().get(pk=paper.pk)
        if MovedSubmission.objects.filter(submission=paper).exists():
            raise CannotMove(['it has already moved'])
        reasons = why_not(paper, target)
        if reasons:
            raise CannotMove(reasons)
        manuscript = _copy_manuscript(paper, target)
        _copy_authors(paper, manuscript, target.authors[paper.submission_code])
        _copy_reviews(paper, manuscript)
        _copy_decisions(paper, manuscript)
        publication = _copy_publication(paper, manuscript, target)
        moved = MovedSubmission.objects.create(manuscript=manuscript, submission=paper, moved_by=person)
        moved.fingerprint = fingerprint(manuscript)
        moved.save(update_fields=['fingerprint'])
        log_audit_event(
            action='research.manuscript.moved_to_journal',
            resource_type='manuscript_submission',
            resource_id=str(paper.pk),
            actor=person,
            metadata={
                'code': paper.submission_code,
                'manuscript': manuscript.manuscript_number,
                'journal': target.journal.code,
                'article': publication.article_number,
                'added_by_hand': added_by_hand(paper, target.authors[paper.submission_code]),
            },
        )
    return moved


def _copy_manuscript(paper, target) -> Manuscript:
    data = paper.data_availability_statement
    if paper.code_availability_statement:
        data = f'{data}\n\nCode availability: {paper.code_availability_statement}'.strip()
    return Manuscript.objects.create(
        journal=target.journal,
        moved_from_research=True,
        submitting_author=paper.corresponding_author,
        # The same last part of the address if it is free. Otherwise the model finds another one.
        slug='' if Manuscript.objects.filter(slug=paper.slug).exists() else paper.slug,
        article_type='Research Paper',
        title=paper.title,
        abstract=paper.abstract,
        keywords=paper.keywords,
        coi_declaration=paper.coi_declaration,
        ethical_approval_info=paper.ethics_statement,
        data_availability_statement=data,
        # The research desk never asked about these, so the defaults of the journal would be false statements.
        funding_declaration='',
        ai_use_disclosure_type='',
        originality_confirmed=False,
        no_parallel_submission_confirmed=False,
        license_policy_confirmed=False,
        policy_version_accepted='',
        set_fees_apply=False,
        status=Manuscript.Status.RETRACTED if paper.status == Status.RETRACTED else Manuscript.Status.PUBLISHED,
        current_version_number=int(VERSION.fullmatch(paper.version_label.strip())[1]),
        submitted_at=paper.created_at,
        accepted_at=current_acceptance(paper).created_at,
        published_at=paper.published_at,
    )


def _copy_authors(paper, manuscript, authors) -> None:
    public = _addresses(paper.authors_text)
    for order, author in enumerate(authors, start=1):
        ManuscriptAuthor.objects.create(
            manuscript=manuscript,
            order=order,
            full_name=author['name'],
            department=author['department'],
            affiliation=author['affiliation'],
            city=author['city'],
            country=author['country'],
            email=author['email'],
            orcid=author['orcid'],
            is_corresponding=author['email'].casefold() == paper.corresponding_email.casefold(),
            # The old page showed the author text to everybody. No other address becomes public.
            publish_email=author['email'].casefold() in public,
        )


def _copy_reviews(paper, manuscript) -> None:
    finished = paper.peer_reviews.filter(completed_at__isnull=False).exclude(
        recommendation=PeerReviewAssignment.Recommendation.PENDING
    )
    for review in finished:
        copy = PeerReview.objects.create(
            manuscript=manuscript,
            reviewer_id=review.reviewer_id,
            round_number=review.round_number,
            status=PeerReview.Status.COMPLETED,
            recommendation=review.recommendation,
            score_originality=review.score_originality,
            score_methodology=review.score_methodology,
            score_clarity=review.score_clarity,
            comments_to_author=review.comments_to_author,
            confidential_comments_to_editor=review.confidential_to_editor,
            coi_confirmed_none=review.coi_declared_none,
            completed_at=review.completed_at,
        )
        PeerReview.objects.filter(pk=copy.pk).update(assigned_at=review.assigned_at)


def _copy_decisions(paper, manuscript) -> None:
    """A request for a revision stays in the old record only: it does not say whether the revision was minor or major."""
    same = {
        EditorialDecision.Decision.ACCEPT: EditorialDecisionRecord.Decision.ACCEPT,
        EditorialDecision.Decision.REJECT: EditorialDecisionRecord.Decision.REJECT,
    }
    for decision in paper.editorial_decisions.filter(decision__in=same):
        copy = EditorialDecisionRecord.objects.create(
            manuscript=manuscript,
            editor_id=decision.editor_id,
            round_number=decision.round_number,
            decision=same[decision.decision],
            decision_letter='',  # The author never got one.
            internal_notes=decision.rationale,
        )
        EditorialDecisionRecord.objects.filter(pk=copy.pk).update(created_at=decision.created_at)


def _copy_publication(paper, manuscript, target) -> PublicationRecord:
    DOIStatus = PublicationRecord.DOIStatus
    return PublicationRecord.objects.create(
        manuscript=manuscript,
        journal=target.journal,
        article_number=paper.submission_code,
        volume=target.volume,
        issue=target.issue,
        page_range='',
        publication_date=timezone.localdate(paper.published_at),
        published_at=paper.published_at,
        is_published=True,
        version_number=manuscript.current_version_number,
        doi=paper.public_doi,
        doi_status=DOIStatus.REGISTERED if paper.public_doi else DOIStatus.NOT_ASSIGNED,
        notice_type=paper.notice_type,
        notice_text=paper.notice_text,
    )


# ---------------------------------------------------------------------------
# The way back
# ---------------------------------------------------------------------------

# These change when somebody only reads the article.
UNIMPORTANT = {'updated_at', 'download_count'}
COPIED = (PublicationRecord, EditorialDecisionRecord, PeerReview, ManuscriptAuthor, Manuscript)


def _rows_about(manuscript: Manuscript) -> dict:
    """Every row that belongs to the paper or to one of its copies, by model."""
    rows, waiting = {}, [manuscript]
    while waiting:
        row = waiting.pop()
        if (type(row), row.pk) in rows:
            continue
        rows[type(row), row.pk] = row
        for relation in row._meta.get_fields(include_hidden=True):
            if relation.auto_created and not relation.concrete and relation.related_model is not MovedSubmission:
                waiting += relation.related_model._base_manager.filter(**{relation.field.name: row.pk})
    return rows


def fingerprint(manuscript: Manuscript) -> dict[str, str]:
    """A checksum for each model, over all rows about the paper as the database has them now."""
    texts = defaultdict(list)
    for (model, _), row in _rows_about(Manuscript.objects.get(pk=manuscript.pk)).items():
        values = {
            field.attname: field.value_from_object(row) for field in row._meta.concrete_fields if field.name not in UNIMPORTANT
        }
        texts[model._meta.label].append(json.dumps(values, sort_keys=True, default=str))
    return {label: hashlib.sha256('\n'.join(sorted(rows)).encode()).hexdigest() for label, rows in texts.items()}


def changed_since(moved: MovedSubmission) -> list[str]:
    """The kinds of records that are not as the move left them."""
    now, then = fingerprint(moved.manuscript), moved.fingerprint
    return sorted(label for label in now.keys() | then.keys() if now.get(label) != then.get(label))


def undo(moved: MovedSubmission, *, person) -> None:
    """Take the copies away. The old record was never changed, so its addresses work as before."""
    with transaction.atomic():
        manuscript = Manuscript.objects.select_for_update().get(pk=moved.manuscript_id)
        moved = MovedSubmission.objects.select_for_update().select_related('submission').get(pk=moved.pk)
        changed = changed_since(moved)
        if changed:
            raise CannotMove([f'it was changed in the journal since the move ({", ".join(changed)})'])
        paper, number = moved.submission, manuscript.manuscript_number
        moved.delete()
        for model in COPIED:
            # Row by row deletion is refused for decisions, because they are a record. These are only copies of it.
            name = 'pk' if model is Manuscript else 'manuscript'
            model.objects.filter(**{name: manuscript.pk}).delete()
        log_audit_event(
            action='research.manuscript.move_undone',
            resource_type='manuscript_submission',
            resource_id=str(paper.pk),
            actor=person,
            metadata={'code': paper.submission_code, 'manuscript': number},
        )
