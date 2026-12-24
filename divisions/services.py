"""
What other apps may ask about divisions.

All answers come from one cached snapshot of the registry, so a request costs one cache read and no
database query, however many divisions exist. The snapshot is replaced when a division, a module switch or
watched content is saved. ``QuerySet.update`` and ``bulk_create`` send no signals: call
``invalidate_divisions`` after them, or wait for ``CACHE_SECONDS``.

A request keeps the snapshot it read first (``DivisionSnapshotMiddleware``), until it changes something
itself. Celery tasks, commands and the shell have no request, so there every call asks the cache.
"""

from __future__ import annotations

import logging
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from urllib.parse import urlencode

from django.core.cache import cache
from django.db import connection, transaction
from django.urls import reverse

from divisions.models import Division, DivisionModule
from divisions.registry import Highlight, Module, providers

logger = logging.getLogger(__name__)

# The digit changes when the shape of the snapshot changes, so a new release never reads an old shape.
SNAPSHOT_KEY = 'divisions:snapshot:2'
VERSION_KEY = 'divisions:version'
CACHE_SECONDS = 600
_FIELDS = [field.attname for field in Division._meta.concrete_fields]
# What ``one_snapshot`` keeps: a dictionary that is empty until the first read. None outside such a block.
_kept: ContextVar[dict | None] = ContextVar('divisions_kept_snapshot', default=None)


def _load() -> dict:
    enabled: dict[int, list[str]] = {}
    for division_id, module in DivisionModule.objects.values_list('division_id', 'module'):
        enabled.setdefault(division_id, []).append(module)
    return {
        'divisions': list(Division.objects.values_list(*_FIELDS)),
        'enabled': enabled,
        'published': {
            module.value: [pk for pk in provider.published_division_ids() if pk is not None]
            for module, provider in providers.items()
        },
    }


def _change_is_pending() -> bool:
    """
    True while this transaction holds registry changes that are not committed.

    Django drops ``run_on_commit`` entries on rollback, so the answer is right after a rollback as well.
    """
    return any(entry[1] is _start_new_version for entry in connection.run_on_commit)


def _start_new_version() -> None:
    try:
        cache.set(VERSION_KEY, uuid.uuid4().hex, None)
    except Exception:
        logger.exception('Could not refresh the division cache. Old values can show for %s seconds.', CACHE_SECONDS)


def invalidate_divisions(**_signal_arguments) -> None:
    """Drop the cached snapshot once the current transaction commits, and the one this request kept now."""
    kept = _kept.get()
    if kept is not None:
        kept.clear()
    if not _change_is_pending():
        transaction.on_commit(_start_new_version)


@contextmanager
def one_snapshot():
    """Read the registry only once inside this block, unless the block itself changes it."""
    token = _kept.set({})
    try:
        yield
    finally:
        _kept.reset(token)


def _snapshot() -> dict:
    # Uncommitted changes are read from the database and never kept: they can still be rolled back, and other
    # requests must not see them.
    if _change_is_pending():
        return _load()
    kept = _kept.get()
    if kept is None:
        return _shared_snapshot()
    if 'data' not in kept:
        kept['data'] = _shared_snapshot()
    return kept['data']


def _shared_snapshot() -> dict:
    """The snapshot in the cache that all processes share, loaded again when it is missing or out of date."""
    try:
        found = cache.get_many([VERSION_KEY, SNAPSHOT_KEY])
        version, entry = found.get(VERSION_KEY), found.get(SNAPSHOT_KEY)
        if version and entry and entry['version'] == version:
            return entry['data']
        if not version:
            cache.add(VERSION_KEY, uuid.uuid4().hex, None)
            version = cache.get(VERSION_KEY)
    except Exception:
        logger.exception('The cache did not answer, so divisions were read from the database.')
        return _load()
    data = _load()
    try:
        # Stored with the version read before loading. If something was saved meanwhile the version has
        # moved on and this entry is ignored, so a slow reader cannot bring old data back.
        cache.set(SNAPSHOT_KEY, {'version': version, 'data': data}, CACHE_SECONDS)
    except Exception:
        logger.exception('Could not store the division cache.')
    return data


def live_divisions() -> list[Division]:
    """Live divisions in menu order."""
    divisions = [Division.from_db('default', _FIELDS, values) for values in _snapshot()['divisions']]
    return [division for division in divisions if division.status == Division.Status.LIVE]


def live_division(slug: str) -> Division | None:
    return next((division for division in live_divisions() if division.slug == slug), None)


def visible_modules(division: Division) -> list[Module]:
    """Modules that are switched on for this division and have something published."""
    data = _snapshot()
    enabled = data['enabled'].get(division.pk, ())
    return [
        module for module in Module
        if module.value in enabled and division.pk in data['published'].get(module.value, ())
    ]


def module_is_on(division: Division, module: str) -> bool:
    """Whether staff switched the module on, published or not."""
    return Module(module).value in _snapshot()['enabled'].get(division.pk, ())


def module_highlights(division: Division, module: str, limit: int) -> list[Highlight]:
    """The first public records of a visible module, or nothing when the module is off or empty."""
    if Module(module) not in visible_modules(division):
        return []
    highlights = providers[Module(module)].highlights
    return highlights(division.pk, limit) if highlights else []


def module_url(division: Division, module: str) -> str:
    return reverse('divisions:module', kwargs={'division': division.slug, 'module': module})


def published_module_url(slug: str, module: str) -> str:
    """Address of a module page that has something to show, or an empty string."""
    division = live_division(slug)
    if division is None or Module(module) not in visible_modules(division):
        return ''
    return module_url(division, module)


def first_module_url(module: str) -> str:
    """This module in the first live division that has something to show in it, or an empty string."""
    for division in live_divisions():
        if Module(module) in visible_modules(division):
            return module_url(division, module)
    return ''


def module_action_url(module: str) -> str:
    """Where a visitor starts in this module, for example the form for a new paper. The owning app says it."""
    provider = providers.get(Module(module))
    return reverse(provider.action) if provider and provider.action else ''


def division_menu(division: Division) -> list[dict]:
    """Menu entries (``key``, ``label``, ``url``) for the visible modules."""
    return [
        {'key': module.value, 'label': module.label, 'url': module_url(division, module)}
        for module in visible_modules(division)
    ]


def contact_form_url(division: Division, **more) -> str:
    """The contact form, which files the message under this division."""
    return f"{reverse('website:contact')}?{urlencode({'division': division.slug, **more})}#form"


def service_request_url(division: Division) -> str:
    """Where "Request a service" leads: the request form once the division has a service, or the contact form."""
    if Module.SERVICES in visible_modules(division):
        return reverse('service_pages:request', kwargs={'division': division.slug})
    return contact_form_url(division)


def service_request_label(division: Division) -> str:
    """The words on that link. A division whose services are switched off can still be written to."""
    return 'Request a service' if module_is_on(division, Module.SERVICES) else 'Contact us'


def editorial_board_url(division: Division) -> str:
    """Where "Join the editorial board" leads: the same form, with its own subject."""
    return contact_form_url(division, topic='editorial-board')


def division_context(division: Division) -> dict:
    """Template context for any page that belongs to a division, wherever its address is."""
    return {
        'division': division,
        'division_menu': division_menu(division),
        'division_theme': division.theme,
        'division_request_url': service_request_url(division),
        'division_request_label': service_request_label(division),
    }


def set_division_modules(division: Division, modules) -> None:
    """Switch on exactly these modules."""
    wanted = {Module(module).value for module in modules}
    division.modules.exclude(module__in=wanted).delete()
    for module in wanted - set(division.modules.values_list('module', flat=True)):
        division.modules.create(module=module)


def division_frame(division_id) -> dict:
    """The header, footer and colour for a page about one record: those of its division, or of the group."""
    division = next((item for item in live_divisions() if item.pk == division_id), None) if division_id else None
    if division is None:
        return {'frame_template': 'base_site.html'}
    return {**division_context(division), 'frame_template': 'base_division.html'}
