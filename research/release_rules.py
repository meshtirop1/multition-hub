"""
Who may sign for a model version, and what stays as it was approved. Superusers are no exception.

- A person who did not own, train or evaluate a version approves it.
- The owner does not sign its evaluation and does not tick its leakage check.
- What people sign for an AI release (``ai_cloud``) stays too: from the first signature on, the version it was made from
  keeps its file, owner, training and intended use.
- What was approved never changes again, also after the version leaves the approved state. A change needs a
  new version.
"""

from __future__ import annotations

from django.core.exceptions import ValidationError
from django.db.models import ProtectedError
from django.utils import timezone

from accounts.audit import log_audit_event
from accounts.models import AuditEvent

APPROVE_ON_ITS_PAGE = (
    'A model cannot be set to approved here. A person who did not own, train or evaluate it approves it '
    'on the page of the model.'
)
OWNER_DOES_NOT_CHECK = 'You own this model version, so another person has to do the leakage check.'
OWNER_DOES_NOT_SIGN = 'The owner of a model version cannot sign its evaluation. Another person has to do that.'
SIGNED_STAYS = 'This evaluation is signed and cannot be changed. Write a new one instead.'
APPROVED_STAYS = 'This model version was approved, so it cannot be changed or deleted. Register a new version instead.'

# What the approver looked at. Fixed from the first approval on.
FIXED = {
    'model_id': 'model ID',
    'version': 'version',
    'architecture': 'architecture',
    'training_run': 'training run',
    'owner': 'owner',
    'artifact_reference': 'artifact',
    'artifact_checksum': 'checksum of the artifact',
    'intended_use': 'intended use',
    'prohibited_use': 'prohibited use',
    'known_limitations': 'limits',
    'leakage_check_passed': 'leakage check',
    'leakage_checked_by': 'person who did the leakage check',
}
# What an AI release rests on. The leakage check stays open, because it may come after the first signature on a release.
RELEASED = {name: words for name, words in FIXED.items() if not name.startswith('leakage_check')}
RELEASED_STAYS = 'People signed for an AI release of this model version, so this cannot be changed. Register a new version instead.'
APPROVAL = ('release_state', 'approved_by', 'approved_at')


class OwnWork(ValidationError):
    """The person who wants to sign had a part in the model that does not allow it."""


class SignedStays(ValidationError):
    """Somebody tried to change what an AI release rests on."""


def same_person(one, other) -> bool:
    from payments.fee_rules import same_person as compare

    return bool(one and other) and compare(one, other)


# ------------------------------------------------------------------------------ who signs


def own_part(version, person) -> str:
    """What the person did for this version, in words for the page. Empty when they may approve it."""
    if same_person(version.owner, person):
        return 'You own this model version'
    if version.training_run_id and same_person(version.training_run.created_by, person):
        return 'You ran the training of this model version'
    evaluations = version.evaluation_reports.exclude(reviewer=None).select_related('reviewer')
    if any(same_person(evaluation.reviewer, person) for evaluation in evaluations):
        return 'You signed an evaluation of this model version'
    return ''


def refuse_own_work(version, person) -> None:
    if part := own_part(version, person):
        raise OwnWork(f'{part}, so another person has to approve it.')


def set_leakage_check(version, passed: bool, *, by) -> None:
    """Tick the leakage check in the name of ``by``. Anybody with access may take the tick away again."""
    if passed and same_person(version.owner, by):
        raise OwnWork(OWNER_DOES_NOT_CHECK)
    version.leakage_check_passed = passed
    version.leakage_checked_by = by if passed else None
    version.leakage_checked_at = timezone.now() if passed else None
    version.save(update_fields=['leakage_check_passed', 'leakage_checked_by', 'leakage_checked_at'])


def may_sign_evaluation(version, person) -> bool:
    return not same_person(version.owner, person)


def sign_evaluation(report, *, by) -> None:
    if report.signed_off_at:
        raise ValidationError(SIGNED_STAYS)
    report.reviewer, report.signed_off_at = by, timezone.now()
    report.save()


def signature_blockers(version) -> list[str]:
    """What is missing in the names under the checks. Older records may lack them."""
    blockers = []
    if version.leakage_check_passed and (
        version.leakage_checked_by is None or same_person(version.leakage_checked_by, version.owner)
    ):
        blockers.append('The leakage check needs the name of a person who does not own the model. Do it again.')
    passed = version.evaluation_reports.filter(subgroup_audit_passed=True).select_related('reviewer')
    if not any(
        report.signed_off_at and report.reviewer and not same_person(report.reviewer, version.owner)
        for report in passed
    ):
        blockers.append(
            'At least one evaluation report with a passing subgroup bias audit is required, signed by a person who '
            'does not own the model.'
        )
    return blockers


# ------------------------------------------------------------------------------ before saving


def is_newly_approved(version) -> bool:
    """Whether saving would turn a version that is not approved into an approved one."""
    stored = _stored(version)
    return _is_approved(version) and (stored is None or stored['release_state'] != version.release_state)


def was_approved(version) -> bool:
    """Whether the stored version is approved, or was once."""
    stored = _stored(version)
    return stored is not None and _is_fixed(version, stored)


def has_signed_release(version) -> bool:
    """Whether anybody decided on an AI release that was made from this version."""
    return version.releases.filter(decisions__isnull=False).exists()


def fixed_fields(version) -> tuple[str, ...]:
    """What cannot change any more, for forms."""
    if was_approved(version):
        return tuple(FIXED)
    return tuple(RELEASED) if has_signed_release(version) else ()


def write_down_refusal(record, kind: str = 'model') -> None:
    log_audit_event(
        action=f'research.{kind}.signed_change_refused', resource_type=record._meta.verbose_name.replace(' ', '_'),
        resource_id=str(record.pk),
        outcome=AuditEvent.Outcome.DENIED,
    )


def check_before_saving(version, update_fields=None, *, lock: bool = False) -> None:
    """Every ``save`` of a version passes here, whichever page, API or command calls it. ``lock`` needs a transaction."""
    stored = _stored(version, lock=lock)
    changed = [
        name for name in _names(update_fields, version) if stored is None or stored[name] != _value(version, name)
    ]
    if not changed:
        return
    newly_approved = is_newly_approved(version)
    if stored and _is_fixed(version, stored):
        words = [FIXED[name] for name in changed if name in FIXED]
        if not newly_approved and {'approved_by', 'approved_at'} & set(changed):
            words.append('approval')
        if words:
            raise ValidationError(f'{APPROVED_STAYS} Changed: {", ".join(words)}.')
    elif stored and (words := [RELEASED[name] for name in changed if name in RELEASED]) and has_signed_release(version):
        raise SignedStays(f'{RELEASED_STAYS} Changed: {", ".join(words)}.')
    if version.leakage_checked_by_id and same_person(version.leakage_checked_by, version.owner):
        raise OwnWork('The owner of a model version cannot be the person who did its leakage check.')
    if _is_approved(version):
        if version.approved_by_id is None:
            raise ValidationError(APPROVE_ON_ITS_PAGE)
        if own_part(version, version.approved_by):
            raise OwnWork('The person who approved this model version cannot also be its owner, trainer or evaluator.')


def check_evaluation(report) -> None:
    """A signature is not the owner's, and what was signed stays as it is."""
    stored = None if report._state.adding else type(report).objects.filter(pk=report.pk).first()
    if stored and stored.signed_off_at:
        names = [field.attname for field in report._meta.concrete_fields]
        if any(getattr(stored, name) != getattr(report, name) for name in names):
            raise ValidationError(SIGNED_STAYS)
        return
    if report.reviewer_id and not may_sign_evaluation(report.model_version, report.reviewer):
        raise OwnWork(OWNER_DOES_NOT_SIGN)


def check_training_run(run) -> None:
    """The training run of an approved version, or of one with a signed AI release, is a part of what was signed."""
    if run._state.adding:
        return
    versions = run.model_versions.all()
    if any(was_approved(version) for version in versions):
        raise ValidationError('An approved model version comes from this training run, so it cannot be changed.')
    if any(has_signed_release(version) for version in versions):
        write_down_refusal(run, 'training_run')
        raise ValidationError('People signed for an AI release that comes from this training run, so it cannot be changed.')


def refuse_update(queryset, names) -> None:
    """``QuerySet.update`` does not call ``save``, so it is refused for everything that has to be checked."""
    if _names(names, queryset.model) and queryset.exclude(approved_at=None, approved_by=None).exists():
        raise ValidationError(APPROVED_STAYS)
    if set(_names(names, queryset.model)) & set(RELEASED) and queryset.filter(releases__decisions__isnull=False).exists():
        raise SignedStays(RELEASED_STAYS)


# ------------------------------------------------------------------------------ before deleting


def keep_approved(sender, instance, **kwargs) -> None:
    """Deleting a version and registering it again would be a change. Its evaluations are the evidence."""
    version = getattr(instance, 'model_version', instance)
    if was_approved(version):
        raise ProtectedError(APPROVED_STAYS, {instance})


def _is_approved(version) -> bool:
    return version.release_state == version.ReleaseState.PILOT_APPROVED


def _is_fixed(version, stored: dict) -> bool:
    return stored['release_state'] == version.ReleaseState.PILOT_APPROVED or stored['approved_at'] is not None


def _names(names, model) -> list[str]:
    """Which of the checked fields are in ``names``. A person can be given as ``owner`` and as ``owner_id``."""
    checked = (*FIXED, *APPROVAL)
    if names is None:
        return list(checked)
    return [name for name in checked if name in names or model._meta.get_field(name).attname in names]


def _value(version, name: str):
    return getattr(version, version._meta.get_field(name).attname)


def _stored(version, *, lock: bool = False) -> dict | None:
    if version._state.adding:
        return None
    rows = type(version).objects.filter(pk=version.pk)
    return (rows.select_for_update() if lock else rows).values(*FIXED, *APPROVAL).first()
