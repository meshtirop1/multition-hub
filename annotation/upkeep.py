"""Work that nobody clicks for, see ``annotation.tasks.upkeep``."""

from __future__ import annotations

from django.db import transaction
from django.utils import timezone

from annotation import tasks
from annotation.batches import take_out
from annotation.content import delete_content
from annotation.models import Batch, Item, Label, Result
from annotation.notifications import record
from annotation.results import remove, start_making
from annotation.states import StepRefused, move


def release_old_claims() -> int:
    """Give back every claim whose time is over, for ordinary items and hidden checks alike."""
    return Label.objects.filter(status=Label.Status.CLAIMED, expires_at__lte=timezone.now()).update(
        status=Label.Status.RELEASED, place=None
    )


def drop_removed_files() -> int:
    """When a file is deleted from the client space, our copy of it goes as well."""
    items = Item.objects.filter(source__removed_at__isnull=False).exclude(status=Item.Status.WITHDRAWN)
    count = 0
    for item_id in list(items.values_list('pk', flat=True)[:500]):
        try:
            with transaction.atomic():
                item = take_out(item_id, reason='The file was removed from the client space.')
                record('item_withdrawn', item.project, item=str(item.pk))
        except StepRefused:  # Somebody took it out at the same moment.
            continue
        count += 1
    return count


def delete_withdrawn_copies() -> int:
    """Our copies of the items that went when a batch was closed early."""
    count = 0
    for item in Item.objects.filter(status=Item.Status.WITHDRAWN).exclude(stored='')[:5000]:
        with transaction.atomic():
            delete_content(item)
            item.save(update_fields=['stored'])
        count += 1
    return count


def prepare_again() -> int:
    lost = Item.objects.filter(
        status=Item.Status.PREPARING, created_at__lt=timezone.now() - tasks.PREPARE_AGAIN_AFTER
    ).order_by('created_at').values_list('pk', flat=True)[:50]
    for item_id in lost:
        tasks.prepare_item.delay(str(item_id))
    return len(lost)


def measure_again() -> int:
    lost = Batch.objects.filter(status=Batch.Status.DONE, agreement__isnull=True).values_list('pk', flat=True)[:20]
    for batch_id in lost:
        tasks.measure_agreement.delay(str(batch_id))
    return len(lost)


def make_again() -> int:
    """Result files whose task was lost. After a day we give up, and staff can start it again."""
    now, count = timezone.now(), 0
    for result in Result.objects.filter(
        status=Result.Status.MAKING, requested_at__lt=now - tasks.MAKE_AGAIN_AFTER
    )[:20]:
        if result.requested_at < now - tasks.GIVE_UP_AFTER:
            move(result, Result.Status.FAILED, problem='It took too long. Choose one batch, or try again.')
        else:
            start_making(result.pk)
        count += 1
    return count


def remove_old_results() -> int:
    """A result file goes after its last day."""
    old = Result.objects.filter(status=Result.Status.READY, ends_on__lt=timezone.localdate())
    return sum(remove(result) for result in old.select_related('project')[:500])
