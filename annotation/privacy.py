"""
What the annotation app holds about one person, for privacy requests (``security_ops.privacy``).

The models name the fields that stay out of an export: they would show which items had a known answer, and which
items two people shared.
"""

from __future__ import annotations

from annotation.models import Annotator, Label


def places_of(user):
    return Annotator.objects.filter(person=user) if user is not None else Annotator.objects.none()


def labels_of(user):
    return Label.objects.filter(annotator__person=user) if user is not None else Label.objects.none()


def clear_notes(user) -> None:
    """Labels are part of what the client paid for, so they stay, without the words the person wrote."""
    labels_of(user).exclude(note='').update(note='')
