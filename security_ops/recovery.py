"""
Encrypted Data Recovery & Disaster Recovery Engine for Multition Health Tech.

Features:
- AES-256-GCM authenticated encryption at rest (separate HKDF 'backup' key)
- Gzip compression + plaintext & ciphertext SHA-256 integrity checksums
- Non-destructive Dry-Run Recovery Drills with measured RTO (ms)
- Controlled Point-in-Time Restore that automatically creates a pre-restore safety snapshot first
- Automated retention pruning
"""

from __future__ import annotations

import gzip
import io
import json
import tempfile
import time
from pathlib import Path

from django.conf import settings
from django.core.management import call_command
from django.db import transaction
from django.utils import timezone

from accounts.audit import log_audit_event
from accounts.models import AuditEvent
from security_ops.crypto import (
    decrypt_bytes,
    encrypt_bytes,
    get_key_fingerprint,
    sha256_bytes,
)
from security_ops.models import BackupSnapshot, RecoveryDrillLog, SecurityIncident

DEFAULT_BACKUP_APPS = ['accounts', 'divisions', 'website', 'workspace', 'research']


def get_backup_storage_dir() -> Path:
    base = Path(getattr(settings, 'BACKUP_STORAGE_DIR', Path(settings.BASE_DIR) / 'backups'))
    base.mkdir(parents=True, exist_ok=True)
    return base


def create_encrypted_backup(
    *,
    label: str = '',
    trigger_source: str = BackupSnapshot.TriggerSource.MANUAL,
    actor=None,
    apps: list[str] | None = None,
    notes: str = '',
) -> BackupSnapshot:
    """Export relational data, compress, encrypt with AES-256-GCM, and persist a BackupSnapshot."""
    target_apps = apps or list(DEFAULT_BACKUP_APPS)
    ts = timezone.now()
    resolved_label = label.strip() or f'multition-snapshot-{ts:%Y%m%d-%H%M%S}'
    storage_dir = get_backup_storage_dir()

    buf = io.StringIO()
    call_command(
        'dumpdata',
        *target_apps,
        natural_foreign=True,
        natural_primary=False,
        exclude=['accounts.AuditEvent'],
        stdout=buf,
    )
    raw_json_bytes = buf.getvalue().encode('utf-8')
    parsed = json.loads(raw_json_bytes.decode('utf-8'))
    record_count = len(parsed) if isinstance(parsed, list) else 0

    compressed = gzip.compress(raw_json_bytes, compresslevel=6)
    plaintext_digest = sha256_bytes(raw_json_bytes)
    aad = f'multition-backup:{resolved_label}:{plaintext_digest}'.encode('utf-8')
    encrypted_blob = encrypt_bytes(compressed, purpose='backup', aad=aad)
    ciphertext_digest = sha256_bytes(encrypted_blob)

    filename = f'{ts:%Y%m%dT%H%M%SZ}_{ciphertext_digest[:12]}.mlt.enc'
    file_path = storage_dir / filename
    file_path.write_bytes(encrypted_blob)

    snapshot = BackupSnapshot.objects.create(
        label=resolved_label,
        trigger_source=trigger_source,
        status=BackupSnapshot.Status.VERIFIED,
        file_path=str(file_path),
        encryption_algorithm='AES-256-GCM',
        key_fingerprint=get_key_fingerprint(purpose='backup'),
        plaintext_sha256=plaintext_digest,
        ciphertext_sha256=ciphertext_digest,
        size_bytes=len(encrypted_blob),
        record_count=record_count,
        included_apps=target_apps,
        notes=notes,
        created_by=actor,
        verified_at=timezone.now(),
    )

    log_audit_event(
        action='security.backup.created',
        resource_type='backup_snapshot',
        resource_id=str(snapshot.id),
        actor=actor,
        outcome=AuditEvent.Outcome.SUCCESS,
        metadata={
            'label': snapshot.label,
            'trigger_source': trigger_source,
            'size_bytes': snapshot.size_bytes,
            'record_count': snapshot.record_count,
            'ciphertext_sha256': snapshot.ciphertext_sha256[:16],
        },
    )

    prune_old_backups()
    return snapshot


def _decrypt_and_validate_snapshot(snapshot: BackupSnapshot) -> bytes:
    """Read, authenticate AES-256-GCM tag, verify SHA-256 digests, and return plaintext JSON bytes."""
    path = Path(snapshot.file_path)
    if not path.exists():
        raise FileNotFoundError(f'Backup file missing on disk: {path.name}')

    encrypted_blob = path.read_bytes()
    actual_cipher_hash = sha256_bytes(encrypted_blob)
    if snapshot.ciphertext_sha256 and actual_cipher_hash != snapshot.ciphertext_sha256:
        raise ValueError('Ciphertext SHA-256 mismatch: backup file may have been tampered with or corrupted.')

    aad = f'multition-backup:{snapshot.label}:{snapshot.plaintext_sha256}'.encode('utf-8')
    compressed = decrypt_bytes(encrypted_blob, purpose='backup', aad=aad)
    raw_json_bytes = gzip.decompress(compressed)

    actual_plain_hash = sha256_bytes(raw_json_bytes)
    if snapshot.plaintext_sha256 and actual_plain_hash != snapshot.plaintext_sha256:
        raise ValueError('Plaintext SHA-256 mismatch after AES-256-GCM decryption.')

    return raw_json_bytes


def verify_backup_snapshot(snapshot: BackupSnapshot, *, actor=None) -> RecoveryDrillLog:
    """Cryptographically verify a snapshot's integrity and record the drill result."""
    start = time.perf_counter()
    try:
        raw_json_bytes = _decrypt_and_validate_snapshot(snapshot)
        parsed = json.loads(raw_json_bytes.decode('utf-8'))
        obj_count = len(parsed) if isinstance(parsed, list) else 0
        elapsed_ms = int((time.perf_counter() - start) * 1000)

        snapshot.status = BackupSnapshot.Status.VERIFIED
        snapshot.verified_at = timezone.now()
        snapshot.save(update_fields=['status', 'verified_at'])

        drill = RecoveryDrillLog.objects.create(
            snapshot=snapshot,
            operation=RecoveryDrillLog.OperationType.VERIFY,
            outcome=RecoveryDrillLog.Outcome.PASSED,
            duration_ms=elapsed_ms,
            verified_objects=obj_count,
            summary=f'AES-256-GCM tag and SHA-256 digests verified intact ({obj_count} objects parsed in {elapsed_ms} ms).',
            executed_by=actor,
        )
        log_audit_event(
            action='security.backup.verified',
            resource_type='backup_snapshot',
            resource_id=str(snapshot.id),
            actor=actor,
            outcome=AuditEvent.Outcome.SUCCESS,
            metadata={'verified_objects': obj_count, 'duration_ms': elapsed_ms},
        )
        return drill
    except Exception as exc:
        elapsed_ms = int((time.perf_counter() - start) * 1000)
        snapshot.status = BackupSnapshot.Status.CORRUPTED
        snapshot.save(update_fields=['status'])

        SecurityIncident.objects.create(
            category=SecurityIncident.Category.BACKUP_CORRUPTION,
            severity=SecurityIncident.Severity.CRITICAL,
            title=f'Backup snapshot integrity failure: {snapshot.label}',
            description=f'Verification failed for snapshot {snapshot.id}: {exc}',
            blocked=False,
            metadata={'snapshot_id': str(snapshot.id), 'error': str(exc)},
        )
        drill = RecoveryDrillLog.objects.create(
            snapshot=snapshot,
            operation=RecoveryDrillLog.OperationType.VERIFY,
            outcome=RecoveryDrillLog.Outcome.FAILED,
            duration_ms=elapsed_ms,
            summary=f'Integrity check FAILED: {exc}',
            executed_by=actor,
        )
        log_audit_event(
            action='security.backup.verify_failed',
            resource_type='backup_snapshot',
            resource_id=str(snapshot.id),
            actor=actor,
            outcome=AuditEvent.Outcome.FAILURE,
            metadata={'error': str(exc)},
        )
        return drill


def run_recovery_drill(snapshot: BackupSnapshot, *, actor=None) -> RecoveryDrillLog:
    """
    Non-destructive disaster-recovery drill: decrypts, validates every serialized model
    object via Django's deserializer without mutating the database, and logs measured RTO.
    """
    from django.core import serializers

    start = time.perf_counter()
    try:
        raw_json_bytes = _decrypt_and_validate_snapshot(snapshot)
        model_counts: dict[str, int] = {}
        total_objects = 0
        for obj in serializers.deserialize('json', raw_json_bytes.decode('utf-8'), ignorenonexistent=True):
            model_label = obj.object._meta.label
            model_counts[model_label] = model_counts.get(model_label, 0) + 1
            total_objects += 1

        elapsed_ms = int((time.perf_counter() - start) * 1000)
        snapshot.status = BackupSnapshot.Status.VERIFIED
        snapshot.verified_at = timezone.now()
        snapshot.save(update_fields=['status', 'verified_at'])

        top_models = ', '.join(f'{k}:{v}' for k, v in sorted(model_counts.items())[:6])
        drill = RecoveryDrillLog.objects.create(
            snapshot=snapshot,
            operation=RecoveryDrillLog.OperationType.DRILL,
            outcome=RecoveryDrillLog.Outcome.PASSED,
            duration_ms=elapsed_ms,
            verified_objects=total_objects,
            summary=(
                f'Dry-run recovery drill PASSED in {elapsed_ms} ms. '
                f'Deserialized {total_objects} objects across {len(model_counts)} models ({top_models}).'
            ),
            executed_by=actor,
        )
        log_audit_event(
            action='security.recovery.drill_passed',
            resource_type='backup_snapshot',
            resource_id=str(snapshot.id),
            actor=actor,
            outcome=AuditEvent.Outcome.SUCCESS,
            metadata={'total_objects': total_objects, 'models': len(model_counts), 'rto_ms': elapsed_ms},
        )
        return drill
    except Exception as exc:
        elapsed_ms = int((time.perf_counter() - start) * 1000)
        drill = RecoveryDrillLog.objects.create(
            snapshot=snapshot,
            operation=RecoveryDrillLog.OperationType.DRILL,
            outcome=RecoveryDrillLog.Outcome.FAILED,
            duration_ms=elapsed_ms,
            summary=f'Dry-run recovery drill FAILED: {exc}',
            executed_by=actor,
        )
        log_audit_event(
            action='security.recovery.drill_failed',
            resource_type='backup_snapshot',
            resource_id=str(snapshot.id),
            actor=actor,
            outcome=AuditEvent.Outcome.FAILURE,
            metadata={'error': str(exc)},
        )
        return drill


def restore_backup_snapshot(snapshot: BackupSnapshot, *, actor=None, create_safety_backup: bool = True) -> RecoveryDrillLog:
    """
    Controlled Point-in-Time Restore:
    1. Automatically takes a pre-restore AES-256-GCM safety snapshot (rollback guarantee).
    2. Verifies target snapshot AES-256-GCM tag and SHA-256 hashes.
    3. Restores inside a database transaction via Django loaddata.
    """
    start = time.perf_counter()
    safety_snapshot = None
    if create_safety_backup:
        safety_snapshot = create_encrypted_backup(
            label=f'pre-restore-safety-{timezone.now():%Y%m%d-%H%M%S}',
            trigger_source=BackupSnapshot.TriggerSource.PRE_RESTORE,
            actor=actor,
            notes=f'Automatic safety backup taken before restoring snapshot {snapshot.label} ({snapshot.id}).',
        )

    try:
        raw_json_bytes = _decrypt_and_validate_snapshot(snapshot)
        parsed = json.loads(raw_json_bytes.decode('utf-8'))
        obj_count = len(parsed) if isinstance(parsed, list) else 0

        with tempfile.NamedTemporaryFile(mode='wb', suffix='.json', delete=False) as tmp:
            tmp.write(raw_json_bytes)
            tmp_path = Path(tmp.name)

        try:
            with transaction.atomic():
                call_command('loaddata', str(tmp_path), verbosity=0)
        finally:
            if tmp_path.exists():
                tmp_path.unlink()

        elapsed_ms = int((time.perf_counter() - start) * 1000)
        drill = RecoveryDrillLog.objects.create(
            snapshot=snapshot,
            operation=RecoveryDrillLog.OperationType.RESTORE,
            outcome=RecoveryDrillLog.Outcome.PASSED,
            duration_ms=elapsed_ms,
            verified_objects=obj_count,
            pre_restore_snapshot=safety_snapshot,
            summary=(
                f'Point-in-time restore COMPLETED in {elapsed_ms} ms ({obj_count} records applied). '
                f'Pre-restore safety snapshot: {safety_snapshot.label if safety_snapshot else "skipped"}.'
            ),
            executed_by=actor,
        )
        log_audit_event(
            action='security.recovery.restored',
            resource_type='backup_snapshot',
            resource_id=str(snapshot.id),
            actor=actor,
            outcome=AuditEvent.Outcome.SUCCESS,
            metadata={
                'restored_objects': obj_count,
                'duration_ms': elapsed_ms,
                'safety_snapshot_id': str(safety_snapshot.id) if safety_snapshot else '',
            },
        )
        return drill
    except Exception as exc:
        elapsed_ms = int((time.perf_counter() - start) * 1000)
        drill = RecoveryDrillLog.objects.create(
            snapshot=snapshot,
            operation=RecoveryDrillLog.OperationType.RESTORE,
            outcome=RecoveryDrillLog.Outcome.FAILED,
            duration_ms=elapsed_ms,
            pre_restore_snapshot=safety_snapshot,
            summary=f'Point-in-time restore FAILED (transaction rolled back): {exc}',
            executed_by=actor,
        )
        log_audit_event(
            action='security.recovery.restore_failed',
            resource_type='backup_snapshot',
            resource_id=str(snapshot.id),
            actor=actor,
            outcome=AuditEvent.Outcome.FAILURE,
            metadata={'error': str(exc)},
        )
        return drill


def prune_old_backups() -> int:
    """Retain the latest N backups configured by BACKUP_RETENTION_COUNT."""
    max_keep = getattr(settings, 'BACKUP_RETENTION_COUNT', 30)
    stale = list(BackupSnapshot.objects.order_by('-created_at')[max_keep:])
    removed = 0
    for snap in stale:
        try:
            p = Path(snap.file_path)
            if p.exists():
                p.unlink()
        except OSError:
            pass
        snap.delete()
        removed += 1
    return removed
