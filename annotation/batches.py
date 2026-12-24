"""
Batches: items come in, some get a known answer, somebody confirms the safeguard by name, and the batch opens.

Annotators see nothing of a batch before it is open.
"""

from __future__ import annotations

import random

from django.db import transaction
from django.db.models import Max, Q
from django.utils import timezone

from accounts.access import role_holders
from annotation import answers, content
from annotation.access_rules import LABEL, RUN, need, settle_action, step
from annotation.guides import current_guide, refuse_dropped_labels
from annotation.models import AnnotationProject, Annotator, Batch, Item, Label
from annotation.notifications import record, tell, tell_annotators
from annotation.projects import locked
from annotation.states import StepRefused, move
from security_ops import malware
from services.files import why_closed
from services.models import ProjectFile

Status, Use = Item.Status, Item.Use
MAX_FILES_AT_ONCE = 500
MIN_TEST_ITEMS = 5
ITEMS_FOR_EACH_HIDDEN = 50
_random = random.SystemRandom()


@step
def create_batch(project: AnnotationProject, *, by, request=None) -> Batch:
    need(by, RUN, project, request=request)
    project = locked(project)
    latest = project.batches.aggregate(latest=Max('number'))['latest'] or 0
    batch = Batch.objects.create(project=project, number=latest + 1, created_by=by)
    record('batch_created', project, by=by, request=request, batch=batch.number)
    return batch


def _preparing(batch: Batch) -> tuple[AnnotationProject, Batch]:
    project = locked(batch.project)
    batch = project.batches.get(pk=batch.pk)
    batch.project = project
    if batch.status != Batch.Status.PREPARING:
        raise StepRefused('This batch is already open, so its items stay as they are.')
    return project, batch


def _forget_safeguard(batch: Batch) -> None:
    """A confirmation is about the items that were there. When items are added somebody has to look again."""
    Batch.objects.filter(pk=batch.pk).update(safeguard_name='', safeguard_by=None, safeguard_at=None)


def usable_files(project: AnnotationProject):
    """The checked files of the client project that can become items here."""
    checked = [ProjectFile.Check.CLEAN]
    if not malware.is_required():
        checked.append(ProjectFile.Check.SKIPPED)  # Only in development, where there is no scanner.
    return ProjectFile.objects.filter(
        engagement=project.engagement, removed_at__isnull=True, deliverable__isnull=True, check_status__in=checked,
        content_type__in=content.IMAGE_TYPES if project.shows_images else content.TEXT_TYPES,
    ).exclude(pk__in=Item.objects.filter(project=project).values('source'))


@step
def add_items(batch: Batch, file_ids, *, by, request=None) -> int:
    """Turn files of the client space into items. Each one is prepared in the background."""
    need(by, RUN, batch, request=request)
    project, batch = _preparing(batch)
    if reason := why_closed(project.engagement):
        raise StepRefused(reason)
    wanted = {str(pk) for pk in file_ids}
    if not 1 <= len(wanted) <= MAX_FILES_AT_ONCE:
        raise StepRefused(f'Choose between 1 and {MAX_FILES_AT_ONCE} files.')
    files = list(usable_files(project).filter(pk__in=wanted))
    if len(files) != len(wanted):
        raise StepRefused(
            'Some of these files cannot be used. They must be checked, of the right type, and not in this project yet.'
        )
    items = Item.objects.bulk_create(Item(project=project, batch=batch, source=file) for file in files)
    _forget_safeguard(batch)
    record('items_added', project, by=by, request=request, batch=batch.number, items=len(items))
    for item in items:
        transaction.on_commit(lambda pk=str(item.pk): _start_preparing(pk), robust=True)
    return len(items)


def _start_preparing(item_id: str) -> None:
    from annotation.tasks import prepare_item

    prepare_item.delay(item_id)


@step
def set_known_answer(item: Item, *, use: str, answer, by, request=None) -> Item:
    """
    Use an item as a check, with the answer that is known to be right.

    In the test everybody knows that it is one. A hidden item looks like all others during the work.
    """
    need(by, settle_action(item.project), item, request=request)
    project, batch = _preparing(item.batch)
    if use not in (Use.TEST, Use.HIDDEN):
        raise StepRefused('Choose the test or the hidden checks.')
    guide = current_guide(project)
    if guide is None:
        raise StepRefused('The client has to agree to the label guide first.')
    item = Item.objects.select_for_update(no_key=True).get(pk=item.pk)
    if item.status not in (Status.OPEN, Status.DONE):
        raise StepRefused('This item is not ready.')
    item.project = project
    answer = answers.clean(answer, item=item, guide=guide)
    refuse_dropped_labels(project, answer)
    item.use, item.status, item.settled = use, Status.DONE, Item.Settled.KNOWN
    item.final_answer, item.final_guide = answer, guide
    item.settled_by, item.settled_at = by, timezone.now()
    item.save()
    record('known_answer_set', project, by=by, request=request, item=str(item.pk), use=use)
    return item


@step
def drop_known_answer(item: Item, *, by, request=None) -> Item:
    """Make it an ordinary item again, as long as the batch is being prepared."""
    need(by, settle_action(item.project), item, request=request)
    project, _batch = _preparing(item.batch)
    item = Item.objects.select_for_update(no_key=True).get(pk=item.pk)
    if item.use == Use.WORK or item.status != Status.DONE:
        raise StepRefused('This item has no known answer.')
    item.use, item.status, item.settled = Use.WORK, Status.OPEN, ''
    item.final_answer = item.final_guide = item.settled_by = item.settled_at = None
    item.save()
    record('known_answer_dropped', project, by=by, request=request, item=str(item.pk))
    return item


@step
def confirm_safeguard(batch: Batch, *, full_name: str, by, request=None) -> Batch:
    """Somebody looked at the items and puts their name under the control of the division."""
    need(by, RUN, batch, request=request)
    project, batch = _preparing(batch)
    full_name = ' '.join(full_name.split())
    if not full_name or len(full_name) > 150:
        raise StepRefused('Type your full name to confirm.')
    statuses = set(batch.items.values_list('status', flat=True))
    if Status.PREPARING in statuses:
        raise StepRefused('Some items are still being prepared. Please wait a moment.')
    if not statuses & {Status.OPEN, Status.DONE}:
        raise StepRefused('There are no items to confirm.')
    batch.safeguard_name, batch.safeguard_by, batch.safeguard_at = full_name, by, timezone.now()
    batch.save(update_fields=['safeguard_name', 'safeguard_by', 'safeguard_at'])
    record(
        'safeguard_confirmed', project, by=by, request=request, batch=batch.number, safeguard=project.safeguard
    )
    return batch


def hidden_needed(work_items: int) -> int:
    return -(-work_items // ITEMS_FOR_EACH_HIDDEN)


def why_not_open(batch: Batch) -> list[str]:
    """What is still missing, in words for the manager. ``open_batch`` asks the same."""
    project, missing = batch.project, []
    if project.stopped_at:
        missing.append('The work on this project is stopped.')
    if reason := why_closed(project.engagement):
        missing.append(reason)
    if current_guide(project) is None:
        missing.append('The client has not agreed to a label guide.')
    if batch.safeguard_at is None:
        missing.append('Nobody has confirmed the safeguard for this batch.')
    rows = list(batch.items.values_list('use', 'status'))
    if any(status == Status.PREPARING for _use, status in rows):
        missing.append('Some items are still being prepared.')
    work = sum(use == Use.WORK and status == Status.OPEN for use, status in rows)
    hidden = sum(use == Use.HIDDEN and status == Status.DONE for use, status in rows)
    if not work:
        missing.append('There is nothing to label.')
    if hidden < hidden_needed(work):
        missing.append(f'The number of hidden checks with a known answer has to be at least {hidden_needed(work)}.')
    tests = project.items.filter(use=Use.TEST, status=Status.DONE).filter(
        Q(batch=batch) | ~Q(batch__status=Batch.Status.PREPARING)
    ).count()
    if tests < MIN_TEST_ITEMS:
        missing.append(f'The test needs {MIN_TEST_ITEMS} items with a known answer.')
    return missing


@step
def open_batch(batch: Batch, *, by, request=None) -> Batch:
    """From now on annotators get these items. A random part of them is labelled twice, as agreed."""
    need(by, RUN, batch, request=request)
    project, batch = _preparing(batch)
    if missing := why_not_open(batch):
        raise StepRefused(' '.join(missing))
    work = list(batch.items.filter(use=Use.WORK, status=Status.OPEN).values_list('pk', flat=True))
    twice = -(-len(work) * project.double_share // 100)
    once = _random.sample(work, len(work) - twice)
    for start in range(0, len(once), 500):
        Item.objects.filter(pk__in=once[start:start + 500]).update(labels_wanted=1)
    move(batch, Batch.Status.OPEN, opened_at=timezone.now())
    record('batch_opened', project, by=by, request=request, batch=batch.number, items=len(work), labelled_twice=twice)
    stopped = Annotator.objects.filter(
        project=project, status__in=(Annotator.Status.FAILED, Annotator.Status.PAUSED)
    ).values('person')
    tell_annotators(
        project, role_holders(LABEL, project).exclude(pk__in=stopped), 'There is work for you',
        'New items are ready to be labelled.',
    )
    return batch


@step
def close_early(batch: Batch, *, reason: str, by, request=None) -> Batch:
    """
    End an open batch. Finished items stay, and everything without a final answer is taken out for good.

    Normally a batch closes by itself with its last item.
    """
    need(by, RUN, batch, request=request)
    project = locked(batch.project)
    batch = project.batches.get(pk=batch.pk)
    reason = ' '.join(reason.split())
    if not reason or len(reason) > 200:
        raise StepRefused('Write why this batch closes early, with 200 letters at most.')
    if batch.status != Batch.Status.OPEN:
        raise StepRefused('Only an open batch can be closed.')
    # Items before the batch, in the order in which everybody else locks them. The copies go in the background.
    left = Item.objects.filter(batch=batch, status__in=(Status.PREPARING, Status.OPEN, Status.REVIEW)).update(
        status=Status.WITHDRAWN, problem=reason, review_reason='', settled_by=by, settled_at=timezone.now()
    )
    # Hidden checks are given back as well. If only ordinary items were, whoever holds one could tell the difference.
    Label.objects.filter(item__batch=batch, status=Label.Status.CLAIMED, attempt__isnull=True).update(
        status=Label.Status.RELEASED, place=None
    )
    record('batch_closed_early', project, by=by, request=request, batch=batch.number, taken_out=left)
    close_if_done(batch.pk)
    transaction.on_commit(_start_deleting, robust=True)
    batch.refresh_from_db()
    return batch


def _start_deleting() -> None:
    from annotation.tasks import delete_withdrawn_copies

    delete_withdrawn_copies.delay()


@step
def withdraw_item(item: Item, *, reason: str, by, request=None) -> Item:
    """Take an item out for good, for example because a face can be seen. Our copy of it is deleted."""
    need(by, RUN, item, request=request)
    project = locked(item.project)
    item = take_out(item.pk, reason=reason, by=by)
    record('item_withdrawn', project, by=by, request=request, item=str(item.pk))
    return item


def take_out(item_id, *, reason: str, by=None) -> Item:
    """Inside a transaction. Labels that were made stay, but no longer count."""
    item = Item.objects.select_for_update(no_key=True, of=('self',)).select_related('project', 'batch').get(pk=item_id)
    if item.status == Status.WITHDRAWN:
        raise StepRefused('This item was already taken out.')
    if item.batch.status == Batch.Status.DONE:
        # Its agreement is calculated again, and somebody has to think of what was already delivered.
        tell(item.project, RUN, 'An item was taken out', 'An item of a finished batch was taken out.')
        transaction.on_commit(lambda: _start_measuring(item.batch_id), robust=True)
    content.delete_content(item)
    item.status, item.problem = Status.WITHDRAWN, ' '.join(reason.split())[:200]
    item.final_answer = item.final_guide = None
    item.settled = item.review_reason = ''
    item.settled_by, item.settled_at = by, timezone.now()
    item.save()
    Label.objects.filter(item=item, status=Label.Status.CLAIMED).update(status=Label.Status.RELEASED, place=None)
    close_if_done(item.batch_id)
    return item


def close_if_done(batch_id) -> bool:
    """
    Inside the transaction that finished an item, after it was saved.

    The row of the batch is locked first. When the last two items finish at the same moment, the second one waits
    here and then sees the first, so the batch is closed once.
    """
    batch = Batch.objects.select_for_update(no_key=True, of=('self',)).select_related('project').get(pk=batch_id)
    left = batch.items.filter(status__in=(Status.PREPARING, Status.OPEN, Status.REVIEW)).exists()
    if batch.status != Batch.Status.OPEN or left:
        return False
    move(batch, Batch.Status.DONE, done_at=timezone.now())
    record('batch_done', batch.project, batch=batch.number)
    tell(batch.project, RUN, 'A batch is labelled', 'All items of a batch have a final answer.')
    transaction.on_commit(lambda: _start_measuring(batch.pk), robust=True)
    return True


def _start_measuring(batch_id) -> None:
    from annotation.tasks import measure_agreement

    measure_agreement.delay(str(batch_id))
