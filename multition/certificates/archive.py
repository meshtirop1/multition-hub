"""Many PDF files as one ZIP, sent while it is made. At most one certificate is in memory at a time."""

from __future__ import annotations

import io
import zipfile
from collections.abc import Callable, Iterable, Iterator
from typing import BinaryIO

from django.http import StreamingHttpResponse
from django.utils import timezone
from django.utils.text import slugify

CHUNK = 64 * 1024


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
    """``files`` gives a name and a function that opens the file. Files that are gone are listed in the ZIP."""
    outbox, missing = _Outbox(), []
    now = timezone.localtime().timetuple()[:6]
    with zipfile.ZipFile(outbox, 'w', zipfile.ZIP_STORED) as archive:
        for name, open_file in files:
            try:
                source = open_file()
            except OSError:
                missing.append(name)
                continue
            with source, archive.open(zipfile.ZipInfo(name, now), 'w') as target:
                while chunk := source.read(CHUNK):
                    target.write(chunk)
                    yield outbox.take()
        if missing:
            archive.writestr('MISSING.txt', 'These files could not be found:\n' + '\n'.join(missing) + '\n')
    yield outbox.take()


def zip_response(name: str, files) -> StreamingHttpResponse:
    response = StreamingHttpResponse(stream_zip(files), content_type='application/zip')
    response['Content-Disposition'] = f'attachment; filename="{name}"'
    response['Cache-Control'] = 'private, no-store, max-age=0'
    return response
