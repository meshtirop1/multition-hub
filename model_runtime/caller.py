"""The other end of the socket. The site uses it, and so do the checks of this package. Needs only Python."""

from __future__ import annotations

import socket
import struct
import time

from model_runtime import limits, wire


class NoAnswer(Exception):
    """Nobody listens there, or the answer took too long."""


def ask(address, message: dict, payload: bytes = b'', *, seconds: float, word: str = '') -> tuple[dict, bytes]:
    """
    One question, one answer. ``address`` is a path, or (host, port) on a developer's computer.

    ``seconds`` covers everything, also the wait while another call is running.
    """
    deadline = time.monotonic() + seconds

    def set_time_left() -> None:
        left = deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError
        connection.settimeout(left)

    family = socket.AF_INET if isinstance(address, tuple) else socket.AF_UNIX
    try:
        with socket.socket(family, socket.SOCK_STREAM) as connection:
            set_time_left()
            connection.connect(address)
            connection.sendall(wire.pack({**message, 'word': word} if word else message, payload))
            return wire.read(wire.from_socket(connection, set_time_left))
    except (OSError, EOFError, wire.BadMessage) as problem:
        raise NoAnswer from problem


def to_bytes(numbers) -> bytes:
    numbers = list(numbers)
    return struct.pack(f'<{len(numbers)}f', *numbers)


def from_bytes(data: bytes) -> list[float]:
    return list(struct.unpack(f'<{len(data) // 4}f', data))


def milliseconds_to_wait(time_limit_ms: int) -> float:
    """How long to wait for a run: its own limit, and a start of the child process before it."""
    return (time_limit_ms + limits.OPEN_TIME_MS) / 1000
