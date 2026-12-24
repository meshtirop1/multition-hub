"""
Takes one call at a time and passes it on to the child process.

The parent never opens a model file. ONNX Runtime has no time limit, so the parent keeps the clock: when the time
is up it ends the child, says so, and starts a new one for the next call.
"""

from __future__ import annotations

import hmac
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

from model_runtime import limits, wire

ACTIONS = ('about', 'inspect', 'load', 'run')
FOLDER = Path(__file__).resolve().parent.parent
PART = 1 << 20


class Child:
    def __init__(self):
        # A list of its own, so nothing from outside gets in. The official builds send usage data unless told not to.
        settings = {'ORT_DISABLE_TELEMETRY': '1', 'PYTHONDONTWRITEBYTECODE': '1', 'LANG': 'C.UTF-8'}
        if os.name == 'nt':
            settings['SYSTEMROOT'] = os.environ['SYSTEMROOT']  # Python does not start without it.
        self.process = subprocess.Popen(
            [sys.executable, '-s', '-m', 'model_runtime.child'], cwd=FOLDER, env=settings,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        )
        self.is_late = False
        self._read = wire.from_file(self.process.stdout)
        with self.time_limit(limits.OPEN_TIME_MS):
            wire.read(self._read)

    def time_limit(self, milliseconds: int):
        return _Clock(self, milliseconds / 1000)

    def ask(self, question: dict, payload_length: int, read_payload) -> tuple[dict, bytes]:
        """The model file goes through in parts, so that the parent never holds all of it."""
        self.process.stdin.write(wire.pack_head(question, payload_length))
        while payload_length:
            part = read_payload(min(PART, payload_length))
            self.process.stdin.write(part)
            payload_length -= len(part)
        self.process.stdin.flush()
        return wire.read(self._read)

    def end(self) -> None:
        self.process.kill()
        self.process.wait()
        for stream in (self.process.stdin, self.process.stdout):
            try:
                stream.close()
            except OSError:
                pass  # Something was still waiting to be written.


class _Clock:
    """Ends the child when the time is up. The parent then finds the pipe closed."""

    def __init__(self, child: Child, seconds: float):
        self.child, self.timer = child, threading.Timer(seconds, self._ring)
        self.timer.daemon = True

    def _ring(self) -> None:
        self.child.is_late = True
        self.child.process.kill()

    def __enter__(self):
        self.timer.start()

    def __exit__(self, *problem):
        self.timer.cancel()


class CallerGone(Exception):
    pass


class Parent:
    def __init__(self, listener, place: dict, word: str = ''):
        self.listener, self.place, self.word = listener, place, word
        self.child: Child | None = None

    def serve(self) -> None:
        while True:
            connection, _ = self.listener.accept()
            with connection:
                try:
                    self.take_call(connection)
                except (CallerGone, OSError):
                    pass  # The caller went away. The next one is served.

    def take_call(self, connection) -> None:
        connection.settimeout(limits.RECEIVE_SECONDS)
        deadline = time.monotonic() + limits.RECEIVE_SECONDS

        def in_time() -> None:
            if time.monotonic() > deadline:
                raise CallerGone

        receive = wire.from_socket(connection, in_time)

        def receive_or_leave(count: int) -> bytes:
            try:
                return receive(count)
            except (EOFError, OSError):
                raise CallerGone from None

        try:
            question, payload_length = wire.read_head(receive_or_leave)
            answer, payload = self.answer(question, payload_length, receive_or_leave)
        except wire.BadMessage:
            answer, payload = {'error': 'bad_message'}, b''
        connection.sendall(wire.pack(answer, payload))

    def answer(self, question: dict, payload_length: int, receive) -> tuple[dict, bytes]:
        if not hmac.compare_digest(str(question.pop('word', '')).encode(), self.word.encode()):
            raise CallerGone
        action = question.get('do')
        milliseconds = question.get('time_ms', limits.OPEN_TIME_MS)
        if action not in ACTIONS or type(milliseconds) is not int or milliseconds < 1:
            raise wire.BadMessage
        if action != 'run':
            milliseconds = limits.OPEN_TIME_MS + limits.RECEIVE_SECONDS * 1000  # The file is received meanwhile.
        if action == 'inspect':
            self.drop_child()
        try:
            answer, payload = self.ask(question, payload_length, receive, min(milliseconds, limits.TIME_MS))
        except BaseException:
            self.drop_child()  # It may wait for the rest of a message.
            raise
        if action == 'inspect' or 'error' in answer and answer['error'] in ('time_limit', 'stopped'):
            self.drop_child()  # A process that opened an unknown file never sees the input of a client.
        if action in ('about', 'inspect'):
            answer['place'] = self.place
        return answer, payload

    def ask(self, question, payload_length, receive, milliseconds) -> tuple[dict, bytes]:
        if self.child is None or self.child.process.poll() is not None:
            self.drop_child()
            try:
                self.child = Child()
            except (EOFError, OSError):
                return {'error': 'stopped'}, b''
        child = self.child
        try:
            with child.time_limit(milliseconds):
                return child.ask(question, payload_length, receive)
        except (EOFError, OSError):
            return {'error': 'time_limit' if child.is_late else 'stopped'}, b''

    def drop_child(self) -> None:
        if self.child is not None:
            self.child.end()
            self.child = None
