"""Calls of clients through the real address, from the key to the answer. The runtime is that of the tests."""

import json
import logging
from datetime import timedelta
from unittest import mock

from django.apps import apps
from django.core import serializers
from django.core.exceptions import ValidationError
from django.db import connection, transaction
from django.test import TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from ai_cloud import api, api_urls, calls, contracts, gates, runtime
from ai_cloud.models import Call, CallAnswer, ReleaseContract, UsageRecord
from ai_cloud.tasks import look_after_calls
from ai_cloud.testing import ROWS, ClientTestCase, ClientWorld
from deployments.models import ClientDeployment, DeploymentApiKey
from model_runtime.caller import NoAnswer
from security_ops.models import IPBlockRule, SecurityIncident
from security_ops.retention import apply_retention

ORDER = [{'position': 3, 'score': 7}, {'position': 1, 'score': 100}, {'position': 2, 'score': 50}]
EARLIER = timedelta(days=-1)


class AnswerTests(ClientTestCase):
    def test_switched_off_the_addresses_do_not_exist(self):
        call_id = self.send().json()['call_id']
        runs = self.runtime.runs
        with override_settings(AI_GATEWAY_ENABLED=False):
            self.assertEqual(self.send(number='n-2').status_code, 404)
            self.assertEqual(self.read(call_id).status_code, 404)
        self.assertEqual((self.runtime.runs, self.counts()), (runs, (0, 1, 1)))

    def test_it_is_off_unless_somebody_switches_it_on(self):
        from pathlib import Path

        from django.conf import settings

        source = (Path(settings.BASE_DIR) / 'multition' / 'settings.py').read_text(encoding='utf-8')
        self.assertIn("os.environ.get('AI_GATEWAY_ENABLED', 'false')", source)

    def test_without_a_key_nothing_is_told(self):
        for name, args in (('ai-api-run', []), ('ai-api-call', ['00000000-0000-4000-8000-000000000000'])):
            self.assertEqual(self.client.options(reverse(name, args=args)).status_code, 405)
            wrong = {'ai-api-run': self.client.get, 'ai-api-call': self.client.post}[name]
            self.assertEqual(wrong(reverse(name, args=args)).status_code, 405)

    def test_an_answer(self):
        response = self.send()
        self.assertEqual(response.status_code, 200, response.content)
        body = response.json()
        self.assertEqual([row['position'] for row in body['answer']['order']], [3, 1, 2])
        for row, right in zip(body['answer']['order'], ORDER, strict=True):
            self.assertAlmostEqual(row['score'], right['score'], places=3)
        self.assertEqual(
            {name: body[name] for name in ('model', 'state', 'is_test', 'repeated', 'model_is_stopped')},
            {'model': self.model, 'state': 'succeeded', 'is_test': True, 'repeated': False, 'model_is_stopped': False},
        )
        self.assertIn('TEST ONLY', body['notice'])
        self.assertIn('no-store', response['Cache-Control'])
        usage = UsageRecord.objects.get()
        self.assertEqual(str(usage.call_id), body['call_id'])
        self.assertEqual((usage.deployment, usage.contract, usage.release), (self.ours, self.contract, self.release))
        self.assertTrue(usage.is_test and usage.call.is_test)
        self.assertEqual(usage.month.day, 1)
        self.assertEqual(self.counts(), (0, 1, 1))

    def test_a_web_request_never_waits_long(self):
        self.send()
        run = self.runtime.questions[-1]
        self.assertLessEqual(run['time_ms'], runtime.DIRECT_TIME_MS)
        asked = len([message for message in self.runtime.questions if message['do'] != 'inspect'])
        self.assertLessEqual(max(self.runtime.waits[-asked:]), runtime.DIRECT_SECONDS)

    def test_a_usage_record_is_only_added(self):
        self.send()
        usage = UsageRecord.objects.get()
        for change in (
            usage.save, usage.delete, UsageRecord.objects.all().delete,
            lambda: UsageRecord.objects.update(duration_ms=1),
            lambda: UsageRecord.objects.bulk_update([usage], ['duration_ms']),
        ):
            with self.assertRaises(ValidationError), transaction.atomic():
                change()
        self.assertEqual(UsageRecord.objects.count(), 1)


class WhoMayCallTests(ClientTestCase):
    def refused(self, status, code='', **options):
        before, runs = Call.objects.count(), self.runtime.runs
        response = self.send(**{'number': 'other', **options})
        self.assertEqual(response.status_code, status, response.content)
        if code:
            self.assertEqual(response.json()['code'], code)
        self.assertNotIn('answer', response.json())
        self.assertEqual((Call.objects.count(), self.runtime.runs), (before, runs))
        return response.json()

    def test_keys(self):
        _, revoked = DeploymentApiKey.issue_key(deployment=self.ours, name='x', environment='test')
        DeploymentApiKey.objects.filter(name='x').update(is_active=False)
        _, old = DeploymentApiKey.issue_key(deployment=self.ours, name='y', environment='test')
        DeploymentApiKey.objects.filter(name='y').update(expires_at=timezone.now() + EARLIER)
        _, reads = DeploymentApiKey.issue_key(
            deployment=self.ours, name='z', environment='test', scopes=['inference:read']
        )
        for key, status in ((revoked, 401), (old, 401), ('mht_test_unknown', 401), (reads, 403)):
            with self.subTest(status=status):
                self.refused(status, key=key)

    def test_a_key_that_is_revoked_later_reads_nothing_either(self):
        call_id = self.send().json()['call_id']
        DeploymentApiKey.objects.filter(pk=self.key.pk).update(is_active=False)
        self.refused(401, number='n-1')
        self.assertEqual(self.read(call_id).status_code, 401)

    def test_a_client_that_is_closed(self):
        clients = ClientDeployment.objects.filter(pk=self.ours.pk)
        for values, status in (
            ({'status': 'suspended'}, 401), ({'contract_end': timezone.localdate() + EARLIER}, 401),
            ({'allowed_ip_cidrs': '10.1.2.0/24'}, 403),
        ):
            with self.subTest(values):
                clients.update(**{'status': 'active', 'contract_end': None, 'allowed_ip_cidrs': '', **values})
                self.refused(status)

    def test_only_a_running_contract_opens_a_model(self):
        rows, today = ReleaseContract.objects.filter(pk=self.contract.pk), timezone.localdate()
        good = {'status': 'approved', 'first_day': today, 'last_day': today}
        for values in (
            {'status': 'proposed'}, {'status': 'refused'}, {'status': 'ended'},
            {'first_day': today + 5 * EARLIER, 'last_day': today + EARLIER},
            {'first_day': today - EARLIER, 'last_day': today - EARLIER},
        ):
            with self.subTest(values):
                rows.update(**{**good, **values})
                self.refused(404, 'unknown_model')
        rows.update(**good)
        self.assertEqual(self.send().status_code, 200)

    def test_an_ended_contract_opens_nothing(self):
        contracts.end(self.contract, by=self.manager, reason='The test is over.')
        self.refused(404, 'unknown_model')

    def test_nobody_learns_what_another_client_has(self):
        unknown = self.refused(404, model='TEST-NOTHING@1.0')
        self.assertEqual(self.refused(404, key=self.other_raw_key), unknown)  # Of the other client.
        self.assertEqual(self.refused(404, model=f'{self.release.package.code}@9.9'), unknown)
        self.trial(label='2.0')
        self.assertEqual(self.refused(404, model=f'{self.release.package.code}@2.0'), unknown)  # Without a contract.
        self.assertEqual(self.refused(404, model="x' or 1=1"), unknown)

    def test_a_release_that_is_not_approved_never_answers(self):
        contract = self.make_contract(self.others)
        for stage in ('received', 'registered', 'tested'):
            with self.subTest(stage):
                release = self.trial(label=stage)
                ReleaseContract.objects.filter(pk=contract.pk).update(release=release)
                self.refused(404, 'unknown_model', key=self.other_raw_key, model=str(release))

    def test_a_health_model_never_answers_even_with_a_contract_in_the_database(self):
        release = self.received()
        type(self.version).objects.filter(pk=self.version.pk).update(
            release_state='pilot_approved', approved_by=self.approver
        )
        release = self.at('approved', type(release).objects.get(pk=release.pk))
        ReleaseContract.objects.filter(pk=self.contract.pk).update(release=release)
        self.refused(404, 'unknown_model', model=str(release))

    def test_a_live_key_gets_no_test_answer(self):
        call_id = self.send().json()['call_id']
        _, live = DeploymentApiKey.issue_key(deployment=self.ours, name='live')
        self.refused(403, 'test_key_needed', key=live)
        self.assertEqual(self.read(call_id, key=live).status_code, 404)

    def test_a_stopped_release(self):
        call_id = self.send().json()['call_id']
        gates.stop(self.release, by=self.engineer, reason='A mistake was found.')
        self.refused(409, 'stopped')
        self.assertTrue(self.read(call_id).json()['model_is_stopped'])

    def test_a_release_or_a_contract_that_is_stopped_while_it_runs_gives_no_answer(self):
        def end():
            contracts.end(self.contract, by=self.manager, reason='Over.')

        def stop():
            gates.stop(self.release, by=self.engineer, reason='A mistake was found.')

        for number, step in enumerate((end, stop)):
            with self.subTest(step.__name__):
                ReleaseContract.objects.update(status='approved')
                self.runtime.while_running = step
                response = self.send(number=f'stopped-{number}')
                self.assertEqual((response.status_code, response.json()['code']), (409, 'stopped'))
                self.assertNotIn('answer', response.json())
                self.assertEqual(self.counts(), (0, 0, 0))

    def test_the_rate_limit_of_the_key_counts(self):
        DeploymentApiKey.objects.filter(pk=self.key.pk).update(rate_limit_per_minute=1)
        self.assertEqual(self.send().status_code, 200)
        self.refused(429, number='n-1')


class OtherClientTests(ClientTestCase):
    """Two clients with the same release and the same request numbers."""

    def setUp(self):
        super().setUp()
        self.other_contract = self.make_contract(self.others, calls=1)

    def test_the_same_request_number_gives_two_calls(self):
        mine, theirs = self.send(), self.send({'rows': [{'first': 1, 'second': 1}]}, key=self.other_raw_key)
        self.assertEqual((mine.status_code, theirs.status_code), (200, 200))
        self.assertNotEqual(mine.json()['call_id'], theirs.json()['call_id'])
        self.assertEqual((len(mine.json()['answer']['order']), len(theirs.json()['answer']['order'])), (3, 1))
        self.assertEqual((self.counts(), self.counts(self.other_contract)), ((0, 1, 1), (0, 1, 1)))

    def test_nobody_reads_the_answer_of_another_client(self):
        call_id = self.send().json()['call_id']
        refused = self.read(call_id, key=self.other_raw_key)
        self.assertEqual(refused.status_code, 404)
        nothing = self.read('00000000-0000-4000-8000-000000000000', key=self.other_raw_key)
        self.assertEqual(refused.json(), nothing.json())
        self.assertEqual(self.read(call_id).status_code, 200)

    def test_the_calls_of_one_client_use_up_nothing_of_the_other(self):
        self.send(key=self.other_raw_key)
        self.assertEqual(self.send(key=self.other_raw_key, number='n-2').json()['code'], 'calls_used_up')
        self.assertEqual(self.send(number='n-2').status_code, 200)

    def test_two_clients_with_the_same_input_have_different_marks(self):
        self.send()
        self.send(key=self.other_raw_key)
        self.assertEqual(len(set(Call.objects.values_list('input_mark', flat=True))), 2)

    def test_there_is_no_address_for_contracts_or_usage(self):
        self.assertEqual({pattern.name for pattern in api_urls.urlpatterns}, {'ai-api-run', 'ai-api-call'})


class RequestNumberTests(ClientTestCase):
    def test_a_repeat_gives_the_first_answer_and_counts_once(self):
        first, runs = self.send().json(), self.runtime.runs
        for _ in range(3):
            again = self.send()
            self.assertEqual(again.status_code, 200)
            self.assertEqual(again.json(), {**first, 'repeated': True})
        self.assertEqual(self.read(first['call_id']).json(), {**first, 'repeated': True})
        self.assertEqual((self.runtime.runs, self.counts()), (runs, (0, 1, 1)))

    def test_the_same_number_with_something_else(self):
        self.send()
        for options in ({'data': {'rows': [{'first': 1, 'second': 2}]}}, {'model': 'TEST-OTHER@1.0'}):
            with self.subTest(options):
                response = self.send(**options)
                self.assertEqual((response.status_code, response.json()['code']), (422, 'request_number_used'))
                self.assertEqual(set(response.json()), {'code', 'detail'})  # Nothing about the first call.
        self.assertEqual(self.counts(), (0, 1, 1))

    def test_a_missing_or_wrong_number(self):
        for number, code in (
            (None, 'request_number_missing'), ('  ', 'request_number_missing'), ('a b', 'request_number_invalid'),
            ('x' * 65, 'request_number_invalid'), ('n/1', 'request_number_invalid'),
        ):
            with self.subTest(number):
                response = self.send(number=number)
                self.assertEqual((response.status_code, response.json()['code']), (400, code))
        self.assertFalse(Call.objects.exists())

    def test_a_repeat_while_the_first_runs(self):
        answers = []
        self.runtime.while_running = lambda: answers.append(self.send()) if not answers else None
        first = self.send()
        self.assertEqual(first.status_code, 200)
        self.assertEqual(answers[0].status_code, 202)
        self.assertEqual(answers[0].json()['call_id'], first.json()['call_id'])
        self.assertEqual(answers[0]['Retry-After'], '2')
        self.assertEqual(self.counts(), (0, 1, 1))

    def test_a_refusal_leaves_the_number_free(self):
        self.assertEqual(self.send({'rows': [{'first': 101, 'second': 0}]}).status_code, 422)
        self.assertFalse(Call.objects.exists())
        self.assertFalse(self.contract.months.exists())
        self.assertEqual(self.send().status_code, 200)

    def test_the_calls_of_a_month(self):
        ReleaseContract.objects.filter(pk=self.contract.pk).update(calls_each_month=2)
        for number in ('n-1', 'n-2'):
            self.assertEqual(self.send(number=number).status_code, 200)
        response = self.send(number='n-3')
        self.assertEqual((response.status_code, response.json()['code']), (429, 'calls_used_up'))
        self.assertFalse(Call.objects.filter(request_number='n-3').exists())
        self.assertEqual(self.send(number='n-2').status_code, 200)  # A repeat needs none.
        self.assertEqual(self.counts(), (0, 2, 2))
        next_month = timezone.now() + timedelta(days=32)
        with mock.patch.object(calls, 'current_billing_month_start', return_value=next_month.replace(day=1)):
            self.assertEqual(self.send(number='n-3').status_code, 200)
        self.assertEqual(sorted(self.contract.months.values_list('used', flat=True)), [1, 2])


class FailureTests(ClientTestCase):
    def test_a_failed_call_never_counts_and_can_be_sent_again(self):
        def silent():
            raise NoAnswer

        cases = (
            (silent, 503, 'unavailable'), (lambda: ({'error': 'time_limit'}, b''), 504, 'time_limit'),
            (lambda: ({'error': 'memory_limit'}, b''), 502, 'model_failed'),
            (lambda: ({'error': 'something new'}, b''), 502, 'model_failed'),
            (lambda: ({'sha256': self.release.sha256, 'outputs': [['order', [1, 2]]]}, bytes(8)), 502, 'bad_answer'),
        )
        for number, (problem, status, code) in enumerate(cases):
            with self.subTest(code, number=number):
                self.runtime.while_running = problem
                response = self.send(number=f'f-{number}')
                self.assertEqual((response.status_code, response.json()['code']), (status, code))
                self.assertEqual(response.json()['state'], 'failed')
                self.assertEqual(response['Retry-After'], '5')
                call = Call.objects.get(request_number=f'f-{number}')
                self.assertEqual((call.state, call.failure), ('failed', code))
                self.assertEqual(self.counts()[0], 0)
                self.assertEqual(self.counts()[1:], (number, number))
                seen = self.read(call.pk)
                self.assertEqual((seen.status_code, seen.json()['state'], seen.json()['code']), (200, 'failed', code))
                # The number of a failed call still belongs to its input.
                self.assertEqual(self.send({'rows': []}, number=f'f-{number}').json()['code'], 'request_number_used')
                self.runtime.while_running = lambda: None
                again = self.send(number=f'f-{number}').json()
                self.assertEqual((again['call_id'], again['repeated']), (str(call.pk), False))
                call.refresh_from_db()
                self.assertEqual((call.state, call.failure, call.attempt), ('succeeded', '', 2))

    def test_no_runtime_at_all(self):
        with override_settings(AI_RUNTIME=''):
            self.assertEqual(self.send().json()['code'], 'unavailable')
        self.assertEqual(self.counts(), (0, 0, 0))

    def test_the_answer_the_record_and_the_count_are_saved_together(self):
        for number, model in enumerate((UsageRecord, CallAnswer)):
            with self.subTest(model.__name__), mock.patch.object(model.objects, 'create', side_effect=OSError('secret')):
                with self.assertLogs('ai_cloud', 'WARNING') as logged:
                    response = self.send(number=f't-{number}')
                self.assertEqual((response.status_code, response.json()['code']), (500, 'internal_error'))
                self.assertNotIn('secret', response.content.decode() + ''.join(logged.output))
            self.assertEqual(Call.objects.get(request_number=f't-{number}').state, 'failed')
            self.assertEqual(self.counts(), (0, 0, 0))
            self.assertFalse(CallAnswer.objects.exists())

    def dead_call(self) -> Call:
        """As if the process ended while the model ran."""
        call, _ = calls.begin(self.contract, self.key, number='n-1', mark='m')
        Call.objects.filter(pk=call.pk).update(lease_until=timezone.now() - timedelta(seconds=1))
        self.assertEqual(self.counts(), (1, 0, 0))
        return call

    def test_a_call_whose_process_died_gives_its_place_back_once(self):
        call = self.dead_call()
        self.assertEqual(look_after_calls(), '1 lost calls ended, 0 answers deleted')
        self.assertEqual(look_after_calls(), '0 lost calls ended, 0 answers deleted')
        self.assertEqual(self.counts(), (0, 0, 0))
        # The process was only slow. Its answer comes too late and is thrown away.
        self.assertEqual(calls.succeed(call, {'order': ORDER}, duration_ms=1), 'lost')
        self.assertFalse(calls.fail(call, 'time_limit'))
        self.assertEqual(self.counts(), (0, 0, 0))
        self.assertFalse(CallAnswer.objects.exists())

    def test_a_dead_call_is_seen_without_the_task(self):
        call = self.dead_call()
        self.assertEqual(self.read(call.pk).json()['code'], 'lost')
        self.assertEqual(self.counts(), (0, 0, 0))

    def test_old_answers_go_also_when_a_lost_call_cannot_be_ended(self):
        self.send()
        CallAnswer.objects.update(expires_at=timezone.now())
        with mock.patch.object(calls, 'end_lost_calls', side_effect=OSError), self.assertRaises(OSError):
            look_after_calls()
        self.assertFalse(CallAnswer.objects.exists())

    def test_a_running_call_is_left_alone(self):
        calls.begin(self.contract, self.key, number='n-1', mark='m')
        look_after_calls()
        self.assertEqual(self.counts(), (1, 0, 0))

    def test_only_two_calls_wait_at_a_time(self):
        inner = {}

        def one_more():
            number = f'inner-{len(inner)}'
            if len(inner) < 2:
                inner[number] = None
                inner[number] = self.send(number=number)

        self.runtime.while_running = one_more
        self.assertEqual(self.send().status_code, 200)
        self.assertEqual([response.status_code for response in inner.values()], [200, 503])
        self.assertEqual(inner['inner-1'].json()['code'], 'busy')
        self.assertFalse(Call.objects.filter(request_number='inner-1').exists())
        self.assertEqual(self.send(number='inner-1').status_code, 200)  # The places are free again.

    def test_without_redis_there_is_no_place(self):
        with mock.patch('ai_cloud.gateway.cache') as cache:
            cache.add.side_effect = OSError
            self.assertEqual(self.send().json()['code'], 'busy')
        self.assertFalse(Call.objects.exists())


class KeptAnswerTests(ClientTestCase):
    def test_an_answer_is_encrypted_and_deleted_after_its_hours(self):
        call_id = self.send().json()['call_id']
        kept = CallAnswer.objects.get()
        self.assertNotIn(b'position', bytes(kept.body))
        self.assertAlmostEqual(
            kept.expires_at, timezone.now() + timedelta(hours=self.release.keep_result_hours),
            delta=timedelta(minutes=1),
        )
        CallAnswer.objects.update(expires_at=timezone.now())
        for response in (self.send(), self.read(call_id)):  # Also before the task came by.
            self.assertEqual((response.status_code, response.json()['code']), (410, 'answer_deleted'))
            self.assertEqual(response.json()['call_id'], call_id)
        self.assertEqual(look_after_calls(), '0 lost calls ended, 1 answers deleted')
        self.assertFalse(CallAnswer.objects.exists())
        self.assertEqual(self.send().status_code, 410)
        self.assertEqual(self.counts(), (0, 1, 1))

    def test_the_answer_of_another_call_cannot_be_put_in_its_place(self):
        self.send()
        self.send({'rows': [{'first': 1, 'second': 1}]}, number='n-2')
        first, second = Call.objects.order_by('accepted_at')
        CallAnswer.objects.filter(call=second).update(body=bytes(first.answer.body))
        self.assertEqual(self.send({'rows': [{'first': 1, 'second': 1}]}, number='n-2').status_code, 500)

    def test_nothing_is_kept_when_the_release_says_so(self):
        type(self.release)._base_manager.filter(pk=self.release.pk).update(keep_result_hours=0)
        first = self.send()
        self.assertEqual(first.status_code, 200)
        self.assertFalse(CallAnswer.objects.exists())
        self.assertEqual(self.send().status_code, 410)
        self.assertEqual(self.counts(), (0, 1, 1))

    def test_the_retention_schedule_deletes_them_too(self):
        self.send()
        CallAnswer.objects.update(expires_at=timezone.now())
        self.assertEqual(apply_retention(dry_run=True)['ai_answers_deleted'], 1)
        self.assertEqual(CallAnswer.objects.count(), 1)
        self.assertEqual(apply_retention()['ai_answers_deleted'], 1)
        self.assertFalse(CallAnswer.objects.exists())


class InputTests(ClientTestCase):
    WORD = 'Zebra4711'

    def post(self, body, content_type='application/json', **headers):
        return self.client.post(reverse('ai-api-run'), body, content_type=content_type, headers={
            'Authorization': f'Bearer {self.raw_key}', 'Idempotency-Key': 'n-1', **headers,
        })

    def test_what_is_refused_before_anything_runs(self):
        full = json.dumps({'model': self.model, 'input': ROWS})
        for body, content_type, status, code in (
            (full + ' ' * (api.MAX_BYTES + 1 - len(full)), 'application/json', 413, 'too_large'),
            ('model=x&input=y', 'application/x-www-form-urlencoded', 415, 'json_needed'),
            (full, 'text/plain', 415, 'json_needed'),
            ('{"model": ' + '[' * 100_000, 'application/json', 400, 'invalid_json'),
            ('{"model": "x", "input": {"a": ' + '[' * 900 + ']' * 900 + '}}', 'application/json', 404, 'unknown_model'),
            ('{"model": NaN}', 'application/json', 400, 'invalid_json'),
            (b'\xff\xfe', 'application/json', 400, 'invalid_json'), (' ', 'application/json', 400, 'invalid_json'),
            ('[]', 'application/json', 400, 'invalid_request'), ('{"model": "x"}', 'application/json', 400, 'invalid_request'),
            (json.dumps({'model': self.model, 'input': ROWS, 'more': 1}), 'application/json', 400, 'invalid_request'),
            (json.dumps({'model': 1, 'input': ROWS}), 'application/json', 404, 'unknown_model'),
        ):
            with self.subTest(code, body=body[:40]):
                response = self.post(body, content_type)
                self.assertEqual((response.status_code, response.json()['code']), (status, code))
        self.assertEqual(self.post(full + ' ' * (api.MAX_BYTES - len(full))).status_code, 200)

    def test_the_body_is_not_read_before_the_key_is_known(self):
        with mock.patch('django.http.request.HttpRequest.body', new_callable=mock.PropertyMock) as body:
            self.assertEqual(self.send(key='mht_test_wrong').status_code, 401)
        body.assert_not_called()

    def test_an_input_has_to_fit_the_declared_one(self):
        row = {'first': 1, 'second': 1}
        for data in (
            {}, {'rows': []}, {'rows': [row] * 101}, {'rows': [{**row, self.WORD: 1}]}, {**ROWS, self.WORD: 1},
            {'rows': [{'first': self.WORD, 'second': 1}]}, {'rows': [{'first': 100.5, 'second': 1}]},
            {'rows': [{'first': True, 'second': 1}]}, {'rows': [{'first': 10**400, 'second': 1}]},
        ):
            with self.subTest(str(data)[:60]):
                response = self.send(data)
                self.assertEqual((response.status_code, response.json()['code']), (422, 'input_refused'))
                self.assertNotIn(self.WORD, response.content.decode())
        self.assertFalse(Call.objects.exists())

    def test_numbers_that_look_like_an_attack_do_not_lock_the_client_out(self):
        for _ in range(7):
            response = self.send({'rows': "' or 1=1 union select 123-45-6789 <script>"})
            self.assertEqual(response.status_code, 422)
        self.assertFalse(SecurityIncident.objects.exists() or IPBlockRule.objects.exists())
        response = self.client.post(f'{reverse("ai-api-run")}?q=<script>', {}, content_type='application/json')
        self.assertEqual(response.status_code, 403)  # The address itself is still looked at.

    def test_an_input_is_in_no_table_log_or_error(self):
        value = 43.21875  # Exact in the numbers of the runtime too, so it would be found.
        marked = {'rows': [{'first': value, 'second': 0}, {'first': 1, 'second': 2}]}
        texts = []

        def broken():
            raise ValueError(f'could not use {value} {self.WORD}')

        def wrong():
            return {'error': f'{value}'}, b''

        with self.assertLogs(level=logging.DEBUG) as logged:
            for number, problem in enumerate((lambda: None, broken, wrong)):
                self.runtime.while_running = problem
                texts += [self.send(marked, number=f'n-{number}').content.decode() for _ in range(2)]
            for data in ({'rows': [{'first': self.WORD, 'second': value}]}, {self.WORD: value}):
                texts.append(self.send(data, number='x').content.decode())
            texts.append(self.post('{"model": "' + self.WORD).content.decode())
            texts.append(self.post(f'first={value}&x={self.WORD}', 'application/x-www-form-urlencoded').content.decode())
        texts += logged.output
        for model in apps.get_models():
            if model._meta.managed:
                texts.append(serializers.serialize('json', model._base_manager.all()))
        self.assertEqual(Call.objects.count(), 3)
        self.assertGreater(len(texts), 50)
        for text in texts:
            self.assertNotIn(self.WORD, text)
            self.assertNotIn(str(value), text)

    def test_no_audit_entry_for_an_answered_call(self):
        from accounts.models import AuditEvent

        before = AuditEvent.objects.count()
        self.send()
        self.assertEqual(AuditEvent.objects.count(), before)


class NoOpenTransactionTests(ClientWorld, TransactionTestCase):
    """Without the transaction that other tests are wrapped in."""

    def setUp(self):
        from divisions.migrations._seed import SEEDED, ensure_division

        for spec in SEEDED:
            ensure_division(apps, spec)
        type(self).build()
        super().setUp()

    def test_nothing_is_locked_while_the_model_runs(self):
        seen = []
        self.runtime.while_running = lambda: seen.append((connection.in_atomic_block, self.counts())) and None
        self.assertEqual(self.send().status_code, 200)
        self.assertEqual(seen, [(False, (1, 0, 0))])
        self.assertEqual(self.counts(), (0, 1, 1))
