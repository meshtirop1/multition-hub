"""Pictures without the notes that cameras and drawing programs leave in them. The picture itself does not change."""

from __future__ import annotations

import io
import re
import struct

from PIL import Image

from .errors import BlindingRefused

JPEG, PNG, EMF, WMF = 'image/jpeg', 'image/png', 'image/x-emf', 'image/x-wmf'
MAX_PIXELS = 60_000_000
# Inside the picture data of a JPEG, FF is followed by 0 or by a restart mark. Anything else begins the next segment.
NEXT_MARK = re.compile(rb'\xff[^\x00\xd0-\xd7\xff]')
# Everything that only changes how the picture looks. Text, time and EXIF are not in this list.
PNG_CHUNKS = {
    b'IHDR', b'PLTE', b'IDAT', b'IEND', b'tRNS', b'gAMA', b'cHRM', b'sRGB', b'iCCP', b'sBIT', b'pHYs', b'bKGD',
}


def clean_picture(data: bytes) -> tuple[bytes, str]:
    """The picture and its content type."""
    try:
        if data.startswith(b'\xff\xd8'):
            return clean_jpeg(data), JPEG
        if data.startswith(b'\x89PNG\r\n\x1a\n'):
            return _clean_png(data), PNG
        if data[:4] == b'\x01\0\0\0' and data[40:44] == b' EMF':
            return _clean_emf(data), EMF
        if data[:4] in (b'\xd7\xcd\xc6\x9a', b'\x01\0\x09\0', b'\x02\0\x09\0'):
            return data, WMF
        return _redraw(data), PNG
    except Exception as problem:
        raise BlindingRefused(
            'A picture in the file is damaged or in a format we cannot clean. Save the pictures as PNG or JPEG, put them in again and upload the file once more.'
        ) from problem


def clean_jpeg(data: bytes) -> bytes:
    kept, at = [b'\xff\xd8'], 2
    while True:
        if data[at] != 0xFF:
            raise ValueError('not a JPEG segment')
        while data[at + 1] == 0xFF:
            at += 1
        kind = data[at + 1]
        if kind == 0xD9:
            # Anything after the end of the picture stays out.
            return b''.join([*kept, b'\xff\xd9'])
        end = at + 2 + struct.unpack('>H', data[at + 2:at + 4])[0]
        body = data[at + 4:end]
        is_note = kind == 0xFE or 0xE0 <= kind <= 0xEF
        if not is_note or body.startswith((b'JFIF\0', b'ICC_PROFILE\0', b'Adobe')):
            kept.append(data[at:end])
        if kind == 0xDA:
            next_mark = NEXT_MARK.search(data, end)
            if next_mark is None:
                # A picture that was cut off. Programs still show it.
                return b''.join([*kept, data[end:], b'\xff\xd9'])
            kept.append(data[end:next_mark.start()])
            end = next_mark.start()
        at = end


def _clean_png(data: bytes) -> bytes:
    kept, at = [data[:8]], 8
    while at < len(data):
        size, kind = struct.unpack('>I4s', data[at:at + 8])
        if kind in PNG_CHUNKS:
            kept.append(data[at:at + 12 + size])
        at += 12 + size
        if kind == b'IEND':
            return b''.join(kept)
    raise ValueError('no end')


def _clean_emf(data: bytes) -> bytes:
    """The header can hold the name of the program and of the picture."""
    size, start = struct.unpack('<II', data[60:68])
    end = start + size * 2
    if size and end <= len(data):
        data = data[:start] + bytes(size * 2) + data[end:]
    return data[:60] + bytes(8) + data[68:]


def _redraw(data: bytes) -> bytes:
    with Image.open(io.BytesIO(data)) as picture:
        if picture.width * picture.height > MAX_PIXELS:
            raise ValueError('too many pixels')
        plain = picture.convert('RGBA' if 'A' in picture.getbands() or 'transparency' in picture.info else 'RGB')
    plain.info.clear()
    out = io.BytesIO()
    plain.save(out, 'PNG')
    return _clean_png(out.getvalue())


def clean_jpeg2000(data: bytes) -> bytes:
    if data.startswith(b'\xff\x4f'):
        return data
    kept, at = [], 0
    while at < len(data):
        size, kind = struct.unpack('>I4s', data[at:at + 8])
        end = len(data) if size == 0 else at + (struct.unpack('>Q', data[at + 8:at + 16])[0] if size == 1 else size)
        if end <= at:
            raise ValueError('not a box')
        if kind in {b'jP  ', b'ftyp', b'jp2h', b'jp2c'}:
            kept.append(data[at:end])
        at = end
    return b''.join(kept)
