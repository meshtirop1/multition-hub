"""
External Hospital, Health-Tech App & Medical Hardware OEM API (/api/v1/deployments/).

Authenticates strictly via scoped, hashed tenant API keys (`X-Multition-Key: mht_live_...`
or `Authorization: Bearer mht_live_...`) with IP allowlist enforcement, monthly quota checks,
per-minute rate limiting, HL7 FHIR R4 export, clinician-in-the-loop feedback, cryptographic
offline/online license verification, and hardware edge device fleet heartbeats.
"""

from __future__ import annotations

import hmac
import ipaddress

from django.conf import settings
from django.db import DataError, IntegrityError, transaction
from django.db.models import F, Value
from django.db.models.functions import Least
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.audit import get_client_ip, log_audit_event
from accounts.models import AuditEvent
from deployments.engine import (
    ANALYSIS_PAUSED_MESSAGE,
    OLD_RESULT_NOTICE,
    UnsupportedModalityError,
    validate_modality,
)
from deployments.licensing import hash_api_key
from deployments.limits import (
    LimitBackendUnavailable,
    release_monthly_quota,
    reserve_monthly_quota,
    reserve_rate_limit,
)
from deployments.models import (
    DeploymentApiKey,
    InferenceJob,
    ModelLicenseCertificate,
    RegisteredEdgeDevice,
)
from deployments.readings import ReadingsRefused, finite_number, read_readings
from deployments.tasks import execute_inference_job, queue_inference_job


def _extract_raw_api_key(request) -> str:
    header_key = (request.META.get('HTTP_X_MULTITION_KEY') or '').strip()
    if header_key:
        return header_key
    auth = (request.META.get('HTTP_AUTHORIZATION') or '').strip()
    if auth.lower().startswith('bearer '):
        candidate = auth[7:].strip()
        if candidate.startswith('mht_'):
            return candidate
    return ''


def _ip_matches_allowlist(client_ip: str | None, allowlist_csv: str) -> bool:
    if not allowlist_csv or not allowlist_csv.strip():
        return True
    if not client_ip:
        return False
    try:
        ip_obj = ipaddress.ip_address(client_ip)
    except ValueError:
        return False
    for raw_entry in allowlist_csv.split(','):
        entry = raw_entry.strip()
        if not entry:
            continue
        try:
            if '/' in entry:
                if ip_obj in ipaddress.ip_network(entry, strict=False):
                    return True
            elif ip_obj == ipaddress.ip_address(entry):
                return True
        except ValueError:
            continue
    return False


def authenticate_tenant_key(request, required_scope: str) -> tuple[DeploymentApiKey | None, Response | None]:
    raw_key = _extract_raw_api_key(request)
    if not raw_key:
        return None, Response(
            {'detail': 'Missing tenant API key. Supply X-Multition-Key or Authorization: Bearer mht_...'},
            status=status.HTTP_401_UNAUTHORIZED,
        )

    key_hash = hash_api_key(raw_key)
    api_key = (
        DeploymentApiKey.objects.select_related('deployment')
        .filter(key_hash=key_hash)
        .first()
    )
    if not api_key or not api_key.is_valid_now:
        return None, Response(
            {'detail': 'Invalid, expired, or revoked Multition API key.'},
            status=status.HTTP_401_UNAUTHORIZED,
        )

    client_ip = get_client_ip(request)
    if not _ip_matches_allowlist(client_ip, api_key.deployment.allowed_ip_cidrs):
        log_audit_event(
            action='deployment_api_ip_denied',
            resource_type='ClientDeployment',
            resource_id=str(api_key.deployment_id),
            actor_email=f'apikey:{api_key.key_prefix}',
            outcome=AuditEvent.Outcome.DENIED,
            request=request,
            metadata={'client_ip': client_ip, 'client_code': api_key.deployment.client_code},
        )
        return None, Response(
            {'detail': 'Client IP address is not in the authorized hospital/tenant IP allowlist.'},
            status=status.HTTP_403_FORBIDDEN,
        )

    if not api_key.has_scope(required_scope):
        return None, Response(
            {'detail': f'API key lacks required scope: {required_scope}.'},
            status=status.HTTP_403_FORBIDDEN,
        )

    # Atomic per-minute burst rate limit per API key (applies to live and test keys alike)
    try:
        allowed = reserve_rate_limit(f'key:{api_key.pk}', api_key.rate_limit_per_minute)
    except LimitBackendUnavailable:
        return None, Response(
            {'detail': 'Rate limit check is temporarily unavailable. Please retry shortly.'},
            status=status.HTTP_503_SERVICE_UNAVAILABLE,
            headers={'Retry-After': '5'},
        )
    if not allowed:
        return None, Response(
            {'detail': 'API key per-minute rate limit exceeded. Retry shortly.'},
            status=status.HTTP_429_TOO_MANY_REQUESTS,
            headers={'Retry-After': '60'},
        )

    DeploymentApiKey.objects.filter(pk=api_key.pk).update(
        last_used_at=timezone.now(),
        total_requests=F('total_requests') + 1,
    )
    return api_key, None


def _serialize_job(
    job: InferenceJob,
    include_fhir: bool = False,
    full_report: tuple[dict, dict] | None = None,
) -> dict:
    """``full_report`` is the report with the client's readings, which only the submitting call receives."""
    clinical_report, fhir_report = full_report or (job.labelled_report, job.labelled_fhir)
    data = {
        'job_id': str(job.id),
        'reference_code': job.reference_code,
        'status': job.status,
        'package_code': job.package.code,
        'model_reference': job.answered_by,
        'demonstration': job.is_demonstration,
        'modality': job.modality,
        'external_study_ref': job.external_study_ref,
        **job.result,
        'latency_ms': job.latency_ms,
        'clinician_disposition': job.clinician_disposition,
        'clinical_report': clinical_report,
        'created_at': job.created_at.isoformat(),
        'completed_at': job.completed_at.isoformat() if job.completed_at else None,
        'fhir_url': f'/api/v1/deployments/inference/{job.id}/fhir/',
    }
    if include_fhir:
        data['fhir_diagnostic_report'] = fhir_report
    if job.has_result and not settings.CLINICAL_ANALYSIS_ENABLED:
        data['notice'] = OLD_RESULT_NOTICE
    return data


def _no_result(job: InferenceJob) -> Response:
    return Response(
        {'detail': f'This analysis has no result. Its status is {job.status}.', 'status': job.status},
        status=status.HTTP_409_CONFLICT,
    )


class LicensedModelsCatalogApiView(APIView):
    """Returns only the AI model packages licensed to the caller's hospital/app/OEM account."""

    authentication_classes = []
    permission_classes = [AllowAny]
    schema = None

    def get(self, request):
        api_key, err = authenticate_tenant_key(request, 'models:read')
        if err:
            return err

        deployment = api_key.deployment
        packages = deployment.licensed_packages.filter(is_active=True).select_related('model_version')
        items = [
            {
                'code': pkg.code,
                'slug': pkg.slug,
                'name': pkg.name,
                'modality': pkg.modality,
                'is_medical': pkg.is_medical,
                'release_tag': pkg.release_tag,
                'model_reference': pkg.model_ref_label,
                'artifact_format': pkg.artifact_format,
                'artifact_sha256': pkg.artifact_sha256,
                'artifact_size_mb': pkg.artifact_size_mb,
                'supported_runtimes': pkg.supported_runtimes,
                'supported_standards': pkg.supported_standards,
                'min_hardware_spec': pkg.min_hardware_spec,
                'regulatory_stage': pkg.regulatory_stage,
                'for_sale': pkg.can_be_sold,
            }
            for pkg in packages
        ]
        return Response(
            {
                'client_code': deployment.client_code,
                'organization': deployment.organization_name,
                'delivery_mode': deployment.delivery_mode,
                'commercial_model': deployment.commercial_model,
                'monthly_call_quota': deployment.monthly_call_quota,
                'current_month_usage': deployment.current_month_usage(),
                'licensed_models': items,
            }
        )


class InferenceSubmitApiView(APIView):
    """
    POST /api/v1/deployments/inference/
    Accepts ECG, blood sugar/CGM, X-ray/scan, or multi-factor clinical lab payloads from
    hospitals, mobile health apps, or edge hardware and returns structured risk reports + FHIR R4.
    """

    authentication_classes = []
    permission_classes = [AllowAny]
    schema = None

    def post(self, request):
        api_key, err = authenticate_tenant_key(request, 'inference:run')
        if err:
            return err

        if not settings.CLINICAL_ANALYSIS_ENABLED:
            return Response({'detail': ANALYSIS_PAUSED_MESSAGE}, status=status.HTTP_503_SERVICE_UNAVAILABLE)

        deployment = api_key.deployment
        body = request.data if isinstance(request.data, dict) else {}
        raw_package_code = body.get('package_code') if body.get('package_code') is not None else body.get('model_code')
        if raw_package_code is not None and not isinstance(raw_package_code, str):
            return Response(
                {'detail': 'Field "package_code" must be a string.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        package_code = (raw_package_code or '').strip()
        if not package_code:
            return Response(
                {'detail': 'Field "package_code" is required (e.g. PKG-CARDIO-ECG-01).'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        package = deployment.licensed_packages.filter(code=package_code, is_active=True).select_related('model_version').first()
        if not package:
            return Response(
                {'detail': f'Model package "{package_code}" is not licensed for {deployment.organization_name}.'},
                status=status.HTTP_403_FORBIDDEN,
            )

        if not package.is_medical:
            return Response(
                {
                    'detail': (
                        f'Model package "{package.code}" does not work on medical data, and this address answers only '
                        'medical packages.'
                    )
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        if not package.can_be_sold and not api_key.is_test_key:
            return Response(
                {
                    'detail': (
                        f'Model package "{package.code}" is not for sale: no trained, validated model is running for it. '
                        'It can only be tried with a test key (mht_test_).'
                    ),
                    'for_sale': False,
                },
                status=status.HTTP_403_FORBIDDEN,
            )

        payload_data = body.get('payload') or body.get('data') or {}
        if not isinstance(payload_data, dict):
            return Response({'detail': 'Field "payload" must be a JSON object.'}, status=status.HTTP_400_BAD_REQUEST)

        try:
            validated_modality = validate_modality(package.modality)
            if 'modality' in body and body['modality'] is not None:
                requested_modality = validate_modality(body['modality'])
                if requested_modality != validated_modality:
                    raise UnsupportedModalityError(
                        f'Modality "{requested_modality}" does not match package "{package.code}" '
                        f'(expected "{validated_modality}").'
                    )
        except UnsupportedModalityError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        # Before the call is counted, billed or stored. The answer names the readings, never their values.
        try:
            read_readings(validated_modality, payload_data)
        except ReadingsRefused as exc:
            return Response({'detail': str(exc), 'fields': exc.fields}, status=status.HTTP_400_BAD_REQUEST)

        external_study_ref = str(body.get('external_study_ref') or body.get('encounter_id') or '').strip()[:120]
        device = None
        device_id = str(body.get('device_id') or '').strip()
        if device_id:
            device = deployment.devices.filter(device_id=device_id).first()

        billable_units = 0 if api_key.is_test_key else 1
        reservation = None
        if billable_units:
            try:
                reservation = reserve_monthly_quota(deployment, billable_units)
            except LimitBackendUnavailable:
                return Response(
                    {'detail': 'Usage limit check is temporarily unavailable. Please retry shortly.'},
                    status=status.HTTP_503_SERVICE_UNAVAILABLE,
                    headers={'Retry-After': '5'},
                )
            if not reservation.allowed:
                return Response(
                    {
                        'detail': 'Monthly contracted analysis quota reached. Contact Multition Health Tech to upgrade quota.',
                        'monthly_call_quota': deployment.monthly_call_quota,
                        'current_month_usage': reservation.current_usage,
                    },
                    status=status.HTTP_402_PAYMENT_REQUIRED,
                )

        try:
            job = InferenceJob.objects.create(
                deployment=deployment,
                package=package,
                api_key=api_key,
                device=device,
                external_study_ref=external_study_ref,
                modality=package.modality,
                status=InferenceJob.Status.QUEUED,
                billable_units=billable_units,
            )
        except Exception:
            if reservation and reservation.reserved:
                release_monthly_quota(deployment.pk, reservation.units, at=reservation.month_start)
            raise

        run_async = bool(body.get('async', False))
        include_fhir = bool(body.get('include_fhir', True))

        full_report = None
        if run_async:
            queue_inference_job(job, payload_data)
            job.refresh_from_db()
            http_status = status.HTTP_202_ACCEPTED if job.status == InferenceJob.Status.QUEUED else status.HTTP_201_CREATED
        else:
            full_report = execute_inference_job(job, payload_data)
            http_status = status.HTTP_201_CREATED

        log_audit_event(
            action='clinical_inference_executed',
            resource_type='InferenceJob',
            resource_id=str(job.id),
            actor_email=f'apikey:{api_key.key_prefix}',
            request=request,
            metadata={
                'client_code': deployment.client_code,
                'package_code': package.code,
                'reference_code': job.reference_code,
                'status': job.status,
                'risk_tier': job.result['risk_tier'],
                'async': run_async,
            },
        )
        return Response(_serialize_job(job, include_fhir=include_fhir, full_report=full_report), status=http_status)


class InferenceDetailApiView(APIView):
    """Retrieve a tenant-scoped inference job and full report."""

    authentication_classes = []
    permission_classes = [AllowAny]
    schema = None

    def get(self, request, job_id):
        api_key, err = authenticate_tenant_key(request, 'inference:read')
        if err:
            return err

        job = get_object_or_404(
            InferenceJob.objects.select_related('package', 'package__model_version'),
            pk=job_id,
            deployment=api_key.deployment,
        )
        include_fhir = str(request.query_params.get('include_fhir', 'true')).lower() in {'1', 'true', 'yes'}
        return Response(_serialize_job(job, include_fhir=include_fhir))


class InferenceFhirExportApiView(APIView):
    """Return a pure HL7 FHIR R4 DiagnosticReport JSON bundle for EMR/HMIS ingestion."""

    authentication_classes = []
    permission_classes = [AllowAny]
    schema = None

    def get(self, request, job_id):
        api_key, err = authenticate_tenant_key(request, 'fhir:export')
        if err:
            return err

        job = get_object_or_404(InferenceJob, pk=job_id, deployment=api_key.deployment)
        if not job.has_result:
            return _no_result(job)
        return Response(job.labelled_fhir, content_type='application/fhir+json')


class InferenceClinicianFeedbackApiView(APIView):
    """Record clinician agreement, modification, or override for continuous safety & drift auditing."""

    authentication_classes = []
    permission_classes = [AllowAny]
    schema = None

    def post(self, request, job_id):
        api_key, err = authenticate_tenant_key(request, 'inference:run')
        if err:
            return err

        job = get_object_or_404(InferenceJob, pk=job_id, deployment=api_key.deployment)
        if not job.has_result:
            return _no_result(job)
        body = request.data if isinstance(request.data, dict) else {}
        disposition = str(body.get('disposition') or '').strip().lower()
        valid_dispositions = {choice[0] for choice in InferenceJob.ClinicianDisposition.choices} - {'pending'}
        if disposition not in valid_dispositions:
            return Response(
                {'detail': f'disposition must be one of: {", ".join(sorted(valid_dispositions))}.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        job.clinician_disposition = disposition
        job.clinician_notes = str(body.get('notes') or '').strip()[:2000]
        job.reviewed_by_label = str(body.get('clinician_label') or 'Authorized Clinician').strip()[:140]
        job.reviewed_at = timezone.now()
        job.save(update_fields=['clinician_disposition', 'clinician_notes', 'reviewed_by_label', 'reviewed_at'])

        log_audit_event(
            action='inference_clinician_feedback',
            resource_type='InferenceJob',
            resource_id=str(job.id),
            actor_email=f'apikey:{api_key.key_prefix}',
            request=request,
            metadata={
                'client_code': api_key.deployment.client_code,
                'reference_code': job.reference_code,
                'disposition': disposition,
            },
        )
        return Response(
            {
                'job_id': str(job.id),
                'reference_code': job.reference_code,
                'clinician_disposition': job.clinician_disposition,
                'reviewed_by_label': job.reviewed_by_label,
                'reviewed_at': job.reviewed_at.isoformat(),
            }
        )


class LicenseVerifyApiView(APIView):
    """
    POST /api/v1/deployments/licenses/verify/
    Online verification endpoint for on-premise hospital Docker appliances & OEM medical hardware.
    Validates cryptographic signature, contract status, expiry, revocation, and hardware binding.

    Anyone can call this, and a license number can be guessed. Without the signature from the license file
    the answer is only whether the license is valid.
    """

    authentication_classes = []
    permission_classes = [AllowAny]
    schema = None

    def post(self, request):
        body = request.data if isinstance(request.data, dict) else {}
        license_key = str(body.get('license_key') or '').strip()
        hardware_fp = str(body.get('hardware_fingerprint') or '').strip()
        provided_sig = str(body.get('signature_hex') or '').strip().lower()

        if not license_key:
            return Response({'valid': False, 'detail': 'license_key is required.'}, status=status.HTTP_400_BAD_REQUEST)

        cert = (
            ModelLicenseCertificate.objects.select_related('deployment', 'package', 'package__model_version')
            .filter(license_key=license_key)
            .first()
        )
        if not cert:
            return Response({'valid': False, 'detail': 'License certificate not found.'}, status=status.HTTP_404_NOT_FOUND)

        if provided_sig and not hmac.compare_digest(provided_sig.encode(), cert.signature_hex.lower().encode()):
            return Response(
                {'valid': False, 'detail': 'Provided signature does not match authoritative Multition certificate.'},
                status=status.HTTP_403_FORBIDDEN,
            )

        is_valid, reason = cert.check_entitlement(hardware_fingerprint=hardware_fp)
        http_status = status.HTTP_200_OK if is_valid else status.HTTP_403_FORBIDDEN
        if not provided_sig:
            verdict = 'License is valid.' if is_valid else 'License is not valid.'
            return Response(
                {'valid': is_valid, 'detail': f'{verdict} Send signature_hex from the license file for details.'},
                status=http_status,
            )
        return Response(
            {
                'valid': is_valid,
                'detail': reason,
                'license_key': cert.license_key,
                'license_type': cert.license_type,
                'package_code': cert.package.code,
                'model_reference': cert.package.model_ref_label,
                'artifact_sha256': cert.package.artifact_sha256,
                'offline_grace_days': cert.offline_grace_days,
                'expires_at': cert.expires_at.isoformat() if cert.expires_at else 'PERPETUAL',
                'checked_at': timezone.now().isoformat(),
            },
            status=http_status,
        )


RUN_COUNT_FIELD = 'offline_inferences_since_last_sync'
MAX_RUNS_PER_HEARTBEAT = 10_000_000
MAX_TOTAL_RUNS = 2_147_483_647  # the largest value of the database column


def _read_run_count(raw) -> int | None:
    """The runs since the last sync, 0 when the field was not sent, or None when it cannot be right."""
    if raw is None:
        return 0
    number = finite_number(raw)
    if number is None or number != int(number) or not 0 <= number <= MAX_RUNS_PER_HEARTBEAT:
        return None
    return int(number)


def _run_count_refused(detail: str) -> Response:
    return Response({'detail': detail, 'fields': [RUN_COUNT_FIELD]}, status=status.HTTP_400_BAD_REQUEST)


class DeviceHeartbeatApiView(APIView):
    """
    POST /api/v1/deployments/devices/heartbeat/
    Medical hardware & on-prem edge node heartbeat: syncs offline inference counts for OEM
    metering/auditing, validates hardware license status, and announces model updates.
    """

    authentication_classes = []
    permission_classes = [AllowAny]
    schema = None

    def post(self, request):
        api_key, err = authenticate_tenant_key(request, 'device:heartbeat')
        if err:
            return err

        deployment = api_key.deployment
        body = request.data if isinstance(request.data, dict) else {}
        device_id = str(body.get('device_id') or '').strip()
        hardware_fp = str(body.get('hardware_fingerprint') or '').strip()
        if not device_id or not hardware_fp:
            return Response(
                {'detail': 'device_id and hardware_fingerprint are required.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        # Read before the device is created or changed. Invoices use this count, so it is never guessed.
        delta_inferences = _read_run_count(body.get(RUN_COUNT_FIELD))
        if delta_inferences is None:
            return _run_count_refused(f'{RUN_COUNT_FIELD} must be a whole number from 0 to {MAX_RUNS_PER_HEARTBEAT}.')

        device = RegisteredEdgeDevice.objects.filter(device_id=device_id, deployment=deployment).first()
        if not device:
            if deployment.devices.count() >= deployment.max_registered_devices:
                return Response(
                    {'detail': f'Maximum registered hardware device limit ({deployment.max_registered_devices}) reached.'},
                    status=status.HTTP_403_FORBIDDEN,
                )
            try:
                with transaction.atomic():
                    device = RegisteredEdgeDevice.objects.create(
                        device_id=device_id,
                        deployment=deployment,
                        device_name=str(body.get('device_name') or device_id)[:160],
                        device_category=str(
                            body.get('device_category') or RegisteredEdgeDevice.DeviceCategory.HOSPITAL_EDGE_BOX
                        ),
                        hardware_fingerprint=hardware_fp[:128],
                        runtime_target=str(body.get('runtime_target') or 'onnx_edge')[:40],
                        firmware_version=str(body.get('firmware_version') or '1.0.0')[:48],
                        installed_model_version=str(body.get('installed_model_version') or '')[:64],
                        status=RegisteredEdgeDevice.Status.ACTIVE,
                        last_heartbeat_at=timezone.now(),
                    )
            except (IntegrityError, DataError):
                # Another client may own this device_id. The caller gets the same answer as for a value that is
                # too long, and only our audit log says more.
                log_audit_event(
                    action='edge_device_registration_refused',
                    resource_type='ClientDeployment',
                    resource_id=str(deployment.id),
                    actor_email=f'apikey:{api_key.key_prefix}',
                    outcome=AuditEvent.Outcome.DENIED,
                    request=request,
                    metadata={'client_code': deployment.client_code, 'device_id': device_id[:48]},
                )
                return Response(
                    {'detail': 'This device could not be registered. Check the values sent, or contact Multition support.'},
                    status=status.HTTP_400_BAD_REQUEST,
                )
        else:
            if device.status == RegisteredEdgeDevice.Status.QUARANTINED:
                return Response(
                    {'detail': 'Device is quarantined by Multition Security Operations.', 'status': 'quarantined'},
                    status=status.HTTP_403_FORBIDDEN,
                )
            if device.status == RegisteredEdgeDevice.Status.DECOMMISSIONED:
                return Response(
                    {'detail': 'Device is decommissioned. Contact Multition support to use it again.', 'status': 'decommissioned'},
                    status=status.HTTP_403_FORBIDDEN,
                )
            if device.hardware_fingerprint and device.hardware_fingerprint != hardware_fp:
                return Response(
                    {'detail': 'Hardware fingerprint mismatch detected for registered device.'},
                    status=status.HTTP_403_FORBIDDEN,
                )

        if device.local_inference_count + delta_inferences > MAX_TOTAL_RUNS:
            return _run_count_refused(f'{RUN_COUNT_FIELD} makes the total for this device too large. Contact Multition support.')

        device.last_heartbeat_at = timezone.now()
        device.status = RegisteredEdgeDevice.Status.ACTIVE
        # Added in the database, so two heartbeats at the same moment are both counted.
        RegisteredEdgeDevice.objects.filter(pk=device.pk).update(
            local_inference_count=Least(F('local_inference_count'), Value(MAX_TOTAL_RUNS - delta_inferences)) + delta_inferences
        )
        device.refresh_from_db(fields=['local_inference_count'])
        if body.get('firmware_version'):
            device.firmware_version = str(body['firmware_version'])[:48]
        if body.get('installed_model_version'):
            device.installed_model_version = str(body['installed_model_version'])[:64]
        device.save(
            update_fields=[
                'last_heartbeat_at',
                'status',
                'firmware_version',
                'installed_model_version',
            ]
        )

        license_status = 'valid'
        if device.license_certificate:
            ok, reason = device.license_certificate.check_entitlement(hardware_fingerprint=hardware_fp)
            license_status = 'valid' if ok else f'invalid: {reason}'

        latest_packages = [
            {'code': p.code, 'release_tag': p.release_tag, 'artifact_sha256': p.artifact_sha256}
            for p in deployment.licensed_packages.filter(is_active=True)
        ]

        return Response(
            {
                'device_id': device.device_id,
                'status': device.status,
                'license_status': license_status,
                'cumulative_local_inferences': device.local_inference_count,
                'licensed_releases': latest_packages,
                'server_time': timezone.now().isoformat(),
            }
        )
