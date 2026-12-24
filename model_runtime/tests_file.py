"""What a model file may contain. Needs nothing but Python, so the tests of the site run these too."""

from __future__ import annotations

import struct
import unittest
from unittest import mock

from ml_pipelines.onnx_export import (
    _encode_node_proto,
    _encode_tensor_proto,
    _encode_value_info_proto,
    _field_bytes,
    _field_str,
    _field_varint,
    build_onnx_model_bytes,
)
from ml_pipelines.table_order import build_table_order, model_bytes
from ml_pipelines.trainer import TrainedLogisticModel
from model_runtime import limits, wire
from model_runtime.onnx_file import Refused, look_through


def small(*, nodes=None, tensors=(), inputs=None, outputs=None) -> bytes:
    return model_bytes(
        nodes or [_encode_node_proto('Relu', ['x'], ['y'], 'n')], list(tensors), inputs or {'x': ['row', 2]},
        outputs or {'y': ['row', 2]},
    )


class LookThroughTests(unittest.TestCase):
    def refused(self, data: bytes, words: str) -> None:
        with self.assertRaises(Refused) as caught:
            look_through(data)
        self.assertIn(words, str(caught.exception))

    def test_the_test_model(self):
        contents = look_through(build_table_order())
        self.assertEqual(contents.inputs, {'rows': [None, 2]})
        self.assertEqual(contents.outputs, {'order': [None, 2]})
        self.assertEqual(
            contents.operators, ['Add', 'Concat', 'Exp', 'MatMul', 'Relu', 'Sign', 'Sub', 'Transpose']
        )
        self.assertEqual((contents.nodes, contents.tensors), (10, 2))

    def test_files_of_the_pipeline(self):
        model = mock.create_autospec(TrainedLogisticModel, instance=True)
        model.configure_mock(
            feature_names=['a', 'b'], feature_means=[0, 0], feature_stds=[1, 1], weights=[1, 1], bias=0,
            calibration_temperature=1, model_id='m', version='1',
        )
        self.assertEqual(look_through(build_onnx_model_bytes(model)).inputs, {'features': [None, 2]})

    def test_other_kinds_of_files(self):
        for name, data in {
            'pickle': b'\x80\x04\x95\x15\0\0\0\0\0\0\0}\x94\x8c\x07weights\x94]\x94G?\xf0\0\0\0\0\0\0a.', 'zip or pt': b'PK\x03\x04' + b'\0' * 60,
            'h5': b'\x89HDF\r\n\x1a\n' + b'\0' * 60, 'script': b'import os\nos.system("id")\n',
            'ort': b'\x18\0\0\0ORTM' + b'\0' * 60, 'cut off': build_table_order()[:-7], 'zeros': b'\0' * 100,
        }.items():
            with self.subTest(kind=name), self.assertRaises(Refused):
                look_through(data)
        self.refused(b'', 'empty')

    def test_every_cut_is_refused_and_not_a_crash(self):
        whole = build_table_order()
        for length in range(len(whole)):
            with self.subTest(length=length), self.assertRaises(Refused):
                look_through(whole[:length])

    def test_changed_bytes_never_crash_the_reader(self):
        whole = build_table_order()
        for at in range(len(whole)):
            for value in (0x00, 0x7F, 0xFF):
                try:
                    look_through(whole[:at] + bytes([value]) + whole[at + 1:])
                except Refused:
                    pass

    def test_operators(self):
        for operator in ('Loop', 'If', 'Scan', 'ConstantOfShape', 'Tile', 'Expand', 'Range', 'MyOwn'):
            with self.subTest(operator=operator):
                self.refused(small(nodes=[_encode_node_proto(operator, ['x'], ['y'], 'n')]), f'"{operator}" is not')
        own = _encode_node_proto('Relu', ['x'], ['y'], 'n') + _field_str(7, 'com.example')
        self.refused(small(nodes=[own]), 'not from the ONNX standard')
        self.refused(small() + _field_bytes(8, _field_str(1, 'com.example') + _field_varint(2, 1)), 'exactly one set')

    def test_an_inner_graph_or_a_tensor_in_a_setting(self):
        for number in (5, 6, 10, 11):
            with self.subTest(number=number):
                node = _encode_node_proto('Relu', ['x'], ['y'], 'n') + _field_bytes(
                    5, _field_str(1, 'body') + _field_bytes(number, b'')
                )
                self.refused(small(nodes=[node]), f'number {number} in "attribute"')

    def test_data_in_another_file(self):
        place = _field_bytes(13, _field_str(1, 'location') + _field_str(2, '../../etc/passwd')) + _field_varint(14, 1)
        self.refused(small(tensors=[_encode_tensor_proto('w', [1], [1.0]) + place]), 'number 13 in "tensor"')

    def test_functions_and_training_parts(self):
        for number in (20, 25):
            self.refused(small() + _field_bytes(number, b''), f'number {number} in "model"')

    def test_a_part_that_comes_twice(self):
        self.refused(small() + _field_bytes(7, b''), 'twice')

    def test_sizes_that_do_not_fit_the_data(self):
        def tensor(dims, data=b'\0' * 4, kind=1):
            return b''.join(_field_varint(1, size) for size in dims) + _field_varint(2, kind) + _field_str(
                8, 'w') + _field_bytes(9, data)

        self.refused(small(tensors=[tensor([1 << 40])]), 'size that is not allowed')
        self.refused(small(tensors=[tensor([1 << 20, 1 << 20])]), 'does not have the size')
        self.refused(small(tensors=[tensor([-1])]), 'size that is not allowed')
        self.refused(small(tensors=[tensor([0])]), 'size that is not allowed')
        self.refused(small(tensors=[tensor([1] * (limits.DIMENSIONS + 1))]), 'too many dimensions')
        self.refused(small(tensors=[tensor([1], kind=8)]), 'type that is not allowed')

    def test_counts(self):
        node = _encode_node_proto('Relu', ['x'], ['y'], 'n')
        self.refused(small(nodes=[node] * (limits.NODES + 1)), 'too many steps')
        tensors = [_encode_tensor_proto(f'w{n}', [1], [1.0]) for n in range(limits.TENSORS + 1)]
        self.refused(small(tensors=tensors), 'too many tables of numbers')
        many = [f'x{n}' for n in range(limits.PORTS + 1)]
        self.refused(small(nodes=[_encode_node_proto('Concat', many, ['y'], 'n')]), 'inputs of one step')
        self.refused(small(inputs={name: [1] for name in many}), 'too many inputs')
        long = 'n' * (limits.NAME_LENGTH + 1)
        self.refused(small(nodes=[_encode_node_proto('Relu', ['x'], ['y'], long)]), 'name in the file is too long')
        self.refused(small() + _field_str(2, 't' * (limits.TEXT_LENGTH + 1)), 'text in the file is too long')
        with mock.patch.object(limits, 'NAMES', 5):
            self.refused(build_table_order(), 'too many names')
        with mock.patch.object(limits, 'FIELDS', 50):
            self.refused(build_table_order(), 'too many parts')
        with mock.patch.object(limits, 'MODEL_BYTES', 100):
            self.refused(build_table_order(), 'bigger than')

    def test_names_that_cannot_be_shown(self):
        for name in ('a\nb', '\x1b[31m', 'caf\u00e9'):
            with self.subTest(name=name):
                self.refused(small(nodes=[_encode_node_proto('Relu', ['x'], ['y'], name)]), 'not allowed')

    def test_shapes(self):
        self.refused(small(inputs={'x': ['row', 'column']}), 'Only the number of rows')
        self.refused(small(inputs={'x': ['row', limits.NUMBERS + 1]}), 'shape of "x"')
        whole = _encode_value_info_proto('x', 7, ['row', 2])
        self.refused(small().replace(_encode_value_info_proto('x', 1, ['row', 2]), whole), 'float32')

    def test_versions(self):
        self.refused(_field_varint(1, 99) + small()[2:], 'version of the file format')


class WireTests(unittest.TestCase):
    def read(self, data: bytes):
        import io

        return wire.read(wire.from_file(io.BytesIO(data)))

    def test_there_and_back(self):
        self.assertEqual(self.read(wire.pack({'do': 'run'}, b'123')), ({'do': 'run'}, b'123'))

    def test_what_is_not_a_message(self):
        head = struct.Struct('>II').pack
        for data in (
            head(limits.HEADER_BYTES + 1, 0), head(2, limits.MODEL_BYTES + 1), head(2, 0) + b'[]', head(2, 0) + b'{x',
            head(60_000, 0) + b'[' * 60_000,
        ):
            with self.subTest(data=data[:12]), self.assertRaises(wire.BadMessage):
                self.read(data)
        with self.assertRaises(EOFError):
            self.read(head(10, 0) + b'{}')
        with self.assertRaises(wire.BadMessage):
            wire.pack({'x': 'a' * limits.HEADER_BYTES})


if __name__ == '__main__':
    unittest.main()
