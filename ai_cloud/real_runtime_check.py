"""
The site and the real runtime together, from the first gate to an answer. Run it where the runtime is:

    AI_RUNTIME=unix:/run/model-runtime/runtime.sock python manage.py test ai_cloud --pattern real_runtime_check.py

The normal test run leaves it out. Without a runtime, or with one that is not shut in, it fails.
"""

from __future__ import annotations

import os

from django.test import override_settings

from ai_cloud import runtime
from ai_cloud.shapes import ShapeError
from ai_cloud.testing import ReleaseTestCase


class RealRuntimeCheck(ReleaseTestCase):
    def setUp(self):
        super().setUp()
        self.transport.stop()
        settings = override_settings(AI_RUNTIME=os.environ.get('AI_RUNTIME', ''))
        settings.enable()
        self.addCleanup(settings.disable)

    def test_the_file_is_opened_behind_walls_and_every_gate_is_passed(self):
        release = self.trial()
        check = release.checks.get()
        self.assertEqual(check.outcome, 'opened', check.reason)
        self.assertEqual([wall for wall, holds in check.place.items() if not holds], [])
        self.assertTrue(check.is_shut_in)
        self.assertEqual(self.at('approved', release).stage, 'approved')

    def test_the_answer_is_right_and_fits_the_shape(self):
        rows = [{'first': 10, 'second': 0}, {'first': 100, 'second': 100}, {'first': 50, 'second': 50}]
        answer = runtime.run(self.trial(), {'rows': rows})
        self.assertEqual([row['position'] for row in answer['order']], [3, 1, 2])
        for row, score in zip(answer['order'], (7, 100, 50), strict=True):
            self.assertAlmostEqual(row['score'], score, places=3)
        with self.assertRaises(ShapeError):
            runtime.run(self.trial(label='t2'), {'rows': rows, 'note': 'x'})

    def test_a_full_table_fits(self):
        release = self.trial()
        rows = [{'first': number, 'second': 100} for number in range(release.max_rows)]
        answer = runtime.run(release, {'rows': rows})
        self.assertEqual([row['position'] for row in answer['order']], list(range(release.max_rows, 0, -1)))

    def test_a_shape_that_is_not_that_of_the_file_is_refused(self):
        column = {'type': 'number', 'min': 0, 'max': 1}
        shape = [{'name': 'other', 'type': 'table', 'columns': [{'name': 'x', **column}]}]
        self.assertEqual(self.received(input_shape=shape).checks.get().outcome, 'refused')
