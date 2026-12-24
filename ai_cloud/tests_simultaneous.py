"""Calls and contracts at the same moment, on real connections. Needs row locks, so SQLite skips it."""

import threading
import uuid

from django.apps import apps
from django.db import connections
from django.test import TransactionTestCase, skipUnlessDBFeature

from ai_cloud import calls
from ai_cloud.models import Call, ContractMonth, ReleaseContract, UsageRecord
from ai_cloud.tasks import look_after_calls
from ai_cloud.testing import ClientWorld
from divisions.migrations._seed import SEEDED, ensure_division
from services.states import StepRefused


@skipUnlessDBFeature('has_select_for_update')
class SimultaneousTests(ClientWorld, TransactionTestCase):
    def setUp(self):
        for spec in SEEDED:
            ensure_division(apps, spec)
        type(self).build()
        super().setUp()

    def together(self, *steps) -> list:
        """Run the steps at once and return what each one gave."""
        barrier, results = threading.Barrier(len(steps)), []

        def run(step):
            try:
                barrier.wait(10)
                results.append(step())
            except Exception as problem:
                results.append(type(problem).__name__)
            finally:
                connections.close_all()  # Of this thread. PostgreSQL cannot drop the test database while one is open.

        threads = [threading.Thread(target=run, args=(step,)) for step in steps]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(30)
        self.assertEqual(len(results), len(steps))
        return results

    def begin(self, number: str, *, contract=None, mark: str = 'm'):
        def step():
            try:
                return calls.begin(contract or self.contract, self.key, number=number, mark=mark)[1]
            except calls.UsedUp:
                return 'used up'

        return step

    def one_call_a_month(self):
        ReleaseContract.objects.filter(pk=self.contract.pk).update(calls_each_month=1)
        self.contract = ReleaseContract.objects.get(pk=self.contract.pk)

    def test_one_request_number_sent_twice_runs_once(self):
        self.assertCountEqual(self.together(self.begin('n-1'), self.begin('n-1')), [True, False])
        self.assertEqual(Call.objects.count(), 1)
        self.assertEqual(self.counts(), (1, 0, 0))

    def test_one_request_number_for_two_contracts_runs_once(self):
        other = self.make_contract(self.ours, self.at('approved', self.trial(label='2.0')))
        results = self.together(self.begin('n-1'), self.begin('n-1', contract=other, mark='x'))
        self.assertCountEqual(results, [True, False])
        self.assertEqual(self.counts()[0] + self.counts(other)[0], 1)

    def test_the_last_call_of_the_month_is_given_once(self):
        self.one_call_a_month()
        self.assertCountEqual(self.together(self.begin('n-1'), self.begin('n-2')), [True, 'used up'])
        self.assertEqual(self.counts(), (1, 0, 0))

    def test_the_twin_of_the_last_call_is_a_repeat_and_not_used_up(self):
        self.one_call_a_month()
        self.assertCountEqual(self.together(self.begin('n-1'), self.begin('n-1')), [True, False])

    def test_an_answer_and_the_end_of_a_lost_call(self):
        call, _ = calls.begin(self.contract, self.key, number='n-1', mark='m')
        Call.objects.update(lease_until=call.accepted_at)
        self.together(lambda: calls.succeed(call, {'order': []}, duration_ms=1), look_after_calls)
        call.refresh_from_db()
        self.assertIn(self.counts(), {'succeeded': [(0, 1, 1)], 'failed': [(0, 0, 0)]}[call.state])

    def test_a_failed_call_is_started_again_once(self):
        call, _ = calls.begin(self.contract, self.key, number='n-1', mark='m')
        calls.fail(call, 'lost')
        self.assertCountEqual(self.together(self.begin('n-1'), self.begin('n-1')), [True, False])
        self.assertEqual((Call.objects.get().attempt, self.counts()), (2, (1, 0, 0)))

    def test_two_calls_through_the_whole_way(self):
        both = [lambda: self.client_class().post(**self.request('n-1')).status_code] * 2
        results = self.together(*both)
        self.assertIn(200, results)
        self.assertLessEqual(set(results), {200, 202})
        self.assertEqual((self.counts(), UsageRecord.objects.count()), ((0, 1, 1), 1))

    def request(self, number: str) -> dict:
        from django.urls import reverse

        from ai_cloud.testing import ROWS

        return {
            'path': reverse('ai-api-run'), 'data': {'model': self.model, 'input': ROWS},
            'content_type': 'application/json',
            'headers': {'Authorization': f'Bearer {self.raw_key}', 'Idempotency-Key': number},
        }

    def test_the_first_calls_of_a_month_make_one_counter(self):
        self.together(*[self.begin(uuid.uuid4().hex) for _ in range(4)])
        self.assertEqual(ContractMonth.objects.get().held, 4)

    def test_two_proposals_for_the_same_days(self):
        def propose():
            try:
                self.make_contract(self.others, status='proposed')
                return 'done'
            except StepRefused:
                return 'refused'

        self.assertCountEqual(self.together(propose, propose), ['done', 'refused'])
