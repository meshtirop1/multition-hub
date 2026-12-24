"""
The result for the client: a file is made in the background, delivered with a milestone, and deleted after its last day.

``services`` does the delivery itself, with the acceptance and the invoice that follow. The file is not one of the
files of the client space, because it has a last day and can be larger. The client opens it on the page of the labels.
"""

from __future__ import annotations

import hashlib
import logging
from datetime import date

from django.core.files.base import ContentFile
from django.db import transaction
from django.db.models import Max
from django.utils import timezone

from accounts.access import can
from annotation import export
from annotation.access_rules import FOLLOW, RUN, need, step
from annotation.models import AnnotationProject, Batch, Result
from annotation.notifications import record
from annotation.projects import locked
from annotation.states import StepRefused, move
from security_ops.crypto import decrypt_bytes, encrypt_bytes
from services import projects as client_projects
from services.models import Engagement
from services.requests import lock

logger = logging.getLogger(__name__)
PURPOSE = 'annotation-results'
Status = Result.Status
NOT_HERE = 'This file is not here any more. Ask us if you still need it.'


def start_making(result_id) -> None:
    from annotation.tasks import make_result

    make_result.delay(str(result_id))


def _last_day(day: date) -> date:
    if day <= timezone.localdate():
        raise StepRefused('Choose a last day after today.')
    return day


@step
def ask_for(
    project: AnnotationProject, *, file_format: str, ends_on: date, batch: Batch | None = None, by, request=None
) -> Result:
    """Have a file made of one finished batch, or of all of them."""
    need(by, RUN, project, request=request)
    project = locked(project)
    if file_format not in export.formats_for(project.kind):
        raise StepRefused('This format does not fit this kind of labels.')
    done = project.batches.filter(status=Batch.Status.DONE)
    if batch is not None:
        done = done.filter(pk=batch.pk)
    if not done.exists():
        raise StepRefused('There is no finished batch yet.')
    if project.results.filter(status=Status.MAKING, format=file_format, batch=batch).exists():
        raise StepRefused('The same file is being made at the moment.')
    latest = project.results.aggregate(latest=Max('number'))['latest'] or 0
    result = Result.objects.create(
        project=project, number=latest + 1, batch=batch, format=file_format, ends_on=_last_day(ends_on),
        requested_by=by,
    )
    record('result_asked_for', project, by=by, request=request, result=result.number, format=file_format)
    transaction.on_commit(lambda: start_making(result.pk), robust=True)
    return result


@step
def ask_again(result: Result, *, ends_on: date, by, request=None) -> Result:
    """
    Make a file that failed or was deleted once more, with the answers of today.

    This is also possible after the client project is completed, so a client who comes late still gets it.
    """
    need(by, RUN, result, request=request)
    service_request = lock(result.project.engagement.request)
    if service_request.engagement.status == Engagement.Status.CANCELLED:
        raise StepRefused('This client project was cancelled.')
    move(result, Status.MAKING, ends_on=_last_day(ends_on), problem='', requested_by=by, requested_at=timezone.now())
    record('result_asked_for', result.project, by=by, request=request, result=result.number, format=result.format)
    transaction.on_commit(lambda: start_making(result.pk), robust=True)
    return result


def make(result_id) -> str:
    """The background part. Two runs at once are harmless: only one of them can finish the row."""
    result = Result.objects.select_related('project__engagement__request', 'batch').get(pk=result_id)
    if result.status != Status.MAKING:
        return 'already made'
    try:
        content, items = export.build(result)
    except StepRefused as refusal:
        return _failed(result, str(refusal))
    except Exception:
        logger.exception('Result file %s could not be made', result.pk)
        return _failed(result, 'Something went wrong. Please try again, or choose one batch.')
    sealed = encrypt_bytes(content, purpose=PURPOSE, aad=str(result.pk).encode())
    storage = result.stored.storage
    name = storage.save(result.stored.field.generate_filename(result, ''), ContentFile(sealed))
    try:
        with transaction.atomic():
            move(
                result, Status.READY, stored=name, size=len(content), sha256=hashlib.sha256(content).hexdigest(),
                items=items, ready_at=timezone.now(),
            )
            record('result_ready', result.project, result=result.number, items=items)
    except StepRefused:
        storage.delete(name)
        return 'already made'
    except Exception:
        storage.delete(name)
        raise
    return result.status


def _failed(result: Result, problem: str) -> str:
    try:
        move(result, Status.FAILED, problem=problem[:200])
    except StepRefused:
        return 'already made'
    return result.status


@step
def deliver(project: AnnotationProject, results, milestone, *, note: str, by, request=None):
    """Hand a milestone to the client together with these files. Accepting it and the invoice follow in ``services``."""
    need(by, RUN, project, request=request)
    project = locked(project)
    results = list(project.results.filter(pk__in=[result.pk for result in results], delivery__isnull=True))
    if not results or not all(result.can_be_opened for result in results):
        raise StepRefused('Choose at least one file that is ready and was not delivered yet.')
    if milestone.engagement_id != project.engagement_id:
        raise StepRefused('This milestone belongs to another project.')
    last = min(result.ends_on for result in results)
    note = f'{note.strip()}\n\nYou can download the labels on the page of the project "{project.name}" until {last:%d %B %Y}.'
    delivery = client_projects.deliver(milestone, note=note.strip(), by=by, request=request)
    Result.objects.filter(pk__in=[result.pk for result in results]).update(delivery=delivery)
    record(
        'result_delivered', project, by=by, request=request, results=[result.number for result in results],
        milestone=milestone.position,
    )
    return delivery


def read(result: Result, *, by, request=None) -> bytes:
    """The content for a download. Each one is recorded."""
    need(by, RUN if can(by, RUN, result) else FOLLOW, result, request=request)
    if not result.can_be_opened:
        raise StepRefused(NOT_HERE)
    with result.stored.open('rb') as sealed:
        content = decrypt_bytes(sealed.read(), purpose=PURPOSE, aad=str(result.pk).encode())
    record('result_downloaded', result.project, by=by, request=request, result=result.number)
    return content


def file_name(result: Result) -> str:
    """Letters, digits and dashes only, so it is safe in a header."""
    return f'{result.project.engagement.request.reference}-labels-{result.number}-{result.format}.zip'


def remove(result: Result) -> bool:
    """Delete the file. The row stays, so everybody can see that there was one."""
    name, storage = result.stored.name, result.stored.storage
    try:
        with transaction.atomic():
            move(result, Status.REMOVED, stored='')
            record('result_removed', result.project, result=result.number)
            transaction.on_commit(lambda: storage.delete(name))
    except StepRefused:
        return False
    return True
