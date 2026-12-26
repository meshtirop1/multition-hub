"""
Grant, change and end roles.

Every change goes through here, so the same rules and the same audit trail apply in the admin, in
commands and in other apps:

- nobody changes their own roles, except to give one up
- people grant roles only for a place they control
- a workspace role is granted by user managers who hold every right of that role themselves
- a role that can itself grant roles is given from one level higher, and for the whole group by a superuser
- a grant is never deleted or reopened, only ended

``by=None`` means the system itself (a migration, a seed or a command run on the server).
"""

from __future__ import annotations

from collections.abc import Iterable

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import F, Q
from django.utils import timezone

from accounts.access import can, forget_grants
from accounts.audit import log_audit_event
from accounts.models import Role, User, UserRoleAssignment
from accounts.role_registry import GROUP, GROUP_LABEL, RoleSpec, places, roles, subjects
from accounts.role_rules import may_hand_out


def place_name(place) -> str:
    return GROUP_LABEL if place is None else str(place)


def place_key(place) -> tuple[str, str]:
    """``(scope_type, scope_id)`` of a record that can be a place, or of the whole group for ``None``."""
    if place is None:
        return GROUP, ''
    subject = subjects.get(place._meta.concrete_model)
    if subject is None or subject.path or not subject.place:
        raise ValidationError('A role cannot be granted for this kind of record.')
    if place.pk is None:
        raise ValidationError('Save this record before granting a role for it.')
    return subject.place, str(place.pk)


def find_place(scope_type: str, scope_id: str):
    """The record a grant points to. ``None`` is the whole group. Raises if it does not exist."""
    if scope_type == GROUP and not scope_id:
        return None
    kind = places.get(scope_type)
    if kind is not None and scope_id:
        try:
            return kind.model._base_manager.get(pk=scope_id)
        except (kind.model.DoesNotExist, ValidationError, ValueError, TypeError):
            pass
    raise ValidationError('This place does not exist.')


def bigger_place(place):
    """The place around this one. ``None`` is the whole group."""
    kind = places[place_key(place)[0]]
    record = place
    if not kind.parent:
        return None
    for step in kind.parent_path.split('__'):
        record = getattr(record, step)
        if record is None:
            return None
    return record


def is_inside(place, outer) -> bool:
    """Whether ``place`` is ``outer`` itself or lies inside it."""
    if outer is None:
        return True
    while place is not None:
        if place_key(place) == place_key(outer):
            return True
        place = bigger_place(place)
    return False


def may_grant(by, spec: RoleSpec, place) -> bool:
    """Whether ``by`` controls ``place`` for this kind of role."""
    if spec.can_grant:
        if place is None:
            return can(by, spec.grant_action, None) and by.is_superuser
        place = bigger_place(place)
    return can(by, spec.grant_action, place)


def role_row(spec: RoleSpec) -> Role:
    """The database row a grant points to. The catalogue in code says what the role may do."""
    role = Role.objects.filter(slug=spec.slug).first()
    if role is None:
        name = spec.name if not Role.objects.filter(name=spec.name).exists() else f'{spec.name} ({spec.slug})'
        role, _ = Role.objects.get_or_create(slug=spec.slug, defaults={'name': name, 'description': spec.description})
    return role


def _check_may_grant(by, person, spec: RoleSpec, place) -> None:
    if by is None:
        return
    if by.pk == person.pk:
        raise ValidationError('You cannot change your own roles. Ask someone else who controls this place.')
    if not may_grant(by, spec, place):
        raise ValidationError(f'You cannot grant the role "{spec.name}" for {place_name(place)}.')


def _audit(action: str, grant: UserRoleAssignment, *, by, request, **metadata) -> None:
    log_audit_event(
        action=action,
        resource_type='role_grant',
        resource_id=str(grant.pk),
        actor=by,
        request=request,
        metadata={
            'person': str(grant.user_id),
            'role': grant.role.slug,
            'scope_type': grant.scope_type,
            'scope_id': grant.scope_id,
            'place': grant.scope,
            'starts_at': grant.starts_at.isoformat() if grant.starts_at else '',
            'ends_at': grant.ends_at.isoformat() if grant.ends_at else '',
            **metadata,
        },
    )


def _check_dates(starts_at, ends_at) -> None:
    now = timezone.now()
    if ends_at is not None and ends_at <= max(now, starts_at or now):
        raise ValidationError('The end must be in the future and after the start. To stop a role now, end it.')


def check_grant(*, person, role: str, place, by, starts_at=None, ends_at=None) -> None:
    """Raise a ``ValidationError`` that says why this role cannot be granted. Forms call it first."""
    scope_type, scope_id = place_key(place)
    spec = roles.get(role)
    if spec is None:
        # A workspace role: its switches know no place. ``role_rules`` says who hands it out.
        if place is not None:
            raise ValidationError('A workspace role is always for the whole group.')
        if not Role.objects.filter(slug=role).exists():
            raise ValidationError('This role does not exist.')
        if by is not None and (by.pk == person.pk or not may_hand_out(by, role)):
            raise ValidationError('You cannot grant this workspace role to this person.')
    elif scope_type not in spec.places:
        raise ValidationError(f'The role "{spec.name}" cannot be granted for {place_name(place)}.')
    else:
        _check_may_grant(by, person, spec, place)
    if not person.is_active:
        raise ValidationError('This account is switched off.')
    _check_dates(starts_at, ends_at)
    if UserRoleAssignment.objects.not_ended().filter(
        user=person, role__slug=role, scope_type=scope_type, scope_id=scope_id
    ).exists():
        raise ValidationError(f'{person} already has this role for {place_name(place)}.')


@transaction.atomic
def grant_role(
    person, role: str, place=None, *, by=None, starts_at=None, ends_at=None, note: str = '', request=None
) -> UserRoleAssignment:
    """Give ``person`` the role with this slug for ``place``, or for the whole group when it is ``None``."""
    User.objects.select_for_update().get(pk=person.pk)  # Two people granting at once must not make two grants.
    check_grant(person=person, role=role, place=place, by=by, starts_at=starts_at, ends_at=ends_at)
    scope_type, scope_id = place_key(place)
    # Earlier grants that ran out by themselves are closed, so the new one is the only open one.
    UserRoleAssignment.objects.filter(
        user=person, role__slug=role, scope_type=scope_type, scope_id=scope_id,
        revoked_at__isnull=True, ends_at__lte=timezone.now(),
    ).update(revoked_at=F('ends_at'))
    try:
        with transaction.atomic():
            grant = UserRoleAssignment.objects.create(
                user=person,
                role=role_row(roles[role]) if role in roles else Role.objects.get(slug=role),
                scope_type=scope_type,
                scope_id=scope_id,
                scope=place_name(place)[:120],
                assigned_by=by,
                starts_at=starts_at,
                ends_at=ends_at,
                note=note[:300],
            )
    except IntegrityError:
        raise ValidationError('Someone else granted this role at the same moment. Look at the list again.') from None
    forget_grants(person)
    _audit('role.granted', grant, by=by, request=request)
    return grant


def _lock_open(grant: UserRoleAssignment) -> UserRoleAssignment:
    fresh = UserRoleAssignment.objects.select_for_update(of=('self',)).select_related('role', 'user').get(pk=grant.pk)
    if fresh.status in ('revoked', 'expired'):
        raise ValidationError('This role has already ended. Grant it again if it is still needed.')
    return fresh


def _forget(grant: UserRoleAssignment, *people) -> None:
    """The accounts in memory may be other copies than the one of the grant, for example the signed-in person."""
    for person in (grant.user, *people):
        if person is not None and person.pk == grant.user_id:
            forget_grants(person)


def may_change(by, grant: UserRoleAssignment) -> bool:
    """Whether ``by`` controls the place of this grant, or may hand out this workspace role."""
    spec = roles.get(grant.role.slug)
    if spec is None:
        return by.has_workspace_permission('can_manage_users')
    try:
        return may_grant(by, spec, find_place(grant.scope_type, grant.scope_id))
    except ValidationError:
        return by.is_superuser


@transaction.atomic
def end_grant(grant: UserRoleAssignment, *, by=None, note: str = '', request=None) -> UserRoleAssignment:
    """End a role now. People may always give up their own."""
    person = grant.user
    grant = _lock_open(grant)
    if by is not None and by.pk != grant.user_id and not may_change(by, grant):
        raise ValidationError('You cannot end this role, because you do not control its place.')
    grant.revoked_at = timezone.now()
    grant.revoked_by = by
    if note:
        grant.note = note[:300]
    grant.save(update_fields=['revoked_at', 'revoked_by', 'note'])
    _forget(grant, person, by)
    _audit('role.ended', grant, by=by, request=request, note=note[:300])
    return grant


def check_change(grant: UserRoleAssignment, *, by, starts_at, ends_at) -> None:
    if by is not None:
        if by.pk == grant.user_id:
            raise ValidationError('You cannot change your own roles. You can only end them.')
        if not may_change(by, grant):
            raise ValidationError('You cannot change this role, because you do not control its place.')
    if (starts_at, ends_at) != (grant.starts_at, grant.ends_at):
        _check_dates(starts_at, ends_at)


@transaction.atomic
def change_dates(grant: UserRoleAssignment, *, starts_at, ends_at, by=None, request=None) -> UserRoleAssignment:
    person = grant.user
    grant = _lock_open(grant)
    check_change(grant, by=by, starts_at=starts_at, ends_at=ends_at)
    grant.starts_at, grant.ends_at = starts_at, ends_at
    grant.save(update_fields=['starts_at', 'ends_at'])
    _forget(grant, person, by)
    _audit('role.dates_changed', grant, by=by, request=request)
    return grant


def open_grants_inside(place):
    """The grants that have not ended for a record and for every smaller place inside it, whatever app added it."""
    outer, _ = place_key(place)
    rule = Q(pk__in=[])
    for kind in places.values():
        path, key = '', kind.key
        while key and key != outer:
            path, key = '__'.join(part for part in (path, places[key].parent_path) if part), places[key].parent
        if key:
            ids = kind.model._base_manager.filter(**{path or 'pk': place.pk}).values_list('pk', flat=True)
            rule |= Q(scope_type=kind.key, scope_id__in=[str(pk) for pk in ids])
    return UserRoleAssignment.objects.not_ended().filter(rule)


def smaller_places(grant: UserRoleAssignment) -> dict[str, object]:
    """``{'journal:<id>': record}`` for every place inside the place of a grant where its role can be granted."""
    outer = find_place(grant.scope_type, grant.scope_id)
    found = {}
    for kind in roles[grant.role.slug].places:
        path, key = '', kind
        while key != GROUP and key != grant.scope_type:
            path, key = '__'.join(part for part in (path, places[key].parent_path) if part), places[key].parent or GROUP
        if kind == grant.scope_type or key != grant.scope_type:
            continue
        records = places[kind].model._default_manager.all()
        if outer is not None:
            records = records.filter(**{path: outer.pk})
        found.update({f'{kind}:{record.pk}': record for record in records})
    return found


@transaction.atomic
def narrow_grant(grant: UserRoleAssignment, new_places: Iterable, *, by=None, request=None) -> list[UserRoleAssignment]:
    """Replace a grant by grants for smaller places inside it, with the same dates."""
    grant = _lock_open(grant)
    check_change(grant, by=by, starts_at=grant.starts_at, ends_at=grant.ends_at)
    outer = find_place(grant.scope_type, grant.scope_id)
    new_places = list(new_places)
    if not new_places:
        raise ValidationError('Choose at least one place, or end the role.')
    for place in new_places:
        if place_key(place) == place_key(outer) or not is_inside(place, outer):
            raise ValidationError(f'{place_name(place)} is not a smaller place inside {place_name(outer)}.')
    end_grant(grant, by=by, note='Replaced by smaller places.', request=request)
    return [
        grant_role(
            grant.user, grant.role.slug, place,
            by=by, starts_at=grant.starts_at, ends_at=grant.ends_at, note=grant.note, request=request,
        )
        for place in new_places
    ]


def end_all_grants(person, *, by=None, note: str = '', request=None) -> int:
    """End every role a person holds, for example when the account is erased."""
    open_grants = list(UserRoleAssignment.objects.not_ended().filter(user=person))
    for grant in open_grants:
        end_grant(grant, by=by, note=note, request=request)
    forget_grants(person)
    return len(open_grants)


def end_grants_of_deleted_place(sender, instance, **_signal_arguments) -> None:
    """A deleted record leaves no open grant behind that could match a later record with the same key."""
    scope_type = next((kind.key for kind in places.values() if kind.model is sender), None)
    if scope_type is None:
        return
    for grant in UserRoleAssignment.objects.filter(
        scope_type=scope_type, scope_id=str(instance.pk), revoked_at__isnull=True
    ).select_related('role'):
        grant.revoked_at = timezone.now()
        grant.note = 'The place was deleted.'
        grant.save(update_fields=['revoked_at', 'note'])
        _audit('role.ended', grant, by=None, request=None, note=grant.note)


def name_places(grants: list[UserRoleAssignment]) -> list[UserRoleAssignment]:
    """
    Add ``place`` (the record, or ``None``) and ``place_name`` to each grant.

    One query for each kind of place, however many grants there are.
    """
    wanted: dict[str, set[str]] = {}
    for grant in grants:
        if grant.scope_type in places:
            wanted.setdefault(grant.scope_type, set()).add(grant.scope_id)
    found = {}
    for kind, ids in wanted.items():
        model = places[kind].model
        valid = []
        for value in ids:
            try:
                valid.append(model._meta.pk.to_python(value))
            except ValidationError:
                continue
        for record in model._base_manager.filter(pk__in=valid):
            found[kind, str(record.pk)] = record
    for grant in grants:
        grant.place = found.get((grant.scope_type, grant.scope_id))
        if grant.place is not None:
            grant.place_name = str(grant.place)
        elif grant.scope_type == GROUP:
            grant.place_name = GROUP_LABEL
        else:
            grant.place_name = f'{grant.scope} (deleted)'
    return grants
