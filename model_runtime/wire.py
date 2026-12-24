"""
One message: the length of the JSON part and of the bytes after it, then both.

The JSON part holds names, shapes and limits. The bytes are a model file, or numbers of the type float32 one after
the other. Nothing here can hold a Python object. The socket and the pipe between the two processes of the
runtime use the same form.
"""

from __future__ import annotations

import json
import struct

from model_runtime import limits

_LENGTHS = struct.Struct('>II')


class BadMessage(Exception):
    pass


def pack_head(message: dict, payload_length: int) -> bytes:
    header = json.dumps(message, separators=(',', ':'), allow_nan=False).encode()
    _check(len(header), payload_length)
    return _LENGTHS.pack(len(header), payload_length) + header


def pack(message: dict, payload: bytes = b'') -> bytes:
    return pack_head(message, len(payload)) + payload


def read_head(read_exactly) -> tuple[dict, int]:
    """The JSON part and the number of bytes that follow. ``read_exactly(count)`` returns that many or raises."""
    header_length, payload_length = _LENGTHS.unpack(read_exactly(_LENGTHS.size))
    _check(header_length, payload_length)
    try:
        message = json.loads(read_exactly(header_length))
    except (ValueError, RecursionError):
        raise BadMessage('The message is not valid JSON.') from None
    if not isinstance(message, dict):
        raise BadMessage('The message is not an object.')
    return message, payload_length


def read(read_exactly) -> tuple[dict, bytes]:
    message, payload_length = read_head(read_exactly)
    return message, read_exactly(payload_length)


def from_file(stream):
    """A ``read_exactly`` for a pipe."""

    def read_exactly(count: int) -> bytes:
        data = stream.read(count)
        if len(data) != count:
            raise EOFError
        return data

    return read_exactly


def from_socket(connection, before_waiting=lambda: None):
    """A ``read_exactly`` for a socket. ``before_waiting`` may raise when it took too long."""

    def read_exactly(count: int) -> bytes:
        data = bytearray()
        while len(data) < count:
            before_waiting()
            part = connection.recv(min(count - len(data), 1 << 20))
            if not part:
                raise EOFError
            data += part
        return bytes(data)

    return read_exactly


def _check(header_length: int, payload_length: int) -> None:
    if header_length > limits.HEADER_BYTES or payload_length > limits.MODEL_BYTES:
        raise BadMessage('The message is too big.')
