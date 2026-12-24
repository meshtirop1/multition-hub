"""
The site's side of the model runtime (docs/MODEL_RUNTIME.md).

``inspect`` belongs in a background task. A web request may only use ``send`` with ``DIRECT_SECONDS``.

What the runtime says is checked here again, and only short words of our own reach the pages and the logs.
"""

from __future__ import annotations

import re
import time

from django.conf import settings

from ai_cloud import files, shapes
from ai_cloud.models import RuntimeCheck
from model_runtime import limits
from model_runtime.caller import NoAnswer, ask, from_bytes, milliseconds_to_wait, to_bytes

STAND_IN = 'stand-in'
WALLS = ('no_internet', 'no_sockets', 'no_writing', 'no_secrets', 'memory_limit')
DEVELOPMENT = re.compile(r'tcp:127\.0\.0\.1:(\d{1,5}):([\w-]+)')
# Opening a file and trying it, after the call that may be running now.
INSPECT_SECONDS = (2 * limits.OPEN_TIME_MS + limits.TIME_MS) / 1000
# While somebody waits for the page: the run itself, and everything together with the way there and back.
DIRECT_TIME_MS = 5_000
DIRECT_SECONDS = 6

NOT_SET_UP = 'No runtime for AI models is set up, so nobody has opened the file.'
SILENT = 'The runtime for AI models did not answer. Try again later.'
UNREADABLE = 'The stored file is missing or was changed.'
OPEN_WALLS = 'This runtime is not shut in, so no gate can rest on its answer.'
REASONS = {
    'memory_limit': 'The model needs more memory than it may use.',
    'time_limit': 'The model took too long.',
    'failed': 'The runtime could not open or run the model.',
    'stopped': 'The runtime ended while it had the model open.',
}


class RunFailed(Exception):
    """One run gave no answer that may be passed on. The text is a word of the runtime, or ``no_answer``."""


def _where() -> tuple[object, str]:
    """``(address, word)`` for the caller. The address is empty when no runtime is set up."""
    if settings.AI_RUNTIME.startswith('unix:/'):
        return settings.AI_RUNTIME.removeprefix('unix:'), ''
    if match := DEVELOPMENT.fullmatch(settings.AI_RUNTIME):
        return ('127.0.0.1', int(match[1])), match[2]
    return '', ''


def inspect(release) -> RuntimeCheck:
    """Let the runtime open the file and try it once. Returns the check without saving it."""
    outcome = RuntimeCheck.Outcome
    if settings.AI_RUNTIME == STAND_IN:
        return RuntimeCheck(release=release, outcome=outcome.STAND_IN)
    address, word = _where()
    if not address:
        return RuntimeCheck(release=release, outcome=outcome.NO_ANSWER, reason=NOT_SET_UP)
    question = {
        'do': 'inspect', 'sha256': release.sha256, 'max_rows': release.max_rows,
        'declared': {
            'inputs': shapes.tensors(release.input_shape), 'outputs': shapes.tensors(release.output_shape),
        },
    }
    try:
        answer, _ = ask(address, question, files.read(release), seconds=INSPECT_SECONDS, word=word)
    except files.CannotRead:
        return RuntimeCheck(release=release, outcome=outcome.REFUSED, reason=UNREADABLE)
    except NoAnswer:
        return RuntimeCheck(release=release, outcome=outcome.NO_ANSWER, reason=SILENT)
    if error := answer.get('error'):
        reason = str(answer.get('text') or '') if error == 'refused' else REASONS.get(error, SILENT)
        # Only what the model itself did counts against it.
        verdict = outcome.REFUSED if error == 'refused' or error in REASONS else outcome.NO_ANSWER
        return RuntimeCheck(release=release, outcome=verdict, reason=reason[:300])
    place = answer.get('place') if isinstance(answer.get('place'), dict) else {}
    place = {wall: place.get(wall) is True for wall in WALLS}
    if answer.get('sha256') != release.sha256:
        return RuntimeCheck(release=release, outcome=outcome.NO_ANSWER, reason=SILENT)
    return RuntimeCheck(
        release=release, outcome=outcome.OPENED, library=str(answer.get('library', ''))[:60], place=place,
        found=answer.get('found') or {}, is_shut_in=isinstance(address, str) and all(place.values()),
    )


def run(release, data) -> dict:
    """One run with the declared input. Raises ``ShapeError`` when the input or the answer does not fit."""
    return send(release, *shapes.encode(release.input_shape, data, release.max_rows))


def send(release, parts: list, numbers: list[float], *, seconds: float | None = None) -> dict:
    """
    One run with an input that ``shapes.encode`` made. ``seconds`` is the longest wait, all steps together.

    Raises ``RunFailed``, or ``ShapeError`` when the answer does not fit the declared output.
    """
    address, word = _where()
    if not address:
        raise RunFailed('no_answer')
    deadline = None if seconds is None else time.monotonic() + seconds
    time_ms = release.time_limit_ms if seconds is None else min(release.time_limit_ms, DIRECT_TIME_MS)

    def call(message: dict, payload: bytes, longest: float):
        left = longest if deadline is None else min(longest, deadline - time.monotonic())
        return ask(address, message, payload, seconds=left, word=word)

    question = {
        'do': 'run', 'sha256': release.sha256, 'inputs': parts, 'max_rows': release.max_rows, 'time_ms': time_ms,
    }
    data, wait = to_bytes(numbers), milliseconds_to_wait(time_ms)
    try:
        answer, payload = call(question, data, wait)
        if answer.get('error') == 'not_loaded':
            answer, payload = call({'do': 'load', 'sha256': release.sha256}, files.read(release), INSPECT_SECONDS)
            if 'error' not in answer:
                answer, payload = call(question, data, wait)
    except (NoAnswer, files.CannotRead) as problem:
        raise RunFailed('no_answer') from problem
    if 'error' in answer:
        raise RunFailed(str(answer['error'])[:40])
    if answer.get('sha256') != release.sha256:
        raise RunFailed('no_answer')
    return shapes.decode(release.output_shape, answer['outputs'], from_bytes(payload))
