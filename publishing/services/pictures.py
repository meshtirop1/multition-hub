"""
The pictures of a paper, ready for its public page.

A picture in a Word file can hold hidden details, such as the place where a photo was taken, or a format that no
browser shows. So every picture is drawn again, without them. The original never leaves the Word file.
"""

from __future__ import annotations

import io
import logging

from django.core.files.base import ContentFile
from django.db import transaction
from PIL import Image, ImageOps

from publishing.models import PublicationPicture, PublicationRecord

logger = logging.getLogger(__name__)

LONGEST_SIDE = 1800  # Sharp on a large screen, and still a small file.
MOST_PIXELS = 80_000_000
MOST_PICTURES = 100


def picture_bytes(block: dict, by_rel: dict[str, bytes], ordered: list[bytes]) -> bytes | None:
    """The picture that belongs to a figure of the paper. The PDF and the page both ask here."""
    found = by_rel.get(block.get('rel_id', ''))
    index = int(block.get('figure_index', 0))
    return ordered[index] if found is None and 0 <= index < len(ordered) else found


def redraw(raw: bytes) -> tuple[bytes, str, tuple[int, int]]:
    """A clean copy: the data, ``jpg`` or ``png``, and its size. Raises an error for what is not a picture."""
    with Image.open(io.BytesIO(raw)) as source:
        if source.width * source.height > MOST_PIXELS:
            raise ValueError('The picture is too large.')
        photo = source.format == 'JPEG'
        upright = ImageOps.exif_transpose(source).convert('RGBA')
    upright.thumbnail((LONGEST_SIDE, LONGEST_SIDE), Image.Resampling.LANCZOS)
    # A new picture has none of the hidden details of the old one. What was see-through becomes white, like paper.
    clean = Image.new('RGB', upright.size, 'white')
    clean.paste(upright, mask=upright.getchannel('A'))
    out = io.BytesIO()
    if photo:
        clean.save(out, 'JPEG', quality=88, optimize=True, progressive=True)
    else:
        clean.save(out, 'PNG', optimize=True)
    return out.getvalue(), 'jpg' if photo else 'png', clean.size


def save_pictures(publication: PublicationRecord) -> int:
    """Replace the pictures of the page with those of the record that the PDF was made from."""
    from publishing.services.publisher_engine import _extract_docx_images_by_rel_and_order

    figures = [
        block
        for section in (publication.source_representation_json or {}).get('sections') or []
        for block in section.get('blocks') or []
        if block.get('type') == 'figure'
    ]
    by_rel, ordered = _extract_docx_images_by_rel_and_order(publication) if figures else ({}, [])
    new = {}
    for block in figures[:MOST_PICTURES]:
        raw = picture_bytes(block, by_rel, ordered)
        number = int(block.get('figure_index', 0)) + 1
        if not raw or number in new:
            continue
        try:
            new[number] = redraw(raw)
        except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as error:
            # A picture that cannot be shown must not stop the paper. The page then points to the PDF.
            logger.warning('Picture %s of %s has no copy for the page: %s', number, publication.article_number, type(error).__name__)
    with transaction.atomic():
        old = list(publication.pictures.all())
        publication.pictures.all().delete()
        for number, (data, kind, (width, height)) in new.items():
            picture = PublicationPicture(publication=publication, number=number, width=width, height=height)
            picture.file.save(f'{publication.article_number.lower()}_{number}.{kind}', ContentFile(data), save=True)
        transaction.on_commit(lambda: [picture.file.storage.delete(picture.file.name) for picture in old])
    return len(new)
