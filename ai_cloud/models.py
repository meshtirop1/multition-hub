"""
Exact versions of AI models, who signed what for them, and the calls of clients.

A ``ModelRelease`` never changes after it is registered, apart from its stage. ``GateDecision``, ``RuntimeCheck`` and
``UsageRecord`` are only added. A correction is a new release with a new label. The steps of a release are in
``ai_cloud.gates``, those of a contract in ``ai_cloud.contracts`` and those of a call in ``ai_cloud.calls``.
"""

from __future__ import annotations

import secrets
import uuid

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import F, Q
from django.urls import reverse
from django.utils import timezone

from model_runtime import limits

UNCHANGEABLE = 'This record cannot be changed or deleted. Add a new one instead.'


class FixedQuerySet(models.QuerySet):
    def update(self, **values):
        raise ValidationError(UNCHANGEABLE)

    def delete(self):
        raise ValidationError(UNCHANGEABLE)

    update.alters_data = delete.alters_data = True


class ReleaseQuerySet(FixedQuerySet):
    def move_to(self, stage) -> int:
        """The only change a release ever sees. ``ai_cloud.gates`` calls it after checking the rules."""
        if stage in ModelRelease.NOT_YET:
            raise ValidationError(f'No release can be "{ModelRelease.Stage(stage).label}" yet.')
        return super(FixedQuerySet, self).update(stage=stage)

    move_to.alters_data = True


class FixedRecord(models.Model):
    objects = FixedQuerySet.as_manager()

    class Meta:
        abstract = True

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValidationError(UNCHANGEABLE)
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError(UNCHANGEABLE)


def _signer(**options):
    # Never emptied: a signature without a name proves nothing. Erasing a person makes the account anonymous.
    return models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='+', **options)


def release_file_path(instance, _filename) -> str:
    return f'ai_releases/{instance.pk}/{secrets.token_hex(16)}.enc'


class ModelRelease(FixedRecord):
    """One exact version of a package."""

    class Stage(models.TextChoices):
        RECEIVED = 'received', 'Received'
        REGISTERED = 'registered', 'Registered'
        TESTED = 'tested', 'Tested'
        APPROVED = 'approved', 'Approved'
        SHADOW = 'shadow', 'Runs beside the live one'
        LIMITED = 'limited', 'Limited use'
        LIVE = 'live', 'Live'
        STOPPED = 'stopped', 'Stopped'

    # They wait for the first real model, and for the parts that compare its answers with those of an older one.
    NOT_YET = frozenset({Stage.SHADOW, Stage.LIMITED, Stage.LIVE})

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    package = models.ForeignKey('deployments.ModelPackage', on_delete=models.PROTECT, db_index=False, related_name='releases')
    label = models.CharField(max_length=20)
    model_version = models.ForeignKey(
        'research.ModelVersion', on_delete=models.PROTECT, null=True, blank=True, related_name='releases'
    )
    is_test = models.BooleanField(default=False)
    stage = models.CharField(max_length=12, choices=Stage.choices, default=Stage.RECEIVED)
    registered_by = _signer()
    registered_at = models.DateTimeField(default=timezone.now)
    file = models.FileField(upload_to=release_file_path, max_length=200)
    sha256 = models.CharField(max_length=64)
    size_bytes = models.PositiveIntegerField()
    input_shape = models.JSONField()
    output_shape = models.JSONField()
    notice = models.CharField(max_length=500)
    time_limit_ms = models.PositiveIntegerField(
        default=5000, validators=[MinValueValidator(100), MaxValueValidator(limits.TIME_MS)]
    )
    max_rows = models.PositiveIntegerField(
        default=100, validators=[MinValueValidator(1), MaxValueValidator(limits.ROWS)]
    )
    keep_result_hours = models.PositiveIntegerField(default=24, validators=[MaxValueValidator(24 * 7)])

    objects = ReleaseQuerySet.as_manager()

    class Meta:
        ordering = ['-registered_at', '-pk']
        constraints = [
            models.UniqueConstraint(fields=['package', 'label'], name='ai_release_label_once'),
            models.CheckConstraint(
                condition=~Q(is_test=True, stage__in=['limited', 'live']), name='ai_test_release_never_live'
            ),
            models.CheckConstraint(
                condition=Q(is_test=True) | Q(model_version__isnull=False), name='ai_release_has_a_model_version'
            ),
        ]
        indexes = [
            models.Index(fields=['package', 'stage'], name='ai_release_stage_idx'),
            models.Index(fields=['-registered_at', '-id'], name='ai_release_newest_idx'),
        ]

    def __str__(self):
        return f'{self.package.code}@{self.label}'

    def get_absolute_url(self):
        return reverse('ai_cloud:release', kwargs={'pk': self.pk})


class RuntimeCheck(FixedRecord):
    """One look of a runtime at the file of a release: which runtime it was, and what it found."""

    class Outcome(models.TextChoices):
        OPENED = 'opened', 'Opened and tried'
        REFUSED = 'refused', 'Refused'
        NO_ANSWER = 'no_answer', 'No answer'
        # Opens no file. It only lets the pages be tried on a computer without a runtime.
        STAND_IN = 'stand_in', 'Not opened, a stand-in answered'

    release = models.ForeignKey(ModelRelease, on_delete=models.PROTECT, db_index=False, related_name='checks')
    outcome = models.CharField(max_length=10, choices=Outcome.choices)
    reason = models.CharField(max_length=300, blank=True)
    is_shut_in = models.BooleanField(default=False)
    library = models.CharField(max_length=60, blank=True)
    place = models.JSONField(default=dict)
    found = models.JSONField(default=dict)
    checked_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ['-checked_at', '-pk']
        indexes = [models.Index(fields=['release', '-checked_at'], name='ai_check_release_idx')]
        constraints = [
            models.CheckConstraint(
                condition=~Q(outcome='stand_in', is_shut_in=True), name='ai_stand_in_is_never_shut_in'
            ),
        ]

    def __str__(self):
        return f'{self.release_id}: {self.get_outcome_display()}'

    @property
    def counts(self) -> bool:
        """Whether a gate may rest on it: a real runtime, shut in. Development may do without the walls."""
        return self.outcome == self.Outcome.OPENED and (self.is_shut_in or settings.AI_RUNTIME_MAY_BE_OPEN)


class GateDecision(FixedRecord):
    """One signature. A gate is passed once for each release; a refusal ends the release."""

    class Gate(models.TextChoices):
        REGISTERED = 'registered', 'Registered'
        TESTED = 'tested', 'Tested'
        APPROVED = 'approved', 'Approved'
        SHADOW = 'shadow', 'Runs beside the live one'
        LIMITED = 'limited', 'Limited use'
        LIVE = 'live', 'Live'
        STOP = 'stop', 'Stopped'

    class Part(models.TextChoices):
        MAIN = 'main', 'Main'
        CLINICAL = 'clinical', 'Clinical'

    release = models.ForeignKey(ModelRelease, on_delete=models.PROTECT, db_index=False, related_name='decisions')
    gate = models.CharField(max_length=12, choices=Gate.choices)
    part = models.CharField(max_length=10, choices=Part.choices, default=Part.MAIN)
    passed = models.BooleanField()
    person = _signer()
    role = models.CharField(max_length=160)
    evidence = models.TextField(max_length=4000)
    runtime_check = models.ForeignKey(RuntimeCheck, on_delete=models.PROTECT, null=True, related_name='+')
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ['created_at', 'pk']
        constraints = [
            models.UniqueConstraint(
                fields=['release', 'gate', 'part'], condition=Q(passed=True), name='ai_gate_passed_once'
            ),
        ]
        indexes = [models.Index(fields=['release', 'created_at'], name='ai_decision_release_idx')]

    def __str__(self):
        return f'{self.release_id}: {self.get_gate_display()}, {"yes" if self.passed else "no"}'


# ------------------------------------------------------------------------------ calls of clients


class ReleaseContract(models.Model):
    """
    What lets one client call one release, for some days, with a number of calls in each month.

    Its terms never change. New terms are a new contract, which a second person approves.
    """

    class Status(models.TextChoices):
        PROPOSED = 'proposed', 'Waiting for approval'
        APPROVED = 'approved', 'Approved'
        REFUSED = 'refused', 'Refused'
        ENDED = 'ended', 'Ended early'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    deployment = models.ForeignKey(
        'deployments.ClientDeployment', on_delete=models.PROTECT, db_index=False, related_name='release_contracts'
    )
    release = models.ForeignKey(ModelRelease, on_delete=models.PROTECT, related_name='contracts')
    is_test = models.BooleanField(default=True)
    first_day = models.DateField()
    last_day = models.DateField()
    calls_each_month = models.PositiveIntegerField(validators=[MinValueValidator(1), MaxValueValidator(1_000_000)])
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PROPOSED)
    proposed_by = _signer()
    proposed_at = models.DateTimeField(default=timezone.now)
    decided_by = _signer(null=True, blank=True)
    decided_at = models.DateTimeField(null=True, blank=True)
    ended_by = _signer(null=True, blank=True)
    ended_at = models.DateTimeField(null=True, blank=True)
    closing_note = models.CharField(max_length=500, blank=True)

    class Meta:
        ordering = ['-proposed_at', '-pk']
        constraints = [
            models.CheckConstraint(condition=Q(last_day__gte=F('first_day')), name='ai_contract_ends_after_start'),
            # Until there is a trained and approved model, every contract is for tests.
            models.CheckConstraint(condition=Q(is_test=True), name='ai_contract_only_for_tests'),
            models.CheckConstraint(
                condition=Q(status__in=['proposed', 'refused'])
                | (Q(decided_by__isnull=False) & ~Q(decided_by=F('proposed_by'))),
                name='ai_contract_needs_two_people',
            ),
        ]
        indexes = [
            models.Index(fields=['deployment', 'status', 'first_day'], name='ai_contract_client_idx'),
            models.Index(fields=['-proposed_at', '-id'], name='ai_contract_newest_idx'),
        ]

    def __str__(self):
        return f'{self.deployment.client_code}: {self.release}'

    def get_absolute_url(self):
        return reverse('ai_cloud:contract', kwargs={'pk': self.pk})


class ContractMonth(models.Model):
    """How many calls of a contract are running and answered in one month. Every call locks this row first."""

    contract = models.ForeignKey(ReleaseContract, on_delete=models.PROTECT, db_index=False, related_name='months')
    month = models.DateField(help_text='The first day of the month.')
    held = models.PositiveIntegerField(default=0)
    used = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ['-month']
        constraints = [models.UniqueConstraint(fields=['contract', 'month'], name='ai_contract_month_once')]

    def __str__(self):
        return f'{self.contract_id}: {self.month:%Y-%m}'


class Call(models.Model):
    """
    One request number of a client and how far its call got. Never holds the input or the answer.

    Only ``ai_cloud.calls`` changes it. What counts for the client is the ``UsageRecord`` beside it.
    """

    class State(models.TextChoices):
        RUNNING = 'running', 'Running'
        SUCCEEDED = 'succeeded', 'Answered'
        FAILED = 'failed', 'Failed'

    class Failure(models.TextChoices):
        UNAVAILABLE = 'unavailable', 'The runtime did not answer'
        TIME_LIMIT = 'time_limit', 'The model took too long'
        MODEL_FAILED = 'model_failed', 'The model gave no answer'
        BAD_ANSWER = 'bad_answer', 'The answer did not fit the declared output'
        STOPPED = 'stopped', 'The release or the contract was stopped meanwhile'
        LOST = 'lost', 'The call was cut off'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    deployment = models.ForeignKey(
        'deployments.ClientDeployment', on_delete=models.PROTECT, db_index=False, related_name='release_calls'
    )
    contract = models.ForeignKey(ReleaseContract, on_delete=models.PROTECT, db_index=False, related_name='calls')
    release = models.ForeignKey(ModelRelease, on_delete=models.PROTECT, related_name='calls')
    api_key = models.ForeignKey('deployments.DeploymentApiKey', on_delete=models.SET_NULL, null=True, related_name='+')
    key_prefix = models.CharField(max_length=24)
    is_test = models.BooleanField()
    request_number = models.CharField(max_length=64)
    input_mark = models.CharField(max_length=64, help_text='A keyed mark, to see whether a repeated input is the same.')
    state = models.CharField(max_length=10, choices=State.choices, default=State.RUNNING)
    failure = models.CharField(max_length=12, choices=Failure.choices, blank=True)
    attempt = models.PositiveIntegerField(default=1)
    lease_until = models.DateTimeField()
    month = models.DateField()
    accepted_at = models.DateTimeField(default=timezone.now)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-accepted_at', '-pk']
        constraints = [
            models.UniqueConstraint(
                fields=['deployment', 'is_test', 'request_number'], name='ai_call_request_number_once'
            ),
        ]
        indexes = [
            models.Index(fields=['contract', '-accepted_at', '-id'], name='ai_call_contract_idx'),
            models.Index(fields=['lease_until'], condition=Q(state='running'), name='ai_call_lease_idx'),
        ]

    def __str__(self):
        return f'{self.pk}: {self.get_state_display()}'


class CallAnswer(models.Model):
    """The encrypted answer, for a client who asks again. Deleted when its time is over, and in no backup."""

    call = models.OneToOneField(Call, on_delete=models.CASCADE, primary_key=True, related_name='answer')
    body = models.BinaryField()
    expires_at = models.DateTimeField(db_index=True)

    def __str__(self):
        return str(self.call_id)


class UsageRecord(FixedRecord):
    """One answered call. Written together with the answer, and never for a call that failed."""

    call = models.OneToOneField(Call, on_delete=models.PROTECT, related_name='usage')
    deployment = models.ForeignKey(
        'deployments.ClientDeployment', on_delete=models.PROTECT, db_index=False, related_name='usage_records'
    )
    contract = models.ForeignKey(ReleaseContract, on_delete=models.PROTECT, db_index=False, related_name='usage_records')
    release = models.ForeignKey(ModelRelease, on_delete=models.PROTECT, related_name='usage_records')
    is_test = models.BooleanField()
    month = models.DateField()
    duration_ms = models.PositiveIntegerField()
    answered_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ['-answered_at', '-pk']
        indexes = [
            models.Index(fields=['deployment', 'month'], name='ai_usage_client_month_idx'),
            models.Index(fields=['contract', 'month'], name='ai_usage_contract_month_idx'),
        ]

    def __str__(self):
        return f'{self.call_id}: {self.month:%Y-%m}'
