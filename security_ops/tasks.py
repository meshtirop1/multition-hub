"""
Celery asynchronous & scheduled background tasks for hospital data protection,
automated encrypted recovery snapshots, vulnerability scanning, and access hygiene.
"""

from __future__ import annotations

from celery import shared_task
from django.utils import timezone

from accounts.audit import log_audit_event
from accounts.models import AuditEvent
from research.models import DataAccessRequest
from security_ops.models import BackupSnapshot, IPBlockRule, VulnerabilityScan
from security_ops.recovery import create_encrypted_backup, run_recovery_drill
from security_ops.scanner import run_vulnerability_scan
from security_ops.signals import verify_audit_chain


@shared_task(bind=True, queue='recovery', max_retries=2, default_retry_delay=60)
def run_scheduled_backup_task(self, label: str = ''):
    """Create an AES-256-GCM encrypted backup snapshot and run a dry-run recovery drill."""
    snapshot = create_encrypted_backup(
        label=label,
        trigger_source=BackupSnapshot.TriggerSource.SCHEDULED,
        notes='Automated scheduled backup via Celery Beat.',
    )
    drill = run_recovery_drill(snapshot)
    push_offsite_backup_task.delay(str(snapshot.id))
    return {
        'snapshot_id': str(snapshot.id),
        'label': snapshot.label,
        'status': snapshot.status,
        'drill_outcome': drill.outcome,
        'verified_objects': drill.verified_objects,
    }


@shared_task(bind=True, queue='security', max_retries=1)
def run_vulnerability_scan_task(self):
    """Run the 6-domain vulnerability and hospital data-protection posture scan."""
    scan = run_vulnerability_scan(trigger=VulnerabilityScan.TriggerType.SCHEDULED)
    return {
        'scan_id': str(scan.id),
        'posture_score': scan.posture_score,
        'critical': scan.critical_count,
        'high': scan.high_count,
    }


@shared_task(bind=True, queue='security')
def verify_audit_chain_task(self):
    """Continuously verify the cryptographic SHA-256 audit log chain."""
    return verify_audit_chain(raise_incident_on_failure=True)


@shared_task(bind=True, queue='security')
def enforce_retention_and_access_hygiene_task(self):
    """Auto-revoke expired DataAccessRequests and deactivate expired temporary IP blocks."""
    today = timezone.now().date()
    expired_dars = DataAccessRequest.objects.filter(
        status=DataAccessRequest.Status.APPROVED,
        expires_at__lt=today,
    )
    dar_count = expired_dars.update(status=DataAccessRequest.Status.REVOKED)

    now = timezone.now()
    expired_blocks = IPBlockRule.objects.filter(is_active=True, expires_at__lte=now)
    block_count = expired_blocks.update(is_active=False)

    log_audit_event(
        action='security.hygiene.sweep',
        resource_type='governance',
        outcome=AuditEvent.Outcome.SUCCESS,
        metadata={'revoked_expired_dars': dar_count, 'expired_ip_blocks_cleared': block_count},
    )
    return {'revoked_expired_dars': dar_count, 'expired_ip_blocks_cleared': block_count}


@shared_task(bind=True, queue='security')
def apply_retention_schedule_task(self):
    """Delete or anonymize personal data whose published retention period has ended."""
    from django.conf import settings

    from security_ops.retention import RetentionRunFailed, apply_retention

    if not getattr(settings, 'RETENTION_PURGE_ENABLED', True):
        return {'skipped': 'RETENTION_PURGE_ENABLED is false'}
    summary = apply_retention()
    log_audit_event(
        action='privacy.retention.applied',
        resource_type='retention_schedule',
        resource_id='daily',
        outcome=AuditEvent.Outcome.SUCCESS if summary['ok'] else AuditEvent.Outcome.FAILURE,
        metadata=summary,
    )
    if not summary['ok']:
        raise RetentionRunFailed(summary)
    return summary


@shared_task(bind=True, queue='recovery', max_retries=3, default_retry_delay=300)
def push_offsite_backup_task(self, snapshot_id: str = ''):
    """Copy the encrypted snapshot and changed media off-site; retried on failure, admins alerted via logging."""
    import logging

    from security_ops.models import BackupSnapshot
    from security_ops.offsite import run_offsite_backup

    snapshot = BackupSnapshot.objects.filter(pk=snapshot_id).first() if snapshot_id else None
    try:
        result = run_offsite_backup(snapshot)
    except Exception as exc:
        logging.getLogger('security_ops').error('Off-site backup failed: %s', exc, exc_info=True)
        raise self.retry(exc=exc)
    if 'skipped' not in result:
        log_audit_event(
            action='security.backup.offsite_pushed',
            resource_type='backup_snapshot',
            resource_id=snapshot_id or 'latest',
            metadata={k: v for k, v in result.items() if k != 'media'} | {'media_uploaded': (result.get('media') or {}).get('uploaded', 0)},
        )
    return result
