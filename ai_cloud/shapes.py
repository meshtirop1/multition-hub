"""
The declared shape: what goes into a model and what comes out, in a small language of our own.

A shape is a list of fields. Everything that is not declared is refused, so an answer cannot carry a sentence about
a person and a caller cannot send more than the model needs. There is no field for free text.

    [{"name": "rows", "type": "table", "columns": [{"name": "first", "type": "number", "min": 0, "max": 100}]}]

The model file has one tensor for each field: [1] for a single value and [rows, columns] for a table.
"""

from __future__ import annotations

import math
import re
import struct

from model_runtime import limits

NUMBER, WHOLE, YES_NO, CHOICE, TABLE = 'number', 'whole', 'yes_no', 'choice', 'table'
TYPE_NAMES = {
    NUMBER: 'Number', WHOLE: 'Whole number', YES_NO: 'Yes or no', CHOICE: 'One of a list', TABLE: 'Table',
}
# What each type may say about itself, besides "name" and "type".
KEYS = {
    NUMBER: {'min', 'max', 'unit', 'required', 'default'}, WHOLE: {'min', 'max', 'unit', 'required', 'default'},
    YES_NO: {'required', 'default'}, CHOICE: {'choices', 'required', 'default'}, TABLE: {'columns'},
}
NAME = re.compile(r'[a-z][a-z0-9_]{0,39}')
WORD = re.compile(r'[A-Za-z0-9][A-Za-z0-9 .,/%()+-]{0,39}')
MAX_COLUMNS = 200
MAX_CHOICES = 50
# float32 holds every whole number up to here.
MAX_NUMBER = 2**24


class ShapeError(ValueError):
    """A shape, an input or an answer that does not fit. The text names the field and never the value."""


# ------------------------------------------------------------------------------ declaring


def check_shape(shape, *, is_output: bool = False) -> None:
    if not isinstance(shape, list) or not shape:
        raise ShapeError('Write a list with at least one field.')
    if len(shape) > limits.PORTS:
        raise ShapeError(f'There can be at most {limits.PORTS} fields. Put values that belong together in a table.')
    _check_fields(shape, is_output=is_output, inside_table=False)


def _check_fields(fields, *, is_output: bool, inside_table: bool) -> None:
    seen = set()
    for field in fields:
        if not isinstance(field, dict):
            raise ShapeError('Each field has to be an object with a name and a type.')
        name, kind = field.get('name'), field.get('type')
        if not isinstance(name, str) or not NAME.fullmatch(name):
            raise ShapeError('The name of a field has small letters, digits and "_", and starts with a letter.')
        if name in seen:
            raise ShapeError(f'The name "{name}" is used twice.')
        seen.add(name)
        if not isinstance(kind, str) or kind not in KEYS or (kind == TABLE and inside_table):
            raise ShapeError(f'"{name}" needs one of these types: {", ".join(sorted(KEYS))}. A table holds no table.')
        if unknown := set(field) - KEYS[kind] - {'name', 'type'}:
            raise ShapeError(f'"{name}" says something that is not known: {", ".join(sorted(map(str, unknown)))}.')
        if is_output and {'required', 'default'} & set(field):
            raise ShapeError(f'"{name}" is an output, so it is always there.')
        _check_field(field, name, kind, is_output)


def _check_field(field, name: str, kind: str, is_output: bool) -> None:
    if kind == TABLE:
        columns = field.get('columns')
        if not isinstance(columns, list) or not 0 < len(columns) <= MAX_COLUMNS:
            raise ShapeError(f'"{name}" needs between 1 and {MAX_COLUMNS} columns.')
        _check_fields(columns, is_output=is_output, inside_table=True)
        return
    if kind in (NUMBER, WHOLE):
        low, high = field.get('min'), field.get('max')
        if not (_is_number(low) and _is_number(high) and -MAX_NUMBER <= low < high <= MAX_NUMBER):
            raise ShapeError(f'"{name}" needs "min" and "max", between -{MAX_NUMBER} and {MAX_NUMBER}.')
        if kind == WHOLE and not (float(low).is_integer() and float(high).is_integer()):
            raise ShapeError(f'The limits of "{name}" have to be whole numbers.')
        if 'unit' in field and not _is_word(field['unit']):
            raise ShapeError(f'The unit of "{name}" is not a short word.')
    if kind == CHOICE:
        choices = field.get('choices')
        if (
            not isinstance(choices, list) or not 1 < len(choices) <= MAX_CHOICES
            or not all(_is_word(choice) for choice in choices) or len(set(choices)) != len(choices)
        ):
            raise ShapeError(f'"{name}" needs between 2 and {MAX_CHOICES} different short words as "choices".')
    if type(field.get('required', True)) is not bool:
        raise ShapeError(f'"required" of "{name}" is true or false.')
    if field.get('required', True) == ('default' in field):
        raise ShapeError(f'"{name}" needs a "default" if it is not required, and only then.')
    if 'default' in field:
        _to_number(field, field['default'], name)


def check_no_echo(input_shape, output_shape) -> None:
    """An output with the name of an input would give a caller's data back and keep it with the answer."""
    if both := sorted(set(_all_names(input_shape)) & set(_all_names(output_shape))):
        raise ShapeError(f'The output repeats the name of an input: {", ".join(both)}. An answer never repeats inputs.')


def _all_names(shape):
    for field in shape:
        yield field['name']
        yield from (column['name'] for column in field.get('columns', ()))


def tensors(shape) -> dict[str, list]:
    """The tensors that the model file must have for this shape."""
    return {field['name']: [None, len(field['columns'])] if field['type'] == TABLE else [1] for field in shape}


# ------------------------------------------------------------------------------ an input


def encode(shape, data, max_rows: int) -> tuple[list, list[float]]:
    """The input as numbers for the runtime. Raises ``ShapeError`` when it does not fit the shape exactly."""
    if not isinstance(data, dict):
        raise ShapeError('The input has to be an object.')
    _refuse_unknown(shape, data, 'The input')
    parts, numbers = [], []
    for field in shape:
        name = field['name']
        if field['type'] != TABLE:
            parts.append([name, [1]])
            numbers.append(_take(field, data, name))
            continue
        rows, columns = data.get(name), field['columns']
        if not isinstance(rows, list) or not rows:
            raise ShapeError(f'"{name}" has to be a list with at least one row.')
        if len(rows) > max_rows:
            raise ShapeError(f'"{name}" has more than {max_rows} rows.')
        if len(numbers) + len(rows) * len(columns) > limits.NUMBERS:
            raise ShapeError(f'The input has more than {limits.NUMBERS} numbers.')
        for number, row in enumerate(rows, start=1):
            place = f'Row {number} of "{name}"'
            if not isinstance(row, dict):
                raise ShapeError(f'{place} has to be an object.')
            _refuse_unknown(columns, row, place)
            numbers += [_take(column, row, f'{name}, row {number}, {column["name"]}') for column in columns]
        parts.append([name, [len(rows), len(columns)]])
    return parts, numbers


def _refuse_unknown(fields, data: dict, place: str) -> None:
    if set(data) - {field['name'] for field in fields}:
        raise ShapeError(f'{place} has a field that is not declared.')  # Its name could be anything, so it is not shown.


def _take(field, data: dict, place: str) -> float:
    if field['name'] not in data:
        if field.get('required', True):
            raise ShapeError(f'"{place}" is missing.')
        return _to_number(field, field['default'], place)
    return _to_number(field, data[field['name']], place)


def _to_number(field, value, place: str) -> float:
    kind = field['type']
    if kind == YES_NO:
        if type(value) is not bool:
            raise ShapeError(f'"{place}" is true or false.')
        return float(value)
    if kind == CHOICE:
        if not isinstance(value, str) or value not in field['choices']:
            raise ShapeError(f'"{place}" is not one of the declared words.')
        return float(field['choices'].index(value))
    if not _is_number(value):
        raise ShapeError(f'"{place}" has to be a {TYPE_NAMES[kind].lower()}.')
    if not field['min'] <= value <= field['max']:
        raise ShapeError(f'"{place}" is outside its limits.')
    if kind == WHOLE and not float(value).is_integer():
        raise ShapeError(f'"{place}" has to be a whole number.')
    return float(value)


# ------------------------------------------------------------------------------ an answer


def decode(shape, parts: list, numbers: list[float]) -> dict:
    """The answer of the model in the words of the shape. An answer that does not fit is not passed on."""
    wanted, values, at = tensors(shape), {}, 0
    for name, size in parts:
        if name not in wanted or name in values:
            raise ShapeError('The answer does not have the declared fields.')
        if len(size) != len(wanted[name]) or size[-1] != wanted[name][-1]:
            raise ShapeError(f'"{name}" does not have the declared size.')
        count = math.prod(size)
        values[name], at = numbers[at:at + count], at + count
    if set(values) != set(wanted) or at != len(numbers):
        raise ShapeError('The answer does not have the declared fields and sizes.')
    answer = {}
    for field in shape:
        name, found = field['name'], values[field['name']]
        if field['type'] != TABLE:
            answer[name] = _from_number(field, found[0], name)
            continue
        columns = field['columns']
        answer[name] = [
            {
                column['name']: _from_number(column, value, name)
                for column, value in zip(columns, found[start:start + len(columns)], strict=True)
            }
            for start in range(0, len(found), len(columns))
        ]
    return answer


def _from_number(field, value: float, place: str):
    kind = field['type']
    if kind == NUMBER:
        if not _as_sent(field['min']) <= value <= _as_sent(field['max']):
            raise ShapeError(f'"{place}" in the answer is outside its limits.')
        return value
    if not math.isfinite(value) or abs(value - round(value)) > 1e-3:
        raise ShapeError(f'"{place}" in the answer is not a whole number.')
    value = round(value)
    low, high = {
        WHOLE: lambda: (field['min'], field['max']), YES_NO: lambda: (0, 1),
        CHOICE: lambda: (0, len(field['choices']) - 1),
    }[kind]()
    if not low <= value <= high:
        raise ShapeError(f'"{place}" in the answer is outside its limits.')
    return value if kind == WHOLE else bool(value) if kind == YES_NO else field['choices'][value]


def _is_number(value) -> bool:
    return type(value) is int or (type(value) is float and math.isfinite(value))


def _as_sent(value: float) -> float:
    """The number as the runtime holds it, so that an answer of exactly the limit is not outside of it."""
    return struct.unpack('<f', struct.pack('<f', value))[0]


def _is_word(value) -> bool:
    return isinstance(value, str) and bool(WORD.fullmatch(value))


# ------------------------------------------------------------------------------ for the pages


def lines(shape) -> list[dict]:
    """One line for each value, with the name of its table in front."""
    found = []
    for field in shape:
        for part in field.get('columns', [field]):
            found.append({
                'name': part['name'] if part is field else f'{field["name"]}: {part["name"]}',
                'type': TYPE_NAMES[part['type']] + ('' if part is field else ', in each row'),
                'limits': (
                    f'{part["min"]} to {part["max"]} {part.get("unit", "")}'.strip() if 'min' in part
                    else ', '.join(part.get('choices', ()))
                ),
                'required': part.get('required', True),
                'default': part.get('default'),
            })
    return found
