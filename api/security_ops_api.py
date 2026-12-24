"""
REST API endpoints for the Security Operations Center (SOC), Vulnerability Scanner,
Encrypted Data Recovery Vault, and Cryptographic Audit-Chain verification.
"""

from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema
from rest_framework import serializers, status, viewsets
from rest_framework.decorators import action, api_view, permission_classes
from rest_framework.response import Response

from api.permissions import CanViewAuditLogs
from security_ops.crypto import get_key_fingerprint
from security_ops.models import (
    BackupSnapshot,
    RecoveryDrillLog,
    SecurityIncident,
    VulnerabilityFinding,
    VulnerabilityScan,
)
from security_ops.recovery import create_encrypted_backup, run_recovery_drill, verify_backup_snapshot
from security_ops.scanner import run_vulnerability_scan
from security_ops.signals import verify_audit_chain
from security_ops.visibility import incidents_visible_to


class VulnerabilityFindingSerializer(serializers.ModelSerializer):
    class Meta:
        model = VulnerabilityFinding
        fields = [
            'id',
            'scan',
            'rule_code',
            'category',
            'title',
            'severity',
            'status',
            'compliance_ref',
            'affected_component',
            'evidence',
            'remediation',
            'created_at',
        ]
        read_only_fields = [
            'id',
            'scan',
            'rule_code',
            'category',
            'title',
            'severity',
            'compliance_ref',
            'affected_component',
            'evidence',
            'remediation',
            'created_at',
        ]


class VulnerabilityScanSerializer(serializers.ModelSerializer):
    class Meta:
        model = VulnerabilityScan
        fields = [
            'id',
            'trigger',
            'posture_score',
            'critical_count',
            'high_count',
            'medium_count',
            'low_count',
            'info_count',
            'checks_run',
            'duration_ms',
            'audit_chain_valid',
            'summary',
            'started_at',
            'completed_at',
        ]
        read_only_fields = fields


class BackupSnapshotSerializer(serializers.ModelSerializer):
    class Meta:
        model = BackupSnapshot
        fields = [
            'id',
            'label',
            'trigger_source',
            'status',
            'encryption_algorithm',
            'key_fingerprint',
            'plaintext_sha256',
            'ciphertext_sha256',
            'size_bytes',
            'record_count',
            'included_apps',
            'notes',
            'created_at',
            'verified_at',
        ]
        read_only_fields = [
            'id',
            'trigger_source',
            'status',
            'encryption_algorithm',
            'key_fingerprint',
            'plaintext_sha256',
            'ciphertext_sha256',
            'size_bytes',
            'record_count',
            'included_apps',
            'created_at',
            'verified_at',
        ]


class RecoveryDrillLogSerializer(serializers.ModelSerializer):
    class Meta:
        model = RecoveryDrillLog
        fields = [
            'id',
            'snapshot',
            'operation',
            'outcome',
            'duration_ms',
            'verified_objects',
            'summary',
            'created_at',
        ]
        read_only_fields = fields


class SecurityIncidentSerializer(serializers.ModelSerializer):
    class Meta:
        model = SecurityIncident
        fields = [
            'id',
            'category',
            'severity',
            'status',
            'title',
            'description',
            'source_ip',
            'request_path',
            'request_id',
            'actor_email',
            'blocked',
            'created_at',
            'resolved_at',
        ]
        read_only_fields = [
            'id',
            'category',
            'severity',
            'title',
            'description',
            'source_ip',
            'request_path',
            'request_id',
            'actor_email',
            'blocked',
            'created_at',
            'resolved_at',
        ]


class VulnerabilityScanViewSet(viewsets.ReadOnlyModelViewSet):
    permission_classes = [CanViewAuditLogs]
    queryset = VulnerabilityScan.objects.all()
    serializer_class = VulnerabilityScanSerializer

    @extend_schema(responses={201: VulnerabilityScanSerializer})
    def create(self, request, *args, **kwargs):
        scan = run_vulnerability_scan(trigger=VulnerabilityScan.TriggerType.MANUAL, actor=request.user)
        return Response(self.get_serializer(scan).data, status=status.HTTP_201_CREATED)


class VulnerabilityFindingViewSet(viewsets.ModelViewSet):
    permission_classes = [CanViewAuditLogs]
    queryset = VulnerabilityFinding.objects.select_related('scan').all()
    serializer_class = VulnerabilityFindingSerializer
    filterset_fields = ['severity', 'status', 'category', 'rule_code']
    http_method_names = ['get', 'patch', 'head', 'options']


class BackupSnapshotViewSet(viewsets.ModelViewSet):
    permission_classes = [CanViewAuditLogs]
    queryset = BackupSnapshot.objects.all()
    serializer_class = BackupSnapshotSerializer
    http_method_names = ['get', 'post', 'head', 'options']

    def create(self, request, *args, **kwargs):
        label = (request.data.get('label') or '').strip()
        notes = (request.data.get('notes') or '').strip()
        snapshot = create_encrypted_backup(
            label=label,
            trigger_source=BackupSnapshot.TriggerSource.MANUAL,
            actor=request.user,
            notes=notes,
        )
        return Response(self.get_serializer(snapshot).data, status=status.HTTP_201_CREATED)

    @extend_schema(responses={200: RecoveryDrillLogSerializer})
    @action(detail=True, methods=['post'])
    def verify(self, request, pk=None):
        snapshot = self.get_object()
        drill = verify_backup_snapshot(snapshot, actor=request.user)
        return Response(RecoveryDrillLogSerializer(drill).data)

    @extend_schema(responses={200: RecoveryDrillLogSerializer})
    @action(detail=True, methods=['post'])
    def drill(self, request, pk=None):
        snapshot = self.get_object()
        drill = run_recovery_drill(snapshot, actor=request.user)
        return Response(RecoveryDrillLogSerializer(drill).data)


class SecurityIncidentViewSet(viewsets.ModelViewSet):
    permission_classes = [CanViewAuditLogs]
    queryset = SecurityIncident.objects.all()
    serializer_class = SecurityIncidentSerializer
    filterset_fields = ['category', 'severity', 'status', 'blocked']
    http_method_names = ['get', 'patch', 'head', 'options']

    def get_queryset(self):
        return incidents_visible_to(self.request.user)


@extend_schema(responses={200: OpenApiTypes.OBJECT})
@api_view(['GET'])
@permission_classes([CanViewAuditLogs])
def security_posture_summary_view(request):
    """Live security posture, cryptographic audit-chain verification, and backup readiness."""
    chain = verify_audit_chain(raise_incident_on_failure=False)
    latest_scan = VulnerabilityScan.objects.first()
    latest_backup = BackupSnapshot.objects.filter(status=BackupSnapshot.Status.VERIFIED).first()
    return Response(
        {
            'posture_score': latest_scan.posture_score if latest_scan else None,
            'latest_scan_at': latest_scan.started_at.isoformat() if latest_scan else None,
            'audit_chain': chain,
            'open_incidents': incidents_visible_to(request.user).exclude(status=SecurityIncident.Status.RESOLVED).count(),
            'open_findings': VulnerabilityFinding.objects.filter(status=VulnerabilityFinding.Status.OPEN).count(),
            'latest_verified_backup': {
                'id': str(latest_backup.id),
                'label': latest_backup.label,
                'created_at': latest_backup.created_at.isoformat(),
                'algorithm': latest_backup.encryption_algorithm,
            }
            if latest_backup
            else None,
            'key_fingerprints': {
                'data': get_key_fingerprint('data'),
                'backup': get_key_fingerprint('backup'),
            },
        }
    )
