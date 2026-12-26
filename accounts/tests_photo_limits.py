"""A profile picture is checked before its pixels are unpacked."""

from __future__ import annotations

import io
import struct
import zlib
from unittest import mock

from django import forms
from django.test import SimpleTestCase
from PIL import Image, ImageFile

from accounts.profile_media import process_profile_photo


def png_header(width: int, height: int) -> io.BytesIO:
    """A small file that says it holds a very large picture."""

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data))

    header = struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0)
    return io.BytesIO(b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', header) + chunk(b'IDAT', b'') + chunk(b'IEND', b''))


def picture(kind: str, size=(900, 700)) -> io.BytesIO:
    buffer = io.BytesIO()
    Image.new('RGB', size, (10, 90, 90)).save(buffer, format=kind)
    buffer.seek(0)
    return buffer


class PhotoLimitTests(SimpleTestCase):
    def test_a_picture_with_too_many_pixels_is_refused_unopened(self):
        with mock.patch.object(ImageFile.ImageFile, 'load') as load:
            with self.assertRaisesMessage(forms.ValidationError, 'too many pixels'):
                process_profile_photo(png_header(12_000, 12_000))
        load.assert_not_called()

    def test_other_formats_are_refused_unopened(self):
        for kind in ('TIFF', 'GIF'):
            other = picture(kind)
            with self.subTest(kind=kind), mock.patch.object(ImageFile.ImageFile, 'load') as load:
                with self.assertRaisesMessage(forms.ValidationError, 'JPEG, PNG or WebP'):
                    process_profile_photo(other)
                load.assert_not_called()

    def test_ordinary_pictures_are_cropped(self):
        for kind in ('JPEG', 'PNG', 'WEBP'):
            with self.subTest(kind=kind):
                self.assertEqual(Image.open(process_profile_photo(picture(kind))).size, (600, 600))
