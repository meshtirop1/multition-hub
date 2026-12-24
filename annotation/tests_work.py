"""The next item, the claim, the answer, the test, the checker and the numbers."""

import dataclasses
import json
from datetime import timedelta
from unittest import mock

from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction
from django.utils import timezone

from accounts.models import AuditEvent
from annotation import batches, checking, content, guides, projects, quality, tasks, upkeep, work
from annotation.models import Agreement, Annotator, Batch, Item, Label
from annotation.states import StepRefused
from annotation.testing import HEALTHY, LABELS, RUST, AnnotationTestCase, Kind, Use, box, boxes
from annotation.tests_access import place
from security_ops.privacy import build_export_archive, collect_personal_data, plan_or_execute_erasure
from services import files
from services import projects as client_projects
from workspace.models import Notification


class NextItemTests(AnnotationTestCase):
    def test_two_people_and_never_a_third(self):
        project = self.running(items=1)
        self.join(project, self.cara)
        self.pass_test(project, self.cara)
        first, second = self.claim_work(project, self.anna), self.claim_work(project, self.ben)
        self.assertEqual(first.item_id, second.item_id)
        self.assertEqual({first.place, second.place}, {1, 2})
        self.assertIsNone(self.claim_work(project, self.cara))
        work.save_label(first, RUST, by=self.anna)
        self.assertIsNone(self.claim_work(project, self.cara))
        work.save_label(second, HEALTHY, by=self.ben)
        self.assertIsNone(self.claim_work(project, self.cara), 'a disagreement goes to a checker, not to a third person')

    def test_the_database_itself_has_no_room_for_a_third_label(self):
        """Whatever the code does wrong, these rows cannot exist."""
        project = self.running(items=1)
        first, second = self.claim_work(project, self.anna), self.claim_work(project, self.ben)
        third = Annotator.objects.create(project=project, person=self.cara)
        row = {
            'item': first.item, 'annotator': third, 'guide': first.guide, 'known': False,
            'expires_at': timezone.now() + timedelta(hours=1),
        }
        for place_taken in (1, 2, 3, 0, None):
            with self.subTest(place=place_taken), self.assertRaises(IntegrityError), transaction.atomic():
                Label.objects.create(**row, place=place_taken)
        with self.assertRaises(IntegrityError), transaction.atomic():
            Label.objects.create(**row | {'annotator': second.annotator}, place=None, status='released')
        with self.assertRaises(IntegrityError), transaction.atomic():
            Label.objects.filter(pk=first.pk).update(place=2)

    def test_pressing_next_twice_gives_the_same_item(self):
        project = self.running(items=3)
        self.assertEqual(work.next_task(project, by=self.anna).id, work.next_task(project, by=self.anna).id)

    def test_nobody_labels_the_same_item_twice(self):
        project = self.running(items=4)
        seen = [self.answer(project, self.anna, RUST).item_id for _ in range(4)]
        self.assertEqual(len(set(seen)), 4)
        self.assertIsNone(self.claim_work(project, self.anna))

    def test_an_item_for_one_person(self):
        project = self.running(items=2, double_share=0)
        self.answer(project, self.anna, RUST)
        self.answer(project, self.ben, RUST)
        self.assertEqual(set(project.items.filter(use=Use.WORK).values_list('settled', flat=True)), {'single'})

    def test_a_claim_ends_and_the_item_goes_on(self):
        project = self.running(items=1, double_share=0)
        label = self.claim_work(project, self.anna)
        self.assertIsNone(self.claim_work(project, self.ben))
        self.expire(label)
        self.assertEqual(self.claim_work(project, self.ben).item_id, label.item_id)
        for step in (lambda: work.save_label(label, RUST, by=self.anna), lambda: work.keep(label, by=self.anna),
                     lambda: work.read_content(label, by=self.anna), lambda: work.ask_checker(label, by=self.anna)):
            with self.assertRaisesMessage(StepRefused, work.TIME_OVER):
                step()

    def expire(self, label):
        Label.objects.filter(pk=label.pk).update(expires_at=timezone.now() - timedelta(seconds=1))

    def test_after_the_time_the_answer_is_refused_for_ordinary_and_hidden_items_alike(self):
        """If only a hidden check could still be saved late, that would give it away."""
        project = self.running(items=2)
        for claim in (self.claim_work, self.claim_hidden):
            label = claim(project, self.anna)
            self.expire(label)
            with self.assertRaisesMessage(StepRefused, work.TIME_OVER):
                work.save_label(label, RUST, by=self.anna)
            self.assertGreaterEqual(upkeep.release_old_claims(), 1)
            label.refresh_from_db()
            self.assertEqual((label.status, label.place), ('released', None))

    def test_an_item_that_was_given_back_can_be_taken_again(self):
        project = self.running(items=1)
        label = self.claim_work(project, self.anna)
        self.expire(label)
        again = self.claim_work(project, self.anna)
        self.assertEqual((again.pk, again.status), (label.pk, 'claimed'))
        work.save_label(again, RUST, by=self.anna)

    def test_more_time_while_the_page_is_open(self):
        project = self.running(items=1)
        label = self.claim_work(project, self.anna)
        Label.objects.filter(pk=label.pk).update(expires_at=timezone.now() + timedelta(minutes=1))
        self.assertGreater(work.keep(label, by=self.anna), timezone.now() + timedelta(minutes=50))
        start = timezone.now() - work.LONGEST_CLAIM + timedelta(minutes=5)
        Label.objects.filter(pk=label.pk).update(claimed_at=start, expires_at=timezone.now() + timedelta(minutes=1))
        self.assertLess(work.keep(label, by=self.anna), timezone.now() + timedelta(minutes=6), 'but not forever')

    def test_nothing_from_a_batch_that_is_not_open(self):
        project = self.running(items=1)
        self.fill(project, work=3, hidden=1)
        self.answer(project, self.anna, RUST)
        self.assertIsNone(self.claim(project, self.anna))

    def test_no_work_when_the_data_agreement_ended(self):
        project = self.running(items=2)
        label = self.claim_work(project, self.anna)
        client_projects.mark_personal_data(project.engagement, by=self.coordinator)
        for step in (lambda: work.next_task(project, by=self.anna), lambda: work.read_content(label, by=self.anna),
                     lambda: work.save_label(label, RUST, by=self.anna)):
            with self.assertRaisesMessage(StepRefused, work.STOPPED):
                step()

    def test_a_file_the_client_deleted_is_gone_here_as_well(self):
        project = self.running(items=2)
        label = self.claim_work(project, self.anna)
        files.remove_file(label.item.source, by=self.owner)
        with self.assertRaises(StepRefused):
            work.read_content(label, by=self.anna)
        name, storage = label.item.stored.name, label.item.stored.storage
        with self.captureOnCommitCallbacks(execute=True):
            self.assertEqual(upkeep.drop_removed_files(), 1)
        self.assertFalse(storage.exists(name))
        self.assertNotEqual(self.claim_work(project, self.anna).item_id, label.item_id)

    def test_items_come_in_a_random_order(self):
        project = self.running(items=12)
        firsts = set()
        for _ in range(12):
            with transaction.atomic():
                firsts.add(self.claim(project, self.anna).item_id)
                transaction.set_rollback(True)
        self.assertGreater(len(firsts), 1)

    def test_a_new_guide_counts_for_new_claims_and_old_labels_keep_theirs(self):
        project = self.running(items=3)
        done, open_claim = self.answer(project, self.anna, RUST), self.claim_work(project, self.anna)
        labels = [{**LABELS[0], 'code': 'rust'}, {**LABELS[1], 'code': 'healthy'}, {'name': 'Mould', 'colour': '#111111'}]
        self.agreed_guide(project, labels)
        with self.assertRaises(StepRefused):
            work.save_label(open_claim, {'label': 'mould'}, by=self.anna)
        work.save_label(open_claim, RUST, by=self.anna)
        newer = self.answer(project, self.anna, {'label': 'mould'})
        versions = [Label.objects.get(pk=label.pk).guide.version for label in (done, open_claim, newer)]
        self.assertEqual(versions, [1, 1, 2])


class AnswerStepTests(AnnotationTestCase):
    def both(self, project, first, second) -> Item:
        """Anna and Ben answer the same item."""
        a, b = self.claim_work(project, self.anna), self.claim_work(project, self.ben)
        self.assertEqual(a.item_id, b.item_id)
        work.save_label(a, first, by=self.anna)
        work.save_label(b, second, by=self.ben)
        return Item.objects.get(pk=a.item_id)

    def test_two_that_agree(self):
        item = self.both(self.running(items=1), RUST, RUST)
        self.assertEqual((item.status, item.settled, item.final_answer), ('done', 'agreed', RUST))

    def test_boxes_that_agree_and_that_do_not(self):
        project = self.running(Kind.BOXES, items=1)
        item = self.both(project, boxes(box(10, 10, 20, 20)), boxes(box(12, 10, 20, 20)))
        self.assertEqual((item.status, item.final_answer), ('done', boxes(box(11, 10, 20, 20))))
        project = self.running(Kind.BOXES, items=1)
        item = self.both(project, boxes(box(10, 10, 20, 20)), boxes())
        self.assertEqual((item.status, item.review_reason), ('review', 'disagree'))

    def test_texts(self):
        project = self.running(Kind.TEXT_CLASS, items=1)
        label = self.claim_work(project, self.anna)
        body, content_type = work.read_content(label, by=self.anna)
        self.assertEqual(content_type, 'text/plain')
        self.assertTrue(body.startswith(b'Text number'))

    def test_a_disagreement_goes_to_a_checker(self):
        project = self.running(items=1)
        item = self.both(project, RUST, HEALTHY)
        self.assertEqual((item.status, item.review_reason), ('review', 'disagree'))
        self.assertEqual(list(checking.queue(project, by=self.checker)), [item])
        checking.settle(item, HEALTHY, by=self.checker)
        item.refresh_from_db()
        self.assertEqual((item.settled, item.final_answer, item.settled_by), ('checker', HEALTHY, self.checker))
        scores = dict(item.labels.values_list('annotator__person__email', 'score'))
        self.assertEqual(scores, {self.anna.email: 0, self.ben.email: 1})
        with self.assertRaises(StepRefused):
            checking.settle(item, RUST, by=self.checker)

    def test_the_checker_sees_both_answers_without_names(self):
        project = self.running(items=1)
        item = self.both(project, RUST, HEALTHY)
        sides = checking.sides(item, by=self.checker)
        self.assertEqual([side.letter for side in sides], ['A', 'B'])
        self.assertCountEqual([side.answer for side in sides], [RUST, HEALTHY])
        self.assertEqual({field.name for field in dataclasses.fields(checking.Side)}, {'letter', 'answer', 'note', 'guide_version'})
        for secret in (str(self.anna.pk), self.anna.email, self.anna.full_name):
            self.assertNotIn(secret, repr(sides))

    def test_asking_a_checker(self):
        project = self.running(items=1)
        a, b = self.claim_work(project, self.anna), self.claim_work(project, self.ben)
        work.ask_checker(a, note='  Rust or  mould? ', by=self.anna)
        work.ask_checker(a, by=self.anna)
        item = Item.objects.get(pk=a.item_id)
        self.assertEqual((item.status, item.review_reason), ('review', 'asked'))
        work.save_label(b, RUST, by=self.ben)
        self.assertEqual([side.note for side in checking.sides(item, by=self.checker) if side.note], ['Rust or mould?'])
        checking.settle(item, HEALTHY, by=self.checker)
        a.refresh_from_db()
        self.assertIsNone(a.score, 'it does not count against the person who asked')

    def ask(self, project, *people, claim=None):
        labels = []
        for person in people:
            labels.append((claim or self.claim_work)(project, person))
            work.ask_checker(labels[-1], by=person)
        return labels

    def test_with_ten_questions_waiting_a_person_has_to_answer_or_wait(self):
        project = self.running(items=5, hidden=2)
        with mock.patch('annotation.work.MOST_QUESTIONS', 3):
            hidden = self.ask(project, self.anna, claim=self.claim_hidden)[0]
            first = self.ask(project, self.anna, self.anna)[0]
            for claim in (self.claim_hidden, self.claim_work):
                with transaction.atomic():
                    label = claim(project, self.anna)
                    with self.assertRaisesMessage(StepRefused, work.TOO_MANY_QUESTIONS):
                        work.ask_checker(label, by=self.anna)
                    transaction.set_rollback(True)
            self.ask(project, self.ben)  # Everybody has their own limit.
            self.answer(project, self.anna, RUST)
            # The oldest question is about the hidden check. Deciding the next one ends both.
            checking.settle(first.item, RUST, by=self.checker)
            annotator = hidden.annotator
            self.assertEqual(work.waiting_questions(annotator).count(), 1)
            self.ask(project, self.anna)

    def test_a_question_does_not_wait_forever(self):
        """The same time for both kinds, so the limit tells nobody which question was about a hidden check."""
        project = self.running(items=2)
        labels = self.ask(project, self.anna, claim=self.claim_hidden) + self.ask(project, self.anna)
        self.assertEqual(work.waiting_questions(labels[0].annotator).count(), 2)
        Label.objects.filter(pk__in=[row.pk for row in labels]).update(
            saved_at=timezone.now() - work.QUESTION_WAITS + timedelta(minutes=1)
        )
        self.assertEqual(work.waiting_questions(labels[0].annotator).count(), 2)
        Label.objects.filter(pk__in=[row.pk for row in labels]).update(saved_at=timezone.now() - work.QUESTION_WAITS)
        self.assertEqual(work.waiting_questions(labels[0].annotator).count(), 0)

    def test_an_answer_after_the_checker_decided_is_kept_and_changes_nothing(self):
        project = self.running(items=1)
        a, b = self.claim_work(project, self.anna), self.claim_work(project, self.ben)
        work.ask_checker(a, by=self.anna)
        checking.settle(a.item, HEALTHY, by=self.checker)
        work.save_label(b, RUST, by=self.ben)
        b.refresh_from_db()
        self.assertEqual((b.status, b.score, Item.objects.get(pk=b.item_id).final_answer), ('saved', 0, HEALTHY))

    def test_sending_twice(self):
        """The page repeats the answer when it did not hear back. Changing it afterwards is not possible."""
        label = self.claim_work(self.running(items=1), self.anna)
        work.save_label(label, RUST, by=self.anna)
        work.save_label(label, RUST, by=self.anna)
        with self.assertRaisesMessage(StepRefused, work.ALREADY_SENT):
            work.save_label(label, HEALTHY, by=self.anna)
        with self.assertRaises(StepRefused):
            work.ask_checker(label, by=self.anna)

    def test_a_wrong_answer_leaves_the_claim_open(self):
        label = self.claim_work(self.running(Kind.BOXES, items=1), self.anna)
        with self.assertRaises(StepRefused):
            work.save_label(label, boxes(box(1000, 0)), by=self.anna)
        label.refresh_from_db()
        self.assertEqual(label.status, 'claimed')

    def test_a_checker_looks_at_every_label_of_an_intern(self):
        project = self.new_project(open_to_interns=True, double_share=0)
        self.join(project, self.checker, role='annotation-checker')
        self.agreed_guide(project)
        self.open(self.fill(project, work=1, test=5, hidden=1))
        place(self.anna)
        self.join(project, self.anna)
        self.pass_test(project, self.anna)
        item = self.answer(project, self.anna, RUST).item
        item.refresh_from_db()
        self.assertEqual((item.status, item.review_reason), ('review', 'intern'))

    def test_the_last_item_closes_the_batch_and_measures_it(self):
        project = self.running(items=2)
        with self.captureOnCommitCallbacks(execute=True):
            self.both(project, RUST, RUST)
            self.assertEqual(project.batches.get().status, 'open')
            self.both(project, HEALTHY, HEALTHY)
        self.assertEqual(project.batches.get().status, 'done')
        agreement = Agreement.objects.get(batch=project.batches.get())
        self.assertEqual((agreement.method, agreement.items, agreement.same, agreement.score), ('kappa', 2, 2, 1))
        self.assertEqual(Agreement.objects.get(project=project, batch=None).items, 2)
        self.assertTrue(Notification.objects.filter(recipient=self.coordinator, title__startswith='A batch').exists())

    def test_the_agreement_counts_answers_from_before_a_checker(self):
        project = self.running(items=3)
        for first, second in ((RUST, RUST), (HEALTHY, HEALTHY), (RUST, HEALTHY)):
            item = self.both(project, first, second)
        checking.settle(item, RUST, by=self.checker)
        agreement = quality.measure(project.batches.get())
        self.assertEqual((agreement.items, agreement.same), (3, 2))
        self.assertAlmostEqual(agreement.score, 1 / 3)

    def test_an_item_that_is_taken_out_leaves_the_agreement(self):
        project = self.running(items=2)
        self.both(project, RUST, RUST)
        with self.captureOnCommitCallbacks(execute=True):
            item = self.both(project, HEALTHY, HEALTHY)
        with self.captureOnCommitCallbacks(execute=True):
            batches.withdraw_item(item, reason='x', by=self.coordinator)
        self.assertEqual(Agreement.objects.get(batch__isnull=False).items, 1)


class TestTests(AnnotationTestCase):
    """The test before the work."""

    def started(self, tests: int = 5):
        project = self.new_project()
        self.join(project, self.checker, role='annotation-checker')
        self.agreed_guide(project)
        self.open(self.fill(project, work=2, test=tests, hidden=1))
        self.join(project, self.anna)
        return project

    def test_no_real_work_before_the_test(self):
        project = self.started()
        for _ in range(5):
            task = work.next_task(project, by=self.anna)
            self.assertTrue(task.is_test)
            label = Label.objects.select_related('item').get(pk=task.id)
            self.assertEqual(label.item.use, 'test')
            with self.assertRaises(StepRefused):
                work.ask_checker(label, by=self.anna)
            work.save_label(label, RUST, by=self.anna)
        annotator = Annotator.objects.get(project=project, person=self.anna)
        self.assertEqual((annotator.status, annotator.test_score), ('working', 100))
        self.assertFalse(work.next_task(project, by=self.anna).is_test)

    def test_the_pass_mark(self):
        for right, passed in ((4, True), (3, False)):
            with self.subTest(right=right):
                project = self.started()
                for number in range(5):
                    self.answer(project, self.anna, RUST if number < right else HEALTHY)
                status = Annotator.objects.get(project=project, person=self.anna).status
                self.assertEqual(status, 'working' if passed else 'failed')

    def test_another_try_uses_new_items(self):
        project = self.started()
        self.pass_test(project, self.anna, HEALTHY)
        annotator = Annotator.objects.get(project=project, person=self.anna)
        with self.assertRaisesMessage(StepRefused, work.FAILED):
            work.next_task(project, by=self.anna)
        with self.assertRaises(StepRefused):
            checking.allow_another_try(annotator, by=self.checker)
        self.open(self.fill(project, work=1, test=5, hidden=1))
        checking.allow_another_try(annotator, by=self.checker)
        self.pass_test(project, self.anna)
        annotator.refresh_from_db()
        self.assertEqual((annotator.status, annotator.attempt), ('working', 2))
        self.assertEqual(Label.objects.filter(annotator=annotator, item__use='test').count(), 10)

    def test_a_test_that_lost_items(self):
        project = self.started(tests=6)
        for _ in range(5):
            self.answer(project, self.anna, RUST)
        self.assertEqual(Annotator.objects.get(project=project, person=self.anna).status, 'testing')
        left = project.items.filter(use='test').exclude(labels__isnull=False).get()
        batches.withdraw_item(left, reason='x', by=self.coordinator)
        self.assertFalse(work.next_task(project, by=self.anna).is_test)
        self.assertEqual(Annotator.objects.get(project=project, person=self.anna).status, 'working')

    def test_too_few_items_left_to_judge(self):
        project = self.started()
        for _ in range(4):
            self.answer(project, self.anna, RUST)
        left = project.items.filter(use='test').exclude(labels__isnull=False).get()
        batches.withdraw_item(left, reason='x', by=self.coordinator)
        with self.assertRaisesMessage(StepRefused, work.NOT_READY):
            work.next_task(project, by=self.anna)

    def test_no_test_before_a_batch_is_open(self):
        project = self.new_project()
        self.join(project, self.checker, role='annotation-checker')
        self.join(project, self.anna)
        with self.assertRaisesMessage(StepRefused, work.NOT_READY):
            work.next_task(project, by=self.anna)
        self.agreed_guide(project)
        self.fill(project, work=1, test=5, hidden=1)
        with self.assertRaisesMessage(StepRefused, work.NOT_READY):
            work.next_task(project, by=self.anna)


class SecretTests(AnnotationTestCase):
    """What an annotator could learn from anything the steps hand out."""

    def test_a_task_holds_nothing_but_what_is_on_the_screen(self):
        project = self.running(items=2)
        ordinary = work.next_task(project, by=self.anna) if self.claim_work(project, self.anna) else None
        work.save_label(Label.objects.get(pk=ordinary.id), RUST, by=self.anna)
        hidden = work.next_task(project, by=self.anna) if self.claim_hidden(project, self.anna) else None
        self.assertEqual(Label.objects.get(pk=hidden.id).item.use, 'hidden')
        a, b = dataclasses.asdict(ordinary), dataclasses.asdict(hidden)
        self.assertEqual(set(a), {
            'id', 'kind', 'is_test', 'width', 'height', 'guide_version', 'labels', 'expires_at',
        })
        for field in ('id', 'expires_at'):
            a.pop(field), b.pop(field)
        self.assertEqual(a, b, 'a hidden check looks like every other item')
        item = Label.objects.get(pk=ordinary.id).item
        text = json.dumps([dataclasses.asdict(ordinary), dataclasses.asdict(hidden)], default=str)
        for secret in (
            item.pk, item.source_id, item.source.name, item.batch_id, project.engagement_id, self.client_org.name,
            project.engagement.request.reference, self.client_org.pk, self.ben.pk, item.stored.name,
        ):
            self.assertNotIn(str(secret), text)

    def test_two_people_get_different_addresses_for_one_item(self):
        project = self.running(items=1)
        a, b = self.claim_work(project, self.anna), self.claim_work(project, self.ben)
        self.assertEqual(a.item_id, b.item_id)
        self.assertNotEqual(a.pk, b.pk)
        self.assertNotIn(a.item_id, (a.pk, b.pk))

    def test_steps_answer_the_same_for_a_hidden_check(self):
        """Right or wrong, saved or asked: the same answer, the same status, and no message."""
        project = self.running(items=3)
        for act in (
            lambda label: work.save_label(label, RUST, by=self.anna),
            lambda label: work.save_label(label, HEALTHY, by=self.anna),
            lambda label: work.ask_checker(label, note='x', by=self.anna),
        ):
            outcomes = []
            for claim in (self.claim_work, self.claim_hidden):
                before = Notification.objects.filter(recipient=self.anna).count(), AuditEvent.objects.count()
                with transaction.atomic():
                    label = claim(project, self.anna)
                    result = act(label)
                    label.refresh_from_db()
                    after = Notification.objects.filter(recipient=self.anna).count(), AuditEvent.objects.count()
                    outcomes.append((result, label.status, label.score, after == before))
                    transaction.set_rollback(True)
            self.assertEqual(outcomes[0], outcomes[1])
            self.assertEqual(outcomes[0][0], None)

    def test_asking_about_a_hidden_check_reaches_no_queue(self):
        project = self.running(items=1)
        label = self.claim_hidden(project, self.anna)
        work.ask_checker(label, by=self.anna)
        self.assertFalse(checking.queue(project, by=self.checker).exists())
        self.assertEqual(Item.objects.get(pk=label.item_id).status, 'done')

    def test_hidden_checks_come_only_while_there_is_real_work(self):
        project = self.running(items=1, hidden=3)
        self.answer(project, self.anna, RUST)
        with mock.patch('annotation.work._hidden_rate', return_value=1):
            self.assertIsNone(self.claim(project, self.anna))

    def test_any_number_of_people_get_a_hidden_check(self):
        project = self.running(items=2, hidden=1)
        self.join(project, self.cara)
        self.pass_test(project, self.cara)
        claims = [self.claim_hidden(project, person) for person in (self.anna, self.ben, self.cara)]
        self.assertEqual(len({label.item_id for label in claims}), 1)

    def test_how_often_a_check_comes(self):
        project = self.running(items=4, hidden=1)
        self.assertEqual(work._hidden_rate(project), 0.2)
        project = self.running(items=1, hidden=3)
        self.assertEqual(work._hidden_rate(project), work.MOST_HIDDEN)

    def test_the_export_of_personal_data_does_not_show_the_checks(self):
        project = self.running(items=2)
        work.save_label(self.claim_hidden(project, self.anna), RUST, by=self.anna)
        self.answer(project, self.anna, RUST)
        quality.check_annotators()
        data = collect_personal_data(self.anna.email)['sections']
        rows = data['annotation_labels']['records']
        self.assertEqual(len(rows), 7)
        for row in rows:
            self.assertEqual(set(row), {
                'id', 'annotator', 'guide', 'status', 'claimed_at', 'expires_at', 'saved_at', 'answer', 'note',
            })
        self.assertEqual({'pause_note', 'counts_from'} & set(data['annotation_places']['records'][0]), set())
        text = json.dumps(data, default=str)
        for item in project.items.all():
            self.assertNotIn(str(item.pk), text)
        self.assertNotIn('known_answer', text)
        # What is left out is said once for all labels, in the same words for everybody.
        self.assertEqual(data['annotation_labels']['held_back'], Label.WHY_WITHHELD)
        self.answer(project, self.ben, RUST)
        others = collect_personal_data(self.ben.email)['sections']
        for section in ('annotation_labels', 'annotation_places'):
            self.assertEqual(others[section]['held_back'], data[section]['held_back'])
        self.assertIn('notes for the checkers', data['annotation_places']['held_back'])
        build_export_archive(self.anna.email)

    def test_erasure_keeps_the_labels_without_words_of_the_person(self):
        project = self.running(items=1)
        label = self.claim_work(project, self.anna)
        work.ask_checker(label, note='Anna is not sure', by=self.anna)
        plan = plan_or_execute_erasure(self.anna.email, execute=True)
        self.assertIn('Labels made in annotation projects', plan.retain)
        label.refresh_from_db()
        self.assertEqual((label.note, label.annotator.person.full_name), ('', 'Erased user'))
        self.assertFalse(projects.team(project).filter(user=self.anna).exists())

    def test_messages_name_no_client_and_no_annotator(self):
        project = self.running(items=1)
        self.answer(project, self.anna, RUST)
        self.answer(project, self.ben, RUST)
        texts = ' '.join(
            f'{row.title} {row.body} {row.link_url}' for row in Notification.objects.filter(title__contains=project.name)
        )
        self.assertTrue(texts)
        for secret in (self.client_org.name, project.engagement.request.reference, self.anna.email, self.ben.full_name):
            self.assertNotIn(secret, texts)


class QualityTests(AnnotationTestCase):
    def check(self, project, person, answer, times: int = 1):
        for _ in range(times):
            work.save_label(self.claim_hidden(project, person), answer, by=person)

    def test_falling_quality_pauses_and_tells_the_checker(self):
        project = self.running(items=1, hidden=12)
        annotator = Annotator.objects.get(project=project, person=self.anna)
        self.check(project, self.anna, HEALTHY, 4)
        self.assertEqual(quality.check_annotators(), 0, 'four are too few to judge')
        self.check(project, self.anna, HEALTHY)
        annotator.refresh_from_db()
        self.assertEqual(annotator.status, 'working', 'not at the moment the answer is saved')
        self.assertEqual(quality.check_annotators(), 1)
        annotator.refresh_from_db()
        self.assertEqual(annotator.status, 'paused')
        with self.assertRaisesMessage(StepRefused, work.PAUSED):
            work.next_task(project, by=self.anna)
        self.assertTrue(Notification.objects.filter(recipient=self.checker, title__startswith='An annotator was').exists())
        self.assertFalse(Notification.objects.filter(recipient=self.anna, title__contains='paused').exists())

        checking.resume(annotator, by=self.checker)
        self.check(project, self.anna, HEALTHY, 4)
        self.assertEqual(quality.check_annotators(), 0, 'it starts again from zero')
        with self.assertRaises(StepRefused):
            checking.resume(annotator, by=self.checker)

    def test_good_answers_do_not_pause(self):
        project = self.running(items=1, hidden=10)
        self.check(project, self.anna, HEALTHY, 2)
        self.check(project, self.anna, RUST, 8)
        self.assertEqual(quality.check_annotators(), 0)

    def test_a_paused_person_can_finish_what_is_on_the_screen(self):
        project = self.running(items=2)
        label = self.claim_work(project, self.anna)
        checking.pause(Annotator.objects.get(project=project, person=self.anna), note='Look', by=self.checker)
        self.assertEqual(work.next_task(project, by=self.anna).id, str(label.pk))
        work.save_label(label, RUST, by=self.anna)
        with self.assertRaisesMessage(StepRefused, work.PAUSED):
            work.next_task(project, by=self.anna)

    def test_numbers_for_staff(self):
        project = self.running(items=2, hidden=2)
        self.check(project, self.anna, RUST)
        self.check(project, self.anna, HEALTHY)
        quality.check_annotators()
        for person, answer in ((self.anna, RUST), (self.ben, HEALTHY)):
            self.answer(project, person, answer)
        checking.settle(Item.objects.get(project=project, status='review'), RUST, by=self.checker)
        with self.assertNumQueries(1):
            rows = {row.person.email: row for row in quality.for_staff(project)}
        anna, ben = rows[self.anna.email], rows[self.ben.email]
        self.assertEqual((anna.saved, anna.known_count, anna.known_score), (3, 2, 0.5))
        self.assertEqual((anna.decided_count, anna.decided_score, ben.decided_score), (1, 1, 0))

    def test_numbers_an_annotator_sees_move_once_a_day_and_not_too_early(self):
        project = self.running(items=11, hidden=2)
        annotator = Annotator.objects.get(project=project, person=self.anna)
        self.check(project, self.anna, HEALTHY)
        quality.check_annotators()
        quality.refresh_shown_numbers()
        annotator.refresh_from_db()
        self.assertEqual((annotator.shown_score, annotator.shown_accepted), (None, 0), 'they would be about checks alone')
        for person in (self.anna, self.ben):
            for _ in range(11):
                self.answer(project, person, RUST)
        annotator.refresh_from_db()
        self.assertIsNone(annotator.shown_score)
        quality.refresh_shown_numbers()
        annotator.refresh_from_db()
        self.assertEqual((annotator.shown_score, annotator.shown_accepted), (92, 11))


class UpkeepTests(AnnotationTestCase):
    def test_every_part_runs(self):
        done = tasks.upkeep()
        self.assertEqual(set(done.values()), {0})
        self.assertEqual(len(done), 5)

    def test_one_broken_part_does_not_stop_the_others(self):
        with mock.patch('annotation.quality.check_annotators', side_effect=ValueError), self.assertLogs('annotation.tasks'):
            done = tasks.upkeep()
        self.assertEqual((done['annotators_paused'], done['batches_measured']), ('failed', 0))

    def test_lost_tasks_run_again(self):
        project = self.running(items=1)
        batch = batches.create_batch(project, by=self.coordinator)
        batches.add_items(batch, [self.upload(project.engagement)[0].pk], by=self.coordinator)
        self.assertEqual(upkeep.prepare_again(), 0, 'it may still be running')
        batch.items.update(created_at=timezone.now() - timedelta(hours=1))
        self.assertEqual(upkeep.prepare_again(), 1)
        self.assertEqual(batch.items.get().status, 'open')
        self.answer(project, self.anna, RUST)
        self.answer(project, self.ben, RUST)
        self.assertEqual(Batch.objects.filter(status='done', agreement=None).count(), 1)
        self.assertEqual(upkeep.measure_again(), 1)
        self.assertEqual(upkeep.measure_again(), 0)

    def test_the_way_through_with_the_guide_and_the_names(self):
        """The records a data sheet needs are all there."""
        project = self.running(items=1)
        batch = project.batches.get()
        guide = guides.current_guide(project)
        self.assertEqual((guide.agreed_name, guide.agreed_by), ('Olive Owner', self.owner))
        self.assertTrue(batch.safeguard_name)
        self.assertTrue(content.content_of(project.items.first()))
        with self.assertRaises(PermissionDenied):
            batches.open_batch(batch, by=self.anna)
