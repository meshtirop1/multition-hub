"""
Review copies for journals that hide the authors from the reviewers.

``make_review_copy`` runs when a file is uploaded and refuses what it cannot clean, with words for the author.
``review_copy_of`` is the only way to the file for a blinded reviewer. It never hands out a file that was not cleaned here.

What nobody can clean by program: a name inside the pixels of a picture, people who are not on the author list of the paper
(outside the author lines and the sections about people), a lone surname such as "as Smith showed before", and the authors'
own papers in the list of references, which stay on purpose.
"""

from __future__ import annotations

from django.core.files.base import ContentFile
from django.db import transaction

from publishing.models import Journal, ManuscriptVersion

from .errors import BlindingRefused
from .identity import Identity
from .pdf import blind_pdf
from .word import blind_word

__all__ = ['BlindingRefused', 'Identity', 'make_review_copy', 'review_copy_of', 'review_copy_name']


def _read(file) -> bytes:
    file.seek(0)
    try:
        return file.read()
    finally:
        file.seek(0)


def _clean(content: bytes, identity: Identity, title: str) -> ContentFile:
    if content.startswith(b'%PDF-'):
        return ContentFile(blind_pdf(content, identity), name='review_copy.pdf')
    return ContentFile(blind_word(content, identity, title), name='review_copy.docx')


def make_review_copy(journal: Journal, manuscript_file, anonymized_file, identity: Identity, title: str) -> ContentFile | None:
    """The author's own anonymized copy, or else the manuscript itself, without what tells who wrote it."""
    if anonymized_file:
        return _clean(_read(anonymized_file), identity, title)
    if journal.review_model == Journal.ReviewModel.DOUBLE_BLIND:
        return _clean(_read(manuscript_file), identity, title)
    return None


def review_copy_of(version: ManuscriptVersion):
    """
    The cleaned file. A copy from before the cleaning existed, or one that somebody replaced in the admin, is
    cleaned now. The caller has checked that the person may open the paper.
    """
    if version.has_clean_review_copy:
        return version.anonymized_review_file
    with transaction.atomic():
        version = ManuscriptVersion.objects.select_for_update().get(pk=version.pk)
        if not version.has_clean_review_copy:
            if not version.anonymized_review_file:
                raise BlindingRefused('This version has no anonymized copy.')
            paper = version.manuscript
            with version.anonymized_review_file.open('rb') as file:
                content = file.read()
            version.keep_review_copy(_clean(content, Identity(paper.authors.all(), paper.submitting_author), paper.title))
            version.save(update_fields=['anonymized_review_file', 'clean_review_copy_name'])
    return version.anonymized_review_file


def review_copy_name(version: ManuscriptVersion, file) -> str:
    return f'{version.manuscript.manuscript_number}_v{version.version_number}_anonymized.{file.name.rsplit(".", 1)[-1]}'
