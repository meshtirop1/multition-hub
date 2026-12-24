"""Tells the division registry which divisions have a listed AI model, for sale or not."""

from deployments.models import ModelPackage
from divisions.registry import register_module


def divisions_with_models():
    return ModelPackage.objects.filter(is_active=True).order_by().values_list('division_id', flat=True).distinct()


def register():
    register_module(
        'ai_models',
        published_division_ids=divisions_with_models,
        watches=[ModelPackage],
        view='deployments.division_views.models',
    )
