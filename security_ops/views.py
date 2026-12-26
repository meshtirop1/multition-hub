from datetime import timedelta

from django import forms
from django.conf import settings
from django.contrib import messages
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from accounts.audit import log_audit_event
from accounts.models import AuditEvent
from accounts.permissions import require_workspace_permission
from accounts.signin import TooManyCodes, UsedCode, check_second_factor
from security_ops.crypto import get_key_fingerprint
from security_ops.models import (
    AuditIntegrityRecord,
    BackupSnapshot,
    IPBlockRule,
    RecoveryDrillLog,
    SecurityIncident,
    VulnerabilityFinding,
    VulnerabilityScan,
)
from security_ops.recovery import (
    create_encrypted_backup,
    restore_backup_snapshot,
    run_recovery_drill,
    verify_backup_snapshot,
)
from security_ops.offsite import is_configured as offsite_is_configured
from security_ops.scanner import run_vulnerability_scan
from security_ops.signals import verify_audit_chain
from security_ops.visibility import incidents_visible_to


@require_workspace_permission('can_view_audit_logs')
def security_center_view(request):
    """Multi-Layer Security Operations Center (SOC) command dashboard."""
    latest_scan = VulnerabilityScan.objects.first()
    open_findings = VulnerabilityFinding.objects.filter(
        status__in=[VulnerabilityFinding.Status.OPEN, VulnerabilityFinding.Status.ACKNOWLEDGED]
    )
    open_incidents = incidents_visible_to(request.user).exclude(status=SecurityIncident.Status.RESOLVED)[:12]
    recent_backups = BackupSnapshot.objects.all()[:6]
    active_ip_blocks = IPBlockRule.objects.filter(is_active=True)[:10]
    chain_count = AuditIntegrityRecord.objects.count()
    latest_chain = AuditIntegrityRecord.objects.order_by('-sequence').first()

    # Non-destructive live health summary of defense layers
    redis_configured = bool(getattr(settings, 'REDIS_URL', ''))
    celery_eager = bool(getattr(settings, 'CELERY_TASK_ALWAYS_EAGER', True))

    return render(
        request,
        'security_ops/center.html',
        {
            'latest_scan': latest_scan,
            'open_findings_count': open_findings.count(),
            'critical_open_count': open_findings.filter(severity=VulnerabilityFinding.Severity.CRITICAL).count(),
            'high_open_count': open_findings.filter(severity=VulnerabilityFinding.Severity.HIGH).count(),
            'open_incidents': open_incidents,
            'open_incidents_count': incidents_visible_to(request.user).exclude(
                status=SecurityIncident.Status.RESOLVED
            ).count(),
            'recent_backups': recent_backups,
            'verified_backups_count': BackupSnapshot.objects.filter(
                status=BackupSnapshot.Status.VERIFIED
            ).count(),
            'active_ip_blocks': active_ip_blocks,
            'chain_count': chain_count,
            'latest_chain': latest_chain,
            'data_key_fp': get_key_fingerprint('data'),
            'backup_key_fp': get_key_fingerprint('backup'),
            'redis_configured': redis_configured,
            'celery_eager': celery_eager,
            'waf_enabled': getattr(settings, 'SECURITY_WAF_ENABLED', True),
            'dlp_enabled': getattr(settings, 'SECURITY_DLP_ENABLED', True),
            'dlp_mode': getattr(settings, 'SECURITY_DLP_MODE', 'block'),
            'mfa_enforced': getattr(settings, 'SECURITY_ENFORCE_PRIVILEGED_MFA', False),
            'idle_timeout_min': getattr(settings, 'SESSION_IDLE_TIMEOUT_SECONDS', 1800) // 60,
        },
    )


@require_workspace_permission('can_view_audit_logs')
@require_http_methods(['POST'])
def trigger_scan_view(request):
    scan = run_vulnerability_scan(trigger=VulnerabilityScan.TriggerType.MANUAL, actor=request.user)
    messages.success(
        request,
        f'Vulnerability scan completed. Posture Score: {scan.posture_score}/100 '
        f'(Critical: {scan.critical_count}, High: {scan.high_count}, Medium: {scan.medium_count}).',
    )
    return redirect('security_ops:vulnerabilities')


@require_workspace_permission('can_view_audit_logs')
@require_http_methods(['POST'])
def verify_audit_chain_view(request):
    report = verify_audit_chain(raise_incident_on_failure=True)
    log_audit_event(
        action='security.audit_chain.verified',
        resource_type='audit_chain',
        actor=request.user,
        outcome=AuditEvent.Outcome.SUCCESS if report['valid'] else AuditEvent.Outcome.FAILURE,
        request=request,
        metadata={
            'valid': report['valid'],
            'checked_records': report['checked_records'],
            'broken_count': report['broken_count'],
        },
    )
    if report['valid']:
        messages.success(
            request,
            f'Audit log hash chain verified INTACT across {report["checked_records"]} records '
            f'(head: {report["head_hash"][:16]}…).',
        )
    else:
        messages.error(
            request,
            f'CRITICAL: Audit log integrity failure detected ({report["broken_count"]} broken links, '
            f'{report["unchained_events"]} unchained records). A CRITICAL incident has been raised.',
        )
    return redirect('security_ops:center')


@require_workspace_permission('can_view_audit_logs')
def vulnerabilities_view(request):
    severity = request.GET.get('severity', '').strip()
    status_filter = request.GET.get('status', '').strip()
    scans = VulnerabilityScan.objects.all()[:10]
    findings = VulnerabilityFinding.objects.select_related('scan', 'resolved_by').all()
    if severity:
        findings = findings.filter(severity=severity)
    if status_filter:
        findings = findings.filter(status=status_filter)

    return render(
        request,
        'security_ops/vulnerabilities.html',
        {
            'scans': scans,
            'latest_scan': scans[0] if scans else None,
            'findings': findings[:150],
            'selected_severity': severity,
            'selected_status': status_filter,
            'severity_choices': VulnerabilityFinding.Severity.choices,
            'status_choices': VulnerabilityFinding.Status.choices,
        },
    )


@require_workspace_permission('can_view_audit_logs')
@require_http_methods(['POST'])
def update_finding_status_view(request, finding_id):
    finding = get_object_or_404(VulnerabilityFinding, pk=finding_id)
    new_status = request.POST.get('status', '').strip()
    valid_statuses = {c[0] for c in VulnerabilityFinding.Status.choices}
    if new_status in valid_statuses:
        finding.status = new_status
        if new_status in {VulnerabilityFinding.Status.MITIGATED, VulnerabilityFinding.Status.FALSE_POSITIVE}:
            finding.resolved_by = request.user
            finding.resolved_at = timezone.now()
        finding.save(update_fields=['status', 'resolved_by', 'resolved_at'])
        log_audit_event(
            action='security.finding.status_updated',
            resource_type='vulnerability_finding',
            resource_id=str(finding.id),
            actor=request.user,
            request=request,
            metadata={'rule_code': finding.rule_code, 'new_status': new_status},
        )
        messages.success(request, f'Finding {finding.rule_code} updated to {finding.get_status_display()}.')
    return redirect('security_ops:vulnerabilities')


@require_workspace_permission('can_view_audit_logs')
def recovery_vault_view(request):
    snapshots = BackupSnapshot.objects.select_related('created_by').all()[:30]
    drills = RecoveryDrillLog.objects.select_related('snapshot', 'executed_by').all()[:25]
    return render(
        request,
        'security_ops/recovery_vault.html',
        {
            'snapshots': snapshots,
            'offsite_configured': offsite_is_configured(),
            'drills': drills,
            'can_restore': request.user.has_workspace_permission('can_restore_backups'),
            'backup_key_fp': get_key_fingerprint('backup'),
        },
    )


@require_workspace_permission('can_view_audit_logs')
@require_http_methods(['POST'])
def create_backup_view(request):
    label = (request.POST.get('label') or '').strip()
    notes = (request.POST.get('notes') or '').strip()
    snapshot = create_encrypted_backup(
        label=label,
        trigger_source=BackupSnapshot.TriggerSource.MANUAL,
        actor=request.user,
        notes=notes,
    )
    messages.success(
        request,
        f'AES-256-GCM encrypted backup "{snapshot.label}" created ({snapshot.record_count} records, '
        f'{snapshot.size_bytes} bytes, SHA-256: {snapshot.ciphertext_sha256[:12]}…).',
    )
    return redirect('security_ops:recovery_vault')


@require_workspace_permission('can_view_audit_logs')
@require_http_methods(['POST'])
def verify_backup_view(request, snapshot_id):
    snapshot = get_object_or_404(BackupSnapshot, pk=snapshot_id)
    drill = verify_backup_snapshot(snapshot, actor=request.user)
    if drill.outcome == RecoveryDrillLog.Outcome.PASSED:
        messages.success(request, drill.summary)
    else:
        messages.error(request, drill.summary)
    return redirect('security_ops:recovery_vault')


@require_workspace_permission('can_view_audit_logs')
@require_http_methods(['POST'])
def drill_backup_view(request, snapshot_id):
    snapshot = get_object_or_404(BackupSnapshot, pk=snapshot_id)
    drill = run_recovery_drill(snapshot, actor=request.user)
    if drill.outcome == RecoveryDrillLog.Outcome.PASSED:
        messages.success(request, drill.summary)
    else:
        messages.error(request, drill.summary)
    return redirect('security_ops:recovery_vault')


def _why_no_restore(request) -> str:
    """A restore changes everything, so an open session is not enough: it needs a new code from the phone."""
    if not request.user.has_totp_enrolled:
        return 'Restore cancelled: set up an authenticator app on your security page first.'
    try:
        if check_second_factor(request, request.user, request.POST.get('code', '')):
            return ''
    except TooManyCodes:
        return 'Too many tries. Please wait 15 minutes.'
    except UsedCode as exc:
        return f'Restore cancelled. {exc.message}'
    return 'Restore cancelled: the code from your authenticator app is not correct.'


@require_workspace_permission('can_restore_backups')
@require_http_methods(['POST'])
def restore_backup_view(request, snapshot_id):
    snapshot = get_object_or_404(BackupSnapshot, pk=snapshot_id)
    confirmation = (request.POST.get('confirmation') or '').strip()
    if confirmation != f'RESTORE {snapshot.label}':
        messages.error(
            request,
            f'Restore cancelled: confirmation phrase must match exactly "RESTORE {snapshot.label}".',
        )
        return redirect('security_ops:recovery_vault')
    refused = _why_no_restore(request)
    if refused:
        log_audit_event(
            action='security.recovery.refused', resource_type='backup_snapshot', resource_id=str(snapshot.id),
            outcome=AuditEvent.Outcome.DENIED, request=request,
        )
        messages.error(request, refused)
        return redirect('security_ops:recovery_vault')

    drill = restore_backup_snapshot(snapshot, actor=request.user, create_safety_backup=True)
    if drill.outcome == RecoveryDrillLog.Outcome.PASSED:
        messages.success(request, drill.summary)
    else:
        messages.error(request, drill.summary)
    return redirect('security_ops:recovery_vault')


@require_workspace_permission('can_view_audit_logs')
def incidents_view(request):
    incidents = incidents_visible_to(request.user).select_related('resolved_by')[:100]
    ip_rules = IPBlockRule.objects.select_related('created_by').all()[:50]
    return render(
        request,
        'security_ops/incidents.html',
        {
            'incidents': incidents,
            'ip_rules': ip_rules,
            'status_choices': SecurityIncident.Status.choices,
        },
    )


@require_workspace_permission('can_view_audit_logs')
@require_http_methods(['POST'])
def update_incident_view(request, incident_id):
    incident = get_object_or_404(incidents_visible_to(request.user), pk=incident_id)
    new_status = request.POST.get('status', '').strip()
    valid_statuses = {c[0] for c in SecurityIncident.Status.choices}
    if new_status in valid_statuses:
        incident.status = new_status
        if new_status == SecurityIncident.Status.RESOLVED:
            incident.resolved_by = request.user
            incident.resolved_at = timezone.now()
        incident.save(update_fields=['status', 'resolved_by', 'resolved_at'])
        log_audit_event(
            action='security.incident.updated',
            resource_type='security_incident',
            resource_id=str(incident.id),
            actor=request.user,
            request=request,
            metadata={'new_status': new_status},
        )
        messages.success(request, f'Incident marked as {incident.get_status_display()}.')
    return redirect('security_ops:incidents')


@require_workspace_permission('can_view_audit_logs')
@require_http_methods(['POST'])
def block_ip_view(request):
    reason = (request.POST.get('reason') or 'Manual SOC block').strip()
    try:
        ip_address = IPBlockRule._meta.get_field('ip_address').clean((request.POST.get('ip_address') or '').strip(), None)
        duration_hours = forms.IntegerField(min_value=0, max_value=24 * 365).clean(request.POST.get('duration_hours') or 24)
    except ValidationError:
        messages.error(request, 'Enter an IP address, and hours from 0 to 8760.')
    else:
        expires = timezone.now() + timedelta(hours=duration_hours) if duration_hours > 0 else None
        rule, _ = IPBlockRule.objects.update_or_create(
            ip_address=ip_address,
            defaults={
                'reason': reason[:240],
                'is_active': True,
                'expires_at': expires,
                'created_by': request.user,
            },
        )
        cache.set(f'secops:ipblock:{ip_address}', rule.reason, timeout=120)
        log_audit_event(
            action='security.ip_block.created',
            resource_type='ip_block_rule',
            resource_id=ip_address,
            actor=request.user,
            request=request,
            metadata={'reason': reason, 'duration_hours': duration_hours},
        )
        messages.success(request, f'IP {ip_address} blocked by WAF.')
    return redirect('security_ops:incidents')


@require_workspace_permission('can_view_audit_logs')
@require_http_methods(['POST'])
def unblock_ip_view(request, rule_id):
    rule = get_object_or_404(IPBlockRule, pk=rule_id)
    rule.is_active = False
    rule.save(update_fields=['is_active'])
    cache.delete(f'secops:ipblock:{rule.ip_address}')
    log_audit_event(
        action='security.ip_block.removed',
        resource_type='ip_block_rule',
        resource_id=rule.ip_address,
        actor=request.user,
        request=request,
    )
    messages.info(request, f'IP {rule.ip_address} unblocked.')
    return redirect('security_ops:incidents')
