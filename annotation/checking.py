"""
The work of a checker: decide items that need it, and look after the annotators.

With health data only a clinician decides. Nobody decides about an item they had themselves, which is a rule in
``annotation.access_rules`` and not a filter in a page.
"""

from __future__ import annotations

from dataclasses import dataclass

from django.db.models import Max, Q
from django.utils import timezone

from accounts.access import allowed, can
from annotation import answers, comparison
from annotation.access_rules import CHECK, RUN, need, settle_action, step
from annotation.batches import MIN_TEST_ITEMS
from annotation.content import content_of
from annotation.guides import current_guide
from annotation.models import AnnotationProject, Annotator, Item, Label
from annotation.notifications import record, tell_annotators
from annotation.projects import is_stopped, locked
from annotation.states import StepRefused
from annotation.work import unseen_tests, finish


DECIDED = 'Somebody else already decided this item.'
SENT = (Label.Status.SAVED, Label.Status.ASKED)


@dataclass(frozen=True)
class Side:
    """One of the answers a checker compares. It does not say whose it is."""

    letter: str
    answer: dict | None
    note: str
    guide_version: int


def queue(project: AnnotationProject, *, by):
    """The items this person may decide now, in the order they came."""
    waiting = Item.objects.filter(project=project, status=Item.Status.REVIEW)
    return allowed(by, settle_action(project), waiting).annotate(
        waiting_since=Max('labels__saved_at', filter=Q(labels__status__in=SENT))
    ).order_by('waiting_since', 'pk')


def sides(item: Item, *, by, request=None) -> list[Side]:
    """The answers side by side, without names. The keys are random, so their order says nothing about who was first."""
    need(by, settle_action(item.project), item, request=request)
    labels = item.labels.filter(status__in=SENT).select_related('guide')
    return [
        Side(letter, label.answer, label.note, label.guide.version)
        for letter, label in zip('AB', labels.order_by('pk'), strict=False)
    ]


def read_content(item: Item, *, by, request=None) -> tuple[bytes, str]:
    """The image or text for somebody who decides about it, or who prepares the batch."""
    action = settle_action(item.project)
    need(by, action if can(by, action, item) else RUN, item, request=request)
    item = Item.objects.select_related('source').get(pk=item.pk)
    if not item.stored or item.source.removed_at:
        raise StepRefused('This item is not here any more.')
    return content_of(item), item.content_type


@step
def settle(item: Item, answer, *, by, request=None) -> Item:
    """The checker's answer is the final one."""
    need(by, settle_action(item.project), item, request=request)
    item = Item.objects.select_for_update(no_key=True).get(pk=item.pk)
    item.project = AnnotationProject.objects.select_related('engagement').get(pk=item.project_id)
    if is_stopped(item.project):
        raise StepRefused('This work is stopped for the moment.')
    if item.status != Item.Status.REVIEW:
        raise StepRefused(DECIDED)
    guide = current_guide(item.project)
    final = answers.clean(answer, item=item, guide=guide)
    for label in Label.objects.filter(item=item, status=Label.Status.SAVED):
        Label.objects.filter(pk=label.pk).update(score=comparison.score(label.answer, final))
    finish(item, final, guide=guide, settled=Item.Settled.CHECKER, by=by)
    record('item_settled', item.project, by=by, request=request, item=str(item.pk), reason=item.review_reason)
    return item


# ------------------------------------------------------------------------------ annotators


def _locked_annotator(annotator: Annotator) -> tuple[AnnotationProject, Annotator]:
    project = locked(annotator.project)
    return project, Annotator.objects.select_for_update(no_key=True).get(pk=annotator.pk)


@step
def resume(annotator: Annotator, *, by, request=None) -> Annotator:
    """End a pause. Known answers from before it no longer count towards the next one."""
    need(by, CHECK, annotator, request=request)
    project, annotator = _locked_annotator(annotator)
    if annotator.status != Annotator.Status.PAUSED:
        raise StepRefused('This annotator is not paused.')
    annotator.status, annotator.counts_from = Annotator.Status.WORKING, timezone.now()
    annotator.paused_at, annotator.pause_note = None, ''
    annotator.save(update_fields=['status', 'counts_from', 'paused_at', 'pause_note'])
    record('annotator_resumed', project, by=by, request=request, annotator=str(annotator.pk))
    tell_annotators(project, [annotator.person], 'You can go on', 'A checker looked at your work. You can go on labelling.')
    return annotator


@step
def pause(annotator: Annotator, *, note: str, by, request=None) -> Annotator:
    """Stop somebody by hand. They keep the item on their screen and get no further one."""
    need(by, CHECK, annotator, request=request)
    project, annotator = _locked_annotator(annotator)
    if annotator.status != Annotator.Status.WORKING:
        raise StepRefused('This annotator is not working at the moment.')
    annotator.status, annotator.paused_at = Annotator.Status.PAUSED, timezone.now()
    annotator.pause_note = ' '.join(note.split())[:300]
    annotator.save(update_fields=['status', 'paused_at', 'pause_note'])
    record('annotator_paused', project, by=by, request=request, annotator=str(annotator.pk))
    return annotator


@step
def allow_another_try(annotator: Annotator, *, by, request=None) -> Annotator:
    """Another test, always with items the person has not seen."""
    need(by, CHECK, annotator, request=request)
    project, annotator = _locked_annotator(annotator)
    if annotator.status != Annotator.Status.FAILED:
        raise StepRefused('This person has not failed the test.')
    if unseen_tests(project, annotator).count() < MIN_TEST_ITEMS:
        raise StepRefused(f'Another try needs {MIN_TEST_ITEMS} test items this person has not seen. Add some first.')
    annotator.status, annotator.attempt, annotator.test_size = Annotator.Status.TESTING, annotator.attempt + 1, 0
    annotator.save(update_fields=['status', 'attempt', 'test_size'])
    record('another_try_allowed', project, by=by, request=request, annotator=str(annotator.pk))
    tell_annotators(project, [annotator.person], 'You can take the test again', 'A checker gave you another try.')
    return annotator
