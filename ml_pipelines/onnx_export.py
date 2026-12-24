"""
Pure-Python Standards-Compliant ONNX Binary Protobuf Exporter (ONNX IR v8 / Opset 13).

Exports a trained standardized & temperature-calibrated logistic model into a genuine `.onnx`
binary `ModelProto` implementing:
    input (float32 [N, D]) -> Sub(mean) -> Div(std) -> MatMul(W) -> Add(b) -> Div(T) -> Sigmoid -> probability (float32 [N, 1])

Requires zero external ML libraries so exports are 100% deterministic and reproducible across
CI, Windows, Linux, and ARM64 hospital edge devices, and loadable by ONNX Runtime.
"""

from __future__ import annotations

import hashlib
import struct
from pathlib import Path

from ml_pipelines.trainer import TrainedLogisticModel


# Protobuf wire types
_WT_VARINT = 0
_WT_LEN = 2
_WT_FLOAT = 5


def _encode_varint(value: int) -> bytes:
    out = bytearray()
    v = int(value)
    if v < 0:
        v += 1 << 64
    while True:
        byte = v & 0x7F
        v >>= 7
        if v:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            break
    return bytes(out)


def _tag(field_number: int, wire_type: int) -> bytes:
    return _encode_varint((field_number << 3) | wire_type)


def _field_varint(field_number: int, value: int) -> bytes:
    return _tag(field_number, _WT_VARINT) + _encode_varint(value)


def _field_bytes(field_number: int, data: bytes) -> bytes:
    return _tag(field_number, _WT_LEN) + _encode_varint(len(data)) + data


def _field_str(field_number: int, text: str) -> bytes:
    return _field_bytes(field_number, text.encode('utf-8'))


def _encode_tensor_proto(name: str, dims: list[int], values: list[float]) -> bytes:
    """Encode ONNX TensorProto (data_type=1 FLOAT, raw_data little-endian float32)."""
    buf = bytearray()
    for d in dims:
        buf += _field_varint(1, d)  # dims
    buf += _field_varint(2, 1)  # data_type = FLOAT (1)
    buf += _field_str(8, name)  # name
    raw_floats = struct.pack(f'<{len(values)}f', *[float(v) for v in values])
    buf += _field_bytes(9, raw_floats)  # raw_data
    return bytes(buf)


def _encode_value_info_proto(name: str, elem_type: int, dims: list[int | str]) -> bytes:
    """Encode ONNX ValueInfoProto with TensorTypeProto shape."""
    shape_buf = bytearray()
    for d in dims:
        dim_buf = _field_str(2, d) if isinstance(d, str) else _field_varint(1, int(d))
        shape_buf += _field_bytes(1, dim_buf)  # TensorShapeProto.dim
    tensor_type = _field_varint(1, elem_type) + _field_bytes(2, bytes(shape_buf))
    type_proto = _field_bytes(1, tensor_type)  # TypeProto.tensor_type
    return _field_str(1, name) + _field_bytes(2, type_proto)


def _encode_node_proto(op_type: str, inputs: list[str], outputs: list[str], name: str) -> bytes:
    buf = bytearray()
    for inp in inputs:
        buf += _field_str(1, inp)
    for out in outputs:
        buf += _field_str(2, out)
    buf += _field_str(3, name)
    buf += _field_str(4, op_type)
    return bytes(buf)


def build_onnx_model_bytes(model: TrainedLogisticModel) -> bytes:
    """Serialize a TrainedLogisticModel into a valid ONNX IR v8 / Opset 13 ModelProto byte stream."""
    d = len(model.feature_names)

    nodes = [
        _encode_node_proto('Sub', ['features', 'feature_means'], ['centered'], 'standardize_sub'),
        _encode_node_proto('Div', ['centered', 'feature_stds'], ['normalized'], 'standardize_div'),
        _encode_node_proto('MatMul', ['normalized', 'weights'], ['matmul_out'], 'linear_matmul'),
        _encode_node_proto('Add', ['matmul_out', 'bias'], ['raw_logit'], 'linear_bias'),
        _encode_node_proto('Div', ['raw_logit', 'temperature'], ['calibrated_logit'], 'platt_temp_scale'),
        _encode_node_proto('Sigmoid', ['calibrated_logit'], ['risk_probability'], 'logistic_sigmoid'),
    ]

    initializers = [
        _encode_tensor_proto('feature_means', [1, d], model.feature_means),
        _encode_tensor_proto('feature_stds', [1, d], model.feature_stds),
        _encode_tensor_proto('weights', [d, 1], model.weights),
        _encode_tensor_proto('bias', [1, 1], [model.bias]),
        _encode_tensor_proto('temperature', [1, 1], [model.calibration_temperature]),
    ]

    graph_buf = bytearray()
    for node in nodes:
        graph_buf += _field_bytes(1, node)  # GraphProto.node
    graph_buf += _field_str(2, f'{model.model_id}_graph')  # GraphProto.name
    for init in initializers:
        graph_buf += _field_bytes(5, init)  # GraphProto.initializer
    graph_buf += _field_bytes(11, _encode_value_info_proto('features', 1, ['batch_size', d]))  # input
    graph_buf += _field_bytes(12, _encode_value_info_proto('risk_probability', 1, ['batch_size', 1]))  # output

    opset_import = _field_str(1, '') + _field_varint(2, 13)  # default ai.onnx domain, version 13

    model_buf = bytearray()
    model_buf += _field_varint(1, 8)  # ir_version = 8
    model_buf += _field_str(2, 'MultitionHealthTech-MLPipeline')  # producer_name
    model_buf += _field_str(3, model.version)  # producer_version
    model_buf += _field_str(4, 'com.multitionhealth.clinical')  # domain
    model_buf += _field_varint(5, 1)  # model_version
    model_buf += _field_str(
        6,
        f'Multition clinician-assistive baseline {model.model_id} v{model.version} '
        f'(features: {", ".join(model.feature_names)}). Research/evaluation artifact only.',
    )
    model_buf += _field_bytes(7, bytes(graph_buf))  # graph
    model_buf += _field_bytes(8, opset_import)  # opset_import
    return bytes(model_buf)


def export_logistic_to_onnx(model: TrainedLogisticModel, output_path: str | Path) -> tuple[Path, str, int]:
    """Write deterministic `.onnx` binary artifact and return (path, sha256_hex, size_bytes)."""
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    raw = build_onnx_model_bytes(model)
    out.write_bytes(raw)
    digest = hashlib.sha256(raw).hexdigest()
    return out, digest, len(raw)
