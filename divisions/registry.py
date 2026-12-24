"""
The list of modules a division can switch on, and the hook other apps use to plug into them.

This file imports no models, so any app can call ``register_module`` from its ``AppConfig.ready``.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass

from django.core.exceptions import ImproperlyConfigured
from django.db import models
from django.db.models.signals import post_delete, post_save


class Module(models.TextChoices):
    """Every module, in the order menus show them."""

    SERVICES = 'services', 'Services'
    PRODUCTS = 'products', 'Products'
    RESEARCH = 'research', 'Research'
    JOURNALS = 'journals', 'Journals'
    INTERNSHIPS = 'internships', 'Internships'
    AI_MODELS = 'ai_models', 'AI models'
    NEWS = 'news', 'News'

    @property
    def url_segment(self) -> str:
        return self.value.replace('_', '-')


@dataclass(frozen=True)
class Highlight:
    """One public record as a division home page shows it. The owning app fills it in."""

    title: str
    url: str
    text: str = ''
    note: str = ''


@dataclass(frozen=True)
class ModuleProvider:
    published_division_ids: Callable[[], Iterable[int | None]]
    view: str = ''
    highlights: Callable[[int, int], list[Highlight]] | None = None
    action: str = ''


# Each gets a division whose "regulated" is about to change, and says why that cannot be, or nothing.
regulated_checks: list[Callable[[models.Model], str]] = []

providers: dict[Module, ModuleProvider] = {}


def register_regulated_check(check: Callable[[models.Model], str]) -> None:
    """For apps whose rules rest on whether a division is regulated."""
    if check not in regulated_checks:
        regulated_checks.append(check)


def watch(model, receiver) -> None:
    """Call ``receiver`` whenever a row of ``model`` is saved or deleted."""
    for signal in (post_save, post_delete):
        signal.connect(receiver, sender=model, dispatch_uid=f'divisions:{model._meta.label_lower}')


def register_module(
    key: str,
    *,
    published_division_ids: Callable[[], Iterable[int | None]],
    watches: Iterable[type[models.Model]],
    view: str = '',
    highlights: Callable[[int, int], list[Highlight]] | None = None,
    action: str = '',
) -> None:
    """
    Say which divisions have something published in one module.

    ``published_division_ids`` returns the ids of every division with at least one public item, in one
    query. ``watches`` lists the models whose changes can alter that answer. ``view`` is the dotted path
    of a ``view(request, division)`` that draws ``/<division>/<module>/``. ``highlights(division_id, limit)``
    returns the first public records for the division home page, in one query. ``action`` is the URL name of
    the page where a visitor starts, such as the form for a new paper.
    """
    from divisions.services import invalidate_divisions

    module = Module(key)
    if module in providers:
        raise ImproperlyConfigured(f'The division module "{key}" is already registered.')
    providers[module] = ModuleProvider(published_division_ids, view, highlights, action)
    for model in watches:
        watch(model, invalidate_divisions)
