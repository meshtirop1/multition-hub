"""Tells the division registry which divisions have a public study."""

from divisions.registry import register_module
from research.models import ResearchStudy


def divisions_with_studies():
    return ResearchStudy.objects.filter(is_public=True).order_by().values_list('division_id', flat=True).distinct()


def register():
    register_module(
        'research',
        published_division_ids=divisions_with_studies,
        watches=[ResearchStudy],
        view='research.division_views.studies',
    )
