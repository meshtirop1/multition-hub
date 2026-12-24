"""
Reading help for peer reviewers: when a paper may go to Gemini, and who sees the answer. See docs/READING_HELP.md.

Gemini never judges a paper, and a person writes every word of a review. The rules here:

- everything must be switched on: the setting, the provider row with a paid project, the journal, and the author of
  this paper. All of it is asked again right before the text is sent, and again before the answer is kept
- one answer for each version of a paper. A reviewer sees only what they asked for themselves, with a wait that is the
  same for an answer that was already there, so they do not learn that another reviewer asked
- the answer goes when the author takes the agreement back, when the paper is decided, and after some days
- records say who, which review, which model, how long and how it ended. Never the text or the answer
"""

from __future__ import annotations

import logging
import secrets
from dataclasses import dataclass, field
from datetime import timedelta

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import F, Q
from django.utils import timezone

from accounts.access import can
from accounts.audit import log_audit_event
from accounts.models import User
from publishing.access_rules import OPEN_PAPER
from publishing.models import (
    ExternalProviderConfig,
    Journal,
    Manuscript,
    PeerReview,
    ReadingHelp,
    ReadingHelpConsent,
    ReadingHelpRequest,
    ReadingHelpUse,
)
from publishing.permissions import is_manuscript_author
from publishing.services import gemini, reading_answer, reading_text

logger = logging.getLogger(__name__)

State = ReadingHelp.State
# A run without an end after this time has lost its worker.
LOST_AFTER = timedelta(minutes=15)
# From the press until an answer shows, also when the answer was already there: a random time between these seconds.
WAIT_SECONDS = (20, 40)


# ---- What is switched on ---------------------------------------------------------------------------------------------


def is_offered(journal: Journal) -> bool:
    return settings.PUBLISHING_READING_HELP_ENABLED and journal.reading_help_enabled


def journals_that_offer_it(journals=None):
    journals = Journal.objects.all() if journals is None else journals
    return journals.filter(reading_help_enabled=True) if settings.PUBLISHING_READING_HELP_ENABLED else journals.none()


def _key() -> str:
    """The key of a provider that is ready, or nothing."""
    provider = ExternalProviderConfig.objects.filter(
        service_type=ExternalProviderConfig.ServiceType.READING_HELP
    ).first()
    if provider is None or not provider.is_connected or not gemini.is_usable_model(settings.PUBLISHING_READING_HELP_MODEL):
        return ''
    key = provider.get_api_key()
    return key if gemini.is_usable_key(key) else ''


def _paper_allows_it(paper: Manuscript) -> bool:
    return (
        is_offered(paper.journal)
        and paper.status in Manuscript.UNDECIDED
        and ReadingHelpConsent.objects.filter(manuscript=paper).exists()
    )


def _reviewer_may(review: PeerReview) -> bool:
    """The assigned reviewer, whose review is accepted and open. ``open`` also asks that the paper is undecided."""
    person = review.reviewer
    return (
        review.status == PeerReview.Status.ACCEPTED
        and review.is_open
        and can(person, OPEN_PAPER, review.manuscript)
        and not is_manuscript_author(person, review.manuscript)
    )


def _is_available(review: PeerReview) -> bool:
    version = review.manuscript_version
    return bool(
        version is not None
        and version.manuscript_id == review.manuscript_id
        and version.anonymized_review_file
        and _reviewer_may(review)
        and _paper_allows_it(review.manuscript)
        and _key()
    )


# ---- The agreement of the author -------------------------------------------------------------------------------------


def save_consent(paper: Manuscript, *, agreed: bool, person, request=None) -> None:
    """From the submission form, in the transaction that saves the paper."""
    if not (agreed and is_offered(paper.journal)):
        take_back_consent(paper, person=person, request=request)
        return
    _, is_new = ReadingHelpConsent.objects.get_or_create(manuscript=paper, defaults={'given_by': person})
    if is_new:
        _record_consent('agreed', paper, person, request)


def take_back_consent(paper: Manuscript, *, person, request=None) -> bool:
    with transaction.atomic():
        _lock(paper)
        gone, _ = ReadingHelpConsent.objects.filter(manuscript=paper).delete()
        delete_answers(paper)
        if gone:
            _record_consent('taken_back', paper, person, request)
    return bool(gone)


def _record_consent(what: str, paper: Manuscript, person, request) -> None:
    log_audit_event(
        action=f'publishing.reading_help.{what}', resource_type='manuscript', resource_id=paper.manuscript_number,
        actor=person, request=request,
    )


def delete_answers(paper: Manuscript) -> None:
    ReadingHelp.objects.filter(manuscript_version__manuscript=paper).delete()


def delete_answers_of_journal(journal: Journal) -> None:
    ReadingHelp.objects.filter(manuscript_version__manuscript__journal=journal).delete()


# ---- What the reviewer sees ------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Box:
    """The box on the page of a review. ``state`` is empty when there is no box at all."""

    state: str = ''
    answer: dict = field(default_factory=dict)

    @property
    def lists(self):
        """For the page: each heading with its points."""
        return [
            ('What the paper says it did', self.answer.get('summary', [])),
            ('Things you may want to look at', self.answer.get('checks', [])),
            ('Asked for by reporting checklists, and not found in the text', self.answer.get('missing', [])),
            ('Terms', self.answer.get('terms', [])),
        ]


def box_for(review: PeerReview) -> Box:
    if review.status != PeerReview.Status.ACCEPTED or not is_offered(review.manuscript.journal):
        return Box()
    if not _is_available(review):
        return Box('unavailable')
    asked = review.reading_help_requests.filter(help__isnull=False).select_related('help').first()
    if asked is not None and asked.help.manuscript_version_id == review.manuscript_version_id and not _is_too_old(asked.help):
        run = asked.help
        is_lost = run.state in (State.WAITING, State.SENDING) and run.created_at < timezone.now() - LOST_AFTER
        if timezone.now() < asked.show_from or (run.state in (State.WAITING, State.SENDING) and not is_lost):
            return Box('reading')
        if run.state == State.READY:
            return Box('ready', run.answer)
        if run.state == State.REFUSED:
            return Box('unavailable')
        did_not_work = True
    else:
        did_not_work = False
    if _reached_the_limit_of_the_day(review.reviewer):
        return Box('limit')
    return Box('failed' if did_not_work else 'ask')


def asks_in_the_review(review: PeerReview) -> bool:
    """Whether the review form has the line "I used the reading help"."""
    return is_offered(review.manuscript.journal) or review.reading_help_requests.exists()


def _oldest_kept():
    return timezone.now() - timedelta(days=settings.PUBLISHING_READING_HELP_DAYS_KEPT)


def _is_too_old(run: ReadingHelp) -> bool:
    return run.created_at < _oldest_kept()


def _reached_the_limit_of_the_day(person) -> bool:
    return ReadingHelpRequest.objects.filter(
        review__reviewer=person, asked_at__gt=timezone.now() - timedelta(days=1)
    ).count() >= settings.PUBLISHING_READING_HELP_PER_DAY


# ---- Asking ----------------------------------------------------------------------------------------------------------


def _lock(paper: Manuscript) -> Manuscript | None:
    """Everything that decides about answers of one paper holds this lock: asking, keeping, agreeing and deciding."""
    return Manuscript.objects.select_for_update(of=('self',)).select_related('journal').filter(pk=paper.pk).first()


def ask(review: PeerReview) -> None:
    """The reviewer pressed the button. What happened is in ``box_for`` afterwards."""
    from publishing.tasks import make_reading_help

    with transaction.atomic():
        # Two reviews of one person at the same moment must not pass the limit of the day together.
        User.objects.select_for_update().filter(pk=review.reviewer_id).first()
        if _lock(review.manuscript) is None:
            return
        review = _fresh(review.pk)
        if review is None or box_for(review).state not in ('ask', 'failed'):
            return
        runs = ReadingHelp.objects.filter(manuscript_version=review.manuscript_version)
        runs.filter(created_at__lt=_oldest_kept()).delete()
        runs.filter(
            state__in=(State.WAITING, State.SENDING), created_at__lt=timezone.now() - LOST_AFTER
        ).update(state=State.FAILED)
        run = runs.exclude(state=State.FAILED).first()
        if run is None:
            try:
                with transaction.atomic():
                    run = ReadingHelp.objects.create(manuscript_version=review.manuscript_version)
            except IntegrityError:
                run = runs.exclude(state=State.FAILED).first()
                if run is None:
                    return
            else:
                run_id = str(run.pk)
                transaction.on_commit(lambda: make_reading_help.delay(run_id), robust=True)
        first, last = WAIT_SECONDS
        ReadingHelpRequest.objects.create(
            review=review, help=run,
            show_from=timezone.now() + timedelta(seconds=first + secrets.randbelow(last - first + 1)),
        )


def _fresh(review_id) -> PeerReview | None:
    return PeerReview.objects.select_related(
        'reviewer', 'manuscript__journal', 'manuscript__submitting_author', 'manuscript_version'
    ).filter(pk=review_id).first()


# ---- The call, in a worker -------------------------------------------------------------------------------------------


def make(run_id) -> str:
    """Send the paper once and keep the answer. Safe to run twice: only the first gets past the claim."""
    if not ReadingHelp.objects.filter(pk=run_id, state=State.WAITING).update(state=State.SENDING):
        return ''
    try:
        return _make(run_id)
    except Exception as error:  # noqa: BLE001 - its words could repeat a part of the paper, so only the kind is logged
        logger.error('Reading help failed: %s', type(error).__name__)
        _end(run_id, State.FAILED)
        return State.FAILED


def _end(run_id, state: str, answer: dict | None = None) -> None:
    ReadingHelp.objects.filter(pk=run_id, state=State.SENDING).update(state=state, answer=answer or {})


def _allowed_review(run_id) -> PeerReview | None:
    """A review from which somebody asked for this answer, and for which everything is still allowed."""
    waiting = ReadingHelpRequest.objects.filter(help=run_id, help__state=State.SENDING).order_by('asked_at')
    for review_id in waiting.values_list('review', flat=True):
        review = _fresh(review_id)
        if review is not None and _is_available(review):
            return review
    return None


def _make(run_id) -> str:
    review = _allowed_review(run_id)
    if review is None:
        _end(run_id, State.FAILED)
        return State.FAILED
    version = review.manuscript_version
    try:
        text = reading_text.text_to_send(version, longest=settings.PUBLISHING_READING_HELP_MAX_CHARACTERS)
    except reading_text.CopyRefused as refused:
        logger.info('A review copy was not sent for reading help: %s', refused.reason)
        _record(review, length=0, result='not sent')
        _end(run_id, State.REFUSED)
        return State.REFUSED

    # Reading the file took time, so everything is asked once more, and then the text goes out.
    with transaction.atomic():
        paper = _lock(review.manuscript)
        review = _allowed_review(run_id) if paper else None
        key = _key()
        may_send = bool(review and key and review.manuscript_version_id == version.pk)
        use = _count_call(paper.journal) if may_send else None
    if not may_send:
        _end(run_id, State.FAILED)
        return State.FAILED
    if use is None:
        _record(review, length=0, result='limit of the month')
        _end(run_id, State.FAILED)
        return State.FAILED

    result, answer = 'failed', None
    try:
        reply = gemini.ask(text, key=key)
        ReadingHelpUse.objects.filter(pk=use).update(
            tokens_sent=F('tokens_sent') + reply.tokens_sent, tokens_received=F('tokens_received') + reply.tokens_received
        )
        answer = reading_answer.shown(reply.text)
    except gemini.GeminiError as error:
        result = error.reason
    except reading_answer.AnswerRefused:
        result = 'answer refused'

    with transaction.atomic():
        paper = _lock(review.manuscript)
        if answer is not None:
            still_allowed = paper is not None and _allowed_review(run_id) is not None
            result, answer = ('kept', answer) if still_allowed else ('thrown away', None)
        _end(run_id, State.READY if answer else State.FAILED, answer)
        _record(review, length=len(text), result=result)
    return State.READY if answer else State.FAILED


def _count_call(journal: Journal):
    """Take one call of this month. ``None`` when the journal has none left."""
    use, _ = ReadingHelpUse.objects.get_or_create(journal=journal, month=timezone.localdate().replace(day=1))
    taken = ReadingHelpUse.objects.filter(
        pk=use.pk, calls__lt=settings.PUBLISHING_READING_HELP_PER_MONTH
    ).update(calls=F('calls') + 1)
    return use.pk if taken else None


def _record(review: PeerReview, *, length: int, result: str) -> None:
    log_audit_event(
        action='publishing.review.reading_help',
        resource_type='peer_review',
        resource_id=str(review.pk),
        actor=review.reviewer,
        metadata={'model': settings.PUBLISHING_READING_HELP_MODEL, 'characters': length, 'result': result},
    )


# ---- Cleaning up -----------------------------------------------------------------------------------------------------


def clean_up(*, dry_run: bool = False) -> int:
    """Every night: answers that are too old, or that nobody may read any more. Returns how many answers went."""
    runs = ReadingHelp.objects.filter(
        Q(created_at__lt=_oldest_kept())
        | ~Q(manuscript_version__manuscript__status__in=Manuscript.UNDECIDED)
        | Q(manuscript_version__manuscript__reading_help_consent__isnull=True)
        | Q(manuscript_version__manuscript__journal__reading_help_enabled=False)
    )
    if not settings.PUBLISHING_READING_HELP_ENABLED:
        runs = ReadingHelp.objects.all()
    if dry_run:
        return runs.count()
    ids = list(runs.values_list('pk', flat=True))
    _, by_model = ReadingHelp.objects.filter(pk__in=ids).delete()
    # A request counts for one day. Later nobody needs to know who asked, except the reviewer who writes the review.
    ReadingHelpRequest.objects.filter(help__isnull=True, asked_at__lt=timezone.now() - timedelta(days=1)).exclude(
        review__in=PeerReview.objects.open()
    ).delete()
    return by_model.get(ReadingHelp._meta.label, 0)
