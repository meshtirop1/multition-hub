"""
Prints how much memory the runtime needs. Runs on Linux as root, against the installed units:

    sudo .venv/bin/python -m model_runtime.measure_memory

"now" and "highest" are counted by the kernel for the whole unit, with the files that it read. "own" is what its
processes hold, where shared memory counts once. The unit starts again before each line, so "highest" belongs to it.
"""

from __future__ import annotations

import time
from pathlib import Path

from ml_pipelines.onnx_export import _encode_node_proto, _encode_tensor_proto
from ml_pipelines.table_order import model_bytes
from model_runtime import caller, limits
from model_runtime.check_process import TABLE_ORDER, checksum
from model_runtime.check_shut_in import SOCKET, UNIT, command, group_file, processes

MB = 1024 * 1024


def ask(message: dict, payload: bytes = b'') -> None:
    answer, _ = caller.ask(SOCKET, message, payload, seconds=120)
    if 'error' in answer:
        raise SystemExit(f'The runtime answered {answer}.')


def load(data: bytes) -> None:
    ask({'do': 'load', 'sha256': checksum(data)}, data)


def run(data: bytes, name: str, rows: int, columns: int) -> None:
    question = {
        'do': 'run', 'sha256': checksum(data), 'inputs': [[name, [rows, columns]]], 'max_rows': rows,
        'time_ms': limits.TIME_MS,
    }
    ask(question, caller.to_bytes(range(rows * columns)))


def wide_model(columns: int) -> bytes:
    return model_bytes(
        [_encode_node_proto('Mul', ['x', 'w'], ['y'], 'n')], [_encode_tensor_proto('w', [1, columns], [2.0] * columns)],
        {'x': ['row', columns]}, {'y': ['row', columns]},
    )


def big_model() -> bytes:
    size = limits.MODEL_BYTES // 4 - 1000
    return model_bytes(
        [_encode_node_proto('MatMul', ['x', 'w'], ['wide'], 'a'), _encode_node_proto('Identity', ['x'], ['y'], 'b')],
        [_encode_tensor_proto('w', [1, size], [0.0] * size)], {'x': ['row', 1]}, {'y': ['row', 1]},
    )


def measure(what: str, *steps) -> None:
    command('systemctl', 'restart', UNIT)
    for step in steps:
        step()
    time.sleep(2)  # A process that has just started is still loading.
    own = 0
    for pid in processes().values():
        lines = Path(f'/proc/{pid}/smaps_rollup').read_text().splitlines()
        own += next(int(line.split()[1]) for line in lines if line.startswith('Pss:'))
    now, highest = int(group_file('memory.current')), int(group_file('memory.peak'))
    print(f'MEMORY | {what:<58} | now {now / MB:6.0f} MB | highest {highest / MB:6.0f} MB | own {own / 1024:6.0f} MB')


def main() -> None:
    wide, big = wide_model(limits.NUMBERS // limits.ROWS), big_model()
    measure('started, no question yet', lambda: None)
    measure('idle, with ONNX Runtime loaded and no model', lambda: ask({'do': 'about'}))
    measure('idle, with the test model', lambda: load(TABLE_ORDER))
    measure(
        f'test model, biggest table ({limits.ROWS} rows)', lambda: load(TABLE_ORDER),
        lambda: run(TABLE_ORDER, 'rows', limits.ROWS, 2),
    )
    measure(
        f'made-up model, biggest input ({limits.NUMBERS} numbers)', lambda: load(wide),
        lambda: run(wide, 'x', limits.ROWS, limits.NUMBERS // limits.ROWS),
    )
    measure(f'made-up model, biggest file ({limits.MODEL_BYTES // MB} MB)', lambda: load(big))
    print('MEMORY | limit of the unit:', int(group_file('memory.max')) // MB, 'MB')


if __name__ == '__main__':
    main()
