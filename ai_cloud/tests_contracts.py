"""Contracts: who may take each step, what is refused, and their pages."""

from datetime import timedelta
from unittest import mock

from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, connection, transaction
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from accounts.models import AuditEvent
from ai_cloud import contracts, gates
from ai_cloud.models import Call, ReleaseContract
from ai_cloud.testing import ClientTestCase
from deployments.models import ClientDeployment
from multition.testing import grant, make_user
from services.states import StepRefused

LIST, NEW = 'ai_cloud:contracts', 'ai_cloud:contract_new'


class ContractTests(ClientTestCase):
    def proposal(self, **options) -> ReleaseContract:
        return self.make_contract(self.others, status='proposed', **options)

    def test_who_may_take_each_step(self):
        proposal = self.proposal()
        for name in ('engineer', 'tester', 'clinician', 'elsewhere', 'nobody'):
            person = getattr(self, name)
            for step in (
                lambda: contracts.propose(
                    self.release, by=person, client_code='CLI-B', calls_each_month=1,
                    first_day=timezone.localdate(), last_day=timezone.localdate(),
                ),
                lambda: contracts.approve(proposal, by=person),
                lambda: contracts.refuse(proposal, by=person, reason='x'),
                lambda: contracts.end(self.contract, by=person, reason='x'),
            ):
                with self.subTest(name), self.assertRaises(PermissionDenied):
                    step()

    def test_nobody_approves_an_own_proposal(self):
        proposal = self.proposal()
        with self.assertRaises(PermissionDenied):
            contracts.approve(proposal, by=self.manager)
        contract = contracts.propose(
            self.release, by=self.superuser, client_code='CLI-A', calls_each_month=1,
            first_day=self.contract.last_day + timedelta(days=1), last_day=self.contract.last_day + timedelta(days=9),
        )
        with self.assertRaises(PermissionDenied):
            contracts.approve(contract, by=self.superuser)
        second_account = make_user('second@multition.example')
        grant(second_account, 'division-manager', self.division)
        type(second_account).objects.filter(pk=second_account.pk).update(email=self.manager.email.upper())
        second_account.refresh_from_db()
        with self.assertRaises(PermissionDenied):
            contracts.approve(proposal, by=second_account)
        with self.assertRaises(IntegrityError), transaction.atomic():
            ReleaseContract.objects.filter(pk=proposal.pk).update(status='approved', decided_by=self.manager)

    def test_what_a_contract_can_be_for(self):
        today = timezone.localdate()
        not_approved, health = self.trial(label='2.0'), self.received()
        ended = ClientDeployment.objects.create(
            client_code='CLI-C', organization_name='C', contract_end=today - timedelta(days=1)
        )
        for change, words in (
            ({'release': not_approved}, 'technical test model'), ({'release': health}, 'technical test model'),
            ({'client_code': 'CLI-NO'}, 'no client'), ({'client_code': ended.client_code}, 'not active'),
            ({'last_day': today - timedelta(days=1)}, 'before the first'), ({'calls_each_month': 0}, 'greater than'),
            ({'first_day': today - timedelta(days=9), 'last_day': today - timedelta(days=1)}, 'over already'),
            ({'client_code': 'CLI-A'}, 'already has a contract'),
        ):
            terms = {
                'release': self.release, 'client_code': 'CLI-B', 'first_day': today, 'last_day': today,
                'calls_each_month': 5, **change,
            }
            with self.subTest(change), self.assertRaisesMessage(StepRefused, words):
                contracts.propose(terms.pop('release'), by=self.manager, **terms)
        self.assertEqual(ReleaseContract.objects.count(), 1)

    def test_an_approval_looks_at_everything_again(self):
        proposal = self.proposal()
        gates.stop(self.release, by=self.engineer, reason='A mistake was found.')
        with self.assertRaisesMessage(StepRefused, contracts.ONLY_TESTS):
            contracts.approve(proposal, by=self.approver)

    def test_a_decision_is_made_once_and_recorded(self):
        proposal = self.proposal()
        contracts.refuse(proposal, by=self.manager, reason='Not now.')
        for step in (
            lambda: contracts.approve(proposal, by=self.approver),
            lambda: contracts.refuse(proposal, by=self.approver, reason='x'),
            lambda: contracts.end(proposal, by=self.approver, reason='x'),
        ):
            with self.assertRaises(StepRefused):
                step()
        contracts.end(self.contract, by=self.manager, reason='Over.')
        names = AuditEvent.objects.filter(action__startswith='ai_cloud.contract_').values_list('action', flat=True)
        self.assertCountEqual(names, [
            'ai_cloud.contract_proposed', 'ai_cloud.contract_approved', 'ai_cloud.contract_proposed',
            'ai_cloud.contract_refused', 'ai_cloud.contract_ended',
        ])

    def test_after_an_ended_contract_a_new_one_is_possible(self):
        contracts.end(self.contract, by=self.manager, reason='New terms.')
        self.make_contract(self.ours, calls=5)
        self.assertEqual(self.send().status_code, 200)

    def test_the_database_takes_no_contract_that_is_not_a_test(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            ReleaseContract.objects.update(is_test=False)


class ContractPageTests(ClientTestCase):
    def as_(self, person):
        self.client.logout()
        if person:
            self.client.force_login(person)

    def test_who_may_open_each_address(self):
        roles = {'approver': 200, 'manager': 200, 'superuser': 200, 'engineer': 403, 'tester': 403, 'clinician': 403,
                 'nobody': 403, None: 302}
        for url, elsewhere in (
            (reverse(LIST), 200), (reverse(NEW), 200), (self.contract.get_absolute_url(), 404),
        ):
            for name, status in {**roles, 'elsewhere': elsewhere}.items():
                with self.subTest(url, person=name):
                    self.as_(getattr(self, name) if name else None)
                    self.assertEqual(self.client.get(url).status_code, status)

    def test_other_divisions_are_not_in_the_list(self):
        self.as_(self.elsewhere)
        self.assertContains(self.client.get(reverse(LIST)), 'There are no contracts yet.')
        page = self.client.get(reverse(NEW))
        self.assertNotContains(page, str(self.release))

    def test_propose_approve_and_end_on_the_pages(self):
        today = timezone.localdate()
        self.as_(self.manager)
        form = {
            'step': 'propose', 'client_code': 'CLI-B', 'release': self.release.pk, 'first_day': today,
            'last_day': today, 'calls_each_month': 5,
        }
        self.assertContains(self.client.post(reverse(NEW), {**form, 'client_code': 'CLI-NO'}), 'no client with exactly')
        self.assertContains(self.client.post(reverse(NEW), {**form, 'last_day': ''}), 'This was not saved.')
        response = self.client.post(reverse(NEW), form)
        contract = ReleaseContract.objects.get(deployment=self.others)
        address = contract.get_absolute_url()
        self.assertRedirects(response, address)
        self.assertNotContains(self.client.get(address), 'Approve this contract')
        self.assertEqual(self.client.post(address, {'step': 'approve'}).status_code, 403)
        self.as_(self.approver)
        self.assertContains(self.client.post(address, {'step': 'approve'}, follow=True), 'The contract is approved.')
        page = self.client.post(address, {'step': 'end', 'note': 'It is <over>.'}, follow=True)
        self.assertContains(page, 'It is &lt;over&gt;.')
        self.assertContains(page, 'Ended early')

    def test_the_page_shows_calls_and_no_answer(self):
        self.send()
        self.runtime.while_running = lambda: ({'error': 'time_limit'}, b'')
        self.send(number='n-2')
        self.as_(self.manager)
        page = self.client.get(self.contract.get_absolute_url())
        self.assertContains(page, '1 of 10')
        self.assertContains(page, 'The model took too long')
        self.assertContains(page, 'Answered')
        for hidden in ('position', 'n-2', Call.objects.first().input_mark):
            self.assertNotContains(page, hidden)

    def test_the_pages_say_when_the_gateway_is_off(self):
        self.as_(self.manager)
        words = 'The addresses for clients are switched off'
        self.assertNotContains(self.client.get(reverse(LIST)), words)
        with self.settings(AI_GATEWAY_ENABLED=False):
            self.assertContains(self.client.get(reverse(LIST)), words)

    def test_lists_are_paged_and_need_no_query_for_each_row(self):
        self.as_(self.manager)
        self.send()

        def queries(url):
            with CaptureQueriesContext(connection) as captured:
                self.assertEqual(self.client.get(url).status_code, 200)
            return len(captured)

        address = self.contract.get_absolute_url()
        queries(address)
        before = queries(address), queries(reverse(LIST))
        call, today = Call.objects.get(), timezone.localdate()
        Call.objects.bulk_create([
            Call(
                deployment=self.ours, contract=self.contract, release=self.release, is_test=True, key_prefix='x',
                request_number=f'r{number}', input_mark='m', state='failed', failure='lost', month=call.month,
                lease_until=timezone.now(),
            ) for number in range(30)
        ])
        with mock.patch.object(contracts, '_record'):
            for number in range(26):
                day = today + timedelta(days=100 + number)
                self.make_contract(self.ours, status='proposed', first_day=day, last_day=day)
        self.assertLessEqual(queries(address), before[0] + 1)  # The page number counts once more.
        self.assertLessEqual(queries(reverse(LIST)), before[1] + 1)
        self.assertContains(self.client.get(address), 'Page 1 of 2')
        self.assertContains(self.client.get(reverse(LIST), {'q': 'CLI-A'}), 'Page 1 of 2')

    def test_nobody_changes_records_in_the_admin(self):
        self.send()
        self.client.force_login(self.superuser)
        usage = self.contract.usage_records.get()
        for record in (self.contract, self.contract.months.get(), usage.call, usage):
            name = record._meta.model_name
            with self.subTest(name):
                self.assertEqual(self.client.get(reverse(f'admin:ai_cloud_{name}_changelist')).status_code, 200)
                self.assertEqual(self.client.get(reverse(f'admin:ai_cloud_{name}_add')).status_code, 403)
                for action in ('change', 'delete'):
                    address = reverse(f'admin:ai_cloud_{name}_{action}', args=[record.pk])
                    self.assertEqual(self.client.post(address, {'post': 'yes'}).status_code, 403)
        page = self.client.get(reverse('admin:ai_cloud_call_change', args=[usage.call_id]))
        self.assertNotContains(page, usage.call.input_mark)
