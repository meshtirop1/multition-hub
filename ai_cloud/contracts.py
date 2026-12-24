"""
Which client may call which release. One person proposes a contract and another one approves it.

Until there is a trained and approved model, a contract can only name an approved technical test release.
"""

from __future__ import annotations

from django.core.exceptions import ValidationError
from django.utils import timezone

from accounts.audit import log_audit_event
from ai_cloud.access_rules import APPROVE_CONTRACT, PROPOSE_CONTRACT
from ai_cloud.models import ModelRelease, ReleaseContract
from deployments.models import ClientDeployment, ModelPackage
from services.access_rules import need, step
from services.states import StepRefused

Status = ReleaseContract.Status

ONLY_TESTS = 'Only an approved release of the technical test model can be used by a client now.'
CLIENT_CLOSED = 'This client is not active, or its own contract is over.'
DECIDED = 'This proposal was decided already.'


def may_answer(release: ModelRelease) -> bool:
    """Whether clients may get an answer from this release at all. No health model passes this."""
    return (
        release.is_test
        and release.package.modality == ModelPackage.Modality.TECHNICAL_TEST
        and release.stage == ModelRelease.Stage.APPROVED
    )


def named(deployment, code: str, label: str) -> ReleaseContract | None:
    """The contract of this client for this exact release today."""
    today = timezone.localdate()
    return ReleaseContract.objects.select_related('release__package').filter(
        deployment=deployment, release__package__code=code, release__label=label, status=Status.APPROVED,
        first_day__lte=today, last_day__gte=today,
    ).first()


def still_open(contract_id) -> bool:
    """Asked again while a call is written down, because somebody may have stopped the release meanwhile."""
    return ReleaseContract.objects.filter(
        pk=contract_id, status=Status.APPROVED, release__stage=ModelRelease.Stage.APPROVED
    ).exists()


# ------------------------------------------------------------------------------ the steps


def _record(name: str, contract, *, by, request=None, **details) -> None:
    log_audit_event(
        action=f'ai_cloud.contract_{name}', resource_type='releasecontract', resource_id=str(contract.pk), actor=by,
        request=request, metadata={'contract': str(contract), **details},
    )


def _check(contract) -> None:
    """The client row has to be locked, so that two contracts for the same days wait for each other."""
    if not may_answer(contract.release):
        raise StepRefused(ONLY_TESTS)
    if not contract.deployment.is_operational:
        raise StepRefused(CLIENT_CLOSED)
    if contract.last_day < timezone.localdate():
        raise StepRefused('The last day is over already.')
    others = ReleaseContract.objects.filter(
        deployment=contract.deployment, release=contract.release, status__in=[Status.PROPOSED, Status.APPROVED],
        first_day__lte=contract.last_day, last_day__gte=contract.first_day,
    ).exclude(pk=contract.pk)
    if others.exists():
        raise StepRefused('This client already has a contract or a proposal for this release in these days.')


def _lock_client(deployment_id) -> ClientDeployment:
    return ClientDeployment.objects.select_for_update().get(pk=deployment_id)


def _lock(contract) -> ReleaseContract:
    client = _lock_client(contract.deployment_id)
    contract = ReleaseContract.objects.select_for_update(of=('self',)).select_related('release__package').get(
        pk=contract.pk
    )
    contract.deployment = client
    return contract


@step
def propose(release, *, by, client_code: str, first_day, last_day, calls_each_month: int, request=None):
    need(by, PROPOSE_CONTRACT, release, request=request)
    client = ClientDeployment.objects.filter(client_code=client_code).first()
    if client is None:
        raise StepRefused('There is no client with exactly this code.')
    contract = ReleaseContract(
        deployment=_lock_client(client.pk), release=release, first_day=first_day, last_day=last_day,
        calls_each_month=calls_each_month, proposed_by=by,
    )
    if last_day < first_day:
        raise StepRefused('The last day is before the first one.')
    _check(contract)
    try:
        contract.clean_fields()
    except ValidationError as problem:
        raise StepRefused(' '.join(problem.messages)) from None
    contract.save(force_insert=True)
    _record('proposed', contract, by=by, request=request, calls_each_month=calls_each_month)
    return contract


@step
def approve(contract, *, by, request=None) -> ReleaseContract:
    need(by, APPROVE_CONTRACT, contract, request=request)
    contract = _lock(contract)
    if contract.status != Status.PROPOSED:
        raise StepRefused(DECIDED)
    _check(contract)
    return _close(contract, Status.APPROVED, 'approved', by=by, request=request)


@step
def refuse(contract, *, by, reason: str, request=None) -> ReleaseContract:
    """Say no to a proposal. Who proposed it can take it back this way."""
    need(by, PROPOSE_CONTRACT, contract, request=request)
    contract = _lock(contract)
    if contract.status != Status.PROPOSED:
        raise StepRefused(DECIDED)
    contract.closing_note = _why(reason)
    return _close(contract, Status.REFUSED, 'refused', by=by, request=request)


@step
def end(contract, *, by, reason: str, request=None) -> ReleaseContract:
    """Ends it now. One person is enough, because this only closes a door."""
    need(by, PROPOSE_CONTRACT, contract, request=request)
    contract = _lock(contract)
    if contract.status != Status.APPROVED:
        raise StepRefused('This contract is not running.')
    contract.closing_note = _why(reason)
    return _close(contract, Status.ENDED, 'ended', by=by, request=request)


def _why(reason: str) -> str:
    if not reason.strip():
        raise StepRefused('Write why.')
    return reason.strip()[:500]


def _close(contract, status, name: str, *, by, request) -> ReleaseContract:
    contract.status = status
    if status == Status.ENDED:
        contract.ended_by, contract.ended_at = by, timezone.now()
    else:
        contract.decided_by, contract.decided_at = by, timezone.now()
    contract.save()
    _record(name, contract, by=by, request=request)
    return contract
