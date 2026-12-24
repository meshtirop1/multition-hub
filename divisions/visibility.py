"""
Which records visitors may see: those of a live division and those of the whole group.

This is the only place that states the rule. A model with a division gets a queryset built on
``DivisionRecordQuerySet`` with a ``public()`` method, and every public page, form, sitemap, feed and API reads
``Model.objects.public()``. How to add one, and the exceptions: docs/DIVISIONS.md, "What visitors may see".
"""

from __future__ import annotations

from django.db.models import Q, QuerySet

from divisions.models import Division


def is_public_division(division: Division | None) -> bool:
    """The rule for one record. ``None`` means the whole group."""
    return division is None or division.status == Division.Status.LIVE


def in_public_division(path: str = 'division') -> Q:
    """The same rule as a filter. ``path`` leads to the division, for example ``program__division``."""
    return Q(**{f'{path}__isnull': True}) | Q(**{f'{path}__status': Division.Status.LIVE})


class DivisionRecordQuerySet(QuerySet):
    """Records that belong to a division. ``division_path`` leads to it."""

    division_path = 'division'

    def in_public_division(self):
        return self.filter(in_public_division(self.division_path))

    def public(self):
        """What visitors may see. Start from ``in_public_division`` and add the switches of the model."""
        raise NotImplementedError(f'{type(self).__name__} does not say which of its records are public.')
