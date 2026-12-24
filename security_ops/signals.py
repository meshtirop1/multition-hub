"""
Cryptographic audit-log hash chain signals and verifier.

Every accounts.AuditEvent automatically gets an immutable AuditIntegrityRecord
whose SHA-256 digest chains onto the previous record's digest. Any retroactive
alteration or deletion breaks the chain and is caught by verify_audit_chain().
"""

from __future__ import annotations

from django.db import transaction
from django.db.models.signals import post_save
from django.dispatch import receiver

from accounts.models import AuditEvent
from security_ops.models import AuditIntegrityRecord, SecurityIncident

GENESIS_HASH = '0' * 64


@receiver(post_save, sender=AuditEvent)
def append_audit_integrity_record(sender, instance: AuditEvent, created: bool, **kwargs):
    if kwargs.get('raw') or not created:
        return
    if AuditIntegrityRecord.objects.filter(audit_event=instance).exists():
        return
    with transaction.atomic():
        last = AuditIntegrityRecord.objects.order_by('-sequence').first()
        prev_hash = last.record_hash if last else GENESIS_HASH
        digest = AuditIntegrityRecord.compute_event_hash(instance, prev_hash)
        AuditIntegrityRecord.objects.create(
            audit_event=instance,
            previous_hash=prev_hash,
            record_hash=digest,
        )


def verify_audit_chain(*, raise_incident_on_failure: bool = True) -> dict:
    """
    Walk the entire AuditIntegrityRecord chain and verify every link and payload digest.
    Returns a structured verification report.
    """
    records = list(AuditIntegrityRecord.objects.select_related('audit_event').order_by('sequence'))
    total_events = AuditEvent.objects.count()
    expected_prev = GENESIS_HASH
    broken_sequences: list[dict] = []

    for rec in records:
        if rec.previous_hash != expected_prev:
            broken_sequences.append(
                {
                    'sequence': rec.sequence,
                    'event_id': str(rec.audit_event_id),
                    'reason': 'previous_hash_mismatch',
                }
            )
        recomputed = AuditIntegrityRecord.compute_event_hash(rec.audit_event, rec.previous_hash)
        if recomputed != rec.record_hash:
            broken_sequences.append(
                {
                    'sequence': rec.sequence,
                    'event_id': str(rec.audit_event_id),
                    'reason': 'payload_digest_tampered',
                }
            )
        expected_prev = rec.record_hash

    unchained_events = AuditEvent.objects.filter(integrity_record__isnull=True).count()
    valid = (len(broken_sequences) == 0) and (unchained_events == 0)

    if not valid and raise_incident_on_failure:
        SecurityIncident.objects.create(
            category=SecurityIncident.Category.AUDIT_TAMPER,
            severity=SecurityIncident.Severity.CRITICAL,
            title='Cryptographic audit-log integrity chain failure detected',
            description=(
                f'Audit chain verification failed: {len(broken_sequences)} broken link(s), '
                f'{unchained_events} unchained AuditEvent(s) out of {total_events}.'
            ),
            blocked=False,
            metadata={'broken_sequences': broken_sequences[:20], 'unchained_events': unchained_events},
        )

    return {
        'valid': valid,
        'checked_records': len(records),
        'total_events': total_events,
        'unchained_events': unchained_events,
        'broken_count': len(broken_sequences),
        'broken_sequences': broken_sequences[:20],
        'head_hash': expected_prev if records else GENESIS_HASH,
    }
