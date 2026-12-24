import hashlib
import json
import uuid

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone


class AuditIntegrityRecord(models.Model):
    """
    Append-only cryptographic hash chain over accounts.AuditEvent.
    Detects any retroactive modification, insertion, or deletion in the audit trail.
    """

    sequence = models.BigAutoField(primary_key=True)
    audit_event = models.OneToOneField(
        'accounts.AuditEvent',
        on_delete=models.PROTECT,
        related_name='integrity_record',
    )
    previous_hash = models.CharField(max_length=64, db_index=True)
    record_hash = models.CharField(max_length=64, unique=True, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['sequence']

    @staticmethod
    def compute_event_hash(audit_event, previous_hash: str) -> str:
        canonical = json.dumps(
            {
                'previous_hash': previous_hash,
                'event_id': str(audit_event.id),
                'actor_id': str(audit_event.actor_id or ''),
                'actor_email': audit_event.actor_email,
                'action': audit_event.action,
                'resource_type': audit_event.resource_type,
                'resource_id': audit_event.resource_id,
                'outcome': audit_event.outcome,
                'request_id': audit_event.request_id,
                'ip_address': str(audit_event.ip_address or ''),
                'metadata': audit_event.metadata or {},
            },
            sort_keys=True,
            separators=(',', ':'),
            default=str,
        )
        return hashlib.sha256(canonical.encode('utf-8')).hexdigest()

    def save(self, *args, **kwargs):
        if self.pk is not None and AuditIntegrityRecord.objects.filter(pk=self.pk).exists():
            raise ValidationError('AuditIntegrityRecord entries are immutable and cannot be modified.')
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError('AuditIntegrityRecord entries are immutable and cannot be deleted.')

    def __str__(self):
        return f'Chain #{self.sequence} ({self.record_hash[:12]})'


class BackupSnapshot(models.Model):
    """Encrypted point-in-time recovery snapshot stored with AES-256-GCM + SHA-256 verification."""

    class Status(models.TextChoices):
        CREATED = 'created', 'Created'
        VERIFIED = 'verified', 'Verified (Intact)'
        CORRUPTED = 'corrupted', 'Integrity Failure'
        FAILED = 'failed', 'Failed'

    class TriggerSource(models.TextChoices):
        MANUAL = 'manual', 'Manual (SOC)'
        SCHEDULED = 'scheduled', 'Scheduled (Celery Beat)'
        PRE_RESTORE = 'pre_restore', 'Pre-Restore Safety Snapshot'
        CLI = 'cli', 'Management Command'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    label = models.CharField(max_length=160)
    trigger_source = models.CharField(
        max_length=24, choices=TriggerSource.choices, default=TriggerSource.MANUAL
    )
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.CREATED, db_index=True)
    file_path = models.CharField(max_length=500, blank=True)
    encryption_algorithm = models.CharField(max_length=40, default='AES-256-GCM')
    key_fingerprint = models.CharField(max_length=40, blank=True)
    plaintext_sha256 = models.CharField(max_length=64, blank=True)
    ciphertext_sha256 = models.CharField(max_length=64, blank=True)
    size_bytes = models.BigIntegerField(default=0)
    record_count = models.PositiveIntegerField(default=0)
    included_apps = models.JSONField(default=list, blank=True)
    notes = models.TextField(blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='created_backups',
    )
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    verified_at = models.DateTimeField(null=True, blank=True)
    offsite_key = models.CharField(max_length=500, blank=True, help_text='Object key of the off-site copy, if uploaded.')
    offsite_uploaded_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.label} [{self.status}]'


class RecoveryDrillLog(models.Model):
    """Audit record of backup integrity checks, non-destructive recovery drills, and restores."""

    class OperationType(models.TextChoices):
        VERIFY = 'verify', 'Integrity Verification'
        DRILL = 'drill', 'Dry-Run Recovery Drill'
        RESTORE = 'restore', 'Point-in-Time Restore'

    class Outcome(models.TextChoices):
        PASSED = 'passed', 'Passed'
        FAILED = 'failed', 'Failed'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    snapshot = models.ForeignKey(BackupSnapshot, on_delete=models.CASCADE, related_name='recovery_logs')
    operation = models.CharField(max_length=20, choices=OperationType.choices)
    outcome = models.CharField(max_length=16, choices=Outcome.choices)
    duration_ms = models.PositiveIntegerField(default=0)
    verified_objects = models.PositiveIntegerField(default=0)
    pre_restore_snapshot = models.ForeignKey(
        BackupSnapshot,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='used_as_safety_for_restores',
    )
    summary = models.TextField(blank=True)
    executed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='recovery_drills',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.get_operation_display()} ({self.outcome}) - {self.snapshot.label}'


class VulnerabilityScan(models.Model):
    """Execution record for the built-in multi-layer vulnerability & posture scanner."""

    class TriggerType(models.TextChoices):
        MANUAL = 'manual', 'Manual'
        SCHEDULED = 'scheduled', 'Scheduled (Celery Beat)'
        CLI = 'cli', 'CLI Command'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    trigger = models.CharField(max_length=20, choices=TriggerType.choices, default=TriggerType.MANUAL)
    posture_score = models.PositiveSmallIntegerField(default=100)
    critical_count = models.PositiveIntegerField(default=0)
    high_count = models.PositiveIntegerField(default=0)
    medium_count = models.PositiveIntegerField(default=0)
    low_count = models.PositiveIntegerField(default=0)
    info_count = models.PositiveIntegerField(default=0)
    checks_run = models.PositiveIntegerField(default=0)
    duration_ms = models.PositiveIntegerField(default=0)
    audit_chain_valid = models.BooleanField(default=True)
    summary = models.TextField(blank=True)
    initiated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='initiated_scans',
    )
    started_at = models.DateTimeField(auto_now_add=True, db_index=True)
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-started_at']

    def __str__(self):
        return f'Scan {self.started_at:%Y-%m-%d %H:%M} - Score {self.posture_score}/100'


class VulnerabilityFinding(models.Model):
    """Individual vulnerability, misconfiguration, or hospital data-protection finding."""

    class Severity(models.TextChoices):
        CRITICAL = 'critical', 'Critical'
        HIGH = 'high', 'High'
        MEDIUM = 'medium', 'Medium'
        LOW = 'low', 'Low'
        INFO = 'info', 'Informational'

    class Status(models.TextChoices):
        OPEN = 'open', 'Open'
        ACKNOWLEDGED = 'acknowledged', 'Acknowledged'
        MITIGATED = 'mitigated', 'Mitigated'
        FALSE_POSITIVE = 'false_positive', 'False Positive'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    scan = models.ForeignKey(VulnerabilityScan, on_delete=models.CASCADE, related_name='findings')
    rule_code = models.CharField(max_length=64, db_index=True)
    category = models.CharField(max_length=64, db_index=True)
    title = models.CharField(max_length=220)
    severity = models.CharField(max_length=16, choices=Severity.choices, db_index=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.OPEN, db_index=True)
    compliance_ref = models.CharField(
        max_length=120,
        blank=True,
        help_text='Control reference (e.g. HIPAA 164.312, Kenya DPA s.41, OWASP A01).',
    )
    affected_component = models.CharField(max_length=220, blank=True)
    evidence = models.TextField(blank=True)
    remediation = models.TextField()
    resolved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='resolved_findings',
    )
    resolved_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f'[{self.severity.upper()}] {self.rule_code}: {self.title}'


class SecurityIncident(models.Model):
    """Real-time security event raised by WAF, DLP, brute-force guard, or integrity monitors."""

    class Category(models.TextChoices):
        WAF_INTRUSION = 'waf_intrusion', 'WAF Intrusion Attempt'
        BRUTE_FORCE = 'brute_force', 'Authentication Brute Force'
        DLP_PHI_LEAK = 'dlp_phi_leak', 'Hospital PHI / Secret DLP Violation'
        AUDIT_TAMPER = 'audit_tamper', 'Audit Chain Tamper Detected'
        BACKUP_CORRUPTION = 'backup_corruption', 'Backup Integrity Failure'
        ACCESS_ANOMALY = 'access_anomaly', 'Unauthorized Access Anomaly'

    class Severity(models.TextChoices):
        CRITICAL = 'critical', 'Critical'
        HIGH = 'high', 'High'
        MEDIUM = 'medium', 'Medium'
        LOW = 'low', 'Low'

    class Status(models.TextChoices):
        OPEN = 'open', 'Open'
        INVESTIGATING = 'investigating', 'Investigating'
        CONTAINED = 'contained', 'Contained'
        RESOLVED = 'resolved', 'Resolved'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    category = models.CharField(max_length=32, choices=Category.choices, db_index=True)
    severity = models.CharField(max_length=16, choices=Severity.choices, default=Severity.HIGH, db_index=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.OPEN, db_index=True)
    title = models.CharField(max_length=220)
    description = models.TextField(blank=True)
    source_ip = models.GenericIPAddressField(null=True, blank=True, db_index=True)
    request_path = models.CharField(max_length=300, blank=True)
    request_id = models.CharField(max_length=64, blank=True)
    actor_email = models.CharField(max_length=255, blank=True)
    blocked = models.BooleanField(default=True)
    metadata = models.JSONField(default=dict, blank=True)
    resolved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='resolved_incidents',
    )
    resolved_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f'[{self.severity.upper()}] {self.title}'


class IPBlockRule(models.Model):
    """Active IP blocklist enforced at the Django WAF middleware layer & cached in Redis."""

    ip_address = models.GenericIPAddressField(unique=True)
    reason = models.CharField(max_length=240)
    is_active = models.BooleanField(default=True, db_index=True)
    expires_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='created_ip_blocks',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    @property
    def is_currently_enforced(self) -> bool:
        if not self.is_active:
            return False
        if self.expires_at and self.expires_at <= timezone.now():
            return False
        return True

    def __str__(self):
        return f'{self.ip_address} ({self.reason[:40]})'


def _generate_dsr_reference() -> str:
    import secrets as _secrets

    return f'DSR-{timezone.now():%Y}-{_secrets.token_hex(3).upper()}'


def _dsr_due_default():
    from datetime import timedelta

    return timezone.now() + timedelta(days=int(getattr(settings, 'DSR_RESPONSE_DAYS', 7)))


class DataSubjectRequest(models.Model):
    """A data subject rights request (access/export, erasure, rectification) and how it was handled."""

    WITHHELD_FROM_EXPORT = frozenset({'identity_check_notes', 'notes', 'export_file', 'export_sha256'})
    WHY_WITHHELD = 'Notes of the privacy team and earlier copies are left out. The person received those copies already.'

    class RequestType(models.TextChoices):
        ACCESS = 'access', 'Access / data export'
        ERASURE = 'erasure', 'Erasure ("right to be forgotten")'
        RECTIFICATION = 'rectification', 'Rectification (correct my data)'
        OBJECTION = 'objection', 'Objection / restrict processing'

    class Status(models.TextChoices):
        RECEIVED = 'received', 'Received'
        IDENTITY_VERIFIED = 'identity_verified', 'Identity verified'
        COMPLETED = 'completed', 'Completed'
        REJECTED = 'rejected', 'Rejected'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    reference = models.CharField(max_length=32, unique=True, default=_generate_dsr_reference, editable=False)
    request_type = models.CharField(max_length=20, choices=RequestType.choices)
    subject_email = models.EmailField(help_text='Email address the person used with us.')
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.RECEIVED, db_index=True)
    received_at = models.DateTimeField(default=timezone.now)
    due_at = models.DateTimeField(default=_dsr_due_default, help_text='Response deadline (DSR_RESPONSE_DAYS).')
    identity_check_notes = models.TextField(blank=True, help_text='How the requester proved they are the data subject.')
    notes = models.TextField(blank=True)
    export_file = models.FileField(upload_to='privacy_exports/', blank=True)
    export_sha256 = models.CharField(max_length=64, blank=True)
    export_generated_at = models.DateTimeField(null=True, blank=True)
    erasure_summary = models.JSONField(default=dict, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    handled_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='handled_data_subject_requests',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-received_at']

    def __str__(self):
        return f'{self.reference} {self.get_request_type_display()} ({self.get_status_display()})'

    @property
    def is_open(self) -> bool:
        return self.status in {self.Status.RECEIVED, self.Status.IDENTITY_VERIFIED}

    @property
    def is_overdue(self) -> bool:
        return self.is_open and timezone.now() > self.due_at


class OffsiteMediaObject(models.Model):
    """
    Content-addressed record of an uploaded media file already copied off-site (encrypted).
    Lets each sync upload only new or changed files.
    """

    relative_path = models.CharField(max_length=500)
    sha256 = models.CharField(max_length=64, db_index=True)
    size_bytes = models.BigIntegerField(default=0)
    object_key = models.CharField(max_length=500)
    uploaded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = [('relative_path', 'sha256')]
        ordering = ['-uploaded_at']

    def __str__(self):
        return f'{self.relative_path} ({self.sha256[:12]})'
