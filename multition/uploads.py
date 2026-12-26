"""Which files people may send with a form. Every portal asks the same function."""

from __future__ import annotations

import os

from django.core.exceptions import ValidationError

MAX_FILE_BYTES = 25 * 1024 * 1024
DOCUMENT_TYPES = frozenset({
    '.pdf', '.doc', '.docx', '.odt', '.xls', '.xlsx', '.ods', '.csv', '.tsv', '.ppt', '.pptx', '.odp', '.txt', '.md',
    '.json', '.xml', '.png', '.jpg', '.jpeg', '.webp', '.tif', '.tiff', '.zip', '.tar', '.gz',
})
SUPPLEMENT_TYPES = DOCUMENT_TYPES | {'.py', '.r', '.ipynb', '.dta', '.sav', '.dcm', '.nii', '.edf', '.mp4'}


def check_upload(uploaded_file, allowed=DOCUMENT_TYPES, max_bytes: int = MAX_FILE_BYTES) -> None:
    if not uploaded_file:
        return
    ext = os.path.splitext(getattr(uploaded_file, 'name', '') or '')[1].lower()
    if ext not in allowed:
        raise ValidationError(f'Unsupported file type "{ext}". Allowed types: {", ".join(sorted(allowed))}.')
    size = getattr(uploaded_file, 'size', 0) or 0
    if size <= 0:
        raise ValidationError('Uploaded file appears empty.')
    if size > max_bytes:
        raise ValidationError(f'File exceeds maximum allowed size of {round(max_bytes / (1024 * 1024))} MB.')
