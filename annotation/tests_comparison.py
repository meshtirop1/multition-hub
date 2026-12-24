"""The numbers, checked against examples worked out by hand."""

import random

from django.test import SimpleTestCase

from annotation.comparison import MATCH_AT, agreed, box_agreement, class_agreement, match_boxes, score
from annotation.testing import box, boxes


def labels(*pairs):
    return [({'label': a}, {'label': b}) for a, b in pairs]


def overlap(a, b):
    """Intersection over union, written as in the definition."""
    wide = min(a['x'] + a['w'], b['x'] + b['w']) - max(a['x'], b['x'])
    high = min(a['y'] + a['h'], b['y'] + b['h']) - max(a['y'], b['y'])
    shared = max(0, wide) * max(0, high)
    return shared / (a['w'] * a['h'] + b['w'] * b['h'] - shared)


def match_one_by_one(first, second):
    """The rule of docs/ANNOTATION.md without any shortcut."""
    free = sorted(second, key=lambda box: (box['x'], box['y'], box['w'], box['h']))
    pairs = []
    for one in sorted(first, key=lambda box: (-box['w'] * box['h'], box['x'], box['y'], box['w'])):
        possible = [other for other in free if other['label'] == one['label'] and overlap(one, other) >= MATCH_AT]
        if possible:
            best = max(possible, key=lambda other: overlap(one, other))
            free.remove(best)
            pairs.append((one, best))
    return pairs


class OverlapTests(SimpleTestCase):
    def test_overlap(self):
        self.assertEqual(overlap(box(0, 0, 10, 10), box(0, 0, 10, 10)), 1)
        self.assertEqual(overlap(box(0, 0, 10, 10), box(10, 0, 10, 10)), 0, 'touching is not overlapping')
        self.assertEqual(overlap(box(0, 0, 10, 10), box(0, 0, 10, 5)), 0.5)
        self.assertAlmostEqual(overlap(box(0, 0, 10, 10), box(5, 0, 10, 10)), 1 / 3)

    def test_exactly_a_half_is_a_match(self):
        self.assertEqual(len(match_boxes([box(0, 0, 10, 10)], [box(0, 0, 10, 5)])), 1)
        self.assertEqual(len(match_boxes([box(0, 0, 10, 5)], [box(0, 0, 10, 10)])), 1)
        self.assertEqual(len(match_boxes([box(0, 0, 100, 100)], [box(0, 0, 100, 49)])), 0)

    def test_another_label_never_matches(self):
        self.assertEqual(match_boxes([box()], [box(label='healthy')]), [])

    def test_a_box_is_matched_once(self):
        self.assertEqual(len(match_boxes([box(0, 0), box(1, 0)], [box(0, 0)])), 1)

    def test_the_closest_box_wins(self):
        pairs = match_boxes([box(10, 10, 20, 20)], [box(5, 10, 20, 20), box(11, 10, 20, 20), box(14, 10, 20, 20)])
        self.assertEqual(pairs[0][1]['x'], 11)

    def test_it_finds_a_wide_partner_that_starts_far_to_the_left(self):
        self.assertEqual(len(match_boxes([box(100, 0, 100, 10)], [box(0, 0, 200, 10)])), 1)

    def test_many_boxes_on_one_spot(self):
        first = [box(number % 40, number // 40, 200, 200) for number in range(400)]
        self.assertEqual(len(match_boxes(first, list(first))), 400)

    def test_the_shortcuts_change_nothing(self):
        chance = random.Random(7)

        def some_boxes(spread):
            return [
                box(chance.randrange(spread), chance.randrange(spread), 2 + chance.randrange(spread),
                    2 + chance.randrange(spread), label=chance.choice(['rust', 'healthy']))
                for _number in range(chance.randrange(90))
            ]

        for spread in (3, 10, 40, 200) * 12:
            first, second = some_boxes(spread), some_boxes(spread)
            self.assertEqual(match_boxes(first, second), match_one_by_one(first, second))


class ScoreTests(SimpleTestCase):
    def test_class(self):
        self.assertEqual(score({'label': 'rust'}, {'label': 'rust'}), 1)
        self.assertEqual(score({'label': 'rust'}, {'label': 'healthy'}), 0)

    def test_boxes(self):
        truth = boxes(box(0, 0), box(30, 20))
        self.assertEqual(score(boxes(box(0, 0)), truth), 2 / 3)
        self.assertEqual(score(boxes(), truth), 0)
        self.assertEqual(score(boxes(), boxes()), 1, 'both found nothing')

    def test_same_needs_a_partner_for_every_box(self):
        self.assertIsNotNone(agreed(boxes(box(0, 0)), boxes(box(1, 1))))
        self.assertIsNone(agreed(boxes(box(0, 0)), boxes(box(0, 0), box(30, 20))))
        self.assertIsNone(agreed(boxes(box(0, 0)), boxes(box(30, 20))))
        self.assertEqual(agreed(boxes(), boxes()), boxes(), 'both found nothing')

    def test_same_class(self):
        self.assertEqual(agreed({'label': 'rust'}, {'label': 'rust'}), {'label': 'rust'})
        self.assertIsNone(agreed({'label': 'rust'}, {'label': 'healthy'}))

    def test_two_that_agree_become_their_average(self):
        final = agreed(boxes(box(10, 10, 20, 20)), boxes(box(12, 10, 20, 24)))
        self.assertEqual(final, boxes(box(11, 10, 20, 22)))


class AgreementTests(SimpleTestCase):
    def test_kappa(self):
        # 10 items, 8 the same. Of the 20 answers 12 are rust and 8 are healthy.
        pairs = labels(*[('rust', 'rust')] * 5, *[('healthy', 'healthy')] * 3, *[('rust', 'healthy')] * 2)
        result = class_agreement(pairs)
        self.assertEqual((result.items, result.same), (10, 8))
        self.assertAlmostEqual(result.score, (0.8 - 0.52) / (1 - 0.52))

    def test_kappa_does_not_depend_on_who_was_first(self):
        pairs = labels(('rust', 'healthy'), ('rust', 'rust'), ('healthy', 'healthy'))
        turned = [(b, a) for a, b in pairs]
        self.assertEqual(class_agreement(pairs), class_agreement(turned))

    def test_kappa_without_an_answer(self):
        self.assertIsNone(class_agreement([]).score)
        self.assertIsNone(class_agreement(labels(('rust', 'rust'))).score, 'only one label was ever used')
        self.assertEqual(class_agreement(labels(('rust', 'healthy'))).score, -1)

    def test_boxes(self):
        result = box_agreement([
            (boxes(box(0, 0), box(30, 20)), boxes(box(0, 0))),
            (boxes(), boxes()),
            (boxes(box()), boxes(box())),
        ])
        self.assertEqual((result.items, result.same), (3, 2))
        self.assertAlmostEqual(result.score, 4 / 5)
        self.assertIsNone(box_agreement([(boxes(), boxes())]).score)
