"""
What is written down about a call. Every change of a ``Call``, a ``ContractMonth`` or a ``UsageRecord`` is here.

- Each change locks the month of the contract first, so two calls at the same moment wait for each other.
- Only the statement that moves a call out of "running" gives its hold back, so that happens exactly once.
- The answer, the usage record and the count are saved together or not at all.
"""

from __future__ import annotations

import json
import logging
from datetime import timedelta

from django.db import IntegrityError, transaction
from django.db.models import F
from django.utils import timezone

from ai_cloud import contracts, runtime
from ai_cloud.models import Call, CallAnswer, ContractMonth, UsageRecord
from deployments.limits import current_billing_month_start
from security_ops.crypto import decrypt_bytes, encrypt_bytes

logger = logging.getLogger(__name__)

State, Failure = Call.State, Call.Failure
PURPOSE = 'ai-answers'
# After this time without an end, the process that ran the call is gone.
LEASE = timedelta(seconds=runtime.DIRECT_SECONDS + 30)
AT_ONCE = 500


class UsedUp(Exception):
    """The contract has no call left in this month."""


class Closed(Exception):
    """The release or the contract was stopped a moment ago."""


def calls_of(key):
    """The only way to the calls of a client. A test key sees test calls and a live key the others."""
    return Call.objects.filter(deployment=key.deployment_id, is_test=key.is_test_key).select_related(
        'release__package', 'answer'
    )


def find(key, **lookup) -> Call | None:
    """One call of this client. If its process died, it is ended first."""
    call = calls_of(key).filter(**lookup).first()
    if call and call.state == State.RUNNING and call.lease_until < timezone.now():
        fail(call, Failure.LOST)
        call = calls_of(key).get(pk=call.pk)
    return call


def begin(contract, key, *, number: str, mark: str) -> tuple[Call, bool]:
    """
    Take one call of the month and write the call down as running.

    Returns ``(call, True)``, or ``(call, False)`` when the number is taken by a call that did not fail.
    """
    try:
        with transaction.atomic():
            return _begin(contract, key, number, mark)
    except IntegrityError:
        # The same number at the same moment for another release, so the two did not wait for each other.
        return calls_of(key).get(request_number=number), False


def _begin(contract, key, number: str, mark: str) -> tuple[Call, bool]:
    month = current_billing_month_start().date()
    ContractMonth.objects.get_or_create(contract=contract, month=month)
    counter = ContractMonth.objects.select_for_update().get(contract=contract, month=month)
    # Only now, because a twin of this call may have been written down while this one waited.
    call = calls_of(key).filter(request_number=number).first()
    if call and (call.state != State.FAILED or call.input_mark != mark):
        return call, False
    if not contracts.still_open(contract.pk):
        raise Closed
    if counter.held + counter.used >= contract.calls_each_month:
        raise UsedUp
    now = timezone.now()
    values = {
        'contract': contract, 'release': contract.release, 'api_key': key, 'key_prefix': key.key_prefix,
        'month': month, 'accepted_at': now, 'lease_until': now + LEASE,
    }
    if call is None:
        call = Call.objects.create(
            deployment=key.deployment, is_test=key.is_test_key, request_number=number, input_mark=mark, **values
        )
    else:
        values |= {'state': State.RUNNING, 'failure': '', 'finished_at': None, 'attempt': call.attempt + 1}
        if not Call.objects.filter(pk=call.pk, state=State.FAILED, attempt=call.attempt).update(**values):
            return calls_of(key).get(pk=call.pk), False
        for name, value in values.items():
            setattr(call, name, value)
    ContractMonth.objects.filter(pk=counter.pk).update(held=F('held') + 1)
    return call, True


def _finish(call, state, *, failure='') -> bool:
    """Needs a transaction. False when somebody else already ended this attempt."""
    month = ContractMonth.objects.select_for_update().get(contract=call.contract_id, month=call.month)
    changed = Call.objects.filter(pk=call.pk, state=State.RUNNING, attempt=call.attempt).update(
        state=state, failure=failure, finished_at=timezone.now()
    )
    if changed:
        used = 1 if state == State.SUCCEEDED else 0
        ContractMonth.objects.filter(pk=month.pk).update(held=F('held') - 1, used=F('used') + used)
        call.state, call.failure = state, failure
    return bool(changed)


@transaction.atomic
def fail(call, failure) -> bool:
    ended = _finish(call, State.FAILED, failure=failure)
    if ended:
        logger.warning('AI call %s failed: %s', call.pk, failure)
    return ended


@transaction.atomic
def succeed(call, answer: dict, *, duration_ms: int) -> str:
    """Save the answer, the usage record and the count together. Returns why the answer may not be given, or ''."""
    if not contracts.still_open(call.contract_id):
        fail(call, Failure.STOPPED)
        return Failure.STOPPED
    if not _finish(call, State.SUCCEEDED):
        call.refresh_from_db(fields=['state'])
        return Failure.LOST
    now = timezone.now()
    UsageRecord.objects.create(
        call=call, deployment_id=call.deployment_id, contract_id=call.contract_id, release_id=call.release_id,
        is_test=call.is_test, month=call.month, duration_ms=duration_ms, answered_at=now,
    )
    if hours := call.release.keep_result_hours:
        body = encrypt_bytes(json.dumps(answer).encode(), purpose=PURPOSE, aad=str(call.pk).encode())
        CallAnswer.objects.create(call=call, body=body, expires_at=now + timedelta(hours=hours))
    logger.info('AI call %s answered in %s ms', call.pk, duration_ms)
    return ''


def answer_of(call) -> dict | None:
    """The kept answer, or None when its time is over."""
    kept = getattr(call, 'answer', None)
    if kept is None or kept.expires_at <= timezone.now():
        return None
    return json.loads(decrypt_bytes(bytes(kept.body), purpose=PURPOSE, aad=str(call.pk).encode()))


def end_lost_calls() -> int:
    """Calls whose process died. The client is not charged, and the call goes back to the month."""
    lost = Call.objects.filter(state=State.RUNNING, lease_until__lt=timezone.now()).order_by('lease_until')[:AT_ONCE]
    return sum(fail(call, Failure.LOST) for call in lost)


def delete_expired_answers(*, dry_run: bool = False) -> int:
    expired = CallAnswer.objects.filter(expires_at__lte=timezone.now())
    if dry_run:
        return expired.count()
    deleted = 0
    while some := list(expired.values_list('pk', flat=True)[:AT_ONCE]):
        deleted += CallAnswer.objects.filter(pk__in=some).delete()[0]
    return deleted
