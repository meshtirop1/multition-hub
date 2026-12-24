"""
TEST ONLY: order a small table by a formula.

A model file for trying out the machinery. It is not medical, learned from no data and must never be sold or used
for a decision. Each row has two numbers, "first" and "second":

    score    = 0.7 * first + 0.3 * second
    position = 1 + how many rows have a higher score

Rows with the same score share a position. The file is written with the ONNX writer of ``ml_pipelines``.
"""

from __future__ import annotations

from ml_pipelines.onnx_export import (
    _encode_node_proto,
    _encode_tensor_proto,
    _encode_value_info_proto,
    _field_bytes,
    _field_str,
    _field_varint,
)

NAME = 'TEST ONLY: order a small table by a formula'
FORMULA = 'score = 0.7 * first + 0.3 * second; position = 1 + how many rows have a higher score'
WEIGHTS = (0.7, 0.3)
FLOAT = 1


def model_bytes(nodes: list[bytes], tensors: list[bytes], inputs: dict, outputs: dict, name: str = NAME) -> bytes:
    """An ONNX file (format 8, operators 13) with these parts. Inputs and outputs are {name: shape}."""
    graph = b''.join(_field_bytes(1, node) for node in nodes) + _field_str(2, 'graph')
    graph += b''.join(_field_bytes(5, tensor) for tensor in tensors)
    for number, values in ((11, inputs), (12, outputs)):
        graph += b''.join(
            _field_bytes(number, _encode_value_info_proto(key, FLOAT, shape)) for key, shape in values.items()
        )
    operators = _field_str(1, '') + _field_varint(2, 13)
    return _field_varint(1, 8) + _field_str(6, name) + _field_bytes(7, graph) + _field_bytes(8, operators)


def whole_number_setting(name: str, value: int) -> bytes:
    """A setting of a node, such as ``axis=1``. The export writer needs none, so it is made here."""
    return _field_bytes(5, _field_str(1, name) + _field_varint(3, value) + _field_varint(20, 2))


def build_table_order() -> bytes:
    nodes = [
        _encode_node_proto('MatMul', ['rows', 'weights'], ['score'], 'score'),
        # Compare each score with each other one: 1 where the other one is higher, else 0.
        _encode_node_proto('Transpose', ['score'], ['others'], 'others'),
        _encode_node_proto('Sub', ['others', 'score'], ['difference'], 'difference'),
        _encode_node_proto('Sign', ['difference'], ['direction'], 'direction'),
        _encode_node_proto('Relu', ['direction'], ['is_higher'], 'is_higher'),
        # A column of ones as long as the table, to add them up: e to the power of 0.
        _encode_node_proto('Sub', ['score', 'score'], ['zeros'], 'zeros'),
        _encode_node_proto('Exp', ['zeros'], ['ones'], 'ones'),
        _encode_node_proto('MatMul', ['is_higher', 'ones'], ['higher_rows'], 'higher_rows'),
        _encode_node_proto('Add', ['higher_rows', 'one'], ['position'], 'position'),
        _encode_node_proto('Concat', ['position', 'score'], ['order'], 'order') + whole_number_setting('axis', 1),
    ]
    tensors = [_encode_tensor_proto('weights', [2, 1], list(WEIGHTS)), _encode_tensor_proto('one', [1, 1], [1.0])]
    return model_bytes(nodes, tensors, {'rows': ['row', 2]}, {'order': ['row', 2]})
