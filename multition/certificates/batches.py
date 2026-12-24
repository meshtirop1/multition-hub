"""
Many certificates at once.

A batch is a list of people. Each person is one task and one transaction, so one failure never stops the others.
The task locks its line and works only while that line is waiting, so a task that runs twice issues once.
"""

from __future__ import annotations

import logging
import uuid
from collections import Counter
from datetime import timedelta

from django.conf import settings
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.utils import timezone

logger = logging.getLogger(__name__)

MAX_IN_ONE_BATCH = 200
# A line that still waits after this time may have lost its task, for example because the worker was restarted.
TRY_AGAIN_AFTER = timedelta(minutes=2)
WENT_WRONG = 'Something went wrong. Try this one again.'


class CertificateBatchBase(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='+')
    created_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        abstract = True
        ordering = ['-created_at']


class CertificateBatchItemBase(models.Model):
    """One person of a batch. The app adds ``batch``, the person and ``certificate``."""

    class Status(models.TextChoices):
        WAITING = 'waiting', 'Waiting'
        ISSUED = 'issued', 'Issued'
        LEFT_OUT = 'left_out', 'Left out'
        FAILED = 'failed', 'Failed'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.WAITING)
    message = models.CharField(max_length=300, blank=True, help_text='Why nothing was issued.')
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        abstract = True


def check_size(chosen: int) -> None:
    if not 1 <= chosen <= MAX_IN_ONE_BATCH:
        raise ValidationError(f'Choose between 1 and {MAX_IN_ONE_BATCH} people.')


def send(items, task) -> None:
    """One task for each waiting line, once the transaction is saved. Lines without a task can be sent again."""
    ids = [str(pk) for pk in items.filter(status=CertificateBatchItemBase.Status.WAITING).values_list('pk', flat=True)]

    def start():
        for item_id in ids:
            task.delay(item_id)

    transaction.on_commit(start, robust=True)


def _sent_again_key(batch) -> str:
    return f'certificates:sent-again:{batch.pk}'


def _may_have_lost_tasks(batch) -> bool:
    return batch.created_at < timezone.now() - TRY_AGAIN_AFTER and not cache.get(_sent_again_key(batch))


def try_again(batch, task) -> None:
    """Send the failed lines, and those that lost their task. A second click soon after sends nothing twice."""
    status = CertificateBatchItemBase.Status
    with transaction.atomic():
        items = batch.items.all()
        lines = dict(items.select_for_update().values_list('pk', 'status'))
        again = {pk for pk, state in lines.items() if state == status.FAILED}
        if _may_have_lost_tasks(batch):
            again |= {pk for pk, state in lines.items() if state == status.WAITING}
        if not again:
            raise ValidationError('There is nothing to try again at the moment.')
        cache.set(_sent_again_key(batch), True, TRY_AGAIN_AFTER.total_seconds())
        items.filter(pk__in=again).update(status=status.WAITING, message='', finished_at=None)
        send(items.filter(pk__in=again), task)


def work_on(model, item_id, issue) -> str:
    """Issue the certificate of one line with ``issue(line)``. Returns the status of the line."""
    status = model.Status
    try:
        with transaction.atomic():
            item = model.objects.select_for_update().filter(pk=item_id).first()
            if item is None or item.status != status.WAITING:
                return item.status if item else ''
            item.certificate = issue(item)
            item.status, item.finished_at = status.ISSUED, timezone.now()
            item.save(update_fields=['certificate', 'status', 'finished_at'])
            return item.status
    except ValidationError as reason:
        outcome, message = status.LEFT_OUT, ' '.join(reason.messages)
    except Exception:
        logger.exception('Certificate line %s failed', item_id)
        outcome, message = status.FAILED, WENT_WRONG
    model.objects.filter(pk=item_id, status=status.WAITING).update(
        status=outcome, message=message[:300], finished_at=timezone.now()
    )
    return outcome


def progress(batch, items) -> dict:
    """The numbers above the list of one batch."""
    status = CertificateBatchItemBase.Status
    counts = Counter(item.status for item in items)
    waiting, failed = counts[status.WAITING], counts[status.FAILED]
    return {
        'total': len(items),
        'done': len(items) - waiting,
        'waiting': waiting,
        'issued': counts[status.ISSUED],
        'left_out': counts[status.LEFT_OUT],
        'failed': failed,
        'can_try_again': bool(failed or (waiting and _may_have_lost_tasks(batch))),
    }
