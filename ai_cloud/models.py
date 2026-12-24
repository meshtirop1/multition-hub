"""
Exact versions of AI models, and who signed what for them.

A ``ModelRelease`` never changes after it is registered, apart from its stage. ``GateDecision`` and ``RuntimeCheck``
are only added. A correction is a new release with a new label. The steps are in ``ai_cloud.gates``.
"""

from __future__ import annotations

import secrets
import uuid

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import Q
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
