"""One model file in ONNX Runtime. Only the child process imports this module."""

from __future__ import annotations

import hashlib
import hmac

import numpy
import onnxruntime

from model_runtime import limits
from model_runtime.onnx_file import Contents, Refused, look_through


class InputRefused(Exception):
    pass


def open_model(data: bytes, sha256: str) -> tuple[onnxruntime.InferenceSession, Contents]:
    """Checksum first, then what is in the file, and only then ONNX Runtime."""
    if not hmac.compare_digest(hashlib.sha256(data).hexdigest(), str(sha256)):
        raise Refused('The checksum does not belong to this file.')
    contents = look_through(data)
    options = onnxruntime.SessionOptions()
    options.intra_op_num_threads = options.inter_op_num_threads = 1
    options.enable_cpu_mem_arena = options.enable_mem_pattern = False
    options.graph_optimization_level = onnxruntime.GraphOptimizationLevel.ORT_DISABLE_ALL
    options.log_severity_level = 4
    options.add_session_config_entry('session.intra_op.allow_spinning', '0')
    options.add_session_config_entry('session.load_model_format', 'ONNX')
    try:
        return onnxruntime.InferenceSession(data, options, providers=['CPUExecutionProvider']), contents
    except Exception:  # noqa: BLE001 - The library has many kinds. Its text can quote the file, so it stays here.
        raise Refused('ONNX Runtime cannot open the model.') from None


def compare(contents: Contents, declared: dict) -> None:
    """The file must have exactly the inputs and outputs that were declared for it."""
    for side in ('inputs', 'outputs'):
        if getattr(contents, side) != declared.get(side):
            raise Refused(f'The {side} of the model are not the declared ones.')


def try_out(session, contents: Contents, rows: int) -> None:
    """One run with zeros and as many rows as a call may have."""
    inputs = {
        name: numpy.zeros([rows if size is None else size for size in shape], numpy.float32)
        for name, shape in contents.inputs.items()
    }
    answers = _run(session, contents, inputs)
    for name, shape in contents.outputs.items():
        if list(answers[name].shape) != [rows if size is None else size for size in shape]:
            raise Refused(f'The output "{name}" does not have the shape that the file names.')


def read_inputs(contents: Contents, shapes, data: bytes, max_rows) -> dict:
    """Numbers one after the other become tables. ``shapes`` is a list of [name, [rows, columns]]."""
    inputs, at, rows_seen = {}, 0, set()
    for name, shape in shapes:
        expected = contents.inputs.get(name)
        if expected is None or name in inputs or len(shape) != len(expected):
            raise InputRefused
        for size, wanted in zip(shape, expected, strict=True):
            if type(size) is not int or not 0 < size <= limits.NUMBERS or wanted not in (None, size):
                raise InputRefused
            if wanted is None:
                rows_seen.add(size)
        count = 1
        for size in shape:
            count *= size
        if count > limits.NUMBERS or at + count * 4 > len(data):
            raise InputRefused
        inputs[name] = numpy.frombuffer(data, '<f4', count, at).reshape(shape)
        at += count * 4
    if set(inputs) != set(contents.inputs) or at != len(data) or at > limits.NUMBERS * 4:
        raise InputRefused
    if type(max_rows) is not int or max(rows_seen, default=0) > min(max_rows, limits.ROWS):
        raise InputRefused
    if not all(numpy.isfinite(table).all() for table in inputs.values()):
        raise InputRefused
    return inputs


def run(session, contents: Contents, inputs: dict) -> tuple[list, bytes]:
    answers = _run(session, contents, inputs)
    if sum(table.size for table in answers.values()) > limits.NUMBERS:
        raise RuntimeError
    if not all(numpy.isfinite(table).all() for table in answers.values()):
        raise RuntimeError
    shapes = [[name, list(table.shape)] for name, table in answers.items()]
    return shapes, b''.join(table.astype('<f4').tobytes() for table in answers.values())


def _run(session, contents, inputs) -> dict:
    names = list(contents.outputs)
    return dict(zip(names, session.run(names, inputs), strict=True))
