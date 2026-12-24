"""Tells the division registry which divisions have a public position open today."""

from django.db.models import Q
from django.utils import timezone

from divisions.registry import register_module
from internships.models import InternshipOpportunity, InternshipProgram


def open_positions():
    """Public positions that take applications today, the same rule as ``is_accepting_applications``."""
    today = timezone.localdate()
    return InternshipOpportunity.objects.filter(
        Q(close_date__isnull=True) | Q(close_date__gte=today),
        open_date__lte=today,
        status=InternshipOpportunity.Status.PUBLISHED,
        visibility=InternshipOpportunity.Visibility.PUBLIC,
    )


def divisions_with_open_positions():
    return open_positions().order_by().values_list('program__division_id', flat=True).distinct()


def register():
    register_module(
        'internships',
        published_division_ids=divisions_with_open_positions,
        watches=[InternshipOpportunity, InternshipProgram],
        view='internships.division_views.positions',
    )
