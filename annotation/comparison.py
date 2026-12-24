"""
Comparing two answers, and the agreement of many pairs. Plain functions without the database.

docs/ANNOTATION.md explains the numbers in words. Change both together.
"""

from __future__ import annotations

from bisect import bisect_left
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass

MATCH_AT = 0.5  # Two boxes mean the same thing when their overlap (IoU) is at least this.


def overlap(a: dict, b: dict) -> float:
    """Intersection over union: 1 for the same box, 0 for boxes that do not touch."""
    wide = min(a['x'] + a['w'], b['x'] + b['w']) - max(a['x'], b['x'])
    high = min(a['y'] + a['h'], b['y'] + b['h']) - max(a['y'], b['y'])
    if wide <= 0 or high <= 0:
        return 0.0
    shared = wide * high
    return shared / (a['w'] * a['h'] + b['w'] * b['h'] - shared)


def match_boxes(first: list[dict], second: list[dict]) -> list[tuple[dict, dict]]:
    """
    Pairs of boxes with the same label and enough overlap. Each box is in one pair at most.

    The boxes of the first answer choose in order of size, largest first, and each takes the free box it overlaps
    most. That needs no list of all possible pairs, so many boxes on one spot cannot use up the memory.
    """
    others = defaultdict(list)
    for box in sorted(second, key=lambda box: (box['x'], box['y'], box['w'], box['h'])):
        others[box['label']].append(box)
    starts = {label: [box['x'] for box in boxes] for label, boxes in others.items()}
    taken, pairs = set(), []
    for box in sorted(first, key=lambda box: (-box['w'] * box['h'], box['x'], box['y'], box['w'])):
        candidates = others.get(box['label'], [])
        best, best_overlap = None, 0.0
        # With an overlap of a half, the other box starts at most one width before this one.
        position = bisect_left(starts.get(box['label'], []), box['x'] - box['w'])
        while position < len(candidates) and candidates[position]['x'] < box['x'] + box['w']:
            other = candidates[position]
            if id(other) not in taken:
                value = overlap(box, other)
                if value >= MATCH_AT and value > best_overlap:
                    best, best_overlap = other, value
            position += 1
        if best is not None:
            taken.add(id(best))
            pairs.append((box, best))
    return pairs


def score(answer: dict, truth: dict) -> float:
    """How close an answer is to the true one: 1 or 0 for a class, F1 of the matched boxes otherwise."""
    if 'boxes' not in truth:
        return float(answer['label'] == truth['label'])
    total = len(answer['boxes']) + len(truth['boxes'])
    return 2 * len(match_boxes(answer['boxes'], truth['boxes'])) / total if total else 1.0


def same(first: dict, second: dict) -> bool:
    """Whether two answers agree: the same class, or every box of each has a partner in the other."""
    return score(first, second) == 1.0


def merged(first: dict, second: dict) -> dict:
    """One answer from two that agree. Matched boxes are averaged, so neither person is preferred."""
    if 'boxes' not in first:
        return first
    boxes = []
    for a, b in match_boxes(first['boxes'], second['boxes']):
        left, top = (a['x'] + b['x']) // 2, (a['y'] + b['y']) // 2
        right = (a['x'] + a['w'] + b['x'] + b['w']) // 2
        bottom = (a['y'] + a['h'] + b['y'] + b['h']) // 2
        boxes.append({'label': a['label'], 'x': left, 'y': top, 'w': right - left, 'h': bottom - top})
    return {'boxes': sorted(boxes, key=lambda box: (box['y'], box['x'], box['h'], box['w'], box['label']))}


@dataclass(frozen=True)
class Result:
    items: int
    same: int
    score: float | None


def class_agreement(pairs: Iterable[tuple[dict, dict]]) -> Result:
    """
    Fleiss' kappa for two answers on each item.

    The pair of people changes from item to item, so Cohen's kappa, which is about two fixed people, does not fit.
    """
    items = agreed = 0
    used = Counter()
    for first, second in pairs:
        items += 1
        agreed += first['label'] == second['label']
        used.update((first['label'], second['label']))
    if not items:
        return Result(0, 0, None)
    observed = agreed / items
    by_chance = sum((count / (2 * items)) ** 2 for count in used.values())
    # With one label everywhere there is nothing to tell apart, and kappa is not defined.
    return Result(items, agreed, None if len(used) == 1 else (observed - by_chance) / (1 - by_chance))


def box_agreement(pairs: Iterable[tuple[dict, dict]]) -> Result:
    """F1 over all boxes of all items: matched boxes of both answers, divided by all boxes of both answers."""
    items = agreed = matched = boxes = 0
    for first, second in pairs:
        found = len(match_boxes(first['boxes'], second['boxes']))
        total = len(first['boxes']) + len(second['boxes'])
        items += 1
        agreed += 2 * found == total
        matched += found
        boxes += total
    return Result(items, agreed, 2 * matched / boxes if boxes else None)
