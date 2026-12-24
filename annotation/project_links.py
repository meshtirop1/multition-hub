"""What the page of a client project says about its labelling, see ``services.links``."""

from __future__ import annotations

from django.urls import reverse

from accounts.access import allowed, can
from annotation.access_rules import FOLLOW, RUN
from annotation.models import AnnotationProject
from services.links import Link, register_links
from services.models import Engagement

MOST = 20


def _projects(person, action: str, engagement):
    return allowed(person, action, AnnotationProject.objects.filter(engagement=engagement))[:MOST]


def desk_links(person, engagement) -> list[Link]:
    if not can(person, RUN, engagement.request):
        return []
    links = [
        Link(reverse('annotation:project', args=[project.pk]), project.name, project.get_kind_display())
        for project in _projects(person, RUN, engagement)
    ]
    if engagement.status == Engagement.Status.ACTIVE:
        links.append(Link(
            reverse('annotation:new', args=[engagement.request_id]), 'Set up a labelling project',
            'Images or texts that our annotators label',
        ))
    return links


def client_links(person, engagement) -> list[Link]:
    return [
        Link(reverse('partner_portal:service_labels', args=[project.pk]), project.name, 'Label guide, progress and results')
        for project in _projects(person, FOLLOW, engagement)
    ]


def register() -> None:
    register_links('desk', desk_links)
    register_links('client', client_links)
