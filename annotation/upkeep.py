"""Work that nobody clicks for, see ``annotation.tasks.upkeep``."""

from __future__ import annotations

from django.db import transaction
from django.utils import timezone

from annotation import tasks
from annotation.batches import take_out
from annotation.models import Batch, Item, Label
from annotation.notifications import record
from annotation.states import StepRefused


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
