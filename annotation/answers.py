"""
What an answer looks like, and the check of everything a browser sends.

- one class: ``{"label": "rust"}``
- boxes: ``{"boxes": [{"label": "rust", "x": 10, "y": 20, "w": 30, "h": 40}]}`` in whole pixels of our copy of the
  image, counted from its top left corner. An empty list means that there is nothing to mark.
"""

from __future__ import annotations

import json

from annotation.models import AnnotationProject
from annotation.states import StepRefused

MAX_BOXES = 2000
MIN_SIDE = 2  # Pixels. A smaller box is a slip of the mouse.
MAX_BYTES = 256 * 1024  # Of one answer as it is sent. 2000 boxes with long label names fit.

NOT_READABLE = 'The answer could not be read. Please load the page again.'
_BOX_KEYS = {'label', 'x', 'y', 'w', 'h'}


def read(body: bytes):
    """The JSON of a request, or ``StepRefused``. The size is checked before anything is read."""
    if len(body) > MAX_BYTES:
        raise StepRefused('The answer is too large to save.')
    try:
        return json.loads(body)
    except (ValueError, RecursionError):
        raise StepRefused(NOT_READABLE) from None


def _label(value, codes) -> str:
    if not isinstance(value, str) or value not in codes:
        raise StepRefused('Choose a label from the list.')
    return value


def _box(raw, codes, width: int, height: int) -> dict:
    if not isinstance(raw, dict) or set(raw) != _BOX_KEYS:
        raise StepRefused(NOT_READABLE)
    numbers = [raw[key] for key in ('x', 'y', 'w', 'h')]
    if any(type(number) is not int for number in numbers):  # Not isinstance: True is an int as well.
        raise StepRefused(NOT_READABLE)
    x, y, w, h = numbers
    if w < MIN_SIDE or h < MIN_SIDE:
        raise StepRefused('One of the boxes is too small. Make it larger or remove it.')
    if x < 0 or y < 0 or x + w > width or y + h > height:
        raise StepRefused('One of the boxes lies outside the image.')
    return {'label': _label(raw['label'], codes), 'x': x, 'y': y, 'w': w, 'h': h}


def clean(raw, *, item, guide) -> dict:
    """The answer in the form we store, or ``StepRefused`` with a text that is safe to show."""
    codes = set(guide.classes.values_list('code', flat=True))
    if not isinstance(raw, dict):
        raise StepRefused(NOT_READABLE)
    if item.project.kind != AnnotationProject.Kind.BOXES:
        if set(raw) != {'label'}:
            raise StepRefused(NOT_READABLE)
        return {'label': _label(raw['label'], codes)}
    if set(raw) != {'boxes'} or not isinstance(raw['boxes'], list):
        raise StepRefused(NOT_READABLE)
    if len(raw['boxes']) > MAX_BOXES:
        raise StepRefused(f'An image can have {MAX_BOXES} boxes at most.')
    boxes = [_box(box, codes, item.width, item.height) for box in raw['boxes']]
    if len({tuple(box.values()) for box in boxes}) != len(boxes):
        raise StepRefused('Two boxes are exactly the same. Remove one of them.')
    return {'boxes': boxes}


def codes_in(answer: dict) -> set[str]:
    return {box['label'] for box in answer['boxes']} if 'boxes' in answer else {answer['label']}
