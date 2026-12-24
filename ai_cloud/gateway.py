"""
One call of a client, from the request to the answer (docs/AI_CLIENT_API.md).

No transaction is open while the model runs. The input is never saved or logged: only a keyed mark of it is kept, and
the texts for the client name fields and never values.
"""

from __future__ import annotations

import hmac
import logging
import re
import secrets
import time
from contextlib import contextmanager
from dataclasses import dataclass

from django.core.cache import cache

from ai_cloud import calls, contracts, runtime, shapes
from ai_cloud.models import Call, ModelRelease
from deployments.licensing import fingerprint_payload
from deployments.limits import CACHE_ERRORS

logger = logging.getLogger(__name__)

NUMBER = re.compile(r'[A-Za-z0-9._-]{1,64}')
MODEL = re.compile(r'([A-Za-z0-9_-]{1,60})@([A-Za-z0-9][A-Za-z0-9.-]{0,19})')
# The web server has few threads, and the whole site shares them. More calls than this never wait for the runtime.
WAITING_AT_ONCE = 2
FAILURES = {
    Call.Failure.UNAVAILABLE: (503, 'The model cannot be reached now.'),
    Call.Failure.TIME_LIMIT: (504, 'The model took too long.'),
    Call.Failure.MODEL_FAILED: (502, 'The model gave no answer.'),
    Call.Failure.BAD_ANSWER: (502, 'The model gave an answer that does not fit its declared output.'),
    Call.Failure.STOPPED: (409, 'This version of the model, or your contract for it, was stopped.'),
    Call.Failure.LOST: (503, 'The call was cut off.'),
}
NOT_CHARGED = 'This call does not count. You can send it again with the same request number.'


class CallRefused(Exception):
    """No answer. Everything in it may be shown to the client."""

    def __init__(self, status: int, code: str, detail: str, *, retry_after: int = 0, call: Call | None = None):
        super().__init__(code)
        self.status, self.code, self.detail = status, code, detail
        self.retry_after, self.call = retry_after, call


@dataclass(frozen=True)
class Answered:
    call: Call
    answer: dict
    repeated: bool = False


def run(key, *, number: str, data) -> Answered:
    code, label, given = _take(number, data)
    try:
        # The client is part of it, so nobody can see that two clients sent the same.
        mark = fingerprint_payload({'client': str(key.deployment_id), **data})
    except RecursionError:
        raise CallRefused(400, 'invalid_json', 'The JSON has too many levels.') from None

    # Before the contract and the calls that are left, so that a repeat needs neither.
    known = calls.find(key, request_number=number)
    if known and (known.state != Call.State.FAILED or not _is_same(known, mark)):
        return _repeat(known, mark)

    contract = _contract(key, code, label)
    try:
        parts, numbers = shapes.encode(contract.release.input_shape, given, contract.release.max_rows)
    except shapes.ShapeError as problem:
        raise CallRefused(422, 'input_refused', str(problem)) from None
    with _place():
        try:
            call, is_new = calls.begin(contract, key, number=number, mark=mark)
        except calls.UsedUp:
            raise CallRefused(429, 'calls_used_up', 'Your contract has no call left in this month.') from None
        except calls.Closed:
            raise _stopped() from None
        if not is_new:
            return _repeat(call, mark)
        return _run(call, parts, numbers)


def _take(number: str, data) -> tuple[str, str, dict]:
    if not number:
        raise CallRefused(400, 'request_number_missing', 'Send a header "Idempotency-Key", a new one for each new call.')
    if not NUMBER.fullmatch(number):
        raise CallRefused(
            400, 'request_number_invalid', 'The "Idempotency-Key" has 1 to 64 letters, digits, ".", "_" and "-".'
        )
    if not isinstance(data, dict) or set(data) != {'model', 'input'} or not isinstance(data['input'], dict):
        raise CallRefused(400, 'invalid_request', 'Send an object with exactly "model" and "input".')
    model = MODEL.fullmatch(data['model']) if isinstance(data['model'], str) else None
    if model is None:
        raise _unknown_model()
    return model[1], model[2], data['input']


def _unknown_model() -> CallRefused:
    # The same words for a model that does not exist, one of another client and one whose contract is over.
    return CallRefused(404, 'unknown_model', 'You have no contract for a model with this name and version now.')


def _stopped() -> CallRefused:
    status, detail = FAILURES[Call.Failure.STOPPED]
    return CallRefused(status, 'stopped', detail)


def _contract(key, code: str, label: str):
    contract = contracts.named(key.deployment, code, label)
    if contract is None:
        raise _unknown_model()
    if contract.release.stage == ModelRelease.Stage.STOPPED:
        raise _stopped()
    if not contracts.may_answer(contract.release):
        raise _unknown_model()
    if contract.is_test != key.is_test_key:
        raise CallRefused(403, 'test_key_needed', 'This contract is a test. Use a key that starts with "mht_test_".')
    return contract


def _is_same(call, mark: str) -> bool:
    return hmac.compare_digest(call.input_mark, mark)


def _repeat(call, mark: str) -> Answered:
    if not _is_same(call, mark):
        raise CallRefused(422, 'request_number_used', 'This request number was used for another call.')
    return read(call)


def read(call) -> Answered:
    """What came of a call that was sent before."""
    if call.state == Call.State.RUNNING:
        raise CallRefused(202, 'running', 'The call is still running. Ask again.', retry_after=2, call=call)
    if call.state == Call.State.FAILED:
        raise _failed(call, call.failure)
    answer = calls.answer_of(call)
    if answer is None:
        raise CallRefused(410, 'answer_deleted', 'The call was answered. The answer is not kept any more.', call=call)
    return Answered(call, answer, repeated=True)


def _failed(call, failure: str) -> CallRefused:
    status, detail = FAILURES[failure]
    if failure == Call.Failure.STOPPED:
        return CallRefused(status, failure, detail, call=call)
    return CallRefused(status, failure, f'{detail} {NOT_CHARGED}', retry_after=5, call=call)


def _run(call, parts, numbers) -> Answered:
    started = time.monotonic()
    try:
        answer = runtime.send(call.release, parts, numbers, seconds=runtime.DIRECT_SECONDS)
        failure = calls.succeed(call, answer, duration_ms=round((time.monotonic() - started) * 1000))
    except runtime.RunFailed as problem:
        failure = {
            'no_answer': Call.Failure.UNAVAILABLE, 'time_limit': Call.Failure.TIME_LIMIT,
        }.get(str(problem), Call.Failure.MODEL_FAILED)
        calls.fail(call, failure)
    except shapes.ShapeError:
        failure = Call.Failure.BAD_ANSWER
        calls.fail(call, failure)
    except Exception:
        calls.fail(call, Call.Failure.LOST)
        raise
    if failure:
        raise _failed(call, failure)
    return Answered(call, answer)


@contextmanager
def _place():
    """One of the few places to wait for the runtime. When Redis is down there is none."""
    mine = secrets.token_hex(8)
    try:
        place = next(
            (
                name for name in (f'ai-cloud:waiting:{number}' for number in range(WAITING_AT_ONCE))
                if cache.add(name, mine, timeout=int(calls.LEASE.total_seconds()))
            ),
            None,
        )
    except CACHE_ERRORS as problem:
        logger.error('The places for AI calls cannot be counted: %s', type(problem).__name__)
        place = None
    if place is None:
        raise CallRefused(503, 'busy', 'The model is busy. Send the same call again.', retry_after=2)
    try:
        yield
    finally:
        try:
            if cache.get(place) == mine:
                cache.delete(place)
        except CACHE_ERRORS:
            pass  # It is free again when its time is over.
