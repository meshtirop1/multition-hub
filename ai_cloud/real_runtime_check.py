"""
The site and the real runtime together, from the first gate to an answer for a client. Run it where the runtime is:

    AI_RUNTIME=unix:/run/model-runtime/runtime.sock python manage.py test ai_cloud --pattern real_runtime_check.py

The normal test run leaves it out. Without a runtime, or with one that is not shut in, it fails.
"""

from __future__ import annotations

import os

from django.test import override_settings

from ai_cloud import runtime
from ai_cloud.shapes import ShapeError
from ai_cloud.testing import ROWS, ClientWorld, ReleaseTestCase


class WithRealRuntime(ReleaseTestCase):
    def setUp(self):
        super().setUp()
        self.transport.stop()
        settings = override_settings(AI_RUNTIME=os.environ.get('AI_RUNTIME', ''))
        settings.enable()
        self.addCleanup(settings.disable)


class RealRuntimeCheck(WithRealRuntime):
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


class RealGatewayCheck(ClientWorld, WithRealRuntime):
    """A client with a key and a contract. The release passes its gates at the real runtime first."""

    def test_a_client_gets_the_right_answer_and_it_counts_once(self):
        # The look at the file ended the process that held it, so this also waits for a new one.
        first = self.send()
        self.assertEqual(first.status_code, 200, first.content)
        answer = first.json()
        self.assertEqual([row['position'] for row in answer['answer']['order']], [3, 1, 2])
        for row, score in zip(answer['answer']['order'], (7, 100, 50), strict=True):
            self.assertAlmostEqual(row['score'], score, places=3)
        self.assertTrue(answer['is_test'])
        self.assertEqual(self.send(ROWS).json(), {**answer, 'repeated': True})
        self.assertEqual(self.counts(), (0, 1, 1))
        # In the log of the check, to see how far it is from the limit.
        print(f'First call after a start: {self.contract.usage_records.get().duration_ms} ms')
