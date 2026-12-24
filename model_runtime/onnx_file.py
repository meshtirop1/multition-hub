"""
Looks through an ONNX file before ONNX Runtime opens it: what is in it, and how much of it.

An ONNX file is a protocol buffer. This reader knows only the parts that an allowed model needs and refuses every
other part, so nothing can hide in a field that it does not understand. A single part that comes twice is refused
too: readers merge such parts, and then two readers can see two different models. Nothing is copied or built
while reading, and it stops at the first count that is over its limit.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from math import prod

from model_runtime import limits

FLOAT, INT64 = 1, 7
SIZES = {FLOAT: 4, INT64: 8}
STANDARD_DOMAINS = ('', 'ai.onnx')

NUMBER, FIXED8, BLOCK, FIXED4 = 0, 1, 2, 5  # How a part is written in the file.

# For each kind of message: the number of a part, its name, how it is written, and whether it may come more than once.
PARTS = {
    'model': {
        1: ('ir_version', NUMBER, False), 2: ('producer_name', BLOCK, False), 3: ('producer_version', BLOCK, False),
        4: ('domain', BLOCK, False), 5: ('model_version', NUMBER, False), 6: ('doc_string', BLOCK, False),
        7: ('graph', BLOCK, False), 8: ('opset_import', BLOCK, True),
    },
    'opset': {1: ('domain', BLOCK, False), 2: ('version', NUMBER, False)},
    'graph': {
        1: ('node', BLOCK, True), 2: ('name', BLOCK, False), 5: ('initializer', BLOCK, True),
        10: ('doc_string', BLOCK, False), 11: ('input', BLOCK, True), 12: ('output', BLOCK, True),
    },
    'node': {
        1: ('input', BLOCK, True), 2: ('output', BLOCK, True), 3: ('name', BLOCK, False),
        4: ('op_type', BLOCK, False), 5: ('attribute', BLOCK, True), 6: ('doc_string', BLOCK, False),
        7: ('domain', BLOCK, False),
    },
    # Only numbers and lists of numbers: no text, no tensor and no inner graph.
    'attribute': {
        1: ('name', BLOCK, False), 2: ('f', FIXED4, False), 3: ('i', NUMBER, False), 7: ('floats', FIXED4, True),
        8: ('ints', NUMBER, True), 13: ('doc_string', BLOCK, False), 20: ('type', NUMBER, False),
    },
    # Only values in the file itself: no data kept elsewhere.
    'tensor': {
        1: ('dims', NUMBER, True), 2: ('data_type', NUMBER, False), 8: ('name', BLOCK, False),
        9: ('raw_data', BLOCK, False), 12: ('doc_string', BLOCK, False),
    },
    'value': {1: ('name', BLOCK, False), 2: ('type', BLOCK, False), 3: ('doc_string', BLOCK, False)},
    'type': {1: ('tensor_type', BLOCK, False)},
    'tensor type': {1: ('elem_type', NUMBER, False), 2: ('shape', BLOCK, False)},
    'shape': {1: ('dim', BLOCK, True)},
    'dimension': {1: ('size', NUMBER, False), 2: ('word', BLOCK, False)},
}


class Refused(Exception):
    """The file is not taken. The text is written here and holds nothing from the file but short names."""


@dataclass
class Contents:
    """What the file says about itself. ``None`` in a shape stands for "any number of rows"."""

    inputs: dict[str, list] = field(default_factory=dict)
    outputs: dict[str, list] = field(default_factory=dict)
    operators: list[str] = field(default_factory=list)
    nodes: int = 0
    tensors: int = 0


def look_through(data: bytes) -> Contents:
    if len(data) > limits.MODEL_BYTES:
        raise Refused(f'The file is bigger than {limits.MODEL_BYTES // 1024 // 1024} MB.')
    if not data:
        raise Refused('The file is empty.')
    return _Reader(memoryview(data)).model()


class _Reader:
    def __init__(self, data: memoryview):
        self.data = data
        self.fields = self.names = 0
        self.contents = Contents()

    # -------------------------------------------------------------------------- the model

    def model(self) -> Contents:
        parts = self.parts(self.data, 'model')
        if parts.get('ir_version') not in limits.FORMAT_VERSIONS:
            raise Refused('The version of the file format is not one that the runtime takes.')
        self.text(parts, 'producer_name', 'producer_version', 'domain', 'doc_string')
        if len(parts.get('opset_import', ())) != 1:
            raise Refused('The file must name exactly one set of operators.')
        operators = self.parts(parts['opset_import'][0], 'opset')
        if self.name(operators, 'domain', optional=True) not in STANDARD_DOMAINS:
            raise Refused('The file uses operators that are not from the ONNX standard.')
        if operators.get('version') not in limits.OPERATOR_VERSIONS:
            raise Refused('The version of the operators is not one that the runtime takes.')
        if 'graph' not in parts:
            raise Refused('There is no model in the file.')
        self.graph(parts['graph'])
        return self.contents

    def graph(self, data) -> None:
        parts = self.parts(data, 'graph')
        self.text(parts, 'name', 'doc_string')
        nodes, tensors = parts.get('node', ()), parts.get('initializer', ())
        self.count(nodes, limits.NODES, 'steps')
        self.count(tensors, limits.TENSORS, 'tables of numbers')
        if not nodes:
            raise Refused('There are no steps in the model.')
        operators, known = set(), set()
        for node in nodes:
            operators.add(self.node(node))
        for tensor in tensors:
            name = self.tensor(tensor)
            if name in known:
                raise Refused('Two tables of numbers have the same name.')
            known.add(name)
        for side, target in (('input', self.contents.inputs), ('output', self.contents.outputs)):
            values = parts.get(side, ())
            self.count(values, limits.PORTS, f'{side}s')
            for value in values:
                name, shape = self.value(value)
                if name in target or name in known:
                    raise Refused(f'The {side} "{name}" is there twice.')
                target[name] = shape
            if not target:
                raise Refused(f'The model has no {side}.')
        self.contents.operators = sorted(operators)
        self.contents.nodes, self.contents.tensors = len(nodes), len(tensors)

    def node(self, data) -> str:
        parts = self.parts(data, 'node')
        self.text(parts, 'doc_string')
        self.name(parts, 'name', optional=True)
        if self.name(parts, 'domain', optional=True) not in STANDARD_DOMAINS:
            raise Refused('The file uses operators that are not from the ONNX standard.')
        operator = self.name(parts, 'op_type')
        if operator not in limits.OPERATORS:
            raise Refused(f'The operator "{operator}" is not allowed.')
        for side in ('input', 'output'):
            self.count(parts.get(side, ()), limits.PORTS, f'{side}s of one step')
            for name in parts.get(side, ()):
                self.word(name, optional=True)
        self.count(parts.get('attribute', ()), limits.PORTS, 'settings of one step')
        for attribute in parts.get('attribute', ()):
            setting = self.parts(attribute, 'attribute')
            self.name(setting, 'name')
            self.text(setting, 'doc_string')
            for numbers in ('ints', 'floats'):
                self.count(setting.get(numbers, ()), limits.SETTING_NUMBERS, 'numbers in one setting')
        return operator

    def tensor(self, data) -> str:
        parts = self.parts(data, 'tensor')
        self.text(parts, 'doc_string')
        size = SIZES.get(parts.get('data_type'))
        if size is None:
            raise Refused('A table of numbers has a type that is not allowed.')
        dimensions = parts.get('dims', ())
        self.count(dimensions, limits.DIMENSIONS, 'dimensions of one table')
        if any(not 0 < number <= limits.NUMBERS_IN_A_TENSOR for number in dimensions):
            raise Refused('A table of numbers has a size that is not allowed.')
        if len(parts.get('raw_data', b'')) != prod(dimensions) * size:
            raise Refused('A table of numbers does not have the size that it names.')
        return self.name(parts, 'name')

    def value(self, data) -> tuple[str, list]:
        parts = self.parts(data, 'value')
        self.text(parts, 'doc_string')
        name = self.name(parts, 'name')
        tensor = self.parts(self.parts(parts.get('type', b''), 'type').get('tensor_type', b''), 'tensor type')
        if tensor.get('elem_type') != FLOAT:
            raise Refused(f'"{name}" does not hold numbers of the type float32.')
        dimensions = self.parts(tensor.get('shape', b''), 'shape').get('dim', ())
        self.count(dimensions, limits.DIMENSIONS, 'dimensions of one table')
        shape = []
        for number, dimension in enumerate(dimensions):
            size = self.parts(dimension, 'dimension')
            if 'word' in size:
                self.name(size, 'word')
            if ('word' in size) == ('size' in size) or (number and 'word' in size):
                raise Refused(f'Only the number of rows of "{name}" may be open.')
            shape.append(size.get('size'))
            if size.get('size') is not None and not 0 < size['size'] <= limits.NUMBERS:
                raise Refused(f'The shape of "{name}" is not allowed.')
        return name, shape

    # -------------------------------------------------------------------------- the format

    def parts(self, data, kind: str) -> dict:
        """The parts of one message. A part that may come more than once is a list."""
        known, found, at = PARTS[kind], {}, 0
        while at < len(data):
            self.fields += 1
            if self.fields > limits.FIELDS:
                raise Refused('The file has too many parts.')
            tag, at = _number(data, at)
            number, written = tag >> 3, tag & 7
            if number not in known:
                raise Refused(f'The file has a part that is not allowed (number {number} in "{kind}").')
            name, expected, repeats = known[number]
            is_packed = repeats and written == BLOCK and expected != BLOCK
            if written != expected and not is_packed:
                raise Refused('The file is damaged or not an ONNX file.')
            if written == NUMBER:
                value, at = _number(data, at)
                values = (value,)
            else:
                length, at = (4, at) if written == FIXED4 else _number(data, at)
                if length > len(data) - at:
                    raise Refused('The file is damaged or not an ONNX file.')
                value, at = data[at:at + length], at + length
                values = self.packed(value, expected) if is_packed else (value,)
            if repeats:
                found.setdefault(name, []).extend(values)
            elif name in found:
                raise Refused('The file has a part twice that may be there once.')
            else:
                found[name] = value
        return found

    def packed(self, data, expected) -> list:
        if len(data) > limits.SETTING_NUMBERS * 10:  # The only lists of this kind are settings and dimensions.
            raise Refused('A list of numbers in the file is too long.')
        if expected == FIXED4:
            if len(data) % 4:
                raise Refused('The file is damaged or not an ONNX file.')
            return [data[at:at + 4] for at in range(0, len(data), 4)]
        values, at = [], 0
        while at < len(data):
            value, at = _number(data, at)
            values.append(value)
        return values

    def count(self, values, limit: int, what: str) -> None:
        if len(values) > limit:
            raise Refused(f'The model has too many {what}: {len(values)}. The limit is {limit}.')

    def text(self, parts, *names) -> None:
        if any(len(parts.get(name, b'')) > limits.TEXT_LENGTH for name in names):
            raise Refused('A text in the file is too long.')

    def name(self, parts, key: str, *, optional: bool = False) -> str:
        return self.word(parts.get(key, b''), optional=optional)

    def word(self, data, *, optional: bool = False) -> str:
        self.names += 1
        if self.names > limits.NAMES:
            raise Refused('The file has too many names.')
        if len(data) > limits.NAME_LENGTH:
            raise Refused('A name in the file is too long.')
        try:
            word = bytes(data).decode('ascii')
        except UnicodeDecodeError:
            raise Refused('A name in the file has letters that are not allowed.') from None
        if not word.isprintable() or not (word or optional):
            raise Refused('A name in the file is missing or has letters that are not allowed.')
        return word


def _number(data, at: int) -> tuple[int, int]:
    value = shift = 0
    while True:
        if at >= len(data) or shift > 63:
            raise Refused('The file is damaged or not an ONNX file.')
        byte = data[at]
        at += 1
        value |= (byte & 0x7F) << shift
        if byte < 0x80:
            return value, at
        shift += 7
