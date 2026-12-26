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

from django.apps import apps as django_apps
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

# Directories under BASE_DIR that belong to local virtualenvs or third-party packages, not our apps.
_NON_PROJECT_PATH_PARTS = frozenset({'.venv', 'venv', 'env', 'site-packages', 'dist-packages'})

# Project apps left out of database backups on purpose, with the reason for each.
EXCLUDED_BACKUP_APPS: dict[str, str] = {
    'api': 'REST API views, serializers, and routing only; owns no database models.',
    'demo_data': 'Synthetic demo seeding commands only; owns no database models.',
}

# Specific models inside backed-up apps left out on purpose, with the reason for each.
EXCLUDED_BACKUP_MODELS: dict[str, str] = {
    'accounts.AuditEvent': (
        'Append-only security audit log; excluded from point-in-time dumps so restores '
        'cannot erase or alter historical audit records.'
    ),
    'security_ops.AuditIntegrityRecord': (
        'Immutable SHA-256 hash chain over accounts.AuditEvent; depends on AuditEvent '
        'and must stay bound to the live audit trail.'
    ),
    'security_ops.BackupSnapshot': (
        'Backup vault catalog referencing local encrypted snapshot files and pre-restore '
        'safety snapshots; restoring it would be circular and conflict with live vault metadata.'
    ),
    'security_ops.RecoveryDrillLog': (
        'Audit history of verification checks, recovery drills, and restores referencing '
        'BackupSnapshot; kept out of dumps so recovery logs are never rolled back.'
    ),
    'security_ops.OffsiteMediaObject': (
        'Local content-addressed upload tracking cache for off-site media sync; '
        'rebuilt automatically during the next off-site sync.'
    ),
    'ai_cloud.CallAnswer': (
        'Encrypted answers to clients that are deleted after some hours; a copy in a backup would outlive '
        'the time that was promised.'
    ),
}


def _is_project_app_config(app_config, *, base_dir: Path | None = None) -> bool:
    """True when ``app_config`` is one of this repository's own installed apps under BASE_DIR."""
    root = (base_dir or Path(settings.BASE_DIR)).resolve()
    try:
        app_path = Path(app_config.path).resolve()
    except (TypeError, ValueError, OSError):
        return False
    if not app_path.is_relative_to(root):
        return False
    rel_parts = app_path.relative_to(root).parts
    if not rel_parts:
        return False
    return not any(part in _NON_PROJECT_PATH_PARTS for part in rel_parts)


def _app_holds_data(app_config) -> bool:
    """True when the app defines at least one managed, concrete model not excluded from backups."""
    excluded_lower = {model_label.lower() for model_label in EXCLUDED_BACKUP_MODELS}
    return any(
        not model._meta.proxy
        and model._meta.managed
        and model._meta.label_lower not in excluded_lower
        for model in app_config.get_models(include_auto_created=False)
    )


def get_project_app_configs(*, app_configs=None, base_dir: Path | None = None) -> list:
    """Return AppConfig objects for all installed apps belonging to this project."""
    configs = django_apps.get_app_configs() if app_configs is None else app_configs
    return [cfg for cfg in configs if _is_project_app_config(cfg, base_dir=base_dir)]


def _topological_sort(deps: dict, *, priority_key=None) -> list:
    """
    Deterministic Kahn topological sort.
    ``deps`` maps each node to the set of nodes that must appear before it.
    Any cycle is broken deterministically by picking the node with the fewest remaining dependencies.
    """
    key_fn = priority_key or (lambda item: item)
    remaining = {node: set(parents) for node, parents in deps.items()}
    ordered = []

    while remaining:
        ready = sorted((node for node, parents in remaining.items() if not parents), key=key_fn)
        if not ready:
            min_deps = min(len(parents) for parents in remaining.values())
            ready = [min((node for node, parents in remaining.items() if len(parents) == min_deps), key=key_fn)]
        for node in ready:
            ordered.append(node)
            remaining.pop(node)
        ready_set = set(ready)
        for parents in remaining.values():
            parents.difference_update(ready_set)

    return ordered


def _model_dependency_graph(models_list) -> dict[str, set[str]]:
    """Build {model_label_lower: referenced_model_labels_lower} for concrete models."""
    known = {model._meta.label_lower: model for model in models_list}
    deps: dict[str, set[str]] = {label: set() for label in known}

    for label, model in known.items():
        for parent in model._meta.parents:
            parent_label = parent._meta.label_lower
            if parent_label in known and parent_label != label:
                deps[label].add(parent_label)

        for field in model._meta.local_fields:
            if not getattr(field, 'is_relation', False) or field.remote_field is None:
                continue
            target = field.remote_field.model
            if target is None or isinstance(target, str):
                continue
            target_label = target._meta.label_lower
            if target_label in known and target_label != label:
                deps[label].add(target_label)

        for field in model._meta.local_many_to_many:
            if field.remote_field is None:
                continue
            through = getattr(field.remote_field, 'through', None)
            if through is not None and not through._meta.auto_created:
                continue
            target = field.remote_field.model
            if target is None or isinstance(target, str):
                continue
            target_label = target._meta.label_lower
            if target_label in known and target_label != label:
                deps[label].add(target_label)

    return deps


def order_apps_for_restore(app_labels: list[str], *, app_configs=None) -> list[str]:
    """Order app labels so referenced apps precede the apps that depend on them."""
    configs = django_apps.get_app_configs() if app_configs is None else app_configs
    config_by_label = {cfg.label: cfg for cfg in configs}

    selected_labels: list[str] = []
    seen: set[str] = set()
    for label in app_labels:
        if label not in seen:
            seen.add(label)
            selected_labels.append(label)

    excluded_lower = {model_label.lower() for model_label in EXCLUDED_BACKUP_MODELS}
    models_in_scope = []
    for label in selected_labels:
        cfg = config_by_label.get(label)
        if cfg is None:
            continue
        for model in cfg.get_models(include_auto_created=False):
            if not model._meta.proxy and model._meta.managed and model._meta.label_lower not in excluded_lower:
                models_in_scope.append(model)

    model_deps = _model_dependency_graph(models_in_scope)
    app_deps: dict[str, set[str]] = {label: set() for label in selected_labels}
    for model_label, target_labels in model_deps.items():
        src_app = model_label.split('.', 1)[0]
        for target_label in target_labels:
            dst_app = target_label.split('.', 1)[0]
            if src_app in app_deps and dst_app in app_deps and dst_app != src_app:
                app_deps[src_app].add(dst_app)

    return _topological_sort(app_deps, priority_key=lambda label: (0 if label == 'accounts' else 1, label))


def get_backup_apps(*, app_configs=None, base_dir: Path | None = None) -> list[str]:
    """
    Discover every installed project app that holds database data (excluding
    EXCLUDED_BACKUP_APPS) and return them in a safe dependency order.
    """
    project_configs = get_project_app_configs(app_configs=app_configs, base_dir=base_dir)
    data_apps = [
        cfg.label
        for cfg in project_configs
        if cfg.label not in EXCLUDED_BACKUP_APPS and _app_holds_data(cfg)
    ]
    return order_apps_for_restore(data_apps, app_configs=project_configs)


def find_unaccounted_backup_apps(
    *,
    app_configs=None,
    base_dir: Path | None = None,
    included_apps: list[str] | set[str] | None = None,
    excluded_apps: dict[str, str] | None = None,
) -> list[str]:
    """
    Return installed project app labels that are neither included in backups
    nor documented in EXCLUDED_BACKUP_APPS.
    """
    project_configs = get_project_app_configs(app_configs=app_configs, base_dir=base_dir)
    included = set(
        get_backup_apps(app_configs=app_configs, base_dir=base_dir)
        if included_apps is None
        else included_apps
    )
    excluded = EXCLUDED_BACKUP_APPS if excluded_apps is None else excluded_apps
    return sorted(
        cfg.label
        for cfg in project_configs
        if cfg.label not in included and cfg.label not in excluded
    )


def _order_self_referential_records(model, records: list[dict]) -> list[dict]:
    """Order rows of one model so self-FK parents appear before child rows."""
    self_fk_fields = [
        field.name
        for field in model._meta.local_fields
        if getattr(field, 'is_relation', False)
        and field.remote_field is not None
        and field.remote_field.model == model
    ]
    if not self_fk_fields or len(records) <= 1:
        return records

    pk_to_index: dict[str, int] = {}
    for idx, rec in enumerate(records):
        pk = rec.get('pk')
        if pk is not None:
            pk_to_index[str(pk)] = idx

    deps: dict[int, set[int]] = {idx: set() for idx in range(len(records))}
    for idx, rec in enumerate(records):
        fields = rec.get('fields') or {}
        if not isinstance(fields, dict):
            continue
        for field_name in self_fk_fields:
            ref = fields.get(field_name)
            if ref is None or isinstance(ref, list):
                continue
            parent_idx = pk_to_index.get(str(ref))
            if parent_idx is not None and parent_idx != idx:
                deps[idx].add(parent_idx)

    if not any(deps.values()):
        return records

    ordered_indices = _topological_sort(deps, priority_key=lambda i: i)
    return [records[i] for i in ordered_indices]


def order_serialized_records_for_restore(records: list[dict]) -> list[dict]:
    """
    Sort a Django JSON fixture list into a safe dependency order across apps,
    models, and self-referential rows. Unknown model labels (such as from older
    backups after a model was removed) are preserved at the end in original order.
    """
    grouped: dict[str, list[dict]] = {}
    model_by_label: dict[str, type] = {}
    unknown_records: list[dict] = []

    for rec in records:
        if not isinstance(rec, dict) or not isinstance(rec.get('model'), str):
            unknown_records.append(rec)
            continue
        label_lower = rec['model'].lower()
        if label_lower not in model_by_label:
            try:
                model_by_label[label_lower] = django_apps.get_model(label_lower)
            except (LookupError, ValueError):
                unknown_records.append(rec)
                continue
        grouped.setdefault(label_lower, []).append(rec)

    if not grouped:
        return list(records)

    model_deps = _model_dependency_graph(list(model_by_label.values()))
    ordered_labels = _topological_sort(
        model_deps,
        priority_key=lambda lbl: (0 if lbl == 'accounts.user' else 1, lbl),
    )

    ordered: list[dict] = []
    for label_lower in ordered_labels:
        model = model_by_label[label_lower]
        ordered.extend(_order_self_referential_records(model, grouped[label_lower]))
    ordered.extend(unknown_records)
    return ordered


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
    target_apps = order_apps_for_restore(list(apps)) if apps else get_backup_apps()
    ts = timezone.now()
    resolved_label = label.strip() or f'multition-snapshot-{ts:%Y%m%d-%H%M%S}'
    storage_dir = get_backup_storage_dir()

    buf = io.StringIO()
    call_command(
        'dumpdata',
        *target_apps,
        natural_foreign=True,
        natural_primary=False,
        exclude=list(EXCLUDED_BACKUP_MODELS),
        stdout=buf,
    )
    parsed = json.loads(buf.getvalue())
    if not isinstance(parsed, list):
        raise ValueError('Backup dumpdata output is not a JSON list.')
    ordered = order_serialized_records_for_restore(parsed)
    raw_json_bytes = json.dumps(ordered).encode('utf-8')
    record_count = len(ordered)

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
    3. Restores inside a database transaction via Django loaddata. Closed accounts, ended roles, revoked keys and
       erased people do not come back, see security_ops/restore_rules.py.
    """
    from django.core.serializers.json import DjangoJSONEncoder

    from security_ops import restore_rules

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
        if not isinstance(parsed, list):
            raise ValueError('Backup payload is not a JSON fixture list.')
        ordered = order_serialized_records_for_restore(parsed)
        obj_count = len(ordered)
        tmp_path = None
        try:
            with transaction.atomic():
                prepared = restore_rules.prepare(ordered)
                with tempfile.NamedTemporaryFile(mode='wb', suffix='.json', delete=False) as tmp:
                    tmp_path = Path(tmp.name)
                    tmp.write(json.dumps(prepared.records, cls=DjangoJSONEncoder).encode('utf-8'))
                call_command('loaddata', str(tmp_path), verbosity=0, ignore=True)
                decisions = restore_rules.finish(prepared)
        finally:
            if tmp_path is not None and tmp_path.exists():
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
                f'Pre-restore safety snapshot: {safety_snapshot.label if safety_snapshot else "skipped"}.{decisions}'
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
