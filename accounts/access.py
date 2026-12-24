"""
The one place that decides who may do what: ``can(person, action, record)``.

It starts at the record, walks up to its journal or other place, then the division, then the whole group,
and looks for a live grant whose role includes the action. ``allowed`` answers the same question for a
list. Both use the same rule in the database, so a list and a single page cannot disagree. The answer is
no unless something says yes.

A person's live grants are read once and kept on the user object, which lives as long as the request. A
grant changed during a request counts from the next one.
"""

from __future__ import annotations

from django.db.models import Q, QuerySet
from django.utils import timezone

from accounts.models import User, UserRoleAssignment
from accounts.role_registry import GROUP, Subject, places, require_known_action, roles_with, subjects

NOTHING = Q(pk__in=[])
EVERYTHING = Q(pk__isnull=False)


def _is_active(person) -> bool:
    return bool(person and person.is_authenticated and person.is_active)


def live_grants(person) -> list[UserRoleAssignment]:
    """The person's grants that count right now, for every place."""
    grants = getattr(person, '_live_grants', None)
    if grants is None:
        grants = list(UserRoleAssignment.objects.not_ended().filter(user_id=person.pk).select_related('role'))
        person._live_grants = grants
    now = timezone.now()
    return [grant for grant in grants if grant.is_live_at(now)]


def forget_grants(person) -> None:
    if getattr(person, '_live_grants', None) is not None:
        person._live_grants = None


def _grants_with(person, action: str) -> list[UserRoleAssignment]:
    slugs = roles_with(action)
    return [grant for grant in live_grants(person) if grant.role.slug in slugs]


def _join(path: str, step: str) -> str:
    return '__'.join(part for part in (path, step) if part)


def _levels(subject: Subject):
    """The record's own place first, then each bigger one, with the lookup that leads there."""
    key, path = subject.place, subject.path
    while key:
        place = places[key]
        yield place, path or 'pk'
        key, path = place.parent, _join(path, place.parent_path)


def _valid_ids(place, grants) -> list:
    pk = place.model._meta.pk
    ids = []
    for grant in grants:
        if grant.scope_type == place.key:
            try:
                ids.append(pk.to_python(grant.scope_id))
            except Exception:  # A damaged id opens nothing. It must not break the page either.
                continue
    return ids


def _subject(model) -> Subject:
    try:
        return subjects[model._meta.concrete_model]
    except KeyError:
        raise LookupError(f'{model.__name__} has no access rule. Register it with register_subject.') from None


def granted(person, action: str, model) -> Q:
    """Rows inside a place where the person holds a role with this action, before any limit."""
    subject = _subject(model)
    if subject.same_as:
        return _through(subject, granted(person, action, subject.same_as))
    grants = _grants_with(person, action)
    if any(grant.scope_type == GROUP for grant in grants):
        return EVERYTHING
    rule = NOTHING
    for place, path in _levels(subject):
        ids = _valid_ids(place, grants)
        if ids:
            here = Q(**{f'{path}__in': ids})
            rule = here if rule is NOTHING else rule | here
    return rule


def _through(subject: Subject, rule: Q) -> Q:
    if rule is NOTHING or rule is EVERYTHING:
        return rule
    return Q(**{f'{subject.path}__in': subject.same_as._base_manager.filter(rule).values('pk')})


def access_rule(person, action: str, model, *, by_role_only: bool = False, superuser_counts: bool = True) -> Q:
    """
    The rows of ``model`` on which the person may do ``action``.

    ``by_role_only`` leaves out what is open for another reason, such as being the author.
    ``superuser_counts=False`` asks what the person could do without superuser status.
    """
    require_known_action(action)
    subject = _subject(model)
    if not _is_active(person):
        return NOTHING
    if subject.same_as:
        return _through(subject, access_rule(
            person, action, subject.same_as, by_role_only=by_role_only, superuser_counts=superuser_counts
        ))
    rule = EVERYTHING if superuser_counts and person.is_superuser else granted(person, action, model)
    if rule is not NOTHING and subject.limits:
        limits = subject.limits(person, action)
        if limits:
            rule &= ~limits
    if subject.own and not by_role_only:
        own = subject.own(person, action)
        if own:
            rule = own if rule is NOTHING else rule | own
    return rule


def allowed(person, action: str, queryset: QuerySet, **options) -> QuerySet:
    """The part of ``queryset`` on which the person may do ``action``. Options are those of ``access_rule``."""
    rule = access_rule(person, action, queryset.model, **options)
    return queryset.none() if rule is NOTHING else queryset.filter(rule)


def can(person, action: str, record=None, **options) -> bool:
    """Whether the person may do ``action`` to ``record``. Without a record: for the whole group."""
    require_known_action(action)
    if not _is_active(person):
        return False
    if record is None:
        if person.is_superuser and options.get('superuser_counts', True):
            return True
        return any(grant.scope_type == GROUP for grant in _grants_with(person, action))
    if record.pk is None:
        return False
    model = record._meta.concrete_model
    return allowed(person, action, model._base_manager.filter(pk=record.pk), **options).exists()


def can_anywhere(person, action: str) -> bool:
    """Whether the person may do ``action`` in at least one place. Use it for menus and for list pages."""
    require_known_action(action)
    return _is_active(person) and (person.is_superuser or bool(_grants_with(person, action)))


def role_holders(action: str, record) -> QuerySet:
    """
    Active people whose role covers ``record``, for messages to "all editors".

    ``limits`` depend on the person, so the caller leaves out anyone who may not hear about this record.
    """
    subject = _subject(type(record))
    while subject.same_as:
        for step in subject.path.split('__'):
            record = getattr(record, step)
        subject = _subject(type(record))
    levels = list(_levels(subject))
    values = type(record)._base_manager.filter(pk=record.pk).values_list(*[path for _, path in levels]).first()
    where = Q(scope_type=GROUP)
    for (place, _), value in zip(levels, values or (), strict=False):
        if value is not None:
            where |= Q(scope_type=place.key, scope_id=str(value))
    grants = UserRoleAssignment.objects.live().filter(where, role__slug__in=roles_with(action))
    return User.objects.filter(is_active=True, pk__in=grants.values('user'))
