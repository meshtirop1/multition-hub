"""Values that visitors type or that stand in an address: a wrong one is no value, not an error page."""

from __future__ import annotations

from django.core.exceptions import ValidationError
from django.db.models import QuerySet
from django.shortcuts import get_object_or_404


def id_or_none(model, text):
    """The id as the model stores it, or None when no record of this model can have it."""
    try:
        return model._meta.pk.clean((text or '').strip(), None)
    except (ValidationError, ValueError):
        return None


def sent_object_or_404(records, text, **also):
    """The record whose id was sent with a form. An id that no record can have is not found, like any other wrong one."""
    model = records.model if isinstance(records, QuerySet) else records
    return get_object_or_404(records, pk=id_or_none(model, text), **also)


def year_or_none(text) -> int | None:
    text = (text or '').strip()
    return int(text) if text.isascii() and text.isdigit() and len(text) == 4 and text != '0000' else None
