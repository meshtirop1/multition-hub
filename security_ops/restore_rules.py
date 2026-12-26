"""
What a restore must not bring back: closed accounts, ended roles, revoked keys and erased people.

``prepare`` changes the records of the backup before they are loaded, and ``finish`` runs after the load, in the same
transaction. Everything else comes back as it was in the backup.

Somebody who never confirmed the email address had only the account erased (``only_account``). Records under that address
may belong to another person, so they come back like all the others.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from django.apps import apps
from django.contrib.admin.models import DELETION, LogEntry
from django.contrib.contenttypes.models import ContentType
from django.core import serializers
from django.utils import timezone

from accounts.models import Role, User, UserRoleAssignment
from security_ops.models import DataSubjectRequest
from security_ops.privacy import plan_or_execute_erasure

ERASED = '@erased.invalid'
# A restore only takes these rights away from an account that exists, it never gives them.
RIGHTS = ('is_active', 'is_staff', 'is_superuser')
# How people sign in stays as it is now. An old password or a lost phone does not work again.
SIGN_IN = (
    'password', 'mfa_enabled', 'totp_secret', 'mfa_recovery_hashes', 'mfa_enrolled_at', 'invitation_token', 'invited_at',
    'invitation_accepted_at', 'groups', 'user_permissions',
)


@dataclass
class Prepared:
    records: list
    erased_accounts: list = field(default_factory=list)  # Accounts that are empty now and stay empty.
    addresses: list = field(default_factory=list)  # Address, name for the log, and whether only the account was erased.
    look_at: list = field(default_factory=list)  # Erasures that a person has to check.


def _final_now(model):
    """The rows of a model that hold a decision which a restore must not undo."""
    if model is Role:
        return model.objects.all()
    if model is UserRoleAssignment:
        return model.objects.exclude(pk__in=model.objects.not_ended())
    if model is DataSubjectRequest:
        return model.objects.filter(status=DataSubjectRequest.Status.COMPLETED)
    if model._meta.label == 'deployments.DeploymentApiKey':
        return model.objects.filter(is_active=False)
    if model._meta.label == 'deployments.RegisteredEdgeDevice':
        return model.objects.filter(status__in=('quarantined', 'decommissioned'))
    if any(column.name == 'revoked_at' for column in model._meta.concrete_fields):
        return model._default_manager.filter(revoked_at__isnull=False)
    return None


def _model_of(record):
    try:
        return apps.get_model(record['model'])
    except (LookupError, ValueError, KeyError, TypeError):
        return None  # From an older version. The loader decides about it.


def _name_people_by_id(records: list, models: dict) -> list:
    """A backup names people by email address, and the address of somebody who was erased exists no longer."""
    ids = {
        record['fields']['email']: record['pk'] for record in records if models[record['model']] is User
    }

    def by_id(value):
        return ids.get(value[0], value) if isinstance(value, list) and len(value) == 1 else value

    named = []
    for record in records:
        model = models[record['model']]
        if model is not None:
            fields = dict(record['fields'])
            for column in (*model._meta.concrete_fields, *model._meta.many_to_many):
                if column.related_model is User and fields.get(column.name):
                    value = fields[column.name]
                    fields[column.name] = [by_id(one) for one in value] if column.many_to_many else by_id(value)
            record = {**record, 'fields': fields}
        named.append(record)
    return named


def _deleted_by_hand(ids) -> set[str]:
    """Accounts that somebody deleted in the admin. Rows that were lost in another way do come back."""
    return set(LogEntry.objects.filter(
        content_type=ContentType.objects.get_for_model(User), action_flag=DELETION, object_id__in=ids
    ).values_list('object_id', flat=True))


def _only_account(request) -> bool:
    return bool((request.erasure_summary or {}).get('only_account'))


def prepare(records: list) -> Prepared:
    models = {}
    for record in records:
        if record['model'] not in models:
            models[record['model']] = _model_of(record)
    records = _name_people_by_id(records, models)
    final = {}
    for name, model in models.items():
        rows = _final_now(model) if model is not None else None
        if rows is not None:
            final[name] = {str(pk) for pk in rows.values_list('pk', flat=True)}

    rows = serializers.serialize('python', User.objects.all(), fields=(*RIGHTS, *SIGN_IN, 'email'))
    now = {str(row['pk']): row['fields'] for row in rows}
    in_backup = {str(record['pk']) for record in records if models[record['model']] is User}
    deleted = _deleted_by_hand(in_backup - set(now))

    prepared = Prepared(records=[])
    addresses = {}
    for record in records:
        model, key, fields = models[record['model']], str(record.get('pk')), record['fields']
        if key in final.get(record['model'], ()):
            continue
        if model is User and key in now:
            current = now[key]
            if current['email'].endswith(ERASED):
                prepared.erased_accounts.append(current['email'])
                if not fields['email'].endswith(ERASED):
                    addresses[fields['email'].lower()] = f'account {key}', not fields.get('email_verified_at')
                continue
            record = {**record, 'fields': {
                **fields, **{name: current[name] for name in SIGN_IN},
                **{name: bool(fields.get(name) and current[name]) for name in RIGHTS},
            }}
        elif model is User and key in deleted:
            record = {**record, 'fields': {**fields, **dict.fromkeys(RIGHTS, False)}}
        elif model is UserRoleAssignment and str(fields.get('user')) in deleted and not fields.get('revoked_at'):
            record = {**record, 'fields': {
                **fields, 'revoked_at': timezone.now(), 'note': 'The account was deleted before the restore.',
            }}
        prepared.records.append(record)

    requests = DataSubjectRequest.objects.filter(
        request_type=DataSubjectRequest.RequestType.ERASURE, status=DataSubjectRequest.Status.COMPLETED
    )
    # The complete erasures come last, so for an address with both kinds the complete one counts.
    for request in sorted(requests, key=_only_account, reverse=True):
        addresses[request.subject_email.lower()] = request.reference, _only_account(request)
    for address, (name, only_account) in addresses.items():
        plan = plan_or_execute_erasure(address, only_account=only_account)
        if plan.blocked_reason or plan.delete or plan.anonymize:
            prepared.look_at.append(name)  # The person came back after the erasure, so new records are there too.
        else:
            prepared.addresses.append((address, name, only_account))
    return prepared


def finish(prepared: Prepared) -> str:
    """Erase again what the backup brought back about erased people. Returns a sentence for the log."""
    again = 0
    for address in prepared.erased_accounts:
        again += _erase(address, address, prepared)
    for address, name, only_account in prepared.addresses:
        again += _erase(address, name, prepared, only_account=only_account)
    text = f' Erased again: {again}.' if again else ''
    if prepared.look_at:
        text += f' Check these erasures by hand: {", ".join(sorted(set(prepared.look_at)))}.'
    return text


def _erase(address: str, name: str, prepared: Prepared, *, only_account: bool = False) -> int:
    account = User.objects.filter(email__iexact=address).first()
    if only_account and account is not None and account.is_email_verified:
        prepared.look_at.append(name)  # Another person, who did confirm this address.
        return 0
    plan = plan_or_execute_erasure(address, only_account=only_account)
    if plan.blocked_reason:
        User.objects.filter(email__iexact=address).update(is_active=False)
        prepared.look_at.append(name)
        return 0
    if not plan.delete and not plan.anonymize:
        return 0
    plan_or_execute_erasure(address, execute=True, only_account=only_account)
    return 1
