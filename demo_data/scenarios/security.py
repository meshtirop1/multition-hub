"""
Security operations and privacy: incidents, IP blocks, a vulnerability scan, a verified backup
with a recovery drill, and data subject requests in every state (including one overdue).

Nothing here weakens a control: IP blocks use documentation ranges (RFC 5737), never local
addresses, and no erasure is executed.
"""

from __future__ import annotations

from datetime import timedelta

from django.utils import timezone


def seed(ctx):
    from security_ops.models import (
        BackupSnapshot,
        DataSubjectRequest,
        IPBlockRule,
        SecurityIncident,
        VulnerabilityScan,
    )
    from security_ops.recovery import (
        create_encrypted_backup,
        run_recovery_drill,
        verify_backup_snapshot,
    )
    from security_ops.scanner import run_vulnerability_scan

    u = ctx.users
    now = timezone.now()
    admin = u["superadmin"]

    incidents = [
        (
            "waf_intrusion",
            "high",
            "resolved",
            "SQL injection probe blocked on /research/calls/",
            "203.0.113.24",
        ),
        (
            "brute_force",
            "medium",
            "contained",
            "Repeated failed sign-ins for a staff account",
            "198.51.100.7",
        ),
        (
            "dlp_phi_leak",
            "critical",
            "investigating",
            "Possible patient identifier in an uploaded note",
            "",
        ),
        (
            "access_anomaly",
            "low",
            "open",
            "Partner account signed in from a new country",
            "192.0.2.55",
        ),
    ]
    for category, severity, status, title, ip in incidents:
        if SecurityIncident.objects.filter(title=title).exists():
            continue
        SecurityIncident.objects.create(
            category=category,
            severity=severity,
            status=status,
            title=title,
            description=f"{title}. Logged by the demo seed.",
            source_ip=ip or None,
            blocked=category in {"waf_intrusion", "brute_force"},
            resolved_by=admin if status == "resolved" else None,
            resolved_at=now - timedelta(hours=6) if status == "resolved" else None,
        )
    for ip, reason, active, expires in (
        ("203.0.113.24", "Automated SQL injection probing", True, None),
        (
            "198.51.100.7",
            "Credential stuffing (temporary block)",
            True,
            now + timedelta(days=2),
        ),
        (
            "192.0.2.200",
            "Lifted after the partner confirmed a VPN exit node",
            False,
            None,
        ),
    ):
        IPBlockRule.objects.get_or_create(
            ip_address=ip,
            defaults={
                "reason": reason,
                "is_active": active,
                "expires_at": expires,
                "created_by": admin,
            },
        )
    ctx.log("incidents and IP block rules")

    if not VulnerabilityScan.objects.exists():
        run_vulnerability_scan(actor=admin)
        ctx.log("vulnerability scan run")
    snapshot = BackupSnapshot.objects.order_by("-created_at").first()
    if snapshot is None:
        snapshot = create_encrypted_backup(
            label="Demo seed baseline backup", actor=admin
        )
        ctx.log("encrypted backup created")
    if snapshot is not None and not snapshot.recovery_logs.exists():
        verify_backup_snapshot(snapshot, actor=admin)
        run_recovery_drill(snapshot, actor=admin)
        ctx.log("backup verified and recovery drill run")

    for request_type, status, email, days_ago, notes in [
        ("access", "received", "jane.wairimu@example.org", 1, ""),
        (
            "rectification",
            "identity_verified",
            "peter.langat@example.org",
            3,
            "Identity confirmed by a video call.",
        ),
        (
            "erasure",
            "completed",
            "former.applicant@example.org",
            20,
            "Applicant records erased after the retention period.",
        ),
        (
            "objection",
            "rejected",
            "marketing.optout@example.org",
            15,
            "No processing for marketing takes place; explained to the requester.",
        ),
        ("access", "received", "overdue.request@example.org", 12, ""),
    ]:
        if DataSubjectRequest.objects.filter(subject_email=email).exists():
            continue
        dsr = DataSubjectRequest.objects.create(
            request_type=request_type,
            subject_email=email,
            status=status,
            notes=notes,
            identity_check_notes=notes if status != "received" else "",
            handled_by=admin if status != "received" else None,
            completed_at=now - timedelta(days=days_ago - 2)
            if status in {"completed", "rejected"}
            else None,
        )
        DataSubjectRequest.objects.filter(pk=dsr.pk).update(
            received_at=now - timedelta(days=days_ago),
            due_at=now - timedelta(days=days_ago) + timedelta(days=7),
        )
    ctx.log("data subject requests (received, verified, completed, rejected, overdue)")
    ctx.record(
        "Security / privacy",
        "4 incidents, 3 IP rules (documentation ranges), scan, verified backup with drill, 5 data subject requests",
    )
