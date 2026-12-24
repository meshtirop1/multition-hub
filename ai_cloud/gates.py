"""
The way of a release: registered, tested, approved. Every step on a release is one function in this file.

- Each gate is signed by another person (``ai_cloud.access_rules.release_limits``).
- A gate rests on a check of the file by a runtime that is shut in. A stand-in never counts.
- A refusal ends the release. A correction is a new release with a new label.
- What a signature rests on stays: the release never changes, and its package and model version are locked by
  ``deployments.package_rules`` and ``research.release_rules`` from the first signature on.
- Nothing goes live yet: ``put_to_use`` refuses every release.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction

from accounts.access import allowed
from accounts.audit import log_audit_event
from ai_cloud import files, notifications, runtime, shapes, test_model
from ai_cloud.access_rules import (
    APPROVE,
    LOOK_AFTER,
    PUT_TO_USE,
    REGISTER,
    SIGN_CLINICAL,
    TEST,
    role_of,
)
from ai_cloud.models import GateDecision, ModelRelease, RuntimeCheck
from deployments import kinds
from deployments.models import ModelPackage
from research.models import ModelVersion
from services.access_rules import need, step
from services.states import StepRefused

Stage, Gate, Part = ModelRelease.Stage, GateDecision.Gate, GateDecision.Part


@dataclass(frozen=True)
class GateRule:
    gate: str
    part: str
    action: str
    before: str
    name: str
    question: str

    @property
    def key(self) -> tuple[str, str]:
        return self.gate, self.part


GATES = (
    GateRule(Gate.REGISTERED, Part.MAIN, REGISTER, Stage.RECEIVED, 'Registered',
             'Is this the right file, with the right inputs, outputs and limits?'),
    GateRule(Gate.TESTED, Part.MAIN, TEST, Stage.REGISTERED, 'Tested',
             'What did the test show, over all and for each group?'),
    GateRule(Gate.APPROVED, Part.MAIN, APPROVE, Stage.TESTED, 'Approved',
             'Is it good enough for the use that is written here?'),
    GateRule(Gate.APPROVED, Part.CLINICAL, SIGN_CLINICAL, Stage.TESTED, 'Approved, clinical part',
             'Is it safe for patients in the use that is written here?'),
)
ENDED = 'This release is stopped. Register a new one with a new label.'
NOT_NOW = 'This gate is not open now. Look at the page again.'
NOT_YET = (
    'No release can run beside another one, in limited use or live yet. That waits for the first trained and '
    'approved model.'
)


def _record(name: str, release, *, by=None, request=None, **details) -> None:
    log_audit_event(
        action=f'ai_cloud.{name}', resource_type='modelrelease', resource_id=str(release.pk), actor=by,
        request=request, metadata={'release': str(release), **details},
    )


# ------------------------------------------------------------------------------ registering


@step
def register(package, *, by, content: bytes, model_version, details: dict, request=None) -> ModelRelease:
    """
    Take a model file as a new release. ``details`` are the other fields of the release.

    The gate "Registered" is signed afterwards, when the runtime has looked at the file.
    """
    need(by, REGISTER, package, request=request)
    if package.modality == kinds.Kind.TECHNICAL_TEST:
        raise StepRefused('This package is only for the test model, which has a form of its own.')
    if package.artifact_format != package.ArtifactFormat.ONNX:
        raise StepRefused('Only packages with an ONNX file can have a release.')
    if model_version is None or model_version.artifact_checksum.lower() != hashlib.sha256(content).hexdigest():
        raise StepRefused(
            'The SHA-256 of this file is not the checksum that is recorded for the model version in the registry.'
        )
    return _create(package, by=by, content=content, details=details, model_version=model_version, request=request)


@step
def register_test_model(division, *, by, label: str, request=None) -> ModelRelease:
    need(by, REGISTER, division, request=request)
    details = {
        'label': label, 'input_shape': test_model.INPUT, 'output_shape': test_model.OUTPUT,
        'notice': test_model.NOTICE, 'max_rows': test_model.MAX_ROWS, 'is_test': True,
    }
    package = test_model.package_for(division)
    if package.modality != kinds.Kind.TECHNICAL_TEST:
        raise StepRefused('Somebody changed the package of the test model, so it cannot be used.')
    return _create(package, by=by, content=test_model.content(), details=details, request=request)


def _create(package, *, by, content: bytes, details: dict, model_version=None, request=None) -> ModelRelease:
    _check_kind(package)
    release = ModelRelease(
        package=package, model_version=model_version, registered_by=by, size_bytes=len(content),
        sha256=hashlib.sha256(content).hexdigest(), **details,
    )
    try:
        shapes.check_shape(release.input_shape)
        shapes.check_shape(release.output_shape, is_output=True)
        shapes.check_no_echo(release.input_shape, release.output_shape)
    except shapes.ShapeError as problem:
        raise StepRefused(str(problem)) from None
    try:
        release.clean_fields(exclude=['file'])
    except ValidationError as problem:
        raise StepRefused(' '.join(problem.messages)) from None
    if ModelRelease.objects.filter(package=package, label=release.label).exists():
        raise StepRefused('This package already has a release with this label. Choose a new one.')
    files.store(release, content)
    try:
        with transaction.atomic():
            release.save(force_insert=True)
        _record('release_received', release, by=by, request=request, sha256=release.sha256)
    except IntegrityError:
        release.file.delete(save=False)
        raise StepRefused('This package already has a release with this label. Choose a new one.') from None
    except Exception:
        release.file.delete(save=False)
        raise
    _check_later(release)
    return release


def _check_kind(package) -> None:
    """Asked again at each signature, so that no gate rests on a package that does not fit its division."""
    if problem := kinds.division_problem(package.division, package.modality):
        raise StepRefused(problem)


# ------------------------------------------------------------------------------ the runtime


def _check_later(release) -> None:
    from ai_cloud.tasks import check_file as task

    transaction.on_commit(lambda: task.delay(str(release.pk)), robust=True)


def check_file(release_id) -> str:
    """Runs in the background. Each look is a new row, so it stays visible what a gate rests on."""
    release = ModelRelease.objects.select_related('package').filter(pk=release_id).first()
    if release is None or release.stage == Stage.STOPPED:
        return 'nothing to check'
    was_blocked = bool(file_blocker(latest_check(release)))
    check = runtime.inspect(release)
    check.save()
    _record('file_checked', release, outcome=check.outcome, is_shut_in=check.is_shut_in)
    if was_blocked and not file_blocker(check):
        notifications.tell_signers(release)
    return check.outcome


@step
def check_again(release, *, by, request=None) -> None:
    need(by, LOOK_AFTER, release, request=request)
    release = _lock(release)
    if release.stage == Stage.STOPPED:
        raise StepRefused(ENDED)
    _record('check_asked', release, by=by, request=request)
    _check_later(release)


def latest_check(release) -> RuntimeCheck | None:
    return RuntimeCheck.objects.filter(release=release).first()


def file_blocker(check: RuntimeCheck | None) -> str:
    """Why no gate can be passed on this check. Empty when it counts."""
    outcome = RuntimeCheck.Outcome
    if check is None:
        return 'The runtime has not looked at the file yet.'
    if check.outcome == outcome.STAND_IN:
        return 'A stand-in answered and nobody opened the file, so no gate can be passed.'
    if check.outcome == outcome.REFUSED:
        return f'The runtime refused the file. {check.reason}'
    if check.outcome == outcome.NO_ANSWER:
        return check.reason
    return '' if check.counts else runtime.OPEN_WALLS


def version_blocker(release) -> str:
    """Why the model version in the research registry does not carry this release."""
    if release.is_test:
        return ''
    version = release.model_version
    if version.release_state != version.ReleaseState.PILOT_APPROVED or version.approved_by_id is None:
        return 'The model version has to be approved in the AI model registry first.'
    return ''


def blocker(release, gate: str, check: RuntimeCheck | None) -> str:
    """Why this gate cannot be passed now, whoever signs. The checksum is compared at every gate."""
    if problem := file_blocker(check):
        return problem
    if not release.is_test and release.model_version.artifact_checksum.lower() != release.sha256:
        return 'The checksum of the model version is not that of this file.'
    return version_blocker(release) if gate == Gate.APPROVED else ''


# ------------------------------------------------------------------------------ the gates


def _lock(release) -> ModelRelease:
    """Also the package and the model version, so that what a signature rests on cannot change meanwhile."""
    release = ModelRelease.objects.select_for_update().get(pk=release.pk)
    release.package = ModelPackage.objects.select_for_update(of=('self',)).select_related('division').get(
        pk=release.package_id
    )
    if release.model_version_id:
        release.model_version = ModelVersion.objects.select_for_update().get(pk=release.model_version_id)
    return release


def passed_gates(release) -> set[tuple[str, str]]:
    return set(GateDecision.objects.filter(release=release, passed=True).values_list('gate', 'part'))


def gates_of(release) -> tuple[GateRule, ...]:
    """The gates that this release has to pass. The clinical part is for regulated divisions and medical data."""
    package = release.package
    clinical = package.division.is_regulated or kinds.is_medical(package.modality)
    return tuple(rule for rule in GATES if clinical or rule.part == Part.MAIN)


def next_gate(release, passed=None) -> GateRule | None:
    if release.stage == Stage.STOPPED:
        return None
    passed = passed_gates(release) if passed is None else passed
    return next((rule for rule in gates_of(release) if rule.key not in passed), None)


def waiting_for(person, limit: int = 8) -> list[tuple[ModelRelease, GateRule]]:
    """The releases whose open gate this person can sign because of a role, oldest first."""
    found = []
    for number, rule in enumerate(GATES):
        rows = ModelRelease.objects.filter(stage=rule.before).exclude(pk__in=_passed(rule))
        for earlier in GATES[:number]:
            if earlier.before == rule.before:
                rows = rows.filter(pk__in=_passed(earlier))
        rows = allowed(person, rule.action, rows, superuser_counts=False).select_related('package__division')
        for release in rows.order_by('registered_at', 'pk')[:limit]:
            # The first gate opens only when the runtime has looked at the file.
            if rule.gate != Gate.REGISTERED or not file_blocker(latest_check(release)):
                found.append((release, rule))
    return sorted((pair for pair in found if pair[1] in gates_of(pair[0])), key=lambda pair: pair[0].registered_at)[:limit]


def _passed(rule: GateRule):
    return GateDecision.objects.filter(gate=rule.gate, part=rule.part, passed=True).values('release')


def signed_releases_problem(division) -> str:
    """Why "regulated" cannot be switched for this division: it decides who has to sign."""
    signed = ModelRelease.objects.filter(package__division=division, decisions__isnull=False)
    if signed.exclude(stage=Stage.STOPPED).exists():
        return 'People signed for AI releases of this division. Stop those releases first.'
    return ''


def _open_gate(release, gate: str, part: str) -> GateRule:
    if release.stage == Stage.STOPPED:
        raise StepRefused(ENDED)
    rule = next_gate(release)
    if rule is None or rule.key != (gate, part) or release.stage != rule.before:
        raise StepRefused(NOT_NOW)
    return rule


def _rule(gate: str, part: str) -> GateRule:
    for rule in GATES:
        if rule.key == (gate, part):
            return rule
    raise StepRefused(NOT_NOW)


def _decide(release, rule_or_gate, *, part=Part.MAIN, passed, by, action, evidence, check=None, request=None):
    decision = GateDecision.objects.create(
        release=release, gate=rule_or_gate, part=part, passed=passed, person=by, role=role_of(by, action)[:160],
        evidence=evidence, runtime_check=check,
    )
    _record(
        'gate_signed', release, by=by, request=request, gate=str(rule_or_gate), part=str(part), passed=passed
    )
    return decision


@step
def sign(release, gate: str, part: str = Part.MAIN, *, by, evidence: str, request=None) -> GateDecision:
    """Pass the gate that is open now."""
    release = _lock(release)
    need(by, _rule(gate, part).action, release, request=request)
    rule = _open_gate(release, gate, part)
    if not evidence.strip():
        raise StepRefused('Write what your signature rests on.')
    _check_kind(release.package)
    check = latest_check(release)
    if problem := blocker(release, gate, check):
        raise StepRefused(problem)
    decision = _decide(
        release, gate, part=part, passed=True, by=by, action=rule.action, evidence=evidence, check=check,
        request=request,
    )
    if all(other.key in passed_gates(release) for other in gates_of(release) if other.gate == gate):
        ModelRelease.objects.filter(pk=release.pk).move_to(Stage(gate))
    notifications.tell_signers(release)
    return decision


@step
def refuse(release, gate: str, part: str = Part.MAIN, *, by, evidence: str, request=None) -> GateDecision:
    """The person whose turn it is says no. That ends the release."""
    release = _lock(release)
    need(by, _rule(gate, part).action, release, request=request)
    rule = _open_gate(release, gate, part)
    if not evidence.strip():
        raise StepRefused('Write why.')
    decision = _decide(
        release, gate, part=part, passed=False, by=by, action=rule.action, evidence=evidence,
        check=latest_check(release), request=request,
    )
    ModelRelease.objects.filter(pk=release.pk).move_to(Stage.STOPPED)
    return decision


@step
def stop(release, *, by, reason: str, request=None) -> GateDecision:
    """Anybody with a role for the release may stop it, at any time. There is no way back."""
    need(by, LOOK_AFTER, release, request=request)
    release = _lock(release)
    if release.stage == Stage.STOPPED:
        raise StepRefused('This release is stopped already.')
    if not reason.strip():
        raise StepRefused('Write why.')
    decision = _decide(
        release, Gate.STOP, passed=True, by=by, action=LOOK_AFTER, evidence=reason, request=request
    )
    ModelRelease.objects.filter(pk=release.pk).move_to(Stage.STOPPED)
    return decision


@step
def put_to_use(release, stage: str, *, by, request=None) -> None:
    """Shadow, limited and live. Refused for every release until there is a real model."""
    need(by, PUT_TO_USE, release, request=request)
    raise StepRefused(NOT_YET)
