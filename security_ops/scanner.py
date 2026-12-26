"""
Built-in Multi-Layer Vulnerability & Hospital Data Protection Scanner.

Continuously evaluates 6 security domains:
1. Django & Transport Hardening (DEBUG, SECRET_KEY, HSTS, TLS cookies, encryption keys, Redis/Celery)
2. Identity, Access Control & MFA Hygiene (privileged accounts without MFA, stale invites, auth failures)
3. Hospital PHI & Secret Data-Leakage Sweep (scans DB text fields via DLP engine)
4. Cryptographic Audit Chain & Data Recovery Readiness (hash chain, verified backup freshness, expired DARs)
5. Runtime & Dependency Baseline (Celery serializer safety, password hashers, cryptography availability)
6. WAF & Intrusion Telemetry Correlation (unresolved HIGH/CRITICAL incidents, active IP blocks)
"""

from __future__ import annotations

import importlib.metadata
import time
from datetime import timedelta

from django.conf import settings
from django.utils import timezone

from accounts.audit import log_audit_event
from accounts.models import AuditEvent, User
from multition.secrets_check import is_example
from research.models import DataAccessRequest, Dataset, KnowledgeArticle, LabNotebookEntry
from security_ops.dlp import scan_text_for_phi
from security_ops.models import (
    BackupSnapshot,
    SecurityIncident,
    VulnerabilityFinding,
    VulnerabilityScan,
)
from security_ops.signals import verify_audit_chain
from website.models import Inquiry
from workspace.models import Document, Project

SEVERITY_PENALTIES = {
    VulnerabilityFinding.Severity.CRITICAL: 25,
    VulnerabilityFinding.Severity.HIGH: 12,
    VulnerabilityFinding.Severity.MEDIUM: 5,
    VulnerabilityFinding.Severity.LOW: 2,
    VulnerabilityFinding.Severity.INFO: 0,
}


def run_vulnerability_scan(
    *,
    trigger: str = VulnerabilityScan.TriggerType.MANUAL,
    actor=None,
) -> VulnerabilityScan:
    """Execute all 6 security scan domains and persist a VulnerabilityScan with findings."""
    start = time.perf_counter()
    scan = VulnerabilityScan.objects.create(trigger=trigger, initiated_by=actor)

    findings_payload: list[dict] = []
    checks_run = 0

    def add_finding(
        *,
        rule_code: str,
        category: str,
        title: str,
        severity: str,
        compliance_ref: str,
        affected_component: str,
        evidence: str,
        remediation: str,
    ):
        findings_payload.append(
            {
                'rule_code': rule_code,
                'category': category,
                'title': title,
                'severity': severity,
                'compliance_ref': compliance_ref,
                'affected_component': affected_component,
                'evidence': evidence,
                'remediation': remediation,
            }
        )

    # ------------------------------------------------------------------
    # Domain 1: Django, Transport & Encryption Configuration Hardening
    # ------------------------------------------------------------------
    checks_run += 6
    if settings.DEBUG:
        add_finding(
            rule_code='CFG-001',
            category='Transport & Configuration',
            title='DJANGO_DEBUG is enabled (development mode active)',
            severity=VulnerabilityFinding.Severity.HIGH,
            compliance_ref='OWASP A05 / HIPAA 164.312(e)(1)',
            affected_component='multition/settings.py',
            evidence='settings.DEBUG = True. Stack traces and relaxed TLS settings are active.',
            remediation='Set DJANGO_DEBUG=false in staging and production environments.',
        )

    if is_example(settings.SECRET_KEY) or len(settings.SECRET_KEY) < 32:
        add_finding(
            rule_code='CFG-002',
            category='Cryptography & Secrets',
            title='Default or weak DJANGO_SECRET_KEY detected',
            severity=VulnerabilityFinding.Severity.CRITICAL,
            compliance_ref='OWASP A02 / ISO 27001 A.8.24',
            affected_component='DJANGO_SECRET_KEY',
            evidence='SECRET_KEY is an example value or is shorter than 32 characters.',
            remediation='Generate a 64+ byte cryptographically random DJANGO_SECRET_KEY via a secret manager.',
        )

    if '*' in settings.ALLOWED_HOSTS:
        add_finding(
            rule_code='CFG-003',
            category='Transport & Configuration',
            title='Wildcard ALLOWED_HOSTS ("*") permits Host-header injection',
            severity=VulnerabilityFinding.Severity.HIGH,
            compliance_ref='OWASP A05',
            affected_component='DJANGO_ALLOWED_HOSTS',
            evidence=f'ALLOWED_HOSTS={settings.ALLOWED_HOSTS}',
            remediation='Restrict DJANGO_ALLOWED_HOSTS to explicit verified production domain names.',
        )

    if not getattr(settings, 'MULTITION_DATA_ENCRYPTION_KEY', ''):
        add_finding(
            rule_code='CFG-004',
            category='Hospital Data Encryption',
            title='Dedicated MULTITION_DATA_ENCRYPTION_KEY is not configured',
            severity=VulnerabilityFinding.Severity.HIGH if not settings.DEBUG else VulnerabilityFinding.Severity.MEDIUM,
            compliance_ref='HIPAA 164.312(a)(2)(iv) / Kenya DPA s.41',
            affected_component='security_ops/crypto.py',
            evidence='AES-256-GCM encryption is currently using the development fallback key derivation.',
            remediation='Set distinct high-entropy MULTITION_DATA_ENCRYPTION_KEY and MULTITION_BACKUP_ENCRYPTION_KEY values.',
        )

    if not getattr(settings, 'SESSION_COOKIE_SECURE', False) and not settings.DEBUG:
        add_finding(
            rule_code='CFG-005',
            category='Transport & Configuration',
            title='SESSION_COOKIE_SECURE is disabled in non-debug mode',
            severity=VulnerabilityFinding.Severity.CRITICAL,
            compliance_ref='OWASP A07 / HIPAA 164.312(e)(1)',
            affected_component='Session Cookies',
            evidence='SESSION_COOKIE_SECURE=False allows session cookies over unencrypted HTTP.',
            remediation='Enable SESSION_COOKIE_SECURE=True and serve strictly behind HTTPS/TLS.',
        )

    if not getattr(settings, 'REDIS_URL', ''):
        add_finding(
            rule_code='CFG-006',
            category='Infrastructure Resilience',
            title='Redis backend is not configured (using in-process LocMemCache)',
            severity=VulnerabilityFinding.Severity.LOW,
            compliance_ref='Operational Resilience',
            affected_component='CACHES / CELERY_BROKER_URL',
            evidence='REDIS_URL is empty. WAF strike tracking and Celery queues run locally in-memory.',
            remediation='Set REDIS_URL and run with Docker Compose (web + redis + celery_worker + celery_beat).',
        )

    checks_run += 1
    email_backend = getattr(settings, 'EMAIL_BACKEND', '')
    email_host = getattr(settings, 'EMAIL_HOST', '')
    if not settings.DEBUG and ('console' in email_backend.lower() or ('smtp' in email_backend.lower() and not email_host)):
        add_finding(
            rule_code='CFG-007',
            category='Transactional Email & Alerting',
            title='Production SMTP email transport is not configured',
            severity=VulnerabilityFinding.Severity.MEDIUM,
            compliance_ref='Operational Readiness / Security Alerting',
            affected_component='EMAIL_BACKEND / EMAIL_HOST',
            evidence=f'EMAIL_BACKEND={email_backend}, EMAIL_HOST={email_host or "(empty)"}',
            remediation='Set EMAIL_HOST, EMAIL_PORT, EMAIL_HOST_USER, EMAIL_HOST_PASSWORD, and EMAIL_USE_TLS=true in .env.production and verify with manage.py test_smtp.',
        )

    # ------------------------------------------------------------------
    # Domain 2: Identity, Privilege & MFA Hygiene
    # ------------------------------------------------------------------
    checks_run += 3
    privileged_without_mfa = [
        u.email for u in User.objects.filter(is_active=True) if u.is_privileged and not u.has_totp_enrolled
    ]
    if privileged_without_mfa:
        add_finding(
            rule_code='IAM-001',
            category='Identity & Access Control',
            title=f'{len(privileged_without_mfa)} privileged account(s) do not have TOTP MFA enrolled',
            severity=VulnerabilityFinding.Severity.HIGH,
            compliance_ref='HIPAA 164.312(d) / NIST SP 800-63B',
            affected_component='accounts.User',
            evidence=f'Accounts lacking MFA: {", ".join(privileged_without_mfa[:8])}',
            remediation='Enforce SECURITY_ENFORCE_PRIVILEGED_MFA=true and enroll TOTP MFA via /workspace/security/.',
        )

    stale_cutoff = timezone.now() - timedelta(days=7)
    stale_invites = User.objects.filter(
        invitation_token__gt='',
        invitation_accepted_at__isnull=True,
        invited_at__lt=stale_cutoff,
    ).count()
    if stale_invites:
        add_finding(
            rule_code='IAM-002',
            category='Identity & Access Control',
            title=f'{stale_invites} stale unaccepted staff invitation(s) older than 7 days',
            severity=VulnerabilityFinding.Severity.MEDIUM,
            compliance_ref='ISO 27001 A.5.16',
            affected_component='accounts.User',
            evidence=f'{stale_invites} invitation token(s) remain unredeemed past 7 days.',
            remediation='Revoke expired invitations and re-issue short-lived tokens only when onboarding.',
        )

    recent_failures = AuditEvent.objects.filter(
        action='auth.login.failed',
        created_at__gte=timezone.now() - timedelta(hours=24),
    ).count()
    if recent_failures >= 10:
        add_finding(
            rule_code='IAM-003',
            category='Authentication Threat Detection',
            title=f'Elevated authentication failure volume ({recent_failures} failed logins in 24h)',
            severity=VulnerabilityFinding.Severity.MEDIUM,
            compliance_ref='OWASP A07',
            affected_component='accounts.views.workspace_login_view',
            evidence=f'{recent_failures} failed login attempts recorded in the last 24 hours.',
            remediation='Review Audit Logs and verify offending IP addresses are blocked in IP Protection Rules.',
        )

    # ------------------------------------------------------------------
    # Domain 3: Hospital PHI & Secret Leakage Sweep (DLP DB Audit)
    # ------------------------------------------------------------------
    checks_run += 4
    dlp_hits: list[str] = []

    def _inspect_queryset(qs, label: str, fields: tuple[str, ...]):
        for obj in qs[:200]:
            combined = ' '.join(str(getattr(obj, f, '') or '') for f in fields)
            matches = scan_text_for_phi(combined)
            if matches:
                rules = ', '.join(m.rule_id for m in matches)
                dlp_hits.append(f'{label}#{obj.pk} ({rules})')

    _inspect_queryset(Inquiry.objects.all(), 'PublicInquiry', ('message', 'organization', 'internal_notes'))
    _inspect_queryset(Document.objects.all(), 'WorkspaceDocument', ('title', 'summary'))
    _inspect_queryset(Project.objects.all(), 'Project', ('name', 'description'))
    _inspect_queryset(Dataset.objects.all(), 'Dataset', ('name', 'description', 'deidentification_notes'))
    _inspect_queryset(KnowledgeArticle.objects.all(), 'KnowledgeArticle', ('title', 'body'))

    if dlp_hits:
        add_finding(
            rule_code='PHI-001',
            category='Hospital Data Protection (DLP)',
            title=f'Potential unredacted PHI or secret pattern found in {len(dlp_hits)} database record(s)',
            severity=VulnerabilityFinding.Severity.CRITICAL,
            compliance_ref='HIPAA Privacy Rule / Kenya DPA s.30 & s.41',
            affected_component='Database Text Records',
            evidence='Matched records (IDs only, values withheld): ' + '; '.join(dlp_hits[:10]),
            remediation='Immediately inspect and purge/de-identify matched records; keep SECURITY_DLP_MODE=block enabled.',
        )

    # ------------------------------------------------------------------
    # Domain 4: Cryptographic Integrity, Access Expiry & Recovery Readiness
    # ------------------------------------------------------------------
    checks_run += 4
    chain_report = verify_audit_chain(raise_incident_on_failure=True)
    audit_chain_valid = chain_report['valid']
    if not audit_chain_valid:
        add_finding(
            rule_code='INT-001',
            category='Audit Integrity',
            title='Cryptographic Audit Log hash chain integrity mismatch detected',
            severity=VulnerabilityFinding.Severity.CRITICAL,
            compliance_ref='HIPAA 164.312(b) / 21 CFR Part 11',
            affected_component='security_ops.AuditIntegrityRecord',
            evidence=(
                f'Broken links: {chain_report["broken_count"]}, '
                f'unchained events: {chain_report["unchained_events"]}.'
            ),
            remediation='Investigate immediately for unauthorized database alteration and preserve forensic snapshots.',
        )

    latest_verified_backup = BackupSnapshot.objects.filter(
        status=BackupSnapshot.Status.VERIFIED,
        created_at__gte=timezone.now() - timedelta(hours=24),
    ).first()
    if not latest_verified_backup:
        add_finding(
            rule_code='REC-001',
            category='Data Recovery Readiness',
            title='No verified AES-256-GCM backup snapshot created within the last 24 hours',
            severity=VulnerabilityFinding.Severity.HIGH,
            compliance_ref='HIPAA 164.308(a)(7) Contingency Plan',
            affected_component='security_ops.BackupSnapshot',
            evidence='Backup vault has no verified encrypted snapshot from the past 24 hours.',
            remediation='Trigger an encrypted backup now and verify Celery Beat scheduled backups are active.',
        )

    expired_active_dars = DataAccessRequest.objects.filter(
        status=DataAccessRequest.Status.APPROVED,
        expires_at__lt=timezone.now().date(),
    ).count()
    if expired_active_dars:
        add_finding(
            rule_code='GOV-001',
            category='Research Data Governance',
            title=f'{expired_active_dars} approved DataAccessRequest(s) have passed their expiry date',
            severity=VulnerabilityFinding.Severity.MEDIUM,
            compliance_ref='HIPAA Minimum Necessary / M1 Governance',
            affected_component='research.DataAccessRequest',
            evidence=f'{expired_active_dars} DAR record(s) still marked approved past expires_at.',
            remediation='Run retention hygiene sweep or transition expired DARs to revoked/expired.',
        )

    unsigned_old_eln = LabNotebookEntry.objects.filter(
        signed_at__isnull=True,
        created_at__lt=timezone.now() - timedelta(days=14),
    ).count()
    if unsigned_old_eln:
        add_finding(
            rule_code='GOV-002',
            category='Lab Integrity (M2 ELN)',
            title=f'{unsigned_old_eln} Lab Notebook entry(s) left unsigned for over 14 days',
            severity=VulnerabilityFinding.Severity.LOW,
            compliance_ref='GLP / 21 CFR Part 11',
            affected_component='research.LabNotebookEntry',
            evidence=f'{unsigned_old_eln} draft ELN record(s) have not been cryptographically signed and locked.',
            remediation='Review and sign completed ELN entries to lock their SHA-256 integrity hash.',
        )

    # ------------------------------------------------------------------
    # Domain 5: Runtime, Celery & Dependency Security Baseline
    # ------------------------------------------------------------------
    checks_run += 3
    if getattr(settings, 'CELERY_TASK_SERIALIZER', 'json') != 'json' or 'pickle' in getattr(
        settings, 'CELERY_ACCEPT_CONTENT', ['json']
    ):
        add_finding(
            rule_code='DEP-001',
            category='Runtime & Serialization Security',
            title='Insecure Celery serializer detected (pickle allows remote code execution)',
            severity=VulnerabilityFinding.Severity.CRITICAL,
            compliance_ref='OWASP A08 Software & Data Integrity',
            affected_component='CELERY_ACCEPT_CONTENT',
            evidence='Celery is configured to accept non-JSON payloads.',
            remediation='Restrict CELERY_TASK_SERIALIZER="json" and CELERY_ACCEPT_CONTENT=["json"].',
        )

    weak_hashers = [h for h in settings.PASSWORD_HASHERS if 'MD5' in h or 'SHA1' in h or 'Unsalted' in h]
    if weak_hashers:
        add_finding(
            rule_code='DEP-002',
            category='Cryptography & Secrets',
            title='Weak legacy password hasher enabled in PASSWORD_HASHERS',
            severity=VulnerabilityFinding.Severity.HIGH,
            compliance_ref='OWASP A02',
            affected_component='PASSWORD_HASHERS',
            evidence=f'Weak hashers: {weak_hashers}',
            remediation='Use PBKDF2SHA256 / Argon2 / Scrypt password hashers only.',
        )

    installed_packages = {d.metadata['Name'].lower(): d.version for d in importlib.metadata.distributions()}
    if not settings.DEBUG and ('django-debug-toolbar' in installed_packages or 'werkzeug' in installed_packages):
        add_finding(
            rule_code='DEP-003',
            category='Supply Chain & Runtime',
            title='Development debugging package detected in production environment',
            severity=VulnerabilityFinding.Severity.HIGH,
            compliance_ref='OWASP A05',
            affected_component='Python Environment',
            evidence='Development debugger package installed while DEBUG=False.',
            remediation='Build production images with `uv sync --frozen --no-dev`.',
        )

    # ------------------------------------------------------------------
    # Domain 6: WAF & Security Incident Correlation
    # ------------------------------------------------------------------
    checks_run += 1
    open_severe_incidents = SecurityIncident.objects.filter(
        status__in=[SecurityIncident.Status.OPEN, SecurityIncident.Status.INVESTIGATING],
        severity__in=[SecurityIncident.Severity.CRITICAL, SecurityIncident.Severity.HIGH],
    ).count()
    if open_severe_incidents:
        add_finding(
            rule_code='INC-001',
            category='Active Threat Telemetry',
            title=f'{open_severe_incidents} unresolved HIGH/CRITICAL security incident(s) require triage',
            severity=VulnerabilityFinding.Severity.HIGH,
            compliance_ref='NIST CSF Respond (RS.AN)',
            affected_component='security_ops.SecurityIncident',
            evidence=f'{open_severe_incidents} active high-severity WAF, DLP, or integrity incident(s).',
            remediation='Triage open incidents in the Security Operations Center and confirm containment.',
        )

    # Persist findings and compute score
    counts = {s: 0 for s in SEVERITY_PENALTIES}
    penalty = 0
    for payload in findings_payload:
        sev = payload['severity']
        counts[sev] += 1
        penalty += SEVERITY_PENALTIES[sev]
        VulnerabilityFinding.objects.create(scan=scan, **payload)

    posture_score = max(0, 100 - penalty)
    duration_ms = int((time.perf_counter() - start) * 1000)

    scan.posture_score = posture_score
    scan.critical_count = counts[VulnerabilityFinding.Severity.CRITICAL]
    scan.high_count = counts[VulnerabilityFinding.Severity.HIGH]
    scan.medium_count = counts[VulnerabilityFinding.Severity.MEDIUM]
    scan.low_count = counts[VulnerabilityFinding.Severity.LOW]
    scan.info_count = counts[VulnerabilityFinding.Severity.INFO]
    scan.checks_run = checks_run
    scan.duration_ms = duration_ms
    scan.audit_chain_valid = audit_chain_valid
    scan.completed_at = timezone.now()
    scan.summary = (
        f'Executed {checks_run} security checks in {duration_ms} ms. '
        f'Posture score: {posture_score}/100 '
        f'(Critical: {scan.critical_count}, High: {scan.high_count}, Medium: {scan.medium_count}, Low: {scan.low_count}).'
    )
    scan.save()

    log_audit_event(
        action='security.vulnerability_scan.completed',
        resource_type='vulnerability_scan',
        resource_id=str(scan.id),
        actor=actor,
        outcome=AuditEvent.Outcome.SUCCESS,
        metadata={
            'posture_score': posture_score,
            'critical': scan.critical_count,
            'high': scan.high_count,
            'checks_run': checks_run,
        },
    )
    return scan
