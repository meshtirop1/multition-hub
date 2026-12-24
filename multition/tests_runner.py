"""The parts of the test suite that GitHub runs side by side."""

from __future__ import annotations

import unittest
from collections import Counter

from django.test import SimpleTestCase

from multition.test_runner import tests_of_part


def made_up_tests(sizes: list[int]) -> list[unittest.TestCase]:
    tests = []
    for number, size in enumerate(sizes):
        names = [f'test_{index}' for index in range(size)]
        made = type(f'Made{number}', (unittest.TestCase,), dict.fromkeys(names, lambda self: None))
        tests += [made(name) for name in names]
    return tests


class PartsTests(SimpleTestCase):
    def test_the_parts_together_are_all_tests_once(self):
        for sizes in ([], [1], [3, 1, 4, 1, 5, 9, 2, 6], [40, 1, 1], [7] * 30):
            tests = made_up_tests(sizes)
            for parts in (1, 2, 4, 7):
                with self.subTest(sizes=sizes, parts=parts):
                    shares = [tests_of_part(tests, part, parts) for part in range(1, parts + 1)]
                    counted = Counter(test for share in shares for test in share)
                    self.assertEqual(counted, Counter(tests))

    def test_a_class_stays_in_one_part_and_in_order(self):
        tests = made_up_tests([5, 2, 8, 3, 3])
        shares = [tests_of_part(tests, part, 3) for part in (1, 2, 3)]
        classes = [{type(test) for test in share} for share in shares]
        self.assertFalse(classes[0] & classes[1] or classes[0] & classes[2] or classes[1] & classes[2])
        for share in shares:
            self.assertEqual(share, [test for test in tests if test in share])

    def test_the_parts_have_about_the_same_size(self):
        tests = made_up_tests([12, 9, 7, 7, 5, 4, 4, 3, 2, 2, 1])
        sizes = [len(tests_of_part(tests, part, 4)) for part in (1, 2, 3, 4)]
        self.assertLessEqual(max(sizes) - min(sizes), 3)

    def test_a_part_that_does_not_exist_is_an_error(self):
        for part in (0, 5):
            with self.subTest(part=part), self.assertRaises(ValueError):
                tests_of_part([], part, 4)
