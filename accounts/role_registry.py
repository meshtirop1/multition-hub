"""
Where a role can be granted, what roles exist, and which records they open.

This file imports no models, so any app can describe its own places, actions and roles from its
``AppConfig.ready``. ``accounts`` never imports the apps that use it. The questions are answered in
``accounts.access``; roles are granted and ended in ``accounts.role_services``. See docs/ROLES.md.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field

from django.core.exceptions import ImproperlyConfigured
from django.db.models import Model, Q
from django.db.models.signals import post_delete

GROUP = 'group'
GROUP_LABEL = 'The whole group'


@dataclass(frozen=True)
class Place:
    """A kind of record a role can be granted for, and the bigger place it belongs to."""

    key: str
    label: str
    model: type[Model]
    parent: str = ''
    parent_path: str = ''


@dataclass(frozen=True)
class Subject:
    """
    How to get from a protected record to its place.

    Either ``place`` is set, with ``path`` leading to it, or ``same_as`` is set, with ``path`` leading to
    the record whose rules apply. ``limits`` returns the rows where no role counts, whatever it is.
    ``own`` returns the rows open to a person for another reason than a role, such as being the author.
    """

    model: type[Model]
    path: str = ''
    place: str = ''
    same_as: type[Model] | None = None
    limits: Callable[[object, str], Q | None] | None = None
    own: Callable[[object, str], Q | None] | None = None


@dataclass
class RoleSpec:
    """A role that is granted for a place. Its meaning lives in code, so nobody can widen it by hand."""

    slug: str
    name: str
    description: str
    places: tuple[str, ...]
    grant_action: str
    actions: set[str] = field(default_factory=set)
    outside: bool = False

    @property
    def can_grant(self) -> bool:
        return any('.grant_' in action for action in self.actions)


places: dict[str, Place] = {}
subjects: dict[type[Model], Subject] = {}
actions: dict[str, str] = {}
roles: dict[str, RoleSpec] = {}


def register_place(
    key: str,
    *,
    label: str,
    model: type[Model],
    parent: str = '',
    parent_path: str = '',
    limits: Callable[[object, str], Q | None] | None = None,
    own: Callable[[object, str], Q | None] | None = None,
) -> None:
    """
    Let roles be granted for one record of ``model``.

    ``parent`` is the kind of the bigger place and ``parent_path`` the field that leads to it. ``limits`` and
    ``own`` count for questions about the place itself, see ``Subject``. When a record is deleted its grants
    end, so they can never apply to a later record.
    """
    from accounts.role_services import end_grants_of_deleted_place

    if key == GROUP or key in places:
        raise ImproperlyConfigured(f'The place "{key}" is already registered.')
    if parent and parent not in places:
        raise ImproperlyConfigured(f'Register the place "{parent}" before "{key}".')
    places[key] = Place(key, label, model, parent, parent_path)
    subjects[model] = Subject(model, place=key, limits=limits, own=own)
    post_delete.connect(end_grants_of_deleted_place, sender=model, dispatch_uid=f'accounts:place:{key}')


def register_subject(
    model: type[Model],
    *,
    path: str,
    place: str = '',
    same_as: type[Model] | None = None,
    limits: Callable[[object, str], Q | None] | None = None,
    own: Callable[[object, str], Q | None] | None = None,
) -> None:
    """Protect the records of ``model``. See ``Subject`` for the arguments."""
    if model in subjects:
        raise ImproperlyConfigured(f'{model.__name__} is already registered.')
    if bool(place) == bool(same_as):
        raise ImproperlyConfigured(f'{model.__name__} needs either a place or a record whose rules it follows.')
    if (place and place not in places) or (same_as and same_as not in subjects):
        raise ImproperlyConfigured(f'Register what {model.__name__} points to first.')
    subjects[model] = Subject(model, path, place, same_as, limits, own)


def register_actions(app: str, descriptions: dict[str, str]) -> None:
    """Name the things people can do in one app. Names look like ``publishing.open_paper``."""
    for name, description in descriptions.items():
        if name.partition('.')[0] != app:
            raise ImproperlyConfigured(f'The action "{name}" must start with "{app}.".')
        actions[name] = description


def register_role(
    slug: str, *, name: str, description: str, places: Iterable[str], actions: Iterable[str], grant_action: str,
    outside: bool = False,
) -> None:
    """
    Describe a role. ``grant_action`` is what a person must be allowed to do at a place to give it there.

    ``outside`` is for people who do not belong to Multition: with only such roles nobody opens the workspace.
    """
    if slug in roles:
        raise ImproperlyConfigured(f'The role "{slug}" is already registered.')
    roles[slug] = RoleSpec(slug, name, description, tuple(places), grant_action, set(actions), outside)


def extend_role(slug: str, extra_actions: Iterable[str]) -> None:
    """Let a role that another app registered do something in this app as well."""
    roles[slug].actions.update(extra_actions)


def require_known_action(action: str) -> None:
    if action not in actions:
        raise ImproperlyConfigured(f'Unknown action "{action}". Register it in the app that owns it.')


def roles_with(action: str) -> set[str]:
    require_known_action(action)
    return {role.slug for role in roles.values() if action in role.actions}
