"""The message to who signs next, and the same releases in the list of tasks."""

from unittest import mock

from django.core import mail
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from ai_cloud import gates
from ai_cloud.testing import ReleaseTestCase
from multition.testing import grant, make_user
from workspace.models import Notification


class MessageTests(ReleaseTestCase):
    def told(self) -> list[str]:
        """Who got an email since the last question."""
        found = sorted(message.to[0].partition('@')[0] for message in mail.outbox)
        mail.outbox.clear()
        return found

    def signed(self, *signature):
        with self.captureOnCommitCallbacks(execute=True):
            return self.sign(*signature)

    def test_each_person_hears_when_it_is_their_turn(self):
        release = self.trial()
        self.assertEqual(self.told(), ['engineer'])
        for gate, person, part, following in (
            ('registered', self.engineer, 'main', ['tester']), ('tested', self.tester, 'main', ['approver']),
            ('approved', self.approver, 'main', ['clinician']), ('approved', self.clinician, 'clinical', []),
        ):
            self.signed(release, gate, person, part)
            with self.subTest(gate, part=part):
                self.assertEqual(self.told(), following)
        self.assertEqual(Notification.objects.filter(category='task').count(), 4)
        note = Notification.objects.get(recipient=self.tester)
        self.assertEqual(note.link_url, release.get_absolute_url())

    def test_only_people_who_may_sign_this_release(self):
        """Not who made the release, not a superuser without the role, not somebody of another division."""
        grant(self.engineer, 'ai-model-tester', self.division)
        far = make_user('far@multition.example')
        grant(far, 'ai-model-tester', self.plain_division)
        release = self.trial()
        mail.outbox.clear()
        self.signed(release, 'registered', self.engineer)
        self.assertEqual(self.told(), ['tester'])

    def test_the_mail_says_little(self):
        release = self.received()
        mail.outbox.clear()
        with self.captureOnCommitCallbacks(execute=True):
            gates.sign(release, 'registered', by=self.engineer, evidence='Very private words.')
        message = mail.outbox[0]
        self.assertIn('PKG-TABLE-01@1.0', message.subject)
        self.assertIn(release.get_absolute_url(), message.body)
        for secret in ('Very private', release.sha256, 'Only to order rows', 'table-model', 'engineer@'):
            self.assertNotIn(secret, message.subject + message.body)

    def test_a_new_look_at_the_file_repeats_nothing(self):
        release = self.trial()
        self.told()
        with self.captureOnCommitCallbacks(execute=True):
            gates.check_again(release, by=self.tester)
        self.assertEqual(self.told(), [])

    def test_no_message_before_the_file_was_opened(self):
        self.runtime.place['no_internet'] = False
        release = self.trial()
        self.assertEqual(self.told(), [])
        self.assertEqual(gates.waiting_for(self.engineer), [])
        self.runtime.place['no_internet'] = True
        with self.captureOnCommitCallbacks(execute=True):
            gates.check_again(release, by=self.tester)
        self.assertEqual(self.told(), ['engineer'])

    def test_nobody_hears_about_a_release_that_ended(self):
        release = self.trial()
        self.told()
        with self.captureOnCommitCallbacks(execute=True):
            gates.refuse(release, 'registered', by=self.engineer, evidence='No.')
        self.assertEqual(self.told(), [])

    def test_a_failing_message_stops_nothing(self):
        release = self.trial()
        for broken, gate, person in (
            ('services.tasks.send_email.delay', 'registered', self.engineer),
            ('services.tasks.send_mail', 'tested', self.tester),
            ('ai_cloud.notifications.notify_user', 'approved', self.approver),
        ):
            with self.subTest(broken), mock.patch(broken, side_effect=OSError('no mail today')) as call:
                self.signed(release, gate, person)
                self.assertTrue(call.called)
        release.refresh_from_db()
        self.assertEqual((release.stage, release.decisions.count()), ('tested', 3))
        # The list does not depend on the messages.
        self.assertEqual([found for found, _ in gates.waiting_for(self.clinician)], [release])


class TaskListTests(ReleaseTestCase):
    def names(self, person) -> list[str]:
        return [f'{release.label} {rule.name}' for release, rule in gates.waiting_for(person)]

    def test_the_list_follows_the_gates(self):
        release = self.trial()
        people = {'engineer': 'Registered', 'tester': 'Tested', 'approver': 'Approved', 'clinician': 'Approved, clinical part'}
        for (gate, part), signer in zip(
            (('registered', 'main'), ('tested', 'main'), ('approved', 'main'), ('approved', 'clinical')), people, strict=True
        ):
            for name in (*people, 'manager', 'superuser', 'elsewhere', 'nobody'):
                with self.subTest(gate, part=part, person=name):
                    expected = [f't1 {people[name]}'] if name == signer else []
                    self.assertEqual(self.names(getattr(self, name)), expected)
            self.sign(release, gate, getattr(self, signer), part)
        for name in people:
            self.assertEqual(self.names(getattr(self, name)), [])

    def test_no_clinical_part_and_no_stopped_ones(self):
        plain = self.trial(self.plain_division)
        for gate, person in (('registered', self.engineer), ('tested', self.tester)):
            self.sign(plain, gate, person)
        self.assertEqual(self.names(self.approver), ['t1 Approved'])
        self.sign(plain, 'approved', self.approver)
        self.assertEqual(self.names(self.clinician), [])
        other = self.at('registered')
        gates.stop(other, by=self.manager, reason='-')
        self.assertEqual(self.names(self.tester), [])

    def test_the_dashboard(self):
        release = self.at('registered')
        self.client.force_login(self.tester)
        page = self.client.get(reverse('workspace:dashboard'))
        self.assertContains(page, f'href="{release.get_absolute_url()}"')
        self.assertContains(page, 'Your turn')
        self.assertEqual(page.context['stats']['my_open_tasks'], 1)
        self.client.force_login(self.nobody)
        self.assertContains(self.client.get(reverse('workspace:dashboard')), 'No open tasks assigned to you.')

    def test_somebody_without_a_role_costs_nothing(self):
        self.at('registered')
        with CaptureQueriesContext(connection) as queries:
            self.assertEqual(gates.waiting_for(self.nobody), [])
        self.assertLessEqual(len(queries), 1)
