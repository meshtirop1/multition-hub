"""Before the work: pictures and texts, the label guide, batches and known answers."""

import io
from datetime import timedelta
from unittest import mock

from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError, transaction
from django.test import SimpleTestCase
from django.utils import timezone
from PIL import Image

from annotation import answers, batches, content, guides, projects
from annotation.access_rules import CHECKER, CLINICIAN
from annotation.models import AnnotationProject, Batch, Item, LabelClass, LabelGuide, Result
from annotation.states import StepRefused
from annotation.testing import HEALTHY, LABELS, RUST, AnnotationTestCase, Kind, Use, box, boxes, picture
from services import files
from services import projects as client_projects
from services.models import ProjectFile
from services.testing import StateChartTest
from workspace.models import Notification

SECRET = b'Client One farm at 1.2921 S, 36.8219 E'


def with_metadata(kind: str) -> bytes:
    """A picture with a position, a comment, a small preview and a profile, as a phone or a drone makes it."""
    image = Image.new('RGB', (60, 40), (10, 120, 30))
    exif = Image.Exif()
    exif[0x010E] = SECRET.decode()
    exif[0x0112] = 6  # The camera was held upright.
    exif.get_ifd(0x8825)[1] = 'S'
    exif.get_ifd(0x8825)[2] = (1.0, 17.0, 31.0)
    written = io.BytesIO()
    if kind == 'JPEG':
        image.save(written, 'JPEG', exif=exif, comment=SECRET, icc_profile=SECRET)
    else:
        from PIL.PngImagePlugin import PngInfo

        words = PngInfo()
        words.add_text('Comment', SECRET.decode())
        image.save(written, 'PNG', exif=exif, pnginfo=words, icc_profile=SECRET)
    return written.getvalue() + SECRET  # And something after the end of the picture.


class PictureTests(SimpleTestCase):
    def test_only_the_pixels_stay(self):
        for kind in ('JPEG', 'PNG'):
            with self.subTest(kind=kind):
                original = with_metadata(kind)
                self.assertIn(SECRET[:10], original)
                prepared = content.prepare_image(original)
                self.assertNotIn(SECRET[:10], prepared.content)
                self.assertNotIn(b'Exif', prepared.content)
                self.assertNotIn(b'eXIf', prepared.content)
                self.assertNotIn(b'iCCP', prepared.content)
                clean = Image.open(io.BytesIO(prepared.content))
                self.assertFalse(clean.getexif())
                self.assertFalse({'comment', 'icc_profile', 'Comment', 'exif'} & set(clean.info))

    def test_it_is_turned_the_right_way_up(self):
        prepared = content.prepare_image(with_metadata('JPEG'))
        self.assertEqual((prepared.width, prepared.height, prepared.orientation), (40, 60, 6))
        self.assertEqual(Image.open(io.BytesIO(prepared.content)).size, (40, 60))

    def test_other_kinds_of_pictures(self):
        for mode in ('L', 'RGBA', 'P', '1', 'LA'):
            with self.subTest(mode=mode):
                self.assertEqual(content.prepare_image(picture(mode=mode)).content_type, 'image/png')
        self.assertEqual(content.prepare_image(picture(kind='JPEG')).content_type, 'image/jpeg')

    def test_transparent_parts_become_white(self):
        written = io.BytesIO()
        Image.new('RGBA', (20, 20), (0, 0, 0, 0)).save(written, 'PNG')
        prepared = content.prepare_image(written.getvalue())
        self.assertEqual(Image.open(io.BytesIO(prepared.content)).getpixel((3, 3)), (255, 255, 255))

    def test_refused(self):
        huge = picture(size=(20001, 16))
        many = picture(size=(8000, 5001), mode='1')
        for name, data in {
            'damaged': picture()[:60], 'text': b'hello', 'gif': picture(kind='GIF'), 'deep': picture(mode='I;16'),
            'wide': huge, 'large': many, 'tiny': picture(size=(5, 5)),
        }.items():
            with self.subTest(name=name), self.assertRaises(content.NotUsable):
                content.prepare_image(data)

    def test_the_size_is_checked_before_the_pixels_are_read(self):
        """A small file that claims to be enormous."""
        data = bytearray(picture())
        data[16:24] = (30000).to_bytes(4, 'big') * 2
        import zlib

        data[29:33] = zlib.crc32(bytes(data[12:29])).to_bytes(4, 'big')
        with self.assertRaisesMessage(content.NotUsable, 'too large'):
            content.prepare_image(bytes(data))

    def test_text(self):
        prepared = content.prepare_text('\ufeffOne\r\ntwo\x00\u202e three'.encode())
        self.assertEqual(prepared.content.decode(), 'One\ntwo three')
        for bad in (b'\xff\xfe\x00', b'  \n ', b'x' * 20001):
            with self.assertRaises(content.NotUsable):
                content.prepare_text(bad)


class ProjectTests(AnnotationTestCase):
    def test_the_safeguard_follows_the_division(self):
        self.assertEqual(self.new_project().safeguard, 'location_hidden')
        for slug, regulated, expected in (
            ('health', True, 'deidentified'), ('transport', False, 'faces_blurred'),
            ('tourism', False, 'nobody_named'), ('law', False, 'nobody_named'),
            ('pharmacy', True, 'deidentified'),
        ):
            division = type(self.division)(slug=slug, is_regulated=regulated)
            self.assertEqual(projects.safeguard_for(division), expected)

    def test_the_name_does_not_name_the_client(self):
        for name in ('Client One leaves', 'Set for ann client', 'CLIENT   ONE'):
            with self.subTest(name=name), self.assertRaises(StepRefused):
                self.new_project(name=name)
        self.assertEqual(str(self.new_project(name='Leaves of clients')), 'Leaves of clients')

    def test_bad_settings(self):
        for wrong in ({'double_share': 101}, {'pass_mark': 0}, {'kind': 'video'}, {'name': ''}):
            with self.subTest(wrong=wrong), self.assertRaises(StepRefused):
                self.new_project(**wrong)

    def test_not_in_a_closed_client_project(self):
        project = self.new_project()
        client_projects.cancel_project(project.engagement, reason='x', by=self.coordinator)
        with self.assertRaises(StepRefused):
            projects.create_project(project.engagement, name='x', kind='boxes', by=self.coordinator)
        with self.assertRaises(StepRefused):
            batches.create_batch(project, by=self.coordinator)


class StateChartTests(StateChartTest, AnnotationTestCase):
    chart_of = 'annotation'

    def chart_records(self):
        project = self.new_project()
        guide = self.agreed_guide(project)
        batch = self.fill(project, work=1)
        batches.confirm_safeguard(batch, full_name='Carl Coordinator', by=self.coordinator)
        result = Result.objects.create(
            project=project, number=1, format='csv', ends_on=timezone.localdate(), stored='annotation_results/x.enc'
        )
        return {LabelGuide: guide, Batch: batch, Result: result}


class GuideTests(AnnotationTestCase):
    def write(self, project, text='Look closely.', labels=LABELS):
        return guides.save_draft(project, text=text, labels=labels, by=self.coordinator)

    def test_a_version_that_was_sent_never_changes(self):
        project = self.new_project()
        guide = self.write(project)
        self.assertEqual(self.write(project, 'Better.').pk, guide.pk, 'a draft is changed in place')
        guide.refresh_from_db()
        guides.send(guide, by=self.coordinator)
        newer = self.write(project, 'Better still.')
        self.assertEqual((newer.version, LabelGuide.objects.get(pk=guide.pk).text), (2, 'Better.'))
        guide.refresh_from_db()
        guide.text = 'Something else'
        with self.assertRaises(ValidationError):
            guide.save()
        with self.assertRaises(ValidationError):
            guide.classes.first().save()

    def test_the_client_agrees_to_the_version_they_read(self):
        project = self.new_project()
        first = guides.send(self.write(project), by=self.coordinator)
        second = guides.send(self.write(project, 'New words.'), by=self.coordinator)
        with self.assertRaises(StepRefused):
            guides.agree(first, full_name='Olive Owner', by=self.owner)
        self.assertIsNone(guides.current_guide(project))
        guides.agree(second, full_name='Olive Owner', by=self.owner)
        self.assertEqual(guides.current_guide(project), second)
        with self.assertRaises(StepRefused):
            guides.agree(second, full_name='Olive Owner', by=self.owner)

    def test_the_old_version_counts_until_the_new_one_is_agreed(self):
        project = self.new_project()
        first = self.agreed_guide(project)
        second = guides.send(self.write(project, 'New words.'), by=self.coordinator)
        self.assertEqual(guides.current_guide(project), first)
        guides.ask_for_changes(second, note='Explain rust.', by=self.owner)
        self.assertEqual(guides.current_guide(project), first)
        third = guides.send(self.write(project, 'Rust is brown.'), by=self.coordinator)
        guides.agree(third, full_name='Olive Owner', by=self.owner)
        self.assertEqual(guides.current_guide(project), third)
        first.refresh_from_db()
        self.assertEqual(first.status, 'replaced')

    def test_labels_keep_their_code_when_they_are_renamed(self):
        project = self.new_project()
        self.agreed_guide(project)
        guide = self.write(project, labels=[
            {'name': 'Brown rust', 'colour': '#A8430A', 'code': 'rust'}, {'name': 'Rust', 'colour': '#111111'},
        ])
        self.assertEqual([(row.code, row.name) for row in guide.classes.all()], [('rust', 'Brown rust'), ('rust-2', 'Rust')])

    def test_the_first_nine_labels_have_a_number_key(self):
        labels = [{'name': f'Kind {number}', 'colour': f'#0000{number:02d}'} for number in range(1, 12)]
        keys = [row.key for row in self.write(self.new_project(), labels=labels).classes.all()]
        self.assertEqual(keys, [*'123456789', '', ''])

    def test_refused(self):
        project = self.new_project()
        rust = LABELS[0]
        for name, text, labels in (
            ('no text', ' ', LABELS), ('one class', 'x', [rust]), ('same name', 'x', [rust, {**rust, 'name': 'RUST', 'colour': '#111111'}]),
            ('same colour', 'x', [rust, {'name': 'Other', 'colour': '#a8430a'}]), ('no colour', 'x', [rust, {'name': 'Other', 'colour': 'red'}]),
            ('no name', 'x', [rust, {'name': ' ', 'colour': '#111111'}]), ('strange code', 'x', [rust, {**LABELS[1], 'code': 'x'}]),
            ('client in the text', 'Leaves of Client One.', LABELS),
            ('client in a label', 'x', [rust, {'name': 'Client One', 'colour': '#111111'}]),
        ):
            with self.subTest(name=name), self.assertRaises(StepRefused):
                self.write(project, text, labels)
        self.assertFalse(LabelGuide.objects.exists())

    def test_a_label_of_a_known_answer_stays(self):
        project = self.new_project()
        self.join(project, self.checker, role=CHECKER)
        self.agreed_guide(project)
        self.fill(project, test=1)
        guide = self.write(project, labels=[LABELS[1] | {'code': 'healthy'}, {'name': 'Mould', 'colour': '#111111'}])
        with self.assertRaisesMessage(StepRefused, 'known answer'):
            guides.send(guide, by=self.coordinator)

    def without_rust(self, project):
        """The client agreed to a guide with rust, and a newer one without it waits for them."""
        self.join(project, self.checker, role=CHECKER)
        self.agreed_guide(project)
        labels = [LABELS[1] | {'code': 'healthy'}, {'name': 'Mould', 'colour': '#111111'}]
        return guides.send(self.write(project, labels=labels), by=self.coordinator)

    def test_no_known_answer_with_a_label_that_the_waiting_version_leaves_out(self):
        project = self.new_project()
        waiting = self.without_rust(project)
        with self.assertRaisesMessage(StepRefused, 'leaves out the label "Rust"'):
            self.fill(project, test=1)
        self.assertFalse(Item.objects.exclude(use=Use.WORK).exists())
        self.fill(project, test=1, answer=HEALTHY)
        guides.ask_for_changes(waiting, note='We need rust.', by=self.owner)
        self.fill(project, test=1)

    def test_a_version_that_no_longer_fits_the_known_answers_goes_back_to_staff(self):
        """The client cannot repair it, so they do not agree to it and staff hear about it."""
        project = self.new_project()
        waiting = self.without_rust(project)
        with mock.patch('annotation.batches.refuse_dropped_labels'):  # As it was before this was checked.
            self.fill(project, test=1)
        Notification.objects.all().delete()
        with self.assertRaisesMessage(StepRefused, guides.NEEDS_A_CORRECTION):
            guides.agree(waiting, full_name='Olive Owner', by=self.owner)
        waiting.refresh_from_db()
        self.assertEqual((waiting.status, waiting.agreed_at), ('returned', None))
        self.assertEqual(guides.current_guide(project).version, 1)
        told = Notification.objects.get(recipient=self.coordinator)
        self.assertIn('known answer', told.body)
        self.assertFalse(Notification.objects.filter(recipient=self.owner).exists())


class BatchTests(AnnotationTestCase):
    def ready(self, kind=Kind.IMAGE_CLASS, **options):
        project = self.new_project(kind, **options)
        self.join(project, self.checker, role=CHECKER)
        self.join(project, self.clinician, role=CLINICIAN)
        self.agreed_guide(project)
        return project

    def test_items_are_our_own_encrypted_copy(self):
        project = self.ready()
        item = self.fill(project, work=1).items.get()
        self.assertEqual((item.status, item.width, item.height), ('open', 60, 40))
        with item.stored.open('rb') as stored:
            self.assertTrue(stored.read().startswith(b'MLT1'))
        for word in ('client', str(project.pk), str(item.pk), str(project.engagement_id), item.source.name):
            self.assertNotIn(word, item.stored.name)
        self.assertTrue(content.content_of(item).startswith(b'\x89PNG'))

    def test_only_checked_files_of_this_client_project(self):
        project, other = self.ready(), self.ready()
        batch = batches.create_batch(project, by=self.coordinator)
        good, waiting, malware, gone, text, foreign = (
            self.upload(project.engagement)[0], self.upload(project.engagement)[0], self.upload(project.engagement)[0],
            self.upload(project.engagement)[0], self.upload(project.engagement, text=True)[0],
            self.upload(other.engagement)[0],
        )
        ProjectFile.objects.filter(pk=waiting.pk).update(check_status='waiting')
        ProjectFile.objects.filter(pk=malware.pk).update(check_status='refused')
        files.remove_file(gone, by=self.owner)
        for bad in (waiting, malware, gone, text, foreign):
            with self.assertRaises(StepRefused):
                batches.add_items(batch, [good.pk, bad.pk], by=self.coordinator)
        self.assertFalse(batch.items.exists(), 'all or nothing')
        ProjectFile.objects.filter(pk=waiting.pk).update(check_status='skipped')
        with self.assertRaises(StepRefused):
            batches.add_items(batch, [waiting.pk], by=self.coordinator)
        batches.add_items(batch, [good.pk], by=self.coordinator)
        with self.assertRaises(StepRefused):
            batches.add_items(batch, [good.pk], by=self.coordinator)

    def test_preparing_runs_in_the_background_and_only_once(self):
        project = self.ready()
        batch = batches.create_batch(project, by=self.coordinator)
        row = self.upload(project.engagement)[0]
        with self.captureOnCommitCallbacks(execute=True):
            batches.add_items(batch, [row.pk], by=self.coordinator)
        item = batch.items.get()
        self.assertEqual(item.status, 'open')
        self.assertEqual(content.prepare(item.pk), 'nothing to prepare')

    def test_a_file_that_is_no_picture_is_refused_with_a_reason(self):
        project = self.ready()
        batch = batches.create_batch(project, by=self.coordinator)
        bad = SimpleUploadedFile('x.png', b'\x89PNG\r\n\x1a\n and nothing more')
        row = files.add_files(project.engagement.request, [bad], by=self.owner, from_client=True)[0]
        files.check_file(row.pk)
        batches.add_items(batch, [row.pk], by=self.coordinator)
        item = batch.items.get()
        self.assertEqual(content.prepare(item.pk), 'refused')
        item.refresh_from_db()
        self.assertIn('damaged', item.problem)
        self.assertFalse(item.stored)

    def test_a_text_that_names_the_client_is_refused(self):
        project = self.ready(Kind.TEXT_CLASS)
        batch = batches.create_batch(project, by=self.coordinator)
        file = SimpleUploadedFile('x.txt', b'Report for Client One, 2026.')
        row = files.add_files(project.engagement.request, [file], by=self.owner, from_client=True)[0]
        files.check_file(row.pk)
        batches.add_items(batch, [row.pk], by=self.coordinator)
        self.assertEqual(content.prepare(batch.items.get().pk), 'refused')

    def test_nobody_opens_a_batch_without_the_confirmed_safeguard(self):
        project = self.ready()
        batch = self.fill(project, work=2, test=5, hidden=1)
        with self.assertRaisesMessage(StepRefused, 'safeguard'):
            batches.open_batch(batch, by=self.coordinator)
        with self.assertRaises(StepRefused):
            batches.confirm_safeguard(batch, full_name='  ', by=self.coordinator)
        batches.confirm_safeguard(batch, full_name='Carl Coordinator', by=self.coordinator)
        more = self.upload(project.engagement)
        batches.add_items(batch, [more[0].pk], by=self.coordinator)
        batch.refresh_from_db()
        self.assertIsNone(batch.safeguard_at, 'new items have to be looked at as well')
        with self.assertRaises(StepRefused):
            batches.confirm_safeguard(batch, full_name='Carl Coordinator', by=self.coordinator)
        for item in batch.items.all():
            content.prepare(item.pk)
        self.open(batch)
        batch.refresh_from_db()
        self.assertEqual((batch.status, batch.safeguard_name, batch.safeguard_by), ('open', 'Carl Coordinator', self.coordinator))
        with self.assertRaises(IntegrityError), transaction.atomic():
            Batch.objects.create(project=project, number=99, status='open')

    def test_what_a_batch_needs(self):
        project = self.new_project()
        self.join(project, self.checker, role=CHECKER)
        batch = self.fill(project, work=1)
        missing = ' '.join(batches.why_not_open(batch))
        for word in ('label guide', 'safeguard', 'hidden', 'test'):
            self.assertIn(word, missing)
        self.assertEqual([batches.hidden_needed(n) for n in (0, 1, 50, 51, 1000)], [0, 1, 1, 2, 20])

    def test_a_random_share_is_labelled_twice(self):
        project = self.ready(double_share=30)
        batch = self.fill(project, work=10, test=5, hidden=1)
        self.open(batch)
        wanted = list(batch.items.filter(use=Use.WORK).values_list('labels_wanted', flat=True))
        self.assertEqual(sorted(wanted), [1] * 7 + [2] * 3)

    def test_known_answers(self):
        project = self.ready()
        batch = self.fill(project, work=2)
        item = batch.items.first()
        for wrong in ({'label': 'cat'}, {'boxes': []}, None):
            with self.assertRaises(StepRefused):
                batches.set_known_answer(item, use=Use.HIDDEN, answer=wrong, by=self.checker)
        with self.assertRaises(StepRefused):
            batches.set_known_answer(item, use=Use.WORK, answer=RUST, by=self.checker)
        batches.set_known_answer(item, use=Use.HIDDEN, answer=RUST, by=self.checker)
        item.refresh_from_db()
        self.assertEqual((item.use, item.status, item.final_answer, item.settled), ('hidden', 'done', RUST, 'known'))
        batches.drop_known_answer(item, by=self.checker)
        item.refresh_from_db()
        self.assertEqual((item.use, item.status, item.final_answer), ('work', 'open', None))

    def test_an_open_batch_takes_no_more_changes(self):
        project = self.running()
        batch, item = project.batches.get(), project.items.filter(use=Use.WORK).first()
        row = self.upload(project.engagement)[0]
        for change in (
            lambda: batches.add_items(batch, [row.pk], by=self.coordinator),
            lambda: batches.set_known_answer(item, use=Use.HIDDEN, answer=RUST, by=self.checker),
            lambda: batches.confirm_safeguard(batch, full_name='x', by=self.coordinator),
            lambda: batches.open_batch(batch, by=self.coordinator),
        ):
            with self.assertRaises(StepRefused):
                change()

    def test_personal_data_needs_the_signed_agreement(self):
        project = self.new_project(personal_data=True)
        agreement = client_projects.record_data_agreement(project.engagement, details={
            'reference': 'D', 'signed_on': timezone.localdate() - timedelta(days=1), 'signed_for_client': 'A',
            'signed_for_multition': 'B',
        }, by=self.manager)
        self.join(project, self.checker, role=CHECKER)
        self.agreed_guide(project)
        batch = self.fill(project, work=1, test=5, hidden=1)
        batches.confirm_safeguard(batch, full_name='Carl', by=self.coordinator)
        client_projects.end_data_agreement(agreement, by=self.manager)
        with self.assertRaisesMessage(StepRefused, 'data agreement'):
            batches.open_batch(batch, by=self.coordinator)

    def test_an_item_that_is_taken_out_is_deleted(self):
        project = self.running(items=2)
        item = project.items.filter(use=Use.WORK).first()
        name, storage = item.stored.name, item.stored.storage
        with self.captureOnCommitCallbacks(execute=True):
            batches.withdraw_item(item, reason='A face can be seen.', by=self.coordinator)
        item.refresh_from_db()
        self.assertEqual((item.status, item.problem), ('withdrawn', 'A face can be seen.'))
        self.assertFalse(storage.exists(name))
        with self.assertRaises(StepRefused):
            batches.withdraw_item(item, reason='x', by=self.coordinator)


class HealthTests(AnnotationTestCase):
    division_slug = 'health'

    def test_a_clinician_decides(self):
        from django.core.exceptions import PermissionDenied

        project = self.new_project()
        self.assertEqual(project.safeguard, 'deidentified')
        self.join(project, self.checker, role=CHECKER)
        self.join(project, self.clinician, role=CLINICIAN)
        self.agreed_guide(project)
        item = self.fill(project, work=1).items.get()
        with self.assertRaises(PermissionDenied):
            batches.set_known_answer(item, use=Use.TEST, answer=RUST, by=self.checker)
        batches.set_known_answer(item, use=Use.TEST, answer=RUST, by=self.clinician)


class AnswerTests(AnnotationTestCase):
    def item(self, kind):
        project = self.new_project(kind)
        guide = guides.save_draft(project, text='x', labels=LABELS, by=self.coordinator)
        return Item(project=project, width=100, height=50), guide

    def test_boxes(self):
        item, guide = self.item(AnnotationProject.Kind.BOXES)
        good = boxes(box(0, 0, 100, 50), box(98, 48, 2, 2, 'healthy'))
        self.assertEqual(answers.clean(good, item=item, guide=guide), good)
        self.assertEqual(answers.clean(boxes(), item=item, guide=guide), boxes())
        for name, wrong in {
            'outside right': boxes(box(81, 0, 20, 10)), 'outside below': boxes(box(0, 41, 20, 10)),
            'before the edge': boxes(box(-1, 0)), 'too small': boxes(box(0, 0, 1, 10)), 'no size': boxes(box(0, 0, 0, 0)),
            'turned around': boxes(box(50, 20, -10, -10)), 'unknown label': boxes(box(label='cat')),
            'half pixels': boxes(box(1.5)), 'text': boxes(box('1')), 'true': boxes(box(True)), 'nan': boxes(box(float('nan'))),
            'huge': boxes(box(10**30)), 'extra': boxes(box() | {'score': 1}), 'missing': boxes({'label': 'rust'}),
            'twice': boxes(box(), box()), 'no list': {'boxes': {}}, 'nothing': None, 'a list': [], 'a class': RUST,
            'label as list': boxes(box(label=['rust'])),
            'more keys': boxes() | {'label': 'rust'},
            'too many': boxes(*(box(x % 90, x // 90, 5, 5) for x in range(answers.MAX_BOXES + 1))),
        }.items():
            with self.subTest(name=name), self.assertRaises(StepRefused):
                answers.clean(wrong, item=item, guide=guide)

    def test_classes(self):
        item, guide = self.item(AnnotationProject.Kind.IMAGE_CLASS)
        self.assertEqual(answers.clean(RUST, item=item, guide=guide), RUST)
        for wrong in ({}, {'label': 'cat'}, {'label': None}, {'label': ['rust']}, RUST | {'x': 1}, boxes(), 'rust', 1):
            with self.subTest(wrong=wrong), self.assertRaises(StepRefused):
                answers.clean(wrong, item=item, guide=guide)

    def test_reading_what_the_browser_sends(self):
        self.assertEqual(answers.read(b'{"label": "rust"}'), RUST)
        for wrong in (b'', b'{', b'\xff', b'[' * 200_000, b' ' * (answers.MAX_BYTES + 1)):
            with self.assertRaises(StepRefused):
                answers.read(wrong)

    def test_the_largest_answer_fits(self):
        import json

        code = 'x' * LabelClass._meta.get_field('code').max_length
        rows = [box(19999, 19999, 19999, 19999, code)] * answers.MAX_BOXES
        self.assertLess(len(json.dumps(boxes(*rows), separators=(',', ':'))), answers.MAX_BYTES)
