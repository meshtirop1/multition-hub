"""Tells the division registry which divisions have a public position open today."""

from django.db.models import Q
from django.utils import timezone

from divisions.registry import register_module
from internships.models import InternshipOpportunity, InternshipProgram


def divisions_with_open_positions():
    today = timezone.localdate()
    return (
        InternshipOpportunity.objects.filter(
            Q(close_date__isnull=True) | Q(close_date__gte=today),
            open_date__lte=today,
            status=InternshipOpportunity.Status.PUBLISHED,
            visibility=InternshipOpportunity.Visibility.PUBLIC,
        )
        .order_by()
        .values_list('program__division_id', flat=True)
        .distinct()
    )


def register():
    register_module(
        'internships',
        published_division_ids=divisions_with_open_positions,
        watches=[InternshipOpportunity, InternshipProgram],
    )
