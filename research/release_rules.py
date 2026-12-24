"""
Who may approve a model version: a person who did not own, train or evaluate it. Superusers are no exception.

The rule looks at the record as it is now. A training run or an evaluation without a named person cannot
be checked, and the person who ticked the leakage check is only in the audit log.
"""

from __future__ import annotations

from django.core.exceptions import ValidationError

APPROVE_ON_ITS_PAGE = (
    'A model cannot be set to approved here. A person who did not own, train or evaluate it approves it '
    'on the page of the model.'
)
# When one of these changes on an approved version, the approver is checked again.
WATCHED = ('release_state', 'approved_by_id', 'owner_id', 'training_run_id')


class OwnWork(ValidationError):
    """The person who wants to approve had a part in the model."""


def own_part(version, person) -> str:
    """What the person did for this version, in words for the page. Empty when they may approve it."""
    from payments.fee_rules import same_person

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


def is_newly_approved(version) -> bool:
    """Whether saving would turn a version that is not approved into an approved one."""
    if version.release_state != version.ReleaseState.PILOT_APPROVED:
        return False
    stored = _stored(version)
    return stored is None or stored['release_state'] != version.ReleaseState.PILOT_APPROVED


def check_before_saving(version, update_fields=None) -> None:
    """Every ``save`` of an approved version passes here, whichever page, API or command calls it."""
    if version.release_state != version.ReleaseState.PILOT_APPROVED:
        return
    if update_fields is not None and not {name.removesuffix('_id') for name in WATCHED} & {
        name.removesuffix('_id') for name in update_fields
    }:
        return
    stored = _stored(version)
    if stored == {name: getattr(version, name) for name in WATCHED}:
        return
    if version.approved_by_id is None:
        raise ValidationError(APPROVE_ON_ITS_PAGE)
    if own_part(version, version.approved_by):
        raise OwnWork('The person who approved this model version cannot also be its owner, trainer or evaluator.')


def _stored(version) -> dict | None:
    if version._state.adding:
        return None
    return type(version).objects.filter(pk=version.pk).values(*WATCHED).first()
