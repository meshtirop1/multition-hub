"""
Model files. The website never opens one: it looks at the name, the size and the SHA-256, stores the file encrypted,
and hands it to the runtime (``ai_cloud.runtime``), which is the first and only place that reads it.
"""

from __future__ import annotations

import hashlib

from cryptography.exceptions import InvalidTag
from django.core.files.base import ContentFile

from ai_cloud.models import ModelRelease
from security_ops.crypto import decrypt_bytes, encrypt_bytes
from services.states import StepRefused

# Smaller than what the runtime takes, because the web server refuses bigger requests.
MAX_BYTES = 25 * 1024 * 1024
PURPOSE = 'ai-releases'


class CannotRead(Exception):
    """The stored file is missing or was changed."""


def take(upload) -> bytes:
    if not (upload.name or '').lower().endswith('.onnx'):
        raise StepRefused('Only a file that ends in .onnx is accepted.')
    if upload.size > MAX_BYTES:
        raise StepRefused(f'The file is larger than {MAX_BYTES // (1024 * 1024)} MB.')
    content = upload.read(MAX_BYTES + 1)
    if not content:
        raise StepRefused('The file is empty.')
    if len(content) > MAX_BYTES:
        raise StepRefused(f'The file is larger than {MAX_BYTES // (1024 * 1024)} MB.')
    return content


def store(release: ModelRelease, content: bytes) -> None:
    sealed = encrypt_bytes(content, purpose=PURPOSE, aad=str(release.pk).encode())
    release.file.save('content', ContentFile(sealed), save=False)


def read(release: ModelRelease) -> bytes:
    try:
        with release.file.open('rb') as sealed:
            content = decrypt_bytes(sealed.read(), purpose=PURPOSE, aad=str(release.pk).encode())
    except (OSError, ValueError, InvalidTag) as problem:
        raise CannotRead from problem
    if hashlib.sha256(content).hexdigest() != release.sha256:
        raise CannotRead
    return content
