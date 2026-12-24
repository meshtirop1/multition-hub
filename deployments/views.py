"""
Internal Workspace Views for Multition Clinical AI Model Distribution, Licensing & Hardware Fleet.
Mounted at /workspace/deployments/.
"""

from __future__ import annotations

import json
from datetime import timedelta
from decimal import Decimal

from cryptography.exceptions import InvalidTag
from django.conf import settings
from django.contrib import messages
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Count, IntegerField, OuterRef, Q, Subquery, Sum
from django.db.models.functions import Coalesce
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from accounts.audit import log_audit_event
from accounts.models import AuditEvent
from accounts.permissions import enforce_workspace_permission, require_workspace_permission
from deployments.engine import (
    ANALYSIS_PAUSED_MESSAGE,
    OLD_RESULT_NOTICE,
    UnsupportedModalityError,
    validate_modality,
)
from deployments.forms import (
    ClientDeploymentForm,
    IssueApiKeyForm,
    IssueLicenseForm,
    RegisterDeviceForm,
)
from deployments.licensing import LicenseSigningUnavailable, get_license_public_key_hex
from deployments.limits import (
    DEFAULT_SANDBOX_RATE_LIMIT_PER_MINUTE,
    LimitBackendUnavailable,
    reserve_rate_limit,
)
from deployments.models import (
    ClientDeployment,
    DeploymentApiKey,
    InferenceJob,
    ModelLicenseCertificate,
    ModelPackage,
    RegisteredEdgeDevice,
)
from deployments.readings import ReadingsRefused, read_readings
from deployments.tasks import execute_inference_job
from multition.query_values import sent_object_or_404

DEPLOYMENTS_PER_PAGE = 20
INVOICES_PER_PAGE = 20


def _deployment_count_subquery(model):
    return Coalesce(
        Subquery(
            model.objects.filter(deployment_id=OuterRef('pk'))
            .order_by()
            .values('deployment_id')
            .annotate(total=Count('pk'))
            .values('total')[:1],
            output_field=IntegerField(),
        ),
        0,
    )

SANDBOX_PRESETS = {
    'ecg_biosignal': {
        'label': 'CardioAI - ECG Rhythm & Interval Analysis',
        'package_code': 'PKG-CARDIO-ECG-01',
        'sample_payload': {
            'heart_rate_bpm': 124,
            'rr_intervals_ms': [470, 610, 445, 705, 520, 635],
            'pr_interval_ms': 168,
            'qrs_duration_ms': 92,
            'qtc_ms': 482,
            'st_deviation_mm': 1.2,
            'irregular_rhythm': True,
        },
    },
    'glycemic_metabolic': {
        'label': 'MetabolicAI - Blood Sugar / CGM & Cardiometabolic Risk',
        'package_code': 'PKG-METABOLIC-CGM-01',
        'sample_payload': {
            'unit': 'mmol/L',
            'fasting_glucose_mmol': 7.4,
            'hba1c_pct': 7.8,
            'glucose_readings_24h': [3.3, 3.7, 6.4, 12.2, 9.8, 7.5, 13.1, 8.9, 5.2],
            'resting_hr_bpm': 92,
            'systolic_bp_mmhg': 142,
            'bmi': 30.8,
        },
    },
    'chest_xray_dicom': {
        'label': 'VisionAI - Chest X-Ray & Medical Scan Triage',
        'package_code': 'PKG-VISION-CXR-01',
        'sample_payload': {
            'scan_type': 'Chest X-Ray (PA)',
            'cardiothoracic_ratio': 0.57,
            'pulmonary_opacity_score': 0.68,
            'pleural_effusion_score': 0.45,
            'pneumothorax_score': 0.06,
            'suspicious_nodule_mm': 8.5,
            'image_quality_snr_db': 27.5,
        },
    },
    'clinical_lab_panel': {
        'label': 'Multi-Factor Clinical Lab & Organ Risk Panel',
        'package_code': 'PKG-LAB-RISK-01',
        'sample_payload': {
            'egfr_ml_min': 52.0,
            'ldl_mmol_l': 4.4,
            'crp_mg_l': 24.5,
            'hba1c_pct': 7.1,
            'spo2_pct': 94.0,
            'systolic_bp_mmhg': 152.0,
        },
    },
}


def _refuse_json_constant(name: str):
    raise ValueError('NaN and Infinity are not valid JSON.')


@require_workspace_permission('can_access_research')
def deployments_hub_view(request):
    """Commercial AI Model Distribution, Hospital Licensing, API Metering & Hardware Fleet Hub."""
    if request.method == 'POST':
        form = ClientDeploymentForm(request.POST)
        if form.is_valid():
            dep = form.save(commit=False)
            dep.created_by = request.user
            dep.save()
            form.save_m2m()
            log_audit_event(
                action='client_deployment_created',
                resource_type='ClientDeployment',
                resource_id=str(dep.id),
                request=request,
                metadata={
                    'client_code': dep.client_code,
                    'delivery_mode': dep.delivery_mode,
                    'commercial_model': dep.commercial_model,
                    'input_retention_until': str(dep.input_retention_until or ''),
                },
            )
            messages.success(request, f'Onboarded client deployment {dep.client_code} ({dep.organization_name}).')
            return redirect('deployments:client_detail', pk=dep.pk)
        messages.error(request, 'Please correct the errors in the client onboarding form.')
    else:
        form = ClientDeploymentForm()

    packages = list(ModelPackage.objects.filter(is_active=True).select_related('model_version', 'division'))
    clients_qs = (
        ClientDeployment.objects.annotate(
            api_keys_count=_deployment_count_subquery(DeploymentApiKey),
            licenses_count=_deployment_count_subquery(ModelLicenseCertificate),
            devices_count=_deployment_count_subquery(RegisteredEdgeDevice),
        )
        .order_by('-updated_at', 'pk')
    )
    clients_page = Paginator(clients_qs, DEPLOYMENTS_PER_PAGE).get_page(request.GET.get('page'))
    recent_jobs = InferenceJob.objects.select_related('deployment', 'package')[:15]
    devices = RegisteredEdgeDevice.objects.select_related('deployment')[:12]

    # Contract values count as income only where the client holds a package that may be sold.
    sellable_ids = [pkg.pk for pkg in packages if pkg.can_be_sold]
    if sellable_ids:
        paying_totals = (
            ClientDeployment.objects.exclude(
                commercial_model=ClientDeployment.CommercialModel.PILOT_TRIAL
            )
            .filter(
                pk__in=ClientDeployment.objects.filter(licensed_packages__in=sellable_ids).values('pk')
            )
            .aggregate(
                mrr_total=Coalesce(
                    Sum('monthly_contract_value_usd', filter=Q(status=ClientDeployment.Status.ACTIVE)),
                    Decimal('0.00'),
                ),
                perpetual_total=Coalesce(Sum('one_time_purchase_usd'), Decimal('0.00')),
            )
        )
        mrr_total = paying_totals['mrr_total']
        perpetual_total = paying_totals['perpetual_total']
    else:
        mrr_total = Decimal('0.00')
        perpetual_total = Decimal('0.00')
    device_stats = RegisteredEdgeDevice.objects.aggregate(
        enrolled_devices=Count('pk'),
        local_hw_inferences=Coalesce(Sum('local_inference_count'), 0),
    )

    return render(
        request,
        'deployments/hub.html',
        {
            'packages': packages,
            'clients': clients_page,
            'page_obj': clients_page,
            'recent_jobs': recent_jobs,
            'devices': devices,
            'form': form,
            'stats': {
                'active_clients': ClientDeployment.objects.filter(status=ClientDeployment.Status.ACTIVE).count(),
                'packages_count': len(packages),
                'active_licenses': ModelLicenseCertificate.objects.filter(revoked_at__isnull=True).count(),
                'enrolled_devices': device_stats['enrolled_devices'],
                'cloud_inferences': InferenceJob.objects.count(),
                'edge_inferences': device_stats['local_hw_inferences'],
                'mrr_usd': mrr_total,
                'perpetual_usd': perpetual_total,
            },
        },
    )


@require_workspace_permission('can_access_research')
def client_detail_view(request, pk):
    """Manage a hospital, app builder, or hardware OEM's API keys, signed licenses, devices, and reports."""
    deployment = get_object_or_404(
        ClientDeployment.objects.prefetch_related(
            'licensed_packages__model_version',
            'api_keys',
            'licenses__package',
            'devices',
        ),
        pk=pk,
    )
    newly_issued_key = request.session.pop(f'new_api_key_{deployment.pk}', None)

    key_form = IssueApiKeyForm()
    license_form = IssueLicenseForm()
    active_licensed_pks = [pkg.pk for pkg in deployment.licensed_packages.all() if pkg.is_active]
    license_form.fields['package'].queryset = (
        ModelPackage.objects.medical().filter(pk__in=active_licensed_pks)
        if active_licensed_pks
        else ModelPackage.objects.medical().filter(is_active=True)
    ).select_related('model_version')
    active_licenses_qs = deployment.licenses.filter(revoked_at__isnull=True).select_related('package', 'deployment')
    device_form = RegisterDeviceForm()
    device_form.fields['license_certificate'].queryset = active_licenses_qs

    if request.method == 'POST':
        action = request.POST.get('action')
        if action == 'issue_key':
            key_form = IssueApiKeyForm(request.POST)
            if key_form.is_valid():
                cd = key_form.cleaned_data
                key_obj, raw_secret = DeploymentApiKey.issue_key(
                    deployment=deployment,
                    name=cd['name'],
                    environment=cd['environment'],
                    rate_limit_per_minute=cd['rate_limit_per_minute'],
                    expires_days=cd['expires_days'],
                    created_by=request.user,
                )
                request.session[f'new_api_key_{deployment.pk}'] = raw_secret
                log_audit_event(
                    action='deployment_api_key_issued',
                    resource_type='DeploymentApiKey',
                    resource_id=str(key_obj.id),
                    request=request,
                    metadata={'client_code': deployment.client_code, 'key_prefix': key_obj.key_prefix},
                )
                messages.success(request, f'Issued new API key "{key_obj.name}". Copy it now because it will not be shown again.')
                return redirect('deployments:client_detail', pk=deployment.pk)

        elif action == 'issue_license':
            license_form = IssueLicenseForm(request.POST)
            license_form.fields['package'].queryset = ModelPackage.objects.medical().filter(is_active=True).select_related('model_version')
            if license_form.is_valid():
                cd = license_form.cleaned_data
                expires_at = None
                if cd['license_type'] != ModelLicenseCertificate.LicenseType.BUY_PERPETUAL and cd['valid_days']:
                    expires_at = timezone.now() + timedelta(days=cd['valid_days'])
                cert = ModelLicenseCertificate(
                    deployment=deployment,
                    package=cd['package'],
                    license_type=cd['license_type'],
                    hardware_binding=cd['hardware_binding'].strip(),
                    max_seats_or_devices=cd['max_seats_or_devices'],
                    offline_grace_days=cd['offline_grace_days'],
                    expires_at=expires_at,
                    issued_by=request.user,
                )
                try:
                    cert.sign_and_save()
                except LicenseSigningUnavailable:
                    messages.error(
                        request,
                        'No license was issued because the license signing key is not set up on this server. '
                        'Ask the server administrator to set MULTITION_LICENSE_PRIVATE_KEY, then try again.',
                    )
                    return redirect('deployments:client_detail', pk=deployment.pk)
                if not deployment.licensed_packages.filter(pk=cd['package'].pk).exists():
                    deployment.licensed_packages.add(cd['package'])
                log_audit_event(
                    action='model_license_certificate_issued',
                    resource_type='ModelLicenseCertificate',
                    resource_id=str(cert.id),
                    request=request,
                    metadata={'license_key': cert.license_key, 'package_code': cert.package.code, 'license_type': cert.license_type},
                )
                messages.success(request, f'Signed portable license {cert.license_key} issued for {cert.package.code}.')
                return redirect('deployments:client_detail', pk=deployment.pk)
            messages.error(request, 'The licence was not issued. Please correct the errors in the licence form.')

        elif action == 'register_device':
            device_form = RegisterDeviceForm(request.POST)
            device_form.fields['license_certificate'].queryset = active_licenses_qs
            if device_form.is_valid():
                device = device_form.save(commit=False)
                device.deployment = deployment
                device.last_heartbeat_at = timezone.now()
                device.save()
                log_audit_event(
                    action='edge_device_registered',
                    resource_type='RegisteredEdgeDevice',
                    resource_id=str(device.id),
                    request=request,
                    metadata={'device_id': device.device_id, 'client_code': deployment.client_code},
                )
                messages.success(request, f'Registered medical hardware device {device.device_id}.')
                return redirect('deployments:client_detail', pk=deployment.pk)

    month_usage = deployment.current_month_usage()
    quota_pct = 0
    if deployment.monthly_call_quota > 0:
        quota_pct = min(100, int((month_usage / deployment.monthly_call_quota) * 100))

    return render(
        request,
        'deployments/client_detail.html',
        {
            'deployment': deployment,
            'newly_issued_key': newly_issued_key,
            'key_form': key_form,
            'license_form': license_form,
            'device_form': device_form,
            'recent_jobs': deployment.inference_jobs.select_related('package')[:15],
            'month_usage': month_usage,
            'quota_pct': quota_pct,
            'license_public_key': get_license_public_key_hex(),
        },
    )


@require_POST
@require_workspace_permission('can_access_research')
def revoke_api_key_view(request, pk):
    key = get_object_or_404(DeploymentApiKey, pk=pk)
    key.is_active = False
    key.save(update_fields=['is_active'])
    log_audit_event(
        action='deployment_api_key_revoked',
        resource_type='DeploymentApiKey',
        resource_id=str(key.id),
        request=request,
        metadata={'key_prefix': key.key_prefix, 'client_code': key.deployment.client_code},
    )
    messages.warning(request, f'Revoked API key {key.key_prefix}...')
    return redirect('deployments:client_detail', pk=key.deployment_id)


@require_POST
@require_workspace_permission('can_access_research')
def revoke_license_view(request, pk):
    cert = get_object_or_404(ModelLicenseCertificate, pk=pk)
    cert.revoked_at = timezone.now()
    cert.revocation_reason = (request.POST.get('reason') or 'Revoked by Multition Operations')[:220]
    cert.save(update_fields=['revoked_at', 'revocation_reason'])
    log_audit_event(
        action='model_license_revoked',
        resource_type='ModelLicenseCertificate',
        resource_id=str(cert.id),
        request=request,
        metadata={'license_key': cert.license_key, 'reason': cert.revocation_reason},
    )
    messages.warning(request, f'Revoked license certificate {cert.license_key}.')
    return redirect('deployments:client_detail', pk=cert.deployment_id)


@require_workspace_permission('can_access_research')
def license_download_view(request, pk):
    """Export cryptographically signed portable license certificate (.json) for hospital Docker or OEM hardware."""
    cert = get_object_or_404(ModelLicenseCertificate.objects.select_related('deployment', 'package'), pk=pk)
    response = JsonResponse(cert.export_portable_bundle(), json_dumps_params={'indent': 2})
    response['Content-Disposition'] = f'attachment; filename="{cert.license_key}.json"'
    return response


@require_workspace_permission('can_access_research')
def inference_sandbox_view(request):
    """Interactive Multi-Modality Clinical Analysis & HL7 FHIR R4 Sandbox for ECG, Blood Sugar, X-Ray, and Labs."""
    packages = ModelPackage.objects.medical().filter(is_active=True).select_related('model_version')
    clients = ClientDeployment.objects.filter(status=ClientDeployment.Status.ACTIVE)
    selected_modality = request.GET.get('modality') or 'ecg_biosignal'
    if selected_modality not in SANDBOX_PRESETS:
        selected_modality = 'ecg_biosignal'

    job = None
    report = fhir = None
    payload_text = json.dumps(SANDBOX_PRESETS[selected_modality]['sample_payload'], indent=2)
    selected_package = packages.filter(modality=selected_modality).first() or packages.first()
    selected_client = clients.first()

    response_status = 200
    paused = '' if settings.CLINICAL_ANALYSIS_ENABLED else ANALYSIS_PAUSED_MESSAGE
    if request.method == 'POST' and paused:
        response_status = 503
    elif request.method == 'POST':
        package_id = request.POST.get('package_id')
        client_id = request.POST.get('client_id')
        external_ref = (request.POST.get('external_study_ref') or 'SANDBOX-DEMO-001').strip()[:120]
        payload_text = request.POST.get('payload_json') or '{}'
        selected_package = sent_object_or_404(ModelPackage, package_id)
        selected_client = sent_object_or_404(ClientDeployment, client_id)
        selected_modality = selected_package.modality

        sandbox_limit = getattr(settings, 'DEPLOYMENT_SANDBOX_RATE_LIMIT_PER_MINUTE', DEFAULT_SANDBOX_RATE_LIMIT_PER_MINUTE)
        try:
            allowed = reserve_rate_limit(f'sandbox:{request.user.pk}', sandbox_limit)
        except LimitBackendUnavailable:
            messages.error(request, 'The sandbox rate limit check is temporarily unavailable. Please try again shortly.')
            response_status = 503
            allowed = False
        else:
            if not allowed:
                messages.error(request, 'Too many sandbox runs in one minute. Wait a moment and try again.')
                response_status = 429

        if allowed:
            try:
                validate_modality(selected_package.modality)
            except UnsupportedModalityError as exc:
                messages.error(request, str(exc))
                response_status = 400
            else:
                try:
                    parsed_payload = json.loads(payload_text, parse_constant=_refuse_json_constant)
                    if not isinstance(parsed_payload, dict):
                        raise ValueError('Payload must be a JSON object.')
                    read_readings(selected_package.modality, parsed_payload)
                except ReadingsRefused as exc:
                    messages.error(request, str(exc))
                    response_status = 400
                except (ValueError, RecursionError):
                    # Messages are kept in the session, so never repeat what was submitted.
                    messages.error(request, 'The data must be a valid JSON object. Check it and run it again.')
                else:
                    job = InferenceJob.objects.create(
                        deployment=selected_client,
                        package=selected_package,
                        external_study_ref=external_ref,
                        modality=selected_package.modality,
                        billable_units=0,
                    )
                    full_report = execute_inference_job(job, parsed_payload)
                    if full_report:
                        report, fhir = full_report
                        messages.success(request, f'Generated clinical report {job.reference_code} ({job.risk_tier.upper()} risk, {job.latency_ms} ms).')
                    else:
                        messages.error(request, f'The analysis {job.reference_code} could not be completed.')

    return render(
        request,
        'deployments/sandbox.html',
        {
            'packages': packages,
            'clients': clients,
            'presets': SANDBOX_PRESETS,
            'selected_modality': selected_modality,
            'selected_package': selected_package,
            'selected_client': selected_client,
            'payload_text': payload_text,
            'job': job if report else None,
            'report': report,
            'paused': paused,
            'fhir_pretty': json.dumps(fhir, indent=2) if fhir else '',
        },
        status=response_status,
    )


def _open_retained_input(request, job) -> tuple[str, str]:
    """Return (kept input, note), one of them empty. Every attempt is audited, without the input itself."""
    pretty = note = ''
    try:
        pretty = json.dumps(job.read_retained_input(), indent=2)
    except (InvalidTag, ValueError):
        note = (
            'The kept data cannot be opened. The encryption key may have changed or the stored copy is damaged. '
            'Tell the server administrator.'
        )
    log_audit_event(
        action='inference_retained_input_viewed',
        resource_type='InferenceJob',
        resource_id=str(job.id),
        outcome=AuditEvent.Outcome.FAILURE if note else AuditEvent.Outcome.SUCCESS,
        request=request,
        metadata={'client_code': job.deployment.client_code, 'reference_code': job.reference_code},
    )
    return pretty, note


@require_workspace_permission('can_access_research')
def inference_report_detail_view(request, pk):
    """Detailed clinical report, multi-factor attribution breakdown, and HL7 FHIR R4 bundle viewer."""
    job = get_object_or_404(InferenceJob.objects.select_related('deployment', 'package', 'device'), pk=pk)
    input_pretty = input_note = ''
    if job.has_retained_input:
        if request.user.has_workspace_permission('can_access_restricted_documents'):
            input_pretty, input_note = _open_retained_input(request, job)
        else:
            input_note = (
                'This client asked us to keep submitted data. Your role can read the report, but not that data.'
            )
    return render(
        request,
        'deployments/report_detail.html',
        {
            'job': job,
            'fhir_pretty': json.dumps(job.labelled_fhir, indent=2),
            'input_pretty': input_pretty,
            'input_note': input_note,
            'notice': OLD_RESULT_NOTICE if job.has_result and not settings.CLINICAL_ANALYSIS_ENABLED else '',
        },
    )


def _month_from_form(request) -> tuple[int | None, int | None]:
    """The chosen month ("2026-11"), or nothing for the last month that is over."""
    from deployments.billing import BillingRefused

    value = request.POST.get('month', '').strip()
    if not value:
        return None, None
    year, _, month = value.partition('-')
    if not (year.isdecimal() and month.isdecimal()):
        raise BillingRefused('Choose a month from the list.')
    return int(year), int(month)


def _bill_all_clients(request, currency) -> None:
    from deployments.monthly_billing import run_monthly_billing

    year, month = _month_from_form(request)
    run = run_monthly_billing(year=year, month=month, currency=currency, created_by=request.user, request=request)
    messages.success(
        request,
        f'{run.month}: {len(run.created)} new invoice(s), {len(run.already_made)} made before. '
        'Paying clients with no package for sale were skipped.',
    )
    if run.failed:
        messages.error(request, f'{len(run.failed)} client(s) could not be billed. See "Last monthly run" for the reasons.')


@require_workspace_permission('can_access_research')
def billing_hub_view(request):
    """Automated hospital, app, and OEM billing ledger with monthly invoice generation and settlement."""
    from deployments.billing import BillingRefused, bill_client, resolve_billing_period
    from deployments.models import DeploymentInvoice
    from deployments.monthly_billing import last_run, missing_calls, months_to_choose

    if request.method == 'POST':
        action = request.POST.get('action')
        currency = request.POST.get('currency') or DeploymentInvoice.Currency.USD
        try:
            if action == 'generate_all':
                _bill_all_clients(request, currency)
            elif action == 'generate_single':
                dep = sent_object_or_404(ClientDeployment, request.POST.get('client_id'))
                start, end = resolve_billing_period(*_month_from_form(request))
                billed = bill_client(
                    dep, period_start=start, period_end=end, currency=currency, created_by=request.user
                )
                inv = billed.invoice
                if missing := missing_calls(billed):
                    messages.warning(request, missing)
                messages.success(request, f'Invoice {inv.invoice_number} for {start:%B %Y} ready for {dep.organization_name}.')
                return redirect('deployments:invoice_detail', pk=inv.pk)
        except BillingRefused as exc:
            messages.error(request, str(exc))
        return redirect('deployments:billing_hub')

    invoices_qs = DeploymentInvoice.objects.select_related('deployment').order_by('-issued_at', '-created_at', 'pk')
    invoices_page = Paginator(invoices_qs, INVOICES_PER_PAGE).get_page(request.GET.get('page'))
    # Clients who left are listed too: their last month is billed after they are gone.
    clients = ClientDeployment.objects.exclude(status=ClientDeployment.Status.PENDING_REVIEW).only(
        'id', 'client_code', 'status'
    ).order_by('client_code')
    open_statuses = [DeploymentInvoice.Status.ISSUED, DeploymentInvoice.Status.OVERDUE]
    invoice_stats = DeploymentInvoice.objects.aggregate(
        total_invoices=Count('pk'),
        paid_count=Count('pk', filter=Q(status=DeploymentInvoice.Status.PAID)),
        open_count=Count('pk', filter=Q(status__in=open_statuses)),
        paid_usd=Coalesce(Sum('total_usd', filter=Q(status=DeploymentInvoice.Status.PAID)), Decimal('0.00')),
        outstanding_usd=Coalesce(Sum('total_usd', filter=Q(status__in=open_statuses)), Decimal('0.00')),
    )

    return render(
        request,
        'deployments/billing.html',
        {
            'invoices': invoices_page,
            'page_obj': invoices_page,
            'clients': clients,
            'stats': invoice_stats,
            'months': months_to_choose(),
            'last_run': last_run(),
        },
    )


@require_workspace_permission('can_access_research')
def invoice_detail_view(request, pk):
    """View itemized deployment invoice and verify SHA-256 receipt hash. Finance staff can settle or void it."""
    from deployments.billing import CLOSED_STATUSES, mark_invoice_paid, void_invoice
    from deployments.models import DeploymentInvoice

    invoice = get_object_or_404(
        DeploymentInvoice.objects.select_related('deployment').prefetch_related('line_items'),
        pk=pk,
    )
    if request.method == 'POST':
        enforce_workspace_permission(request, 'can_access_finance', resource_type='finance')
        action = request.POST.get('action')
        if action == 'mark_paid':
            ref = (request.POST.get('payment_reference') or f'MANUAL-{invoice.invoice_number}').strip()
            method = (request.POST.get('payment_method') or 'wire_eft').strip()
            with transaction.atomic():
                # Locked, so that an online payment that arrives now is not written over.
                invoice = DeploymentInvoice.objects.select_for_update(of=('self',)).select_related('deployment').get(pk=pk)
                if invoice.status in CLOSED_STATUSES:
                    messages.error(request, f'Invoice {invoice.invoice_number} is already {invoice.get_status_display()}.')
                    return redirect('deployments:invoice_detail', pk=invoice.pk)
                mark_invoice_paid(
                    invoice,
                    payment_reference=ref,
                    payment_method=method,
                    actor=request.user,
                    request=request,
                )
            messages.success(request, f'Invoice {invoice.invoice_number} marked as PAID ({method}).')
            return redirect('deployments:invoice_detail', pk=invoice.pk)
        if action == 'void_invoice' and void_invoice(invoice, actor=request.user, request=request):
            messages.warning(request, f'Invoice {invoice.invoice_number} voided.')
            return redirect('deployments:billing_hub')

    return render(
        request,
        'deployments/invoice_detail.html',
        {'invoice': invoice, 'can_settle': request.user.has_workspace_permission('can_access_finance')},
    )


@require_workspace_permission('can_access_research')
def invoice_receipt_json_view(request, pk):
    """Download machine-readable JSON billing receipt with SHA-256 integrity hash."""
    from deployments.models import DeploymentInvoice

    invoice = get_object_or_404(
        DeploymentInvoice.objects.select_related('deployment').prefetch_related('line_items'),
        pk=pk,
    )
    response = JsonResponse(invoice.export_receipt_dict(), json_dumps_params={'indent': 2})
    response['Content-Disposition'] = f'attachment; filename="{invoice.invoice_number}.json"'
    return response

