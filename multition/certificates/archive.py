"""Many PDF files as one ZIP, sent while it is made. At most one certificate is in memory at a time."""

from __future__ import annotations

import io
import logging
import zipfile
from collections.abc import Callable, Iterable, Iterator
from typing import BinaryIO

from django.http import StreamingHttpResponse
from django.utils import timezone
from django.utils.text import slugify

logger = logging.getLogger(__name__)


class _Outbox(io.RawIOBase):
    """Takes what zipfile writes and hands it on. It cannot go back, and zipfile knows how to deal with that."""

    def __init__(self):
        self.parts: list[bytes] = []

    def writable(self):
        return True

    def write(self, data):
        self.parts.append(bytes(data))
        return len(data)

    def take(self) -> bytes:
        data, self.parts = b''.join(self.parts), []
        return data


def file_name(person: str, number: str) -> str:
    return f'{slugify(person)[:60] or "certificate"}_{number}.pdf'


def stream_zip(files: Iterable[tuple[str, Callable[[], BinaryIO]]]) -> Iterator[bytes]:
    """
    ``files`` gives a name and a function that opens the file. Each file is read before anything of it is sent, so one
    that is gone or cannot be drawn does not damage the ZIP. MISSING.txt names those.
    """
    outbox, missing = _Outbox(), []
    now = timezone.localtime().timetuple()[:6]
    with zipfile.ZipFile(outbox, 'w', zipfile.ZIP_STORED) as archive:
        for name, open_file in files:
            try:
                with open_file() as source:
                    data = source.read()
            except Exception:
                logger.exception('A certificate is missing in a ZIP')
                missing.append(name)
                continue
            archive.writestr(zipfile.ZipInfo(name, now), data)
            yield outbox.take()
        if missing:
            archive.writestr('MISSING.txt', 'These certificates could not be added:\n' + '\n'.join(missing) + '\n')
    yield outbox.take()


def zip_response(name: str, files) -> StreamingHttpResponse:
    response = StreamingHttpResponse(stream_zip(files), content_type='application/zip')
    response['Content-Disposition'] = f'attachment; filename="{name}"'
    response['Cache-Control'] = 'private, no-store, max-age=0'
    return response
