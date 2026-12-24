"""
The label guide: we write a version, the client owner agrees to it or asks for changes.

A version that was sent never changes, so a client always agrees to exactly what they read.
"""

from __future__ import annotations

from django.core.exceptions import ValidationError
from django.db.models import Max
from django.urls import reverse
from django.utils import timezone
from django.utils.text import slugify

from annotation.access_rules import AGREE_GUIDE, RUN, need, step
from annotation.answers import codes_in
from annotation.models import AnnotationProject, Item, LabelClass, LabelGuide
from annotation.neutral import refuse_client_names
from annotation.notifications import record, tell
from annotation.projects import locked
from annotation.states import StepRefused, move
from services.notifications import tell_client

Status = LabelGuide.Status
MAX_LABELS = 30
NEEDS_A_CORRECTION = (
    'We have to correct this version first. Our team knows about it and will send you a new one. '
    'Until then the work follows the version you agreed to before.'
)


def current_guide(project: AnnotationProject) -> LabelGuide | None:
    """The version the work uses: the one the client agreed to last."""
    return project.guides.filter(status=Status.AGREED).first()


def _new_code(name: str, used: set[str]) -> str:
    base = slugify(name)[:40] or 'label'
    code, number = base, 2
    while code in used:
        code, number = f'{base}-{number}', number + 1
    return code


def _classes(project: AnnotationProject, rows: list[dict]) -> list[LabelClass]:
    """
    ``rows`` are ``{'name', 'colour', 'code'}`` in the order of the number keys. ``code`` is empty for a new label.

    A code is never used again for another label, so old answers keep their meaning.
    """
    fewest = 1 if project.kind == AnnotationProject.Kind.BOXES else 2
    if not fewest <= len(rows) <= MAX_LABELS:
        raise StepRefused(f'A guide needs between {fewest} and {MAX_LABELS} labels.')
    earlier = set(LabelClass.objects.filter(guide__project=project).values_list('code', flat=True))
    used, classes = set(earlier), []
    for position, row in enumerate(rows, start=1):
        code = row.get('code') or ''
        if code and code not in earlier:
            raise StepRefused('One of the labels does not belong to this project.')
        name = ' '.join((row.get('name') or '').split())
        code = code or _new_code(name, used)
        used.add(code)
        label = LabelClass(code=code, name=name, colour=(row.get('colour') or '').upper(), position=position)
        try:
            label.clean_fields(exclude=['guide'])
        except ValidationError as error:
            raise StepRefused(f'Label {position}: {" ".join(error.messages)}') from None
        classes.append(label)
    for what, values in (
        ('name', [label.name.casefold() for label in classes]),
        ('colour', [label.colour for label in classes]),
        ('label', [label.code for label in classes]),
    ):
        if len(set(values)) != len(values):
            raise StepRefused(f'Every label needs its own {what}.' if what != 'label' else 'A label is there twice.')
    return classes


@step
def save_draft(project: AnnotationProject, *, text: str, labels: list[dict], by, request=None) -> LabelGuide:
    """Write the next version, or change it while it is a draft."""
    need(by, RUN, project, request=request)
    project = locked(project)
    text = text.strip()
    if not text or len(text) > LabelGuide._meta.get_field('text').max_length:
        raise StepRefused('Write the instructions, with 20 000 letters at most.')
    guide = project.guides.filter(status=Status.DRAFT).first()
    if guide is not None:
        # Before the codes are chosen: labels that were only ever in this draft are free again.
        guide.classes.exclude(
            code__in=LabelClass.objects.filter(guide__project=project).exclude(guide=guide).values('code')
        ).exclude(code__in=[row.get('code') for row in labels if row.get('code')]).delete()
    classes = _classes(project, labels)
    refuse_client_names(project.engagement, text, *(label.name for label in classes))
    if guide is None:
        latest = project.guides.aggregate(latest=Max('version'))['latest'] or 0
        guide = LabelGuide(project=project, version=latest + 1)
    guide.text, guide.written_by = text, by
    guide.save()
    guide.classes.all().delete()
    for label in classes:
        label.guide = guide
    LabelClass.objects.bulk_create(classes)
    record('guide_saved', project, by=by, request=request, version=guide.version)
    return guide


def _leaves_out(guide: LabelGuide) -> bool:
    """Whether a known answer of the project uses a label this version does not have. Nobody could give it any more."""
    codes = set(guide.classes.values_list('code', flat=True))
    known = Item.objects.filter(project=guide.project, status=Item.Status.DONE).exclude(use=Item.Use.WORK)
    return any(not codes_in(answer) <= codes for answer in known.values_list('final_answer', flat=True))


def refuse_dropped_labels(project: AnnotationProject, answer: dict) -> None:
    """A new known answer also has to fit the version that waits for the client."""
    waiting = project.guides.filter(status=Status.WAITING).first()
    if waiting is None:
        return
    dropped = codes_in(answer) - set(waiting.classes.values_list('code', flat=True))
    if dropped:
        names = LabelClass.objects.filter(guide=current_guide(project), code__in=dropped).values_list('name', flat=True)
        raise StepRefused(
            f'Version {waiting.version} of the guide waits for the client and leaves out the label '
            f'{", ".join(f'"{name}"' for name in names)}. Give another answer, or send a version that keeps it.'
        )


@step
def send(guide: LabelGuide, *, by, request=None) -> LabelGuide:
    """Ask the client to agree. An older version that still waits is replaced."""
    need(by, RUN, guide, request=request)
    project = locked(guide.project)
    guide = project.guides.get(pk=guide.pk)
    if _leaves_out(guide):
        raise StepRefused('A known answer uses a label that this version leaves out. Keep the label.')
    for older in project.guides.filter(status=Status.WAITING):
        move(older, Status.REPLACED)
    move(guide, Status.WAITING, sent_at=timezone.now())
    record('guide_sent', project, by=by, request=request, version=guide.version)
    tell_client(
        project.engagement.request, 'Please read the label guide',
        'A label guide is ready. The work follows it once you agree.', action=AGREE_GUIDE,
        path=reverse('partner_portal:service_labels', args=[project.pk]),
    )
    return guide


def agree(guide: LabelGuide, *, full_name: str, by, request=None) -> LabelGuide:
    """
    The client owner agrees. New work uses this version from now on, and labels made before keep theirs.

    A version that no longer fits the known answers goes back to staff instead. That has to be saved, so the
    refusal comes after the step and not inside it.
    """
    guide = _agree(guide, full_name=full_name, by=by, request=request)
    if guide.status != Status.AGREED:
        raise StepRefused(NEEDS_A_CORRECTION)
    return guide


@step
def _agree(guide: LabelGuide, *, full_name: str, by, request) -> LabelGuide:
    need(by, AGREE_GUIDE, guide, request=request)
    project = locked(guide.project)
    full_name = ' '.join(full_name.split())
    if not full_name or len(full_name) > 150:
        raise StepRefused('Type your full name to agree.')
    guide = project.guides.get(pk=guide.pk)
    if guide.status == Status.WAITING:
        if _leaves_out(guide):
            move(guide, Status.RETURNED, client_note='Sent back by the system: a label that is in use is missing.')
            record('guide_did_not_fit', project, by=by, request=request, version=guide.version)
            tell(
                project, RUN, 'The label guide needs a correction',
                f'The client wanted to agree to version {guide.version}, but a known answer uses a label that it '
                'leaves out. Send a version that keeps the label.',
            )
            return guide
        for older in project.guides.filter(status=Status.AGREED):
            move(older, Status.REPLACED)
    move(guide, Status.AGREED, agreed_by=by, agreed_name=full_name, agreed_at=timezone.now())
    record('guide_agreed', project, by=by, request=request, version=guide.version)
    tell(project, RUN, 'Label guide agreed', 'The client agreed to the label guide.')
    return guide


@step
def ask_for_changes(guide: LabelGuide, *, note: str, by, request=None) -> LabelGuide:
    need(by, AGREE_GUIDE, guide, request=request)
    project = locked(guide.project)
    note = note.strip()
    if not note or len(note) > 5000:
        raise StepRefused('Write what should change, with 5000 letters at most.')
    guide = project.guides.get(pk=guide.pk)
    move(guide, Status.RETURNED, client_note=note)
    record('guide_returned', project, by=by, request=request, version=guide.version)
    tell(project, RUN, 'Changes to the label guide', 'The client asks for changes to the label guide.')
    return guide
