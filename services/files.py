"""
Files in the client space.

A file is accepted only after the client agreed to the quote, and with personal data only while a signed data
agreement is recorded. It is checked by type, size and content, stored encrypted, scanned for malware in the
background, and opened only through ``read_file``, which every download page must use.
"""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass

from django.core.files.base import ContentFile
from django.db import transaction
from django.utils import timezone
from django.utils.text import get_valid_filename

from accounts.access import can
from security_ops import malware
from security_ops.crypto import decrypt_bytes, encrypt_bytes
from services.access_rules import OPEN_SPACE, OPEN_WORK, TAKE_PART, WORK_ON_PROJECT, need, step
from services.models import Deliverable, Engagement, ProjectFile
from services.notifications import record, tell_client, tell_staff
from services.requests import lock
from services.states import StepRefused

MAX_BYTES = 25 * 1024 * 1024
MAX_FILES_AT_ONCE = 10
PURPOSE = 'client-files'

_ZIP = (b'PK\x03\x04',)
_OFFICE = 'application/vnd.openxmlformats-officedocument'
# Extension: (type sent to the browser, how the content must begin). No beginning means plain text.
TYPES = {
    'pdf': ('application/pdf', (b'%PDF-',)),
    'png': ('image/png', (b'\x89PNG\r\n\x1a\n',)),
    'jpg': ('image/jpeg', (b'\xff\xd8\xff',)),
    'jpeg': ('image/jpeg', (b'\xff\xd8\xff',)),
    'tif': ('image/tiff', (b'II*\x00', b'MM\x00*')),
    'tiff': ('image/tiff', (b'II*\x00', b'MM\x00*')),
    'dcm': ('application/dicom', ()),
    'zip': ('application/zip', _ZIP),
    'docx': (f'{_OFFICE}.wordprocessingml.document', _ZIP),
    'xlsx': (f'{_OFFICE}.spreadsheetml.sheet', _ZIP),
    'pptx': (f'{_OFFICE}.presentationml.presentation', _ZIP),
    'csv': ('text/csv', None),
    'txt': ('text/plain', None),
    'json': ('application/json', None),
}
ACCEPT = ','.join(f'.{extension}' for extension in TYPES)


@dataclass(frozen=True)
class Checked:
    name: str
    content: bytes
    content_type: str


def _content_fits(extension: str, content: bytes) -> bool:
    beginnings = TYPES[extension][1]
    if extension == 'dcm':
        return content[128:132] == b'DICM'
    if beginnings is not None:
        return content.startswith(beginnings)
    if b'\0' in content:
        return False
    try:
        content.decode('utf-8')
    except UnicodeDecodeError:
        return False
    return True


def check_upload(upload) -> Checked:
    """Type, size and content of one uploaded file, or ``StepRefused`` with a reason for the person."""
    name = get_valid_filename(os.path.basename(upload.name or '').strip() or 'file')
    stem, dot, extension = name.rpartition('.')
    extension = extension.lower()
    if not dot or extension not in TYPES:
        raise StepRefused(f'{name}: this type of file is not accepted. Use one of: {", ".join(sorted(TYPES))}.')
    if upload.size > MAX_BYTES:
        raise StepRefused(f'{name}: the file is larger than {MAX_BYTES // (1024 * 1024)} MB.')
    content = upload.read(MAX_BYTES + 1)
    if not content:
        raise StepRefused(f'{name}: the file is empty.')
    if len(content) > MAX_BYTES or not _content_fits(extension, content):
        raise StepRefused(f'{name}: the content does not match the type of the file.')
    return Checked(f'{stem[:150]}.{extension}', content, TYPES[extension][0])


def lacks_agreement(engagement: Engagement) -> bool:
    """Whether the project holds personal data and no signed data agreement is valid today."""
    return engagement.personal_data and not any(
        agreement.is_valid for agreement in engagement.data_agreements.all()
    )


def why_closed(engagement: Engagement | None) -> str:
    """Why no file can be uploaded now, in words for both sides. Empty when uploads are open."""
    if engagement is None:
        return 'Files can be uploaded after the quote is accepted.'
    if engagement.status != Engagement.Status.ACTIVE:
        return 'This project is closed, so no more files can be uploaded.'
    if lacks_agreement(engagement):
        return 'This project holds personal data. Files can be uploaded once the signed data agreement is recorded.'
    if not malware.uploads_possible():
        return 'Uploads are closed, because the malware scanner is not available. Please use messages for now.'
    return ''


@step
def add_files(
    service_request, uploads, *, by, from_client: bool, note: str = '', deliverable: Deliverable | None = None,
    request=None,
) -> list[ProjectFile]:
    """Store all of ``uploads`` or none of them, and check each one for malware afterwards."""
    need(by, TAKE_PART if from_client else WORK_ON_PROJECT, service_request, request=request)
    service_request = lock(service_request)
    engagement = getattr(service_request, 'engagement', None)
    if reason := why_closed(engagement):
        raise StepRefused(reason)
    if not 1 <= len(uploads) <= MAX_FILES_AT_ONCE:
        raise StepRefused(f'Choose between 1 and {MAX_FILES_AT_ONCE} files.')
    if sum(upload.size for upload in uploads) > MAX_BYTES:
        raise StepRefused(f'Together the files are larger than {MAX_BYTES // (1024 * 1024)} MB. Send them in parts.')
    engagement.request = service_request
    checked = [check_upload(upload) for upload in uploads]
    stored: list[ProjectFile] = []
    try:
        for item in checked:
            stored.append(_store(
                engagement, item, by=by, from_client=from_client, note=note, deliverable=deliverable, request=request
            ))
    except Exception:
        # The rows are rolled back, so the stored content must not stay behind either.
        for row in stored:
            row.stored.delete(save=False)
        raise
    return stored


def _store(engagement, item: Checked, *, by, from_client, note, deliverable, request) -> ProjectFile:
    row = ProjectFile(
        engagement=engagement,
        deliverable=deliverable,
        name=item.name,
        note=note,
        content_type=item.content_type,
        size=len(item.content),
        sha256=hashlib.sha256(item.content).hexdigest(),
        from_client=from_client,
        uploaded_by=by,
    )
    sealed = encrypt_bytes(item.content, purpose=PURPOSE, aad=str(row.pk).encode())
    row.stored.save('content', ContentFile(sealed), save=False)
    try:
        row.save(force_insert=True)
    except Exception:
        row.stored.delete(save=False)
        raise
    record(
        'file_uploaded', engagement.request, by=by, request=request, file=str(row.pk), size=row.size,
        sha256=row.sha256,
    )
    transaction.on_commit(lambda: _start_check(row.pk), robust=True)
    return row


def _start_check(file_id) -> None:
    from services.tasks import check_file as task

    task.delay(str(file_id))


def _content(row: ProjectFile) -> bytes:
    with row.stored.open('rb') as sealed:
        return decrypt_bytes(sealed.read(), purpose=PURPOSE, aad=str(row.pk).encode())


def check_file(file_id) -> str:
    """Runs in the background. An unclear answer leaves the file closed, and it is checked again later."""
    row = ProjectFile.objects.select_related('engagement__request').filter(
        pk=file_id, check_status=ProjectFile.Check.WAITING, removed_at__isnull=True
    ).first()
    if row is None:
        return 'nothing to check'
    if malware.is_configured():
        # ScannerUnavailable goes up to Celery, which records it. ``check_waiting_files`` tries again.
        status = ProjectFile.Check.CLEAN if malware.is_clean(_content(row)) else ProjectFile.Check.REFUSED
    elif malware.is_required():
        return 'no scanner'
    else:
        status = ProjectFile.Check.SKIPPED
    with transaction.atomic():
        changed = ProjectFile.objects.filter(pk=row.pk, check_status=ProjectFile.Check.WAITING).update(
            check_status=status, checked_at=timezone.now()
        )
        if not changed:
            return 'already checked'
        service_request = row.engagement.request
        record('file_checked', service_request, file=str(row.pk), result=status)
        if status == ProjectFile.Check.REFUSED:
            text = 'We found malware in an uploaded file and deleted it. Please check the computer it came from.'
            tell_staff(service_request, WORK_ON_PROJECT, 'File refused', text)
            if row.from_client:
                tell_client(service_request, 'File refused', text, action=TAKE_PART)
            _delete_content(row)
    return status


def _delete_content(row: ProjectFile) -> None:
    """The content goes when the change is saved. The row stays, so the history shows there was a file."""
    stored = row.stored
    name, storage = stored.name, stored.storage
    ProjectFile.objects.filter(pk=row.pk).update(stored='')
    if name:
        transaction.on_commit(lambda: storage.delete(name))


def read_file(row: ProjectFile, *, by, request=None) -> bytes:
    """The content for a download. Each one is recorded."""
    service_request = row.engagement.request
    action = OPEN_WORK if can(by, OPEN_WORK, service_request) else OPEN_SPACE
    need(by, action, service_request, request=request)
    if not row.can_be_opened:
        raise StepRefused('This file cannot be opened.')
    content = _content(row)
    record('file_downloaded', service_request, by=by, request=request, file=str(row.pk))
    return content


def read_for_task(row: ProjectFile, *, purpose: str) -> bytes:
    """
    The content for a background step that somebody with the right to it has started. Each one is recorded.

    ``purpose`` is a short word for the audit log. A page must use ``read_file``, which asks who is reading.
    """
    if not row.can_be_opened:
        raise StepRefused('This file cannot be opened.')
    content = _content(row)
    record('file_processed', row.engagement.request, file=str(row.pk), purpose=purpose)
    return content


def may_remove(user, row: ProjectFile, *, actions=None) -> bool:
    """Each side removes only its own files. A file that is part of a delivery stays."""
    if row.removed_at or row.deliverable_id:
        return False
    action = TAKE_PART if row.from_client else WORK_ON_PROJECT
    return action in actions if actions is not None else can(user, action, row.engagement.request)


@step
def remove_file(row: ProjectFile, *, by, request=None) -> None:
    """Delete the content for good. The name, the size and the fingerprint stay in the history."""
    service_request = row.engagement.request
    need(by, TAKE_PART if row.from_client else WORK_ON_PROJECT, service_request, request=request)
    row = ProjectFile.objects.select_for_update().get(pk=row.pk)
    if row.removed_at:
        raise StepRefused('This file was already removed.')
    if row.deliverable_id:
        raise StepRefused('This file is part of a delivery, so it stays.')
    ProjectFile.objects.filter(pk=row.pk).update(removed_at=timezone.now(), removed_by=by)
    _delete_content(row)
    record('file_removed', service_request, by=by, request=request, file=str(row.pk))
