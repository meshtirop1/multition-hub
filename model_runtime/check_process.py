"""
The real thing: starts ``python -m model_runtime`` and asks it questions. Run inside the environment of this package:

    .venv/bin/python -m unittest model_runtime.check_process

Set MODEL_RUNTIME_SOCKET to ask a runtime that systemd started instead.
"""

from __future__ import annotations

import hashlib
import os
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path

from ml_pipelines.onnx_export import _encode_node_proto, _encode_tensor_proto
from ml_pipelines.table_order import build_table_order, model_bytes
from model_runtime import caller, limits

FOLDER = Path(__file__).resolve().parent.parent
TABLE_ORDER = build_table_order()
DECLARED = {'inputs': {'rows': [None, 2]}, 'outputs': {'order': [None, 2]}}


def checksum(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def slow_model(size: int = 1000, steps: int = 400) -> bytes:
    """Multiplies big tables again and again. Nothing in the file looks wrong."""
    column = _encode_tensor_proto('column', [size, 1], [1e-3] * size)
    row = _encode_tensor_proto('row', [1, size], [1e-3] * size)
    nodes = [_encode_node_proto('MatMul', ['column', 'row'], ['t0'], 'start')]
    nodes += [_encode_node_proto('MatMul', [f't{n}', 't0'], [f't{n + 1}'], f'n{n}') for n in range(steps)]
    nodes += [
        _encode_node_proto('MatMul', [f't{steps}', 'column'], ['sum'], 'sum'),
        _encode_node_proto('MatMul', ['row', 'sum'], ['one'], 'one'), _encode_node_proto('Add', ['x', 'one'], ['y'], 'y'),
    ]
    return model_bytes(nodes, [column, row], {'x': ['row', 1]}, {'y': ['row', 1]})


def greedy_model(size: int = 23_000) -> bytes:
    """Two hundred kilobytes that make a table of 2 GB: a column times a row."""
    column = _encode_tensor_proto('column', [size, 1], [1.0] * size)
    row = _encode_tensor_proto('row', [1, size], [1.0] * size)
    nodes = [
        _encode_node_proto('MatMul', ['column', 'row'], ['big'], 'big'),
        _encode_node_proto('MatMul', ['big', 'column'], ['sum'], 'sum'),
        _encode_node_proto('MatMul', ['row', 'sum'], ['one'], 'one'), _encode_node_proto('Add', ['x', 'one'], ['y'], 'y'),
    ]
    return model_bytes(nodes, [column, row], {'x': ['row', 1]}, {'y': ['row', 1]})


ONE_COLUMN = {'inputs': {'x': [None, 1]}, 'outputs': {'y': [None, 1]}}


class RuntimeCase(unittest.TestCase):
    """Starts one runtime for the whole class, or uses the one that MODEL_RUNTIME_SOCKET names."""

    @classmethod
    def setUpClass(cls):
        cls.word, cls.process = '', None
        if path := os.environ.get('MODEL_RUNTIME_SOCKET'):
            cls.address = path
            return
        cls.process = subprocess.Popen(
            [sys.executable, '-m', 'model_runtime', '--development'], cwd=FOLDER, stdout=subprocess.PIPE, text=True,
        )
        cls.first_line = cls.process.stdout.readline()
        _, host, port, cls.word = cls.process.stdout.readline().strip().split(':')
        cls.address = (host, int(port))

    @classmethod
    def tearDownClass(cls):
        if cls.process:
            cls.process.kill()
            cls.process.wait()
            cls.process.stdout.close()

    def ask(self, message: dict, payload: bytes = b'', seconds: float = 60) -> tuple[dict, bytes]:
        return caller.ask(self.address, message, payload, seconds=seconds, word=self.word)

    def inspect(self, data: bytes, declared=None, max_rows: int = 10, **changes) -> dict:
        question = {
            'do': 'inspect', 'sha256': checksum(data), 'declared': declared or DECLARED, 'max_rows': max_rows, **changes
        }
        return self.ask(question, data)[0]

    def load(self, data: bytes) -> dict:
        return self.ask({'do': 'load', 'sha256': checksum(data)}, data)[0]

    def run_model(self, data: bytes, rows, name: str = 'rows', **changes) -> tuple[dict, list[float]]:
        columns = len(rows[0])
        question = {
            'do': 'run', 'sha256': checksum(data), 'inputs': [[name, [len(rows), columns]]], 'max_rows': limits.ROWS,
            'time_ms': 20_000, **changes,
        }
        answer, numbers = self.ask(question, caller.to_bytes(number for row in rows for number in row))
        return answer, caller.from_bytes(numbers)


class RunTests(RuntimeCase):
    def test_it_orders_the_table(self):
        self.assertEqual(self.load(TABLE_ORDER)['sha256'], checksum(TABLE_ORDER))
        answer, numbers = self.run_model(TABLE_ORDER, [[1, 1], [10, 0], [0, 10], [10, 0]])
        self.assertEqual((answer['sha256'], answer['outputs']), (checksum(TABLE_ORDER), [['order', [4, 2]]]))
        self.assertEqual(numbers[0::2], [4, 1, 3, 1])
        for found, expected in zip(numbers[1::2], (1, 7, 3, 7), strict=True):
            self.assertAlmostEqual(found, expected, places=5)

    def test_the_biggest_table(self):
        self.load(TABLE_ORDER)
        answer, numbers = self.run_model(TABLE_ORDER, [[n, 0] for n in range(limits.ROWS)])
        self.assertNotIn('error', answer)
        self.assertEqual(numbers[0::2], [limits.ROWS - n for n in range(limits.ROWS)])

    def test_a_run_names_the_exact_file(self):
        self.load(TABLE_ORDER)
        answer, _ = self.run_model(TABLE_ORDER, [[1, 1]], sha256='0' * 64)
        self.assertEqual(answer['error'], 'not_loaded')

    def test_inputs_that_do_not_fit(self):
        self.load(TABLE_ORDER)
        for name, changes in {
            'other name': {'inputs': [['other', [1, 2]]]}, 'other columns': {'inputs': [['rows', [2, 1]]]},
            'less numbers than named': {'inputs': [['rows', [5, 2]]]}, 'too many rows': {'max_rows': 0},
            'none': {'inputs': []}, 'twice': {'inputs': [['rows', [1, 2]], ['rows', [1, 2]]]},
            'negative': {'inputs': [['rows', [-1, 2]]]}, 'huge': {'inputs': [['rows', [1 << 60, 2]]]},
        }.items():
            with self.subTest(case=name):
                self.assertEqual(self.run_model(TABLE_ORDER, [[1, 1]], **changes)[0]['error'], 'input_refused')
        for number in (float('nan'), float('inf')):
            self.assertEqual(self.run_model(TABLE_ORDER, [[number, 1]])[0]['error'], 'input_refused')
        self.assertEqual(self.run_model(TABLE_ORDER, [[1, 1]] * (limits.ROWS + 1), max_rows=10**6)[0]['error'], 'input_refused')

    def test_a_question_that_makes_no_sense(self):
        self.assertEqual(self.ask({'do': 'exec'})[0]['error'], 'bad_message')
        self.assertEqual(self.ask({'do': 'run', 'time_ms': 'x'})[0]['error'], 'bad_message')
        self.assertEqual(self.ask({'do': 'load'})[0]['error'], 'failed')


class InspectTests(RuntimeCase):
    def test_a_good_file(self):
        answer = self.inspect(TABLE_ORDER)
        self.assertNotIn('error', answer)
        self.assertEqual(answer['found']['steps'], 10)
        self.assertRegex(answer['library'], r'^ONNX Runtime 1\.')
        self.assertIn('place', answer)

    def test_an_unknown_file_never_shares_a_process_with_a_call(self):
        self.load(TABLE_ORDER)
        self.inspect(TABLE_ORDER)
        self.assertEqual(self.run_model(TABLE_ORDER, [[1, 1]])[0]['error'], 'not_loaded')

    def test_files_that_are_refused(self):
        self.assertIn('checksum', self.inspect(TABLE_ORDER, sha256='0' * 64)['text'])
        self.assertIn('not the declared ones', self.inspect(TABLE_ORDER, {**DECLARED, 'inputs': {'rows': [None, 3]}})['text'])
        self.assertIn('not the declared ones', self.inspect(TABLE_ORDER, {**DECLARED, 'outputs': {'other': [None, 2]}})['text'])
        self.assertEqual(self.inspect(b'\x80\x04K\x01.')['error'], 'refused')
        broken = model_bytes([_encode_node_proto('Relu', ['nothing'], ['y'], 'n')], [], {'x': ['r', 1]}, {'y': ['r', 1]})
        self.assertEqual(self.inspect(broken, ONE_COLUMN)['text'], 'ONNX Runtime cannot open the model.')
        lying = model_bytes([_encode_node_proto('Transpose', ['x'], ['y'], 'n')], [], {'x': ['r', 1]}, {'y': ['s', 1]})
        self.assertEqual(self.inspect(lying, ONE_COLUMN)['error'], 'refused')

    def test_the_biggest_file(self):
        size = limits.MODEL_BYTES // 4 - 1000
        tensor = _encode_tensor_proto('w', [1, size], [0.0] * size)
        nodes = [_encode_node_proto('MatMul', ['x', 'w'], ['wide'], 'a'), _encode_node_proto('Identity', ['x'], ['y'], 'b')]
        data = model_bytes(nodes, [tensor], {'x': ['row', 1]}, {'y': ['row', 1]})
        self.assertLess(len(data), limits.MODEL_BYTES)
        self.assertNotIn('error', self.load(data))


class TimeAndDeathTests(RuntimeCase):
    def test_the_time_limit(self):
        data = slow_model()
        self.assertNotIn('error', self.load(data))
        started = time.monotonic()
        answer, _ = self.run_model(data, [[1]], 'x', time_ms=300)
        self.assertEqual(answer['error'], 'time_limit')
        self.assertLess(time.monotonic() - started, 5)
        self.load(TABLE_ORDER)  # A new process took over.
        self.assertNotIn('error', self.run_model(TABLE_ORDER, [[1, 1]])[0])

    def test_calls_wait_for_each_other(self):
        self.load(TABLE_ORDER)
        answers = []
        threads = [
            threading.Thread(target=lambda: answers.append(self.run_model(TABLE_ORDER, [[1, 1]])[0])) for _ in range(6)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual([answer.get('error') for answer in answers], [None] * 6)

    def test_a_caller_that_leaves_in_the_middle_of_a_file(self):
        import socket

        from model_runtime import wire

        family = socket.AF_INET if isinstance(self.address, tuple) else socket.AF_UNIX
        with socket.socket(family, socket.SOCK_STREAM) as connection:
            connection.connect(self.address)
            head = {'do': 'load', 'sha256': checksum(TABLE_ORDER), 'word': self.word}
            connection.sendall(wire.pack_head(head, len(TABLE_ORDER)) + TABLE_ORDER[:50])
        self.assertNotIn('error', self.ask({'do': 'about'})[0])


@unittest.skipIf(os.environ.get('MODEL_RUNTIME_SOCKET'), 'Only for a runtime that this file starts.')
class DevelopmentTests(RuntimeCase):
    def test_it_says_that_nothing_shuts_it_in(self):
        self.assertIn('NOT shut in', self.first_line)

    def test_the_word(self):
        for word in ('', 'wrong'):
            with self.subTest(word=word), self.assertRaises(caller.NoAnswer):
                caller.ask(self.address, {'do': 'about'}, seconds=5, word=word)
        self.assertNotIn('error', self.ask({'do': 'about'})[0])


if __name__ == '__main__':
    unittest.main()
