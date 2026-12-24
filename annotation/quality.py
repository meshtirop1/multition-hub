"""
How good the labels are: for each annotator, for a batch and for a project. docs/ANNOTATION.md explains the numbers.

Answers to hidden checks are compared here, by the clock, and never while they are saved. A pause or a score that
came right after one item would show the annotator which item was a check.
"""

from __future__ import annotations

from itertools import groupby

from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Avg, Count, F, Q
from django.utils import timezone

from annotation import comparison
from annotation.access_rules import CHECK
from annotation.models import Agreement, AnnotationProject, Annotator, Batch, Item, Label
from annotation.notifications import record, tell

LAST_CHECKS = 10  # A pause looks at the last ten known answers,
ENOUGH_CHECKS = 5  # and at five at least.
# Annotators see numbers after this many finished ordinary items. Before, the numbers would be about the checks alone.
ENOUGH_TO_SHOW = 10


def check_annotators() -> int:
    """Every ten minutes: compare new answers to hidden checks, and pause whoever fell below the pass mark."""
    waiting = Label.objects.filter(
        known=True, attempt__isnull=True, score__isnull=True, status=Label.Status.SAVED,
        item__status=Item.Status.DONE,
    )
    paused = 0
    for annotator_id in waiting.order_by().values_list('annotator', flat=True).distinct():
        paused += _check_annotator(annotator_id, waiting)
    return paused


@transaction.atomic
def _check_annotator(annotator_id, waiting) -> bool:
    annotator = Annotator.objects.select_for_update(of=('self',), no_key=True).select_related('project').get(
        pk=annotator_id
    )
    for label in waiting.filter(annotator=annotator).select_related('item'):
        Label.objects.filter(pk=label.pk).update(score=comparison.score(label.answer, label.item.final_answer))
    if annotator.status != Annotator.Status.WORKING:
        return False
    checks = Label.objects.filter(annotator=annotator, known=True, attempt__isnull=True, score__isnull=False)
    if annotator.counts_from:
        checks = checks.filter(saved_at__gt=annotator.counts_from)
    scores = list(checks.order_by('-saved_at').values_list('score', flat=True)[:LAST_CHECKS])
    if len(scores) < ENOUGH_CHECKS or 100 * sum(scores) / len(scores) >= annotator.project.pass_mark:
        return False
    annotator.status, annotator.paused_at = Annotator.Status.PAUSED, timezone.now()
    annotator.pause_note = f'{round(100 * sum(scores) / len(scores))} percent in the last {len(scores)} known answers.'
    annotator.save(update_fields=['status', 'paused_at', 'pause_note'])
    record('annotator_paused', annotator.project, annotator=str(annotator.pk), checks=len(scores))
    tell(
        annotator.project, CHECK, 'An annotator was paused',
        'The known answers of an annotator fell below the pass mark. Please look at their work.',
    )
    return True


def percent(value: float | None) -> int | None:
    return None if value is None else round(100 * value)


def for_staff(project: AnnotationProject):
    """
    The annotators of a project with their numbers, for checkers and managers. One query for all of them.

    ``known`` is about hidden checks, ``decided`` about items a checker decided.
    """
    work = Q(labels__attempt__isnull=True, labels__status=Label.Status.SAVED)
    known = work & Q(labels__known=True, labels__score__isnull=False)
    decided = work & Q(labels__item__settled=Item.Settled.CHECKER, labels__score__isnull=False)
    return project.annotators.select_related('person').annotate(
        saved=Count('labels', filter=work),
        asked=Count('labels', filter=Q(labels__status=Label.Status.ASKED)),
        known_count=Count('labels', filter=known), known_score=Avg('labels__score', filter=known),
        decided_count=Count('labels', filter=decided), decided_score=Avg('labels__score', filter=decided),
    ).order_by('person__full_name', 'pk')  # A query with counts ignores the order of the model.


def page_for_staff(project: AnnotationProject, number, size: int):
    """One page of ``for_staff``, with the scores in percent."""
    page = Paginator(for_staff(project), size).get_page(number)
    for row in page:
        row.known_percent, row.decided_percent = percent(row.known_score), percent(row.decided_score)
    return page


def refresh_shown_numbers() -> int:
    """
    Every night: what annotators read about themselves.

    The score is the average of all their finished answers with a true answer to compare with. Accepted are the
    finished answers at or above the pass mark. Hidden checks count in both exactly like other items, and nobody
    can tell them apart from the numbers. The test does not count.
    """
    done = Q(labels__attempt__isnull=True, labels__status=Label.Status.SAVED, labels__item__status=Item.Status.DONE)
    unchecked = Q(labels__known=True, labels__score__isnull=True)
    good = Q(labels__score__isnull=True) | Q(labels__score__gte=F('project__pass_mark') / 100.0)
    rows = list(Annotator.objects.exclude(status=Annotator.Status.TESTING).annotate(
        average=Avg('labels__score', filter=done), accepted=Count('labels', filter=done & good & ~unchecked),
        ordinary=Count('labels', filter=done & Q(labels__known=False)),
    ).filter(ordinary__gte=ENOUGH_TO_SHOW))
    now = timezone.now()
    for annotator in rows:
        annotator.shown_score, annotator.shown_accepted = percent(annotator.average), annotator.accepted
        annotator.shown_at = now
    Annotator.objects.bulk_update(rows, ['shown_score', 'shown_accepted', 'shown_at'], batch_size=500)
    return len(rows)


# ------------------------------------------------------------------------------ agreement


def _pairs(**which):
    """Both answers of every item that two people labelled before any checker saw it."""
    rows = Label.objects.filter(known=False, status=Label.Status.SAVED, **which).exclude(
        item__status=Item.Status.WITHDRAWN
    ).order_by('item_id', 'place').values_list('item_id', 'answer')
    for _item, group in groupby(rows.iterator(chunk_size=2000), key=lambda row: row[0]):
        answers = [answer for _pk, answer in group]
        if len(answers) == 2:
            yield tuple(answers)


def agreement_of(project, **which) -> dict:
    """The agreement over some of the labels, as the fields of an ``Agreement``."""
    boxes = project.kind == AnnotationProject.Kind.BOXES
    calculate = comparison.box_agreement if boxes else comparison.class_agreement
    result = calculate(_pairs(**which))
    return {
        'method': Agreement.Method.BOX_F1 if boxes else Agreement.Method.KAPPA, 'items': result.items,
        'same': result.same, 'score': result.score,
    }


def _store(project, batch) -> Agreement:
    numbers = agreement_of(project, **({'item__batch': batch} if batch else {'item__project': project}))
    agreement, _ = Agreement.objects.update_or_create(
        project=project, batch=batch, defaults={**numbers, 'calculated_at': timezone.now()}
    )
    return agreement


def measure(batch: Batch) -> Agreement:
    """The agreement of a batch, and of the whole project with it. Runs in the background when a batch is done."""
    agreement = _store(batch.project, batch)
    _store(batch.project, None)
    return agreement
