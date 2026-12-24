"""One annotation project for the tests of this app, on top of the small world of the services app."""

from __future__ import annotations

import io
from unittest import mock

from django.core.files.uploadedfile import SimpleUploadedFile

from annotation import batches, content, guides, projects, work
from annotation.access_rules import ANNOTATOR, CHECKER, CLINICIAN
from annotation.models import AnnotationProject, Batch, Item, Label
from multition.testing import make_user
from services import files
from services.testing import FilesTestCase, World

Kind, Use = AnnotationProject.Kind, Item.Use
WIDTH, HEIGHT = 60, 40
LABELS = [{'name': 'Rust', 'colour': '#A8430A'}, {'name': 'Healthy', 'colour': '#3D6B1F'}]
RUST, HEALTHY = {'label': 'rust'}, {'label': 'healthy'}


def picture(number: int = 0, *, kind: str = 'PNG', size=(WIDTH, HEIGHT), mode: str = 'RGB', **options) -> bytes:
    """A small image that differs for each number."""
    from PIL import Image

    image = Image.new(mode, size, (number * 7 % 256, number * 13 % 256, 90) if mode == 'RGB' else 0)
    written = io.BytesIO()
    image.save(written, format=kind, **options)
    return written.getvalue()


def box(x: int = 5, y: int = 5, w: int = 20, h: int = 10, label: str = 'rust') -> dict:
    return {'label': label, 'x': x, 'y': y, 'w': w, 'h': h}


def boxes(*rows: dict) -> dict:
    return {'boxes': list(rows)}


class AnnotationWorld(World):
    """``division_slug`` chooses the division, and with it the safeguard and who may settle."""

    division_slug = 'agriculture'

    @classmethod
    def build(cls):
        from divisions.models import Division

        Division.objects.filter(slug=cls.division_slug).update(status='live')
        division = Division.objects.get(slug=cls.division_slug)
        with mock.patch('services.testing.health_division', return_value=division):
            super().build()
        cls.anna, cls.ben, cls.cara = (make_user(f'{name}@multition.example') for name in ('anna', 'ben', 'cara'))
        cls.checker = make_user('checker@multition.example')
        cls.clinician = make_user('clinician@multition.example')

    def upload(self, engagement, count: int = 1, *, text: bool = False) -> list:
        """Files in the client space, already checked for malware."""
        made = []
        self._uploaded = getattr(self, '_uploaded', 0)
        for _ in range(count):
            self._uploaded += 1
            name = f'farm-of-client-one-{self._uploaded}.{"txt" if text else "png"}'
            data = f'Text number {self._uploaded}.'.encode() if text else picture(self._uploaded)
            row = files.add_files(
                engagement.request, [SimpleUploadedFile(name, data)], by=self.owner, from_client=True
            )[0]
            files.check_file(row.pk)
            made.append(row)
        return made

    def new_project(self, kind: str = Kind.IMAGE_CLASS, *, personal_data: bool = False, **options):
        engagement = self.project(personal_data=personal_data)
        return projects.create_project(
            engagement, **{'name': 'Leaf set', 'kind': kind, 'by': self.coordinator, **options}
        )

    def agreed_guide(self, project, labels=None):
        guide = guides.save_draft(
            project, text='Mark what you see.', labels=labels or LABELS, by=self.coordinator
        )
        return guides.agree(guides.send(guide, by=self.coordinator), full_name='Olive Owner', by=self.owner)

    def fill(self, project, *, work: int = 0, test: int = 0, hidden: int = 0, answer=None) -> Batch:
        """A batch with prepared items. ``answer`` is the known one of the test and of the hidden checks."""
        batch = batches.create_batch(project, by=self.coordinator)
        rows = self.upload(project.engagement, work + test + hidden, text=not project.shows_images)
        batches.add_items(batch, [row.pk for row in rows], by=self.coordinator)
        items = list(batch.items.all())
        for item in items:
            content.prepare(item.pk)
        answer = answer or (boxes(box()) if project.kind == Kind.BOXES else RUST)
        decides = self.clinician if project.needs_clinician else self.checker
        for number, item in enumerate(items[:test + hidden]):
            use = Use.TEST if number < test else Use.HIDDEN
            batches.set_known_answer(item, use=use, answer=answer, by=decides)
        return batch

    def join(self, project, *people, role: str = ANNOTATOR) -> None:
        for person in people:
            projects.add_member(
                project, person.email, role, by=self.manager,
                confirmed_name='Mary Manager' if role == CLINICIAN else '',
            )
            person._live_grants = None  # The people are the same objects for the whole test.

    def open(self, batch) -> Batch:
        batches.confirm_safeguard(batch, full_name='Carl Coordinator', by=self.coordinator)
        return batches.open_batch(batch, by=self.coordinator)

    def running(self, kind: str = Kind.IMAGE_CLASS, *, items: int = 1, hidden: int = 1, **options):
        """An open project with Anna and Ben, who both passed the test."""
        project = self.new_project(kind, **options)
        self.join(project, self.checker, role=CHECKER)
        self.join(project, self.clinician, role=CLINICIAN)
        self.agreed_guide(project)
        self.open(self.fill(project, work=items, test=5, hidden=hidden))
        self.join(project, self.anna, self.ben)
        for person in (self.anna, self.ben):
            self.pass_test(project, person)
        return project

    def pass_test(self, project, person, answer=None) -> None:
        for _ in range(5):
            self.answer(project, person, answer or (boxes(box()) if project.kind == Kind.BOXES else RUST))

    def claim(self, project, person) -> Label | None:
        """The label row behind the next task, which only a test may look at."""
        task = work.next_task(project, by=person)
        return Label.objects.select_related('item').get(pk=task.id) if task else None

    def claim_work(self, project, person) -> Label | None:
        """The next ordinary item, never a hidden check. Everybody goes through the items in the same order."""
        with mock.patch('annotation.work._hidden_rate', return_value=0), mock.patch('annotation.work.WINDOW', 1):
            return self.claim(project, person)

    def claim_hidden(self, project, person) -> Label:
        with mock.patch('annotation.work._hidden_rate', return_value=1):
            return self.claim(project, person)

    def answer(self, project, person, answer) -> Label:
        label = self.claim_work(project, person)
        work.save_label(label, answer, by=person)
        label.refresh_from_db()
        return label


class AnnotationTestCase(AnnotationWorld, FilesTestCase):
    pass
