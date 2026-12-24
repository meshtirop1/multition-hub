"""
Our own copy of each image and text, without anything that could tell an annotator where it comes from.

An image is decoded and written again, so only the pixels remain: no EXIF, no GPS position, no embedded thumbnail,
no comment, no colour profile. The copy is stored encrypted under a random name.
"""

from __future__ import annotations

import io
import unicodedata
from dataclasses import dataclass

from django.core.files.base import ContentFile
from django.db import transaction

from annotation.models import Item
from annotation.neutral import names_the_client
from security_ops.crypto import decrypt_bytes, encrypt_bytes

PURPOSE = 'annotation-items'
MAX_PIXELS = 40_000_000  # About 120 MB of memory while it is decoded.
MAX_SIDE = 20_000
MIN_SIDE = 16
MAX_LETTERS = 20_000
IMAGE_TYPES = ('image/jpeg', 'image/png')
TEXT_TYPES = ('text/plain',)
TOO_LARGE = 'The image is too large. It can have 40 million pixels and 20 000 on one side.'
_ORIENTATION = 0x0112


class NotUsable(Exception):
    """The file cannot become an item. The message is for staff."""


@dataclass(frozen=True)
class Prepared:
    content: bytes
    content_type: str
    width: int = 0
    height: int = 0
    orientation: int = 1


def prepare_image(content: bytes) -> Prepared:
    from PIL import Image, ImageOps

    try:
        # Opening reads only the beginning of the file, so the size is known before anything is decoded.
        image = Image.open(io.BytesIO(content), formats=('JPEG', 'PNG'))
        width, height = image.size
        if width * height > MAX_PIXELS or max(width, height) > MAX_SIDE:
            raise NotUsable(TOO_LARGE)
        if min(width, height) < MIN_SIDE:
            raise NotUsable('The image is too small.')
        if image.mode.startswith(('I', 'F')):
            raise NotUsable('Images with 16 or more bits for each colour are not supported yet.')
        kind = 'PNG' if image.format == 'PNG' else 'JPEG'
        orientation = image.getexif().get(_ORIENTATION, 1)
        image.load()
        image = ImageOps.exif_transpose(image)
        if image.mode in ('RGBA', 'LA', 'PA') or 'transparency' in image.info:
            image = image.convert('RGBA')
            background = Image.new('RGBA', image.size, (255, 255, 255, 255))
            image = Image.alpha_composite(background, image)
        image = image.convert('L' if image.mode in ('1', 'L') else 'RGB')
        # A new image from the pixels alone. Saving the old one would copy its comment and colour profile.
        clean = Image.frombytes(image.mode, image.size, image.tobytes())
        written = io.BytesIO()
        if kind == 'PNG':
            clean.save(written, format='PNG')
        else:
            clean.save(written, format='JPEG', quality=93, subsampling=0)
    except NotUsable:
        raise
    except Image.DecompressionBombError:  # So large that Pillow does not even open it.
        raise NotUsable(TOO_LARGE) from None
    except Exception as error:  # Pillow raises many kinds of errors for damaged files.
        raise NotUsable('The image is damaged or not a JPEG or PNG image.') from error
    return Prepared(
        written.getvalue(), 'image/png' if kind == 'PNG' else 'image/jpeg', *clean.size,
        orientation if orientation in range(1, 9) else 1,
    )


def prepare_text(content: bytes) -> Prepared:
    try:
        text = content.decode('utf-8-sig')
    except UnicodeDecodeError:
        raise NotUsable('The text is not in UTF-8.') from None
    text = unicodedata.normalize('NFC', text.replace('\r\n', '\n').replace('\r', '\n'))
    # Control and invisible characters go. They are not part of what a person reads.
    text = ''.join(letter for letter in text if letter in '\n\t' or unicodedata.category(letter)[0] != 'C').strip()
    if not text:
        raise NotUsable('The text is empty.')
    if len(text) > MAX_LETTERS:
        raise NotUsable('The text is longer than 20 000 letters. Split it into parts.')
    return Prepared(text.encode(), 'text/plain')


def prepare(item_id) -> str:
    """Runs in the background. Doing it twice changes nothing. Returns the new status, for the log of the worker."""
    from services.files import read_for_task
    from services.states import StepRefused

    item = Item.objects.select_related('source__engagement__request__organization', 'project').filter(
        pk=item_id, status=Item.Status.PREPARING
    ).first()
    if item is None:
        return 'nothing to prepare'
    prepared, problem = None, ''
    try:
        content = read_for_task(item.source, purpose='annotation')
        prepared = prepare_image(content) if item.project.shows_images else prepare_text(content)
        if not item.project.shows_images and names_the_client(prepared.content.decode(), item.source.engagement):
            raise NotUsable('The text names the client or its contact person.')
    except (NotUsable, StepRefused, FileNotFoundError) as error:
        problem = 'The file is not in the storage.' if isinstance(error, FileNotFoundError) else str(error)
    with transaction.atomic():
        item = Item.objects.select_for_update(no_key=True).get(pk=item.pk)
        if item.status != Item.Status.PREPARING:
            return 'already prepared'
        if problem:
            item.status, item.problem = Item.Status.REFUSED, problem
        else:
            _store(item, prepared)
            item.status = Item.Status.OPEN
        try:
            item.save()
        except Exception:
            if item.stored:
                item.stored.storage.delete(item.stored.name)
            raise
    return item.status


def _store(item: Item, prepared: Prepared) -> None:
    sealed = encrypt_bytes(prepared.content, purpose=PURPOSE, aad=str(item.pk).encode())
    item.stored.save('content', ContentFile(sealed), save=False)
    item.content_type = prepared.content_type
    item.width, item.height, item.source_orientation = prepared.width, prepared.height, prepared.orientation


def content_of(item: Item) -> bytes:
    """Only for code that has checked who is asking: ``work.read_content`` and ``checking.read_content``."""
    with item.stored.open('rb') as sealed:
        return decrypt_bytes(sealed.read(), purpose=PURPOSE, aad=str(item.pk).encode())


def delete_content(item: Item) -> None:
    """Our copy goes when the change is saved. The row stays, so the history shows there was an item."""
    name, storage = item.stored.name, item.stored.storage
    item.stored = ''
    if name:
        transaction.on_commit(lambda: storage.delete(name))
