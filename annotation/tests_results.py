"""The result files: what is in them, who gets them, and when they go."""

import csv
import io
import json
import zipfile
from collections import Counter
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

from django.core.exceptions import PermissionDenied
from django.test import SimpleTestCase
from django.utils import timezone

from accounts.models import AuditEvent
from annotation import batches, checking, content, export, guides, results, tasks, upkeep
from annotation.models import Batch, Item, Result
from annotation.states import StepRefused
from annotation.testing import HEALTHY, RUST, AnnotationTestCase, Kind, box, boxes
from multition.csv_cells import safe_cell
from services import projects as client_projects
from services.models import ProjectFile

Format, Status = Result.Format, Result.Status


class CellTests(SimpleTestCase):
    def test_a_formula_becomes_text(self):
        for text in ('=1+1', '+1', '-1', '@SUM(A1)', '\t=1', '\r=1', '\n=1', '  =1', '=HYPERLINK("http://x")'):
            self.assertEqual(safe_cell(text), f"'{text}")
        for text in ('Rust', 'a=b', '', 'leaf-1.png', "'x"):
            self.assertEqual(safe_cell(text), text)
        self.assertEqual(safe_cell(None), '')
        self.assertEqual(safe_cell(5), '5')


class ResultTestCase(AnnotationTestCase):
    def setUp(self):
        super().setUp()
        self.last_day = timezone.localdate() + timedelta(days=30)

    def finished(self, kind=Kind.IMAGE_CLASS, *, items=2, hidden=1, answers=None, **options):
        """A project whose only batch is finished: Anna and Ben gave ``answers`` for each item."""
        project = self.running(kind, items=items, hidden=hidden, **options)
        same = boxes(box()) if kind == Kind.BOXES else RUST
        for number in range(items):
            for person, answer in zip((self.anna, self.ben), (answers or {}).get(number, (same, same)), strict=True):
                self.answer(project, person, answer)
        decides = self.clinician if project.needs_clinician else self.checker
        for item in checking.queue(project, by=decides):
            checking.settle(item, same, by=decides)
        self.assertEqual(project.batches.get().status, 'done')
        return project

    def ask(self, project, file_format=Format.CSV, **options) -> Result:
        result = results.ask_for(
            project, file_format=file_format, by=self.coordinator, **{'ends_on': self.last_day, **options}
        )
        results.make(result.pk)
        result.refresh_from_db()
        return result

    def open_file(self, result, by=None) -> dict[str, str]:
        with zipfile.ZipFile(io.BytesIO(results.read(result, by=by or self.coordinator))) as archive:
            return {name: archive.read(name).decode() for name in archive.namelist()}

    def table(self, text: str) -> list[dict]:
        return list(csv.DictReader(io.StringIO(text, newline='')))


class FormatTests(ResultTestCase):
    def test_csv_for_classes(self):
        project = self.finished(items=3, answers={0: (RUST, HEALTHY)})
        result = self.ask(project)
        self.assertEqual((result.status, result.items), ('ready', 9))
        files = self.open_file(result)
        self.assertEqual(set(files), {'labels.csv', 'data-sheet.txt'})
        rows = self.table(files['labels.csv'])
        self.assertEqual(list(rows[0]), [
            'file', 'sha256', 'width', 'height', 'orientation', 'label', 'label_code', 'decided', 'guide_version',
        ])
        sources = ProjectFile.objects.filter(annotation_items__project=project)
        self.assertEqual({(row['file'], row['sha256']) for row in rows}, set(sources.values_list('name', 'sha256')))
        # Five test items, one hidden check and one decision look the same. Nothing says which were checks.
        self.assertEqual(Counter(row['decided'] for row in rows), {'checker': 7, 'agreed': 2})
        self.assertEqual({row['label'] for row in rows}, {'Rust'})
        self.assertEqual({row['guide_version'] for row in rows}, {'1'})

    def test_texts_have_no_size(self):
        files = self.open_file(self.ask(self.finished(Kind.TEXT_CLASS)))
        self.assertEqual(
            list(self.table(files['labels.csv'])[0]), ['file', 'sha256', 'label', 'label_code', 'decided', 'guide_version']
        )

    def boxes_project(self):
        two = boxes(box(0, 0, 30, 20), box(40, 20, 20, 20, 'healthy'))
        return self.finished(Kind.BOXES, answers={0: (two, two), 1: (boxes(), boxes())})

    def test_csv_for_boxes(self):
        rows = self.table(self.open_file(self.ask(self.boxes_project()))['labels.csv'])
        self.assertEqual(len(rows), 6 + 2 + 1)
        empty = [row for row in rows if not row['label']]
        self.assertEqual([(row['x'], row['w'], row['decided']) for row in empty], [('', '', 'agreed')])
        self.assertIn(('Healthy', '40', '20', '20', '20'), {tuple(row[key] for key in ('label', *'xywh')) for row in rows})

    def test_coco(self):
        files = self.open_file(self.ask(self.boxes_project(), Format.COCO))
        data = json.loads(files['annotations.json'])
        self.assertEqual([row['name'] for row in data['categories']], ['Rust', 'Healthy'])
        self.assertEqual([row['id'] for row in data['images']], list(range(1, 9)))
        self.assertEqual([row['id'] for row in data['annotations']], list(range(1, 9)))
        self.assertEqual({(row['width'], row['height']) for row in data['images']}, {(60, 40)})
        self.assertIn([40, 20, 20, 20], [row['bbox'] for row in data['annotations'] if row['category_id'] == 2])
        self.assertTrue(all(row['area'] == row['bbox'][2] * row['bbox'][3] for row in data['annotations']))
        empty = {row['id'] for row in data['images']} - {row['image_id'] for row in data['annotations']}
        self.assertEqual(len(empty), 1, 'a picture without a box is still there')

    def test_yolo(self):
        project = self.boxes_project()
        first, second = ProjectFile.objects.filter(annotation_items__project=project)[:2]
        ProjectFile.objects.filter(pk=first.pk).update(name='leaf.jpg')
        ProjectFile.objects.filter(pk=second.pk).update(name='LEAF.png')
        files = self.open_file(self.ask(project, Format.YOLO))
        self.assertIn('names:\n  0: "Rust"\n  1: "Healthy"\n', files['data.yaml'])
        rows = self.table(files['images.csv'])
        self.assertEqual(len({row['label_file'].casefold() for row in rows}), 8)
        self.assertEqual({row['label_file'] for row in rows}, {name for name in files if name.startswith('labels/')})
        lines = [line for row in rows for line in files[row['label_file']].splitlines()]
        self.assertIn('1 0.833333 0.750000 0.333333 0.500000', lines)
        self.assertEqual(sorted(len(files[row['label_file']].splitlines()) for row in rows), [0, *[1] * 6, 2])

    def test_a_name_never_leads_out_of_the_folder(self):
        used = set()
        for name, stem in (
            ('../../x.png', '_.._x'), ('..\\x.png', '_x'), ('/etc/x.png', '_etc_x'), ('C:x.png', 'C_x'), ('...', 'item'),
            ('a\nb.png', 'a_b'), ('Leaf.png', 'Leaf'), ('leaf.jpg', 'leaf-2'),
        ):
            with self.subTest(name=name):
                self.assertEqual(export._once(name, used), stem)

    def test_no_name_of_a_person_and_no_word_about_checks(self):
        project = self.finished(Kind.BOXES, items=2)
        for file_format in Format.values:
            text = '\n'.join(self.open_file(self.ask(project, file_format)).values())
            for person in (self.anna, self.ben, self.checker, self.coordinator, self.manager, self.owner, self.reviewer):
                for word in (person.email, person.full_name, str(person.pk)):
                    self.assertNotIn(word, text)
            for word in ('Olive Owner', 'Carl Coordinator', 'hidden', 'Hidden', 'known', *map(str, Item.objects.values_list('pk', flat=True))):
                self.assertNotIn(word, text)

    def test_names_that_are_formulas(self):
        """The label name comes from staff and the file name from the client. Both are only text."""
        project = self.new_project()
        self.agreed_guide(project, [{'name': '=1+1', 'colour': '#A8430A'}, {'name': '@x"\n', 'colour': '#3D6B1F'}])
        batch = self.fill(project, work=1)
        ProjectFile.objects.filter(annotation_items__batch=batch).update(name='-cmd.png')
        code = guides.current_guide(project).classes.first().code
        Item.objects.filter(batch=batch).update(
            status='done', settled='single', final_answer={'label': code}, final_guide=guides.current_guide(project)
        )
        Batch.objects.filter(pk=batch.pk).update(status='done', safeguard_name='x', safeguard_at=timezone.now())
        files = self.open_file(self.ask(project))
        row = self.table(files['labels.csv'])[0]
        self.assertEqual((row['file'], row['label']), ("'-cmd.png", "'=1+1"))

    def test_the_data_sheet(self):
        project = self.finished(items=3, answers={0: (RUST, HEALTHY)})
        item = Item.objects.filter(project=project, use='work', settled='agreed').first()
        batches.withdraw_item(item, reason='A face', by=self.coordinator)
        Item.objects.filter(project=project, settled='agreed').update(source_orientation=6)
        sheet = self.open_file(self.ask(project))['data-sheet.txt']
        for words in (
            'Items with a final answer: 8', 'could not be used: 1.', 'Rust, rust, 8', 'Healthy, healthy, 0',
            'without seeing each other: 1', 'gave the final answer: 7', 'Version 1, agreed on', ': 8 items',
            'from 2 items that two people labelled', 'In 1 of them', '1 pictures were stored turned',
            project.engagement.request.reference, 'all finished batches',
        ):
            self.assertIn(words, sheet)
        self.assertNotIn('A face', sheet)

    def test_a_renamed_label_and_an_older_one(self):
        project = self.finished(items=1, answers={0: (HEALTHY, HEALTHY)})
        guide = guides.save_draft(project, text='x', by=self.coordinator, labels=[
            {'name': 'Brown rust', 'colour': '#A8430A', 'code': 'rust'}, {'name': 'New one', 'colour': '#111111'},
        ])
        guides.agree(guides.send(guide, by=self.coordinator), full_name='Olive Owner', by=self.owner)
        result = self.ask(project)
        self.assertEqual(
            export.label_names(result), {'rust': 'Brown rust', 'new-one': 'New one', 'healthy': 'Healthy'}
        )
        rows = self.table(self.open_file(result)['labels.csv'])
        self.assertEqual({row['label'] for row in rows}, {'Brown rust', 'Healthy'})

    def test_the_number_of_queries_does_not_grow(self):
        small, large = self.finished(items=1), self.finished(items=4)
        counts = []
        for project in (small, large):
            result = Result.objects.select_related('project__engagement__request', 'batch').get(
                pk=self.ask(project).pk
            )
            with self.assertNumQueries(7):
                counts.append(export.build(result)[1])
        self.assertEqual(counts, [7, 10])


class StepTests(ResultTestCase):
    def test_what_can_be_asked_for(self):
        project = self.finished()
        for options in (
            {'file_format': 'coco'}, {'file_format': 'x'}, {'ends_on': timezone.localdate()},
            {'ends_on': date(2020, 1, 1)}, {'batch': batches.create_batch(project, by=self.coordinator)},
        ):
            with self.subTest(options=options), self.assertRaises(StepRefused):
                results.ask_for(project, **{'file_format': 'csv', 'ends_on': self.last_day, 'by': self.coordinator, **options})
        with self.assertRaisesMessage(StepRefused, 'no finished batch'):
            results.ask_for(self.new_project(), file_format='csv', ends_on=self.last_day, by=self.coordinator)
        results.ask_for(project, file_format='csv', ends_on=self.last_day, by=self.coordinator)
        with self.assertRaisesMessage(StepRefused, 'being made'):
            results.ask_for(project, file_format='csv', ends_on=self.last_day, by=self.coordinator)

    def test_one_batch_or_all(self):
        project = self.finished(items=1)
        self.open(self.fill(project, work=2, hidden=1))
        first = project.batches.get(number=1)
        self.assertEqual(self.ask(project).items, 7, 'the open batch is not in it')
        self.assertEqual(self.ask(project, batch=first).items, 7)

    def test_it_is_stored_encrypted_under_a_random_name(self):
        result = self.ask(self.finished())
        with result.stored.open('rb') as stored:
            sealed = stored.read()
        self.assertNotIn(b'PK', sealed[:4])
        self.assertRegex(result.stored.name, r'^annotation_results/[0-9a-f]{2}/[0-9a-f]{32}\.enc$')
        self.assertEqual(result.size, len(results.read(result, by=self.coordinator)))

    def test_making_it_twice_changes_nothing(self):
        result = self.ask(self.finished())
        self.assertEqual(results.make(result.pk), 'already made')
        # The second run was already writing when the first one finished.
        name = result.stored.name
        folder = self.media_files()

        def build(row):
            Result.objects.filter(pk=row.pk).update(status='ready', stored=name)
            return b'x', 1

        Result.objects.filter(pk=result.pk).update(status='making')
        with mock.patch.object(export, 'build', side_effect=build):
            self.assertEqual(results.make(result.pk), 'already made')
        self.assertEqual(self.media_files(), folder)

    def media_files(self) -> set[str]:
        return {str(path) for path in Path(self.media).rglob('*') if path.is_file()}

    def test_a_problem_is_shown_and_can_be_tried_again(self):
        project = self.finished()
        with mock.patch.object(export, 'build', side_effect=StepRefused('Too large.')):
            result = self.ask(project)
        self.assertEqual((result.status, result.problem), ('failed', 'Too large.'))
        with (
            mock.patch.object(export, 'build', side_effect=RuntimeError('secret')),
            self.assertLogs('annotation.results', 'ERROR'),
        ):
            result = self.ask(project)
        self.assertEqual(result.status, 'failed')
        self.assertIn('Something went wrong', result.problem)
        self.assertNotIn('secret', result.problem)
        results.ask_again(result, ends_on=self.last_day, by=self.coordinator)
        results.make(result.pk)
        result.refresh_from_db()
        self.assertEqual((result.status, result.problem), ('ready', ''))

    def test_a_file_that_would_be_too_large(self):
        with mock.patch.object(export, 'MAX_BYTES', 100):
            result = self.ask(self.finished())
        self.assertEqual(result.status, 'failed')
        self.assertIn('Choose one batch', result.problem)

    def deliver(self, project, *rows, by=None):
        return results.deliver(
            project, rows, project.engagement.milestones.first(), note='The labels.', by=by or self.coordinator
        )

    def test_the_client_gets_it_with_the_delivery(self):
        project = self.finished()
        result = self.ask(project)
        for person in (self.owner, self.reviewer):
            with self.assertRaises(PermissionDenied):
                results.read(result, by=person)
        delivery = self.deliver(project, result)
        self.assertIn('until', delivery.note)
        result.refresh_from_db()
        for person in (self.owner, self.reviewer):
            self.assertIn('labels.csv', self.open_file(result, by=person))
        for person in (self.other_owner, self.finance, self.member, self.anna, self.checker, self.other_manager):
            with self.assertRaises(PermissionDenied):
                results.read(result, by=person)
        self.assertEqual(AuditEvent.objects.filter(action='annotation.result_downloaded').count(), 2)
        client_projects.accept_delivery(delivery, by=self.owner)  # The invoice follows as for every delivery.

    def test_what_cannot_be_delivered(self):
        project, other = self.finished(), self.finished()
        ready, foreign = self.ask(project), self.ask(other)
        old = self.ask(project)
        Result.objects.filter(pk=old.pk).update(ends_on=timezone.localdate() - timedelta(days=1))
        for rows in ((), (foreign,), (old,), (ready, old)):
            with self.subTest(rows=rows), self.assertRaises(StepRefused):
                self.deliver(project, *rows)
        with self.assertRaises(StepRefused):
            results.deliver(project, [ready], other.engagement.milestones.first(), note='x', by=self.coordinator)
        self.deliver(project, ready)
        with self.assertRaises(StepRefused):
            self.deliver(project, ready)

    def test_after_the_last_day_the_file_is_gone(self):
        project = self.finished()
        result = self.ask(project)
        delivery = self.deliver(project, result)
        name, storage = result.stored.name, result.stored.storage
        Result.objects.filter(pk=result.pk).update(ends_on=timezone.localdate())
        self.assertEqual(upkeep.remove_old_results(), 0, 'the last day still counts')
        Result.objects.filter(pk=result.pk).update(ends_on=timezone.localdate() - timedelta(days=1))
        result.refresh_from_db()
        with self.assertRaisesMessage(StepRefused, 'not here any more'):
            results.read(result, by=self.owner)
        with self.captureOnCommitCallbacks(execute=True):
            self.assertEqual(upkeep.remove_old_results(), 1)
        self.assertFalse(storage.exists(name))
        result.refresh_from_db()
        self.assertEqual((result.status, result.stored.name), ('removed', ''))
        # A client who comes late, after the project was completed, can still get it.
        client_projects.accept_delivery(delivery, by=self.owner)
        project.engagement.milestones.exclude(status='accepted').update(status='accepted')
        type(project.engagement).objects.filter(pk=project.engagement_id).update(status='completed')
        results.ask_again(result, ends_on=self.last_day, by=self.coordinator)
        results.make(result.pk)
        result.refresh_from_db()
        self.assertIn('labels.csv', self.open_file(result, by=self.owner))
        type(project.engagement).objects.filter(pk=project.engagement_id).update(status='cancelled')
        Result.objects.filter(pk=result.pk).update(status='failed')
        with self.assertRaises(StepRefused):
            results.ask_again(Result.objects.get(pk=result.pk), ends_on=self.last_day, by=self.coordinator)

    def test_a_lost_task_is_started_again_and_given_up_after_a_day(self):
        result = results.ask_for(self.finished(), file_format='csv', ends_on=self.last_day, by=self.coordinator)
        with mock.patch('annotation.tasks.make_result.delay') as start:
            self.assertEqual(upkeep.make_again(), 0)
            Result.objects.update(requested_at=timezone.now() - tasks.MAKE_AGAIN_AFTER - timedelta(minutes=1))
            self.assertEqual(upkeep.make_again(), 1)
            start.assert_called_once_with(str(result.pk))
            Result.objects.update(requested_at=timezone.now() - tasks.GIVE_UP_AFTER - timedelta(minutes=1))
            upkeep.make_again()
        result.refresh_from_db()
        self.assertEqual(result.status, 'failed')


class CloseEarlyTests(AnnotationTestCase):
    def test_the_rest_is_taken_out_and_finished_items_stay(self):
        project = self.running(items=3, hidden=1)
        for person in (self.anna, self.ben):
            self.answer(project, person, RUST)
        held = self.claim_work(project, self.anna)
        hidden = self.claim_hidden(project, self.ben)
        batch = project.batches.get()
        left = Item.objects.filter(batch=batch, status='open')
        names = list(left.values_list('stored', flat=True))
        with self.assertRaises(StepRefused):
            batches.close_early(batch, reason=' ', by=self.coordinator)
        with self.captureOnCommitCallbacks(execute=True):
            batches.close_early(batch, reason='The client has enough', by=self.coordinator)
        batch.refresh_from_db()
        self.assertEqual(batch.status, 'done')
        self.assertEqual(Item.objects.filter(batch=batch, status='withdrawn', stored='').count(), len(names))
        self.assertEqual(len(names), 2)
        self.assertFalse(any(held.item.stored.storage.exists(name) for name in names))
        self.assertEqual(Item.objects.filter(batch=batch, status='done').count(), 7)
        for label in (held, hidden):  # Nobody can tell from the end of the batch what they held.
            label.refresh_from_db()
            self.assertEqual(label.status, 'released')
        with self.assertRaises(StepRefused):
            batches.close_early(batch, reason='x', by=self.coordinator)
        self.assertTrue(content.content_of(Item.objects.filter(batch=batch, use='work', status='done').get()))

    def test_only_an_open_batch(self):
        with self.assertRaises(StepRefused):
            batches.close_early(self.fill(self.new_project(), work=1), reason='x', by=self.coordinator)
