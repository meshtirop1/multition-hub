"""
The work of an annotator: take the next item, label it, or ask a checker.

The server chooses the item. An annotator gets a ``Task`` and the content, and nothing else from this module may
reach a page: not the item, not whether its answer is known, not whether somebody else labels it too. Every step
answers in the same words for ordinary items and for hidden checks.

Locks are always taken in this order: the annotator, the item, the batch.
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from datetime import timedelta

from django.db import IntegrityError, transaction
from django.db.models import Count, Exists, F, OuterRef, Q, Subquery
from django.db.models.functions import Coalesce
from django.utils import timezone

from annotation import answers, comparison
from annotation.access_rules import CHECK, LABEL, intern_state, need, step
from annotation.batches import MIN_TEST_ITEMS, close_if_done
from annotation.content import content_of
from annotation.guides import current_guide
from annotation.models import PLACES, AnnotationProject, Annotator, Batch, Item, Label, LabelGuide
from annotation.notifications import record, tell
from annotation.projects import is_stopped
from annotation.states import StepRefused

CLAIM_FOR = timedelta(minutes=60)
LONGEST_CLAIM = timedelta(hours=4)  # However often the page asks for more time.
TEST_ITEMS = 20
WINDOW = 40  # How many free items the next one is drawn from.
LEAST_HIDDEN, MOST_HIDDEN = 0.05, 0.20
MOST_QUESTIONS = 10
QUESTION_WAITS = timedelta(days=3)  # At most. After that a question no longer counts towards the limit.

STOPPED = 'This work is stopped for the moment.'
NOT_READY = 'There is no work yet. We will tell you when it starts.'
FAILED = 'You did not pass the test. A checker can give you another try.'
PAUSED = 'Your work in this project is paused. A checker will look at it and write to you.'
TIME_OVER = 'The time for this one ran out, so it went back. Please take the next one.'
ALREADY_SENT = 'You already sent an answer for this one. Please take the next one.'
TOO_MANY_QUESTIONS = (
    f'{MOST_QUESTIONS} of your questions still wait for a checker. Choose the answer that fits best, or wait until '
    'a checker has decided some of them.'
)

_random = random.SystemRandom()


@dataclass(frozen=True)
class Task:
    """All an annotator may know about what is on the screen. ``id`` belongs to the label, never to the item."""

    id: str
    kind: str
    is_test: bool
    width: int
    height: int
    guide_version: int
    labels: tuple[dict, ...]
    expires_at: object


def _task(label: Label) -> Task:
    item, guide = label.item, label.guide
    return Task(
        id=str(label.pk), kind=item.project.kind, is_test=label.attempt is not None, width=item.width,
        height=item.height, guide_version=guide.version, expires_at=label.expires_at,
        labels=tuple(
            {'code': row.code, 'name': row.name, 'colour': row.colour, 'key': row.key} for row in guide.classes.all()
        ),
    )


# ------------------------------------------------------------------------------ the next item


def _active(now) -> Q:
    """Labels that hold their place: everything but a released one and a claim whose time is over."""
    return ~Q(status=Label.Status.RELEASED) & ~Q(status=Label.Status.CLAIMED, expires_at__lte=now)


def _unseen(project, annotator, **which):
    mine = Label.objects.filter(item=OuterRef('pk'), annotator=annotator).exclude(status=Label.Status.RELEASED)
    return Item.objects.filter(
        ~Exists(mine), project=project, source__removed_at__isnull=True, **which
    )


def unseen_tests(project, annotator):
    # Test items stay in use after their batch is done, for people who join later.
    return _unseen(project, annotator, use=Item.Use.TEST, status=Item.Status.DONE).exclude(
        batch__status=Batch.Status.PREPARING
    )


def _free_work(project, annotator, now):
    """Real items with a free place that the person has not had."""
    held = Label.objects.filter(_active(now), item=OuterRef('pk')).order_by().values('item').annotate(
        held=Count('pk')
    ).values('held')
    return _unseen(
        project, annotator, use=Item.Use.WORK, status=Item.Status.OPEN, batch__status=Batch.Status.OPEN
    ).annotate(held=Coalesce(Subquery(held), 0)).filter(held__lt=F('labels_wanted')).order_by('random_order', 'pk')


def _hidden_rate(project) -> float:
    """How often the next item is a hidden check: about their share of the open batches, within limits."""
    counts = dict(
        project.items.filter(batch__status=Batch.Status.OPEN, use__in=(Item.Use.WORK, Item.Use.HIDDEN))
        .order_by().values_list('use').annotate(Count('pk'))
    )
    hidden = counts.get(Item.Use.HIDDEN, 0)
    share = hidden / max(1, hidden + counts.get(Item.Use.WORK, 0))
    return min(MOST_HIDDEN, max(LEAST_HIDDEN, share))


def _lock_annotator(project, person) -> Annotator:
    """One row for a person in a project. Whatever they click twice waits here for the first click."""
    Annotator.objects.get_or_create(project=project, person=person)
    return Annotator.objects.select_for_update(no_key=True).get(project=project, person=person)


def _claim(item_id, annotator, guide, now, *, wait: bool) -> Label | None:
    """
    Take a place on this item, or ``None`` when somebody else was faster.

    The row of the item is locked, so two people never count the free places at the same time. A second guard is in
    the database: an item has two places, and each can be taken once. Without success the lock is let go at once,
    so nobody ever holds one item while waiting for another.
    """
    with transaction.atomic():
        label = _take_place(item_id, annotator, guide, now, wait=wait)
        if label is None:
            transaction.set_rollback(True)
    return label


def _take_place(item_id, annotator, guide, now, *, wait: bool) -> Label | None:
    item = Item.objects.select_for_update(skip_locked=not wait, no_key=True).filter(pk=item_id).first()
    if item is None:
        return None
    known = item.use != Item.Use.WORK
    if item.status != (Item.Status.DONE if known else Item.Status.OPEN):
        return None
    place = None
    if not known:
        rows = Label.objects.filter(item=item, place__isnull=False)
        rows.filter(status=Label.Status.CLAIMED, expires_at__lte=now).update(
            status=Label.Status.RELEASED, place=None
        )
        held = set(rows.values_list('place', flat=True))
        free = [number for number in PLACES[: item.labels_wanted] if number not in held]
        if len(held) >= item.labels_wanted or not free:
            return None
        place = free[0]
    values = {
        'guide': guide, 'known': known, 'place': place, 'status': Label.Status.CLAIMED, 'claimed_at': now,
        'expires_at': now + CLAIM_FOR, 'attempt': annotator.attempt if item.use == Item.Use.TEST else None,
    }
    try:
        with transaction.atomic():
            label, is_new = Label.objects.get_or_create(item=item, annotator=annotator, defaults=values)
            if not is_new:
                if label.status != Label.Status.RELEASED:
                    return None
                for field, value in values.items():
                    setattr(label, field, value)
                label.save()
    except IntegrityError:
        return None
    return label


def _next_test(project, annotator, guide, now) -> Label | None:
    unseen = list(unseen_tests(project, annotator).values_list('pk', flat=True))
    if not annotator.test_size:
        if len(unseen) < MIN_TEST_ITEMS:
            raise StepRefused(NOT_READY)
        annotator.test_size = min(len(unseen), TEST_ITEMS)
        annotator.save(update_fields=['test_size'])
    _random.shuffle(unseen)
    for wait in (False, True):
        for item_id in unseen:
            if label := _claim(item_id, annotator, guide, now, wait=wait):
                return label
    return None


def _next_work(project, annotator, guide, now) -> Label | None:
    # Both questions are always asked, so the time of the answer does not depend on what comes next.
    rate = _hidden_rate(project)
    hidden = list(
        _unseen(project, annotator, use=Item.Use.HIDDEN, status=Item.Status.DONE, batch__status=Batch.Status.OPEN)
        .values_list('pk', flat=True)
    )
    # Items that somebody else is taking right now are passed over. Only the last round waits for them, so that
    # nobody hears "nothing left" because of a busy moment.
    for wait in (False, False, True):
        free = list(_free_work(project, annotator, now).values_list('pk', flat=True)[:WINDOW])
        if not free:
            return None  # Without real work there are no checks either.
        _random.shuffle(free)
        if hidden and _random.random() < rate:
            free.insert(0, _random.choice(hidden))
        for item_id in free:
            if label := _claim(item_id, annotator, guide, now, wait=wait):
                return label
    return None


@step
def next_task(project: AnnotationProject, *, by, request=None) -> Task | None:
    """
    What this person labels now: the item they already hold, or a new one. ``None`` when there is nothing left.
    """
    need(by, LABEL, project, request=request)
    project = AnnotationProject.objects.select_related('engagement').get(pk=project.pk)
    if is_stopped(project):
        raise StepRefused(STOPPED)
    guide = current_guide(project)
    if guide is None:
        raise StepRefused(NOT_READY)
    annotator = _lock_annotator(project, by)
    now = timezone.now()
    held = _held(annotator)
    if held is not None:
        if held.expires_at > now and held.item.stored:
            return _task(held)
        # Always given back, also when nobody else wants it. Otherwise a hidden check would behave differently.
        Label.objects.filter(pk=held.pk).update(status=Label.Status.RELEASED, place=None)
    if annotator.status == Annotator.Status.FAILED:
        raise StepRefused(FAILED)
    if annotator.status == Annotator.Status.PAUSED:
        raise StepRefused(PAUSED)
    label = None
    if annotator.status == Annotator.Status.TESTING:
        label = _next_test(project, annotator, guide, now)
        if label is None:
            # Items of the test were taken out in the meantime. What was answered counts.
            _finish_test(project, annotator)
            if annotator.status == Annotator.Status.FAILED:
                return None
    if label is None:
        label = _next_work(project, annotator, guide, now)
    return _task(_held(annotator)) if label is not None else None


def _held(annotator) -> Label | None:
    return Label.objects.select_related('item__project', 'guide').filter(
        annotator=annotator, status=Label.Status.CLAIMED
    ).first()


# ------------------------------------------------------------------------------ while it is on the screen


def _own_claim(label: Label, by, request) -> tuple[Annotator, Label]:
    """The claim as it is now, with the annotator and the item locked. ``StepRefused`` when it is over."""
    need(by, LABEL, label, request=request)
    annotator = Annotator.objects.select_for_update(no_key=True).get(pk=label.annotator_id)
    item = Item.objects.select_for_update(no_key=True).get(pk=label.item_id)
    label = Label.objects.select_related('guide', 'annotator').get(pk=label.pk)
    item.project = AnnotationProject.objects.select_related('engagement').get(pk=item.project_id)
    label.item = item
    if is_stopped(item.project):
        raise StepRefused(STOPPED)
    return annotator, label


def _require_live(label: Label) -> None:
    if label.status in (Label.Status.SAVED, Label.Status.ASKED):
        raise StepRefused(ALREADY_SENT)
    if label.status != Label.Status.CLAIMED or label.expires_at <= timezone.now():
        raise StepRefused(TIME_OVER)


@step
def keep(label: Label, *, by, request=None):
    """The page is still open and asks for more time. Returns the new end of the claim."""
    _annotator, label = _own_claim(label, by, request)
    _require_live(label)
    label.expires_at = max(
        label.expires_at, min(timezone.now() + CLAIM_FOR, label.claimed_at + LONGEST_CLAIM)
    )
    label.save(update_fields=['expires_at'])
    return label.expires_at


def read_content(label: Label, *, by, request=None) -> tuple[bytes, str]:
    """The image or text of a claim, while the person holds it."""
    need(by, LABEL, label, request=request)
    label = Label.objects.select_related('item__project__engagement', 'item__source').get(pk=label.pk)
    if is_stopped(label.item.project):
        raise StepRefused(STOPPED)
    _require_live(label)
    if not label.item.stored or label.item.source.removed_at:
        raise StepRefused(TIME_OVER)
    return content_of(label.item), label.item.content_type


# ------------------------------------------------------------------------------ the answer


@step
def save_label(label: Label, answer, *, by, request=None) -> None:
    """
    Store the answer. Sending the same answer twice is fine, because a page repeats it after a lost connection.
    """
    annotator, label = _own_claim(label, by, request)
    item = label.item
    if label.status == Label.Status.SAVED and label.answer == answers.clean(answer, item=item, guide=label.guide):
        return
    _require_live(label)
    label.answer = answers.clean(answer, item=item, guide=label.guide)
    label.status, label.saved_at = Label.Status.SAVED, timezone.now()
    label.by_intern = bool(intern_state(by))
    if label.attempt is not None:
        label.score = comparison.score(label.answer, item.final_answer)
    elif not label.known and item.status == Item.Status.DONE:
        # A checker was faster, because the other person had asked. The answer still says something about quality.
        label.score = comparison.score(label.answer, item.final_answer)
    label.save()
    if label.attempt is not None:
        _count_test(item.project, annotator)
    elif not label.known and item.status == Item.Status.OPEN:
        _settle_if_complete(item)
    # An answer to a hidden check is compared later, by ``quality.check_annotators``. Nothing happens here that the
    # annotator could notice.


def waiting_questions(annotator):
    """
    Questions of this person that no checker has decided yet.

    Nobody sees a question about a hidden check, because its answer is known. It still has to count, and to stop
    counting some time later: it is over as soon as a checker has decided a question that came after it. A checker
    works through questions in about the order they came, so it ends when an ordinary one would.
    """
    later_one_decided = Label.objects.filter(
        item__project=OuterRef('item__project'), known=False, status=Label.Status.ASKED,
        saved_at__gt=OuterRef('saved_at'), item__settled=Item.Settled.CHECKER,
    )
    return Label.objects.filter(
        Q(known=False, item__status=Item.Status.REVIEW)
        | Q(~Exists(later_one_decided), known=True, item__status=Item.Status.DONE),
        annotator=annotator, status=Label.Status.ASKED, saved_at__gt=timezone.now() - QUESTION_WAITS,
    )


@step
def ask_checker(label: Label, *, note: str = '', by, request=None) -> None:
    """Not sure: a checker decides, and it does not count against the annotator."""
    annotator, label = _own_claim(label, by, request)
    if label.status == Label.Status.ASKED:
        return
    _require_live(label)
    if label.attempt is not None:
        raise StepRefused('This is the test, so choose the answer that fits best.')
    if waiting_questions(annotator).count() >= MOST_QUESTIONS:
        raise StepRefused(TOO_MANY_QUESTIONS)
    label.status, label.saved_at = Label.Status.ASKED, timezone.now()
    label.note = ' '.join(note.replace('\x00', '').split())[:500]  # PostgreSQL stores no zero characters.
    label.by_intern = bool(intern_state(by))
    label.save()
    if not label.known and label.item.status == Item.Status.OPEN:
        send_to_checker(label.item, Item.Review.ASKED)


def send_to_checker(item: Item, reason: str) -> None:
    item.status, item.review_reason = Item.Status.REVIEW, reason
    item.save(update_fields=['status', 'review_reason'])


def _settle_if_complete(item: Item) -> None:
    """The item is locked. When all wanted answers are there, they agree or a checker decides."""
    saved = list(Label.objects.filter(item=item, status=Label.Status.SAVED).order_by('place'))
    if len(saved) < item.labels_wanted:
        return
    final, settled = saved[0].answer, Item.Settled.SINGLE
    if len(saved) == 2:
        final, settled = comparison.agreed(saved[0].answer, saved[1].answer), Item.Settled.AGREED
    if final is None:
        return send_to_checker(item, Item.Review.DISAGREE)
    if any(label.by_intern for label in saved):
        return send_to_checker(item, Item.Review.INTERN)
    if len(saved) == 2:
        Label.objects.filter(pk__in=[label.pk for label in saved]).update(score=1.0)
    finish(item, final, guide=max((label.guide for label in saved), key=lambda guide: guide.version), settled=settled)


def finish(item: Item, answer: dict, *, guide: LabelGuide, settled: str, by=None) -> None:
    """Give a locked item its final answer, and close the batch when it was the last one."""
    item.status, item.settled, item.final_answer, item.final_guide = Item.Status.DONE, settled, answer, guide
    item.settled_by, item.settled_at = by, timezone.now()
    item.save(update_fields=['status', 'settled', 'final_answer', 'final_guide', 'settled_by', 'settled_at'])
    close_if_done(item.batch_id)


# ------------------------------------------------------------------------------ the test


def _test_labels(annotator):
    return Label.objects.filter(annotator=annotator, attempt=annotator.attempt, status=Label.Status.SAVED)


def _count_test(project, annotator) -> None:
    answered = _test_labels(annotator).count()
    # When items were taken out, the test can end early, but never with too few answers to judge by.
    nothing_left = answered >= MIN_TEST_ITEMS and not unseen_tests(project, annotator).exists()
    if answered >= annotator.test_size or nothing_left:
        _finish_test(project, annotator)


def _finish_test(project, annotator) -> None:
    scores = list(_test_labels(annotator).values_list('score', flat=True))
    if len(scores) < MIN_TEST_ITEMS:
        # Too little to judge by. New test items are needed first.
        raise StepRefused(NOT_READY)
    # Rounded down, so nobody passes with less than the pass mark.
    annotator.test_score = int(100 * sum(scores) / len(scores) + 1e-9)
    passed = annotator.test_score >= project.pass_mark
    annotator.status = Annotator.Status.WORKING if passed else Annotator.Status.FAILED
    annotator.counts_from = timezone.now() if passed else None
    annotator.save(update_fields=['test_score', 'status', 'counts_from'])
    record('test_passed' if passed else 'test_failed', project, by=annotator.person, attempt=annotator.attempt)
    if not passed:
        tell(project, CHECK, 'Test not passed', 'Somebody did not pass the test. You can give them another try.')
