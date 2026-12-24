"""
What the annotation app holds about one person, for privacy requests (``security_ops.privacy``).

The models name the fields that stay out of an export: they would show which items had a known answer, and which
items two people shared.
"""

from __future__ import annotations

from django.db.models import Q

from annotation.models import Annotator, ClinicianConfirmation, Label


def places_of(user):
    return Annotator.objects.filter(person=user) if user is not None else Annotator.objects.none()


def labels_of(user):
    return Label.objects.filter(annotator__person=user) if user is not None else Label.objects.none()


def clinicians_of(user):
    """Where the person was confirmed as a clinician, or confirmed somebody."""
    if user is None:
        return ClinicianConfirmation.objects.none()
    return ClinicianConfirmation.objects.filter(Q(clinician=user) | Q(confirmed_by=user))


def clear_notes(user) -> None:
    """Labels are part of what the client paid for, so they stay, without the words the person wrote."""
    labels_of(user).exclude(note='').update(note='')
