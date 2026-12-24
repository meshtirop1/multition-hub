"""Tells the division registry which divisions have services that can be requested."""

from divisions.registry import Highlight, register_module
from services.models import ServiceOffering


def divisions_with_services():
    return ServiceOffering.objects.public().order_by().values_list('division_id', flat=True).distinct()


def service_highlights(division_id, limit):
    offerings = ServiceOffering.objects.public().filter(division_id=division_id).select_related('division')
    return [
        Highlight(offering.name, offering.get_absolute_url(), offering.summary, offering.reply_promise)
        for offering in offerings[:limit]
    ]


def register():
    register_module(
        'services',
        published_division_ids=divisions_with_services,
        watches=[ServiceOffering],
        highlights=service_highlights,
        view='services.public_views.offerings',
    )
