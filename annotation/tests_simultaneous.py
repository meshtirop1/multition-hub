"""People who press "next" and "save" at the same moment, on real connections. Needs row locks, so SQLite skips it."""

import shutil
import tempfile
import threading
from unittest import mock

from django.apps import apps
from django.core.cache import cache
from django.db import connections
from django.test import TransactionTestCase, override_settings, skipUnlessDBFeature

from accounts.models import User
from annotation import batches, checking, work
from annotation.models import Annotator, Batch, Item, Label
from annotation.states import StepRefused
from annotation.testing import HEALTHY, RUST, AnnotationWorld, Use
from divisions.migrations._seed import SEEDED, ensure_division
from multition.testing import make_user
from services.testing import SCANNER


@skipUnlessDBFeature('has_select_for_update')
class SimultaneousTests(AnnotationWorld, TransactionTestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        folder = tempfile.mkdtemp(prefix='annotation-test-')
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        settings = override_settings(MEDIA_ROOT=folder, **SCANNER)
        settings.enable()
        self.addCleanup(settings.disable)
        scanner = mock.patch('security_ops.malware.is_clean', return_value=True)
        scanner.start()
        self.addCleanup(scanner.stop)
        for spec in SEEDED:  # Another test of this kind may have emptied the tables.
            ensure_division(apps, spec)
        type(self).build()

    def together(self, *steps) -> list:
        """Run the steps at once. Returns what each one gave back, "refused", or the error."""
        barrier, results = threading.Barrier(len(steps)), [None] * len(steps)

        def run(number, step):
            try:
                barrier.wait(10)
                results[number] = step()
            except StepRefused:
                results[number] = 'refused'
            except Exception as error:  # A deadlock must show up in the test and not only in the thread.
                results[number] = error
            finally:
                connections.close_all()  # Of this thread. PostgreSQL cannot drop the test database otherwise.

        threads = [threading.Thread(target=run, args=pair) for pair in enumerate(steps)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(60)
        self.assertEqual([result for result in results if isinstance(result, Exception)], [])
        return results

    @staticmethod
    def fresh(person) -> User:
        """Each request has an account object of its own."""
        return User.objects.get(pk=person.pk)

    def crowd(self, project, size: int) -> list:
        """More people who may start with the work at once."""
        people = [make_user() for _ in range(size)]
        self.join(project, *people)
        for person in people:
            Annotator.objects.create(project=project, person=person, status='working')
        return people

    def assert_two_at_most(self, project):
        for item in Item.objects.filter(project=project, use=Use.WORK):
            labels = item.labels.exclude(status=Label.Status.RELEASED)
            self.assertLessEqual(labels.count(), 2)
            self.assertEqual(labels.values('annotator').distinct().count(), labels.count())

    def test_eight_people_press_next_for_one_item(self):
        project = self.running(items=1)
        people = self.crowd(project, 8)
        with mock.patch('annotation.work._hidden_rate', return_value=0):
            for _round in range(3):  # Somebody who found the row locked asks again.
                self.together(*[
                    lambda person=person: work.next_task(project, by=self.fresh(person)) for person in people
                ])
                self.assert_two_at_most(project)
        self.assertEqual(Label.objects.filter(item__project=project, status='claimed').count(), 2)

    def test_everybody_gets_something_while_there_is_enough(self):
        project = self.running(items=10)
        people = self.crowd(project, 8)
        with mock.patch('annotation.work._hidden_rate', return_value=0):
            tasks = self.together(*[
                lambda person=person: work.next_task(project, by=self.fresh(person)) for person in people
            ])
        self.assertNotIn(None, tasks)
        self.assert_two_at_most(project)

    def test_one_person_presses_next_four_times(self):
        project = self.running(items=5)
        tasks = self.together(*[lambda: work.next_task(project, by=self.fresh(self.anna))] * 4)
        self.assertEqual(len({task.id for task in tasks}), 1)

    def test_an_old_claim_is_given_to_one_person(self):
        project = self.running(items=1, double_share=0)
        label = self.claim_work(project, self.anna)
        Label.objects.filter(pk=label.pk).update(expires_at=label.claimed_at)
        people = self.crowd(project, 4)
        with mock.patch('annotation.work._hidden_rate', return_value=0):
            tasks = self.together(
                *[lambda person=person: work.next_task(project, by=self.fresh(person)) for person in people],
                lambda: work.save_label(label, RUST, by=self.fresh(self.anna)),
            )
        self.assertEqual(tasks[-1], 'refused')
        self.assertEqual(sum(task is not None for task in tasks[:-1]), 1)

    def test_both_answers_arrive_together(self):
        project = self.running(items=1)
        a, b = self.claim_work(project, self.anna), self.claim_work(project, self.ben)
        self.together(
            lambda: work.save_label(a, RUST, by=self.fresh(self.anna)),
            lambda: work.save_label(b, HEALTHY, by=self.fresh(self.ben)),
        )
        self.assertEqual(Item.objects.get(pk=a.item_id).status, 'review')

    def test_the_last_two_items_close_the_batch_once(self):
        project = self.running(items=2, double_share=0)
        a, b = self.claim_work(project, self.anna), self.claim_work(project, self.ben)
        self.together(
            lambda: work.save_label(a, RUST, by=self.fresh(self.anna)),
            lambda: work.save_label(b, RUST, by=self.fresh(self.ben)),
        )
        self.assertEqual(Batch.objects.get(project=project).status, 'done')

    def test_two_checkers_decide_one_item(self):
        project = self.running(items=1)
        self.answer(project, self.anna, RUST)
        item = self.answer(project, self.ben, HEALTHY).item
        results = self.together(
            lambda: checking.settle(item, RUST, by=self.fresh(self.checker)) and 'done',
            lambda: checking.settle(item, HEALTHY, by=self.fresh(self.clinician)) and 'done',
        )
        self.assertCountEqual(results, ['done', 'refused'])

    def test_an_item_is_taken_out_while_it_is_labelled(self):
        project = self.running(items=1)
        label = self.claim_work(project, self.anna)
        self.together(
            lambda: work.save_label(label, RUST, by=self.fresh(self.anna)),
            lambda: batches.withdraw_item(label.item, reason='x', by=self.fresh(self.coordinator)) and None,
        )
        self.assertEqual(Item.objects.get(pk=label.item_id).status, 'withdrawn')
        self.assertFalse(Label.objects.filter(item=label.item, status='claimed').exists())
