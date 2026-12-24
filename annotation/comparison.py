"""
Comparing two answers, and the agreement of many pairs. Plain functions without the database.

docs/ANNOTATION.md explains the numbers in words. Change both together.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass

MATCH_AT = 0.5  # Two boxes mean the same thing when their overlap (intersection over union) is at least this.
GROUP_SIZE = 24


def _split(rows: list[tuple]) -> list[list[tuple]]:
    """Small groups of boxes that lie close together and have about the same size."""
    if len(rows) <= GROUP_SIZE:
        return [rows]
    edge = max(range(4), key=lambda edge: max(row[edge] for row in rows) - min(row[edge] for row in rows))
    rows = sorted(rows, key=lambda row: (row[edge], row[5]))
    middle = len(rows) // 2
    return _split(rows[:middle]) + _split(rows[middle:])


def _group(boxes: list[dict]) -> dict[str, list[tuple]]:
    """
    For each label the groups of its boxes, as ``(left, top, right, bottom, size, position, rows)``.

    The edges enclose every box of the group, ``size`` is the smallest one and ``position`` the first one. Each row
    has the same fields for a single box, with the box itself at the end.
    """
    by_label = defaultdict(list)
    for position, box in enumerate(sorted(boxes, key=lambda box: (box['x'], box['y'], box['w'], box['h']))):
        by_label[box['label']].append(
            (box['x'], box['y'], box['x'] + box['w'], box['y'] + box['h'], box['w'] * box['h'], position, box)
        )
    return {
        label: [
            (*(pick(row[field] for row in rows) for field, pick in enumerate((min, min, max, max, min, min))), rows)
            for rows in _split(all_rows)
        ]
        for label, all_rows in by_label.items()
    }


def match_boxes(first: list[dict], second: list[dict]) -> list[tuple[dict, dict]]:
    """
    Pairs of boxes with the same label and enough overlap. Each box is in one pair at most.

    The boxes of the first answer choose in order of size, largest first, and each takes the free box it overlaps
    most, the first one from the left when several are equal. That needs no list of all possible pairs, so many
    boxes on one spot cannot use up the memory.

    An item is locked while this runs, so it has to be quick with thousands of boxes on one spot as well. The boxes
    of the second answer are put in groups. No box of a group can overlap more than ``most``, so most groups are
    passed over without a look at their boxes. The arithmetic is written out twice, because calls would take most
    of the time.
    """
    groups = _group(second)
    pairs = []
    for box in sorted(first, key=lambda box: (-box['w'] * box['h'], box['x'], box['y'], box['w'])):
        left, top, size = box['x'], box['y'], box['w'] * box['h']
        right, bottom = left + box['w'], top + box['h']
        near = []
        for x0, y0, x1, y1, smallest, position, rows in groups.get(box['label'], ()):
            wide = (x1 if x1 < right else right) - (x0 if x0 > left else left)
            high = (y1 if y1 < bottom else bottom) - (y0 if y0 > top else top)
            if wide > 0 and high > 0:
                shared = wide * high
                most = shared / (size + smallest - shared)
                if most >= MATCH_AT:
                    near.append((-most, position, rows))
        near.sort(key=lambda group: group[:2])
        best, best_overlap, best_position, home = None, 0.0, 0, None
        for most, position, rows in near:
            if -most < best_overlap:
                break
            if -most == best_overlap and position > best_position:
                continue
            for row in rows:
                x0, y0, x1, y1, other_size, position, _box = row
                wide = (x1 if x1 < right else right) - (x0 if x0 > left else left)
                high = (y1 if y1 < bottom else bottom) - (y0 if y0 > top else top)
                if wide <= 0 or high <= 0:
                    continue
                shared = wide * high
                value = shared / (size + other_size - shared)
                if value >= MATCH_AT and (
                    value > best_overlap or value == best_overlap and position < best_position
                ):
                    best, best_overlap, best_position, home = row, value, position, rows
        if best is not None:
            home.remove(best)
            pairs.append((box, best[6]))
    return pairs


def score(answer: dict, truth: dict) -> float:
    """How close an answer is to the true one: 1 or 0 for a class, F1 of the matched boxes otherwise."""
    if 'boxes' not in truth:
        return float(answer['label'] == truth['label'])
    total = len(answer['boxes']) + len(truth['boxes'])
    return 2 * len(match_boxes(answer['boxes'], truth['boxes'])) / total if total else 1.0


def agreed(first: dict, second: dict) -> dict | None:
    """
    One answer from two that agree, or ``None`` when they do not. They agree with the same class, or when every box
    of each has a partner in the other. Matched boxes are averaged, so neither person is preferred.
    """
    if 'boxes' not in first:
        return first if first['label'] == second['label'] else None
    if len(first['boxes']) != len(second['boxes']):
        return None
    pairs = match_boxes(first['boxes'], second['boxes'])
    if len(pairs) != len(first['boxes']):
        return None
    boxes = []
    for a, b in pairs:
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
