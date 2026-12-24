"""
Idempotent demo seed for Multition Clinical AI Model Distribution, Licensing & Hardware OEMs.
"""

from __future__ import annotations

import hashlib
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.utils import timezone

from deployments.licensing import LicenseSigningUnavailable
from deployments.models import (
    ClientDeployment,
    DeploymentApiKey,
    InferenceJob,
    ModelLicenseCertificate,
    ModelPackage,
    RegisteredEdgeDevice,
)
from deployments.tasks import execute_inference_job
from divisions.models import Division
from research.models import ModelVersion, PartnerOrganization


def _sign_if_possible(cert: ModelLicenseCertificate) -> None:
    """Without a license key the sample stays unsigned, which reads as needing reissue."""
    try:
        cert.sign_and_save()
    except LicenseSigningUnavailable:
        pass


def seed_deployments_demo() -> dict[str, int]:
    """Seed 4 commercial AI model packages, 3 multi-model client deployments, signed licenses, hardware & sample jobs."""
    cardio_mv = ModelVersion.objects.filter(model_id__icontains='cardio').first()
    any_mv = cardio_mv or ModelVersion.objects.first()

    package_specs = [
        {
            'code': 'PKG-CARDIO-ECG-01',
            'slug': 'multition-cardioai-ecg',
            'name': 'Multition CardioAI - ECG Rhythm & Interval Analyzer',
            'modality': ModelPackage.Modality.ECG_BIOSIGNAL,
            'model_version': cardio_mv or any_mv,
            'release_tag': '1.0.0-eval',
            'description': (
                'Analyzes 12-lead and single-lead ECG intervals, R-R variability, QTc prolongation, '
                'and ST-segment shifts to produce structured arrhythmia risk reports and HL7 FHIR R4 bundles.'
            ),
            'supported_runtimes': ['cloud_api', 'docker_onprem', 'onnx_edge', 'tflite_mcu'],
            'supported_standards': ['REST/JSON', 'HL7 FHIR R4', 'WFDB / EDF', 'BLE Edge Cart'],
            'artifact_format': ModelPackage.ArtifactFormat.ONNX,
            'artifact_uri': 'oci://registry.multitionhealth.com/models/cardioai-ecg:1.0.0-eval',
            'artifact_sha256': hashlib.sha256(b'PKG-CARDIO-ECG-01:1.0.0-eval').hexdigest(),
            'artifact_size_mb': 34,
            'min_hardware_spec': '2 vCPU / 2 GB RAM or ARM Cortex-A / Edge NPU (>= 1 TOPS)',
            'monthly_rent_usd': Decimal('650.00'),
            'price_per_1k_calls_usd': Decimal('22.00'),
            'perpetual_buy_usd': Decimal('24000.00'),
            'oem_per_device_usd': Decimal('45.00'),
            'regulatory_stage': ModelPackage.RegulatoryStage.PILOT_ONLY,
        },
        {
            'code': 'PKG-METABOLIC-CGM-01',
            'slug': 'multition-metabolicai-glycemic',
            'name': 'Multition MetabolicAI - Blood Sugar, CGM & Cardiometabolic Risk',
            'modality': ModelPackage.Modality.GLYCEMIC_METABOLIC,
            'model_version': any_mv,
            'release_tag': '1.0.0-eval',
            'description': (
                'Evaluates glucometer logs, 24-hour CGM traces, HbA1c, and resting autonomic markers to compute '
                'Time-in-Range, nocturnal hypoglycemia exposure, glycemic variability (%CV), and cardiometabolic risk.'
            ),
            'supported_runtimes': ['cloud_api', 'docker_onprem', 'onnx_edge', 'coreml_mobile'],
            'supported_standards': ['REST/JSON', 'HL7 FHIR R4', 'CGM / Glucometer JSON', 'Mobile SDK'],
            'artifact_format': ModelPackage.ArtifactFormat.ONNX,
            'artifact_uri': 'oci://registry.multitionhealth.com/models/metabolicai-cgm:1.0.0-eval',
            'artifact_sha256': hashlib.sha256(b'PKG-METABOLIC-CGM-01:1.0.0-eval').hexdigest(),
            'artifact_size_mb': 18,
            'min_hardware_spec': '1 vCPU / 1 GB RAM or Smartphone / Glucometer Gateway MCU',
            'monthly_rent_usd': Decimal('420.00'),
            'price_per_1k_calls_usd': Decimal('15.00'),
            'perpetual_buy_usd': Decimal('16500.00'),
            'oem_per_device_usd': Decimal('28.00'),
            'regulatory_stage': ModelPackage.RegulatoryStage.RESEARCH_EVAL,
        },
        {
            'code': 'PKG-VISION-CXR-01',
            'slug': 'multition-visionai-cxr-triage',
            'name': 'Multition VisionAI - Chest X-Ray & Medical Scan Triage',
            'modality': ModelPackage.Modality.CHEST_XRAY_DICOM,
            'model_version': any_mv,
            'release_tag': '0.9.0-eval',
            'description': (
                'Radiographic triage engine scoring cardiothoracic ratio, pulmonary opacities, pleural effusion, '
                'pneumothorax urgency, focal nodules, and acquisition SNR for hospital PACS worklist prioritization.'
            ),
            'supported_runtimes': ['cloud_api', 'docker_onprem', 'tensorrt_jetson'],
            'supported_standards': ['REST/JSON', 'DICOM SR', 'HL7 FHIR R4'],
            'artifact_format': ModelPackage.ArtifactFormat.TENSORRT,
            'artifact_uri': 'oci://registry.multitionhealth.com/models/visionai-cxr:0.9.0-eval',
            'artifact_sha256': hashlib.sha256(b'PKG-VISION-CXR-01:0.9.0-eval').hexdigest(),
            'artifact_size_mb': 185,
            'min_hardware_spec': '4 vCPU / 8 GB RAM + NVIDIA T4 / Jetson Orin Nano (or Cloud GPU)',
            'monthly_rent_usd': Decimal('950.00'),
            'price_per_1k_calls_usd': Decimal('40.00'),
            'perpetual_buy_usd': Decimal('38000.00'),
            'oem_per_device_usd': Decimal('140.00'),
            'regulatory_stage': ModelPackage.RegulatoryStage.RESEARCH_EVAL,
        },
        {
            'code': 'PKG-LAB-RISK-01',
            'slug': 'multition-clinical-multifactor',
            'name': 'Multition Multi-Factor Lab & Organ Risk Stratifier',
            'modality': ModelPackage.Modality.CLINICAL_LAB_PANEL,
            'model_version': any_mv,
            'release_tag': '1.0.0-eval',
            'description': (
                'Combines renal (eGFR), lipid (LDL), inflammatory (CRP), glycemic (HbA1c), and vital signs '
                '(SpO2, blood pressure) into transparent multi-factor clinical risk reports for HMIS and telemedicine apps.'
            ),
            'supported_runtimes': ['cloud_api', 'docker_onprem', 'onnx_edge'],
            'supported_standards': ['REST/JSON', 'HL7 FHIR R4', 'HL7v2 ORU'],
            'artifact_format': ModelPackage.ArtifactFormat.DOCKER_OCI,
            'artifact_uri': 'oci://registry.multitionhealth.com/models/multifactor-lab:1.0.0-eval',
            'artifact_sha256': hashlib.sha256(b'PKG-LAB-RISK-01:1.0.0-eval').hexdigest(),
            'artifact_size_mb': 42,
            'min_hardware_spec': '2 vCPU / 4 GB RAM (standard hospital server or cloud container)',
            'monthly_rent_usd': Decimal('500.00'),
            'price_per_1k_calls_usd': Decimal('18.00'),
            'perpetual_buy_usd': Decimal('20000.00'),
            'oem_per_device_usd': Decimal('55.00'),
            'regulatory_stage': ModelPackage.RegulatoryStage.RESEARCH_EVAL,
        },
    ]

    packages: dict[str, ModelPackage] = {}
    health = Division.objects.get(slug='health')
    for spec in package_specs:
        pkg, _ = ModelPackage.objects.update_or_create(
            code=spec['code'], defaults=spec, create_defaults={**spec, 'division': health}
        )
        packages[pkg.code] = pkg

    partner_org = PartnerOrganization.objects.first()
    today = timezone.localdate()

    # 1. Hospital renting via Multition-Hosted Cloud SaaS (EMR + PACS integration)
    hosp_dep, _ = ClientDeployment.objects.update_or_create(
        client_code='CLI-HOSP-001',
        defaults={
            'organization_name': 'Nairobi Heart & Referral Hospital (Demo)',
            'partner_organization': partner_org,
            'client_type': ClientDeployment.ClientType.HOSPITAL,
            'delivery_mode': ClientDeployment.DeliveryMode.HOSTED_CLOUD,
            'commercial_model': ClientDeployment.CommercialModel.RENT_SUBSCRIPTION,
            'status': ClientDeployment.Status.ACTIVE,
            'monthly_call_quota': 25000,
            'max_registered_devices': 12,
            'monthly_contract_value_usd': Decimal('1600.00'),
            'contact_name': 'Dr. Amina Ochieng (Chief Medical Information Officer)',
            'contact_email': 'cmi@nairobiheart-demo.org',
            'country': 'Kenya',
            'contract_start': today - timedelta(days=30),
            'contract_end': today + timedelta(days=335),
            'notes': 'Hospital HMIS/HL7 FHIR R4 integration for CardioAI ECG & VisionAI Chest X-Ray triage.',
        },
    )
    hosp_dep.licensed_packages.set([packages['PKG-CARDIO-ECG-01'], packages['PKG-VISION-CXR-01'], packages['PKG-LAB-RISK-01']])

    # 2. Health-Tech App Builder renting pay-per-analysis API for blood sugar & diabetes tracking
    app_dep, _ = ClientDeployment.objects.update_or_create(
        client_code='CLI-APP-002',
        defaults={
            'organization_name': 'AfyaTrack Diabetes & Telehealth App (Demo)',
            'client_type': ClientDeployment.ClientType.APP_DEVELOPER,
            'delivery_mode': ClientDeployment.DeliveryMode.HOSTED_CLOUD,
            'commercial_model': ClientDeployment.CommercialModel.RENT_PAY_PER_CALL,
            'status': ClientDeployment.Status.ACTIVE,
            'monthly_call_quota': 50000,
            'max_registered_devices': 5,
            'monthly_contract_value_usd': Decimal('750.00'),
            'contact_name': 'Kevin Mwangi (Lead Mobile Engineer)',
            'contact_email': 'engineering@afyatrack-demo.co.ke',
            'country': 'Kenya',
            'contract_start': today - timedelta(days=14),
            'contract_end': today + timedelta(days=351),
            'notes': 'Mobile diabetes app sending 24-hour glucometer/CGM traces for risk reports and nocturnal hypo flags.',
        },
    )
    app_dep.licensed_packages.set([packages['PKG-METABOLIC-CGM-01'], packages['PKG-LAB-RISK-01']])

    # 3. Medical Hardware OEM buying perpetual / OEM embedded models for portable ECG & X-ray boxes
    oem_dep, _ = ClientDeployment.objects.update_or_create(
        client_code='CLI-OEM-003',
        defaults={
            'organization_name': 'EastMed Portable Diagnostics Hardware OEM (Demo)',
            'client_type': ClientDeployment.ClientType.HARDWARE_OEM,
            'delivery_mode': ClientDeployment.DeliveryMode.OEM_EMBEDDED,
            'commercial_model': ClientDeployment.CommercialModel.BUY_PERPETUAL,
            'status': ClientDeployment.Status.ACTIVE,
            'monthly_call_quota': 0,  # Unlimited offline inferences under perpetual/OEM buy
            'max_registered_devices': 250,
            'one_time_purchase_usd': Decimal('42000.00'),
            'contact_name': 'Grace Wanjiku (VP Embedded Firmware)',
            'contact_email': 'firmware@eastmed-oem-demo.com',
            'country': 'Kenya',
            'contract_start': today - timedelta(days=60),
            'contract_end': None,
            'notes': 'Perpetual ONNX/TensorRT license embedded in rural clinic portable ECG carts & X-ray edge boxes.',
        },
    )
    oem_dep.licensed_packages.set([packages['PKG-CARDIO-ECG-01'], packages['PKG-VISION-CXR-01']])

    # Ensure each demo client has at least one active API key
    for dep, label in [
        (hosp_dep, 'KenyaEMR / FHIR Production Key'),
        (app_dep, 'AfyaTrack Mobile Backend Key'),
        (oem_dep, 'EastMed Fleet Telemetry & Heartbeat Key'),
    ]:
        if not dep.api_keys.exists():
            DeploymentApiKey.issue_key(deployment=dep, name=label, environment='live')

    # Issue signed offline/online license certificates
    oem_cert, created = ModelLicenseCertificate.objects.get_or_create(
        license_key='MHT-LIC-2026-OEMECG01',
        defaults={
            'deployment': oem_dep,
            'package': packages['PKG-CARDIO-ECG-01'],
            'license_type': ModelLicenseCertificate.LicenseType.BUY_PERPETUAL,
            'hardware_binding': 'TPM2-EASTMED-ECG-BOARD-8841A',
            'max_seats_or_devices': 250,
            'offline_grace_days': 365,
            'expires_at': None,
        },
    )
    if created or oem_cert.needs_reissue:
        _sign_if_possible(oem_cert)

    hosp_cert, created_h = ModelLicenseCertificate.objects.get_or_create(
        license_key='MHT-LIC-2026-HOSPXR01',
        defaults={
            'deployment': hosp_dep,
            'package': packages['PKG-VISION-CXR-01'],
            'license_type': ModelLicenseCertificate.LicenseType.RENT_SUBSCRIPTION,
            'hardware_binding': '',
            'max_seats_or_devices': 4,
            'offline_grace_days': 30,
            'expires_at': timezone.now() + timedelta(days=335),
        },
    )
    if created_h or hosp_cert.needs_reissue:
        _sign_if_possible(hosp_cert)

    # Register sample medical hardware devices
    RegisteredEdgeDevice.objects.update_or_create(
        device_id='DEV-ECG-WARD4-01',
        defaults={
            'deployment': oem_dep,
            'license_certificate': oem_cert,
            'device_name': 'EastMed Portable 12-Lead ECG Cart #01',
            'device_category': RegisteredEdgeDevice.DeviceCategory.ECG_MONITOR,
            'hardware_fingerprint': 'TPM2-EASTMED-ECG-BOARD-8841A',
            'runtime_target': 'onnx_edge',
            'firmware_version': '2.4.1',
            'installed_model_version': 'PKG-CARDIO-ECG-01 v1.0.0-eval',
            'status': RegisteredEdgeDevice.Status.ACTIVE,
            'last_heartbeat_at': timezone.now() - timedelta(minutes=12),
            'local_inference_count': 418,
        },
    )
    RegisteredEdgeDevice.objects.update_or_create(
        device_id='DEV-PACS-NBO-01',
        defaults={
            'deployment': hosp_dep,
            'license_certificate': hosp_cert,
            'device_name': 'Nairobi Heart Radiology DICOM Edge Node',
            'device_category': RegisteredEdgeDevice.DeviceCategory.XRAY_PACS_NODE,
            'hardware_fingerprint': 'GPU-ORIN-NBO-RAD-001',
            'runtime_target': 'tensorrt_jetson',
            'firmware_version': '1.3.0',
            'installed_model_version': 'PKG-VISION-CXR-01 v0.9.0-eval',
            'status': RegisteredEdgeDevice.Status.ACTIVE,
            'last_heartbeat_at': timezone.now() - timedelta(minutes=4),
            'local_inference_count': 192,
        },
    )

    # Seed illustrative completed inference jobs across ECG, Blood Sugar, and Chest X-Ray
    if settings.CLINICAL_ANALYSIS_ENABLED and not InferenceJob.objects.exists():
        sample_jobs = [
            (
                hosp_dep,
                packages['PKG-CARDIO-ECG-01'],
                'ACC-NBO-ECG-9041',
                {'heart_rate_bpm': 118, 'rr_intervals_ms': [480, 620, 440, 710, 510, 640], 'qtc_ms': 478, 'st_deviation_mm': 0.4, 'irregular_rhythm': True},
            ),
            (
                app_dep,
                packages['PKG-METABOLIC-CGM-01'],
                'AFYA-CGM-2281',
                {'unit': 'mmol/L', 'fasting_glucose_mmol': 6.9, 'hba1c_pct': 7.4, 'glucose_readings_24h': [3.4, 3.8, 6.2, 11.4, 9.2, 7.6, 12.1, 8.4, 5.1], 'resting_hr_bpm': 91, 'systolic_bp_mmhg': 138},
            ),
            (
                hosp_dep,
                packages['PKG-VISION-CXR-01'],
                'DICOM-CXR-7732',
                {'scan_type': 'Chest X-Ray (PA)', 'cardiothoracic_ratio': 0.56, 'pulmonary_opacity_score': 0.64, 'pleural_effusion_score': 0.42, 'pneumothorax_score': 0.04, 'image_quality_snr_db': 28.4},
            ),
        ]
        for dep, pkg, ext_ref, payload in sample_jobs:
            job = InferenceJob.objects.create(
                deployment=dep,
                package=pkg,
                external_study_ref=ext_ref,
                modality=pkg.modality,
                billable_units=1,
            )
            execute_inference_job(job, payload)

    # The demo packages are not for sale, so these sample invoices skip the sale check on purpose.
    # Seed commercial billing invoices (Hospital SaaS Rent open invoice + OEM Perpetual Buy settled invoice)
    from deployments.billing import generate_deployment_invoice, mark_invoice_paid, resolve_billing_period
    from deployments.models import DeploymentInvoice

    # The sample calls were made today, so the sample invoices are for the running month and say so.
    p_start, p_end = resolve_billing_period(today.year, today.month)
    generate_deployment_invoice(
        hosp_dep,
        period_start=p_start,
        period_end=p_end,
        currency=DeploymentInvoice.Currency.USD,
        notes='Monthly hospital CardioAI + VisionAI + Lab Panel SaaS subscription.',
        enforce_sale_status=False,
        open_month_sample=True,
    )
    generate_deployment_invoice(
        app_dep,
        period_start=p_start,
        period_end=p_end,
        currency=DeploymentInvoice.Currency.KES,
        notes='Metered diabetes app API usage + platform tier (KES billing).',
        enforce_sale_status=False,
        open_month_sample=True,
    )
    oem_inv = generate_deployment_invoice(
        oem_dep,
        period_start=p_start,
        period_end=p_end,
        currency=DeploymentInvoice.Currency.USD,
        notes='Perpetual OEM embedded license purchase for portable ECG & X-ray hardware fleet.',
        enforce_sale_status=False,
        open_month_sample=True,
    )
    if oem_inv.status != DeploymentInvoice.Status.PAID:
        mark_invoice_paid(
            oem_inv,
            payment_reference='WIRE-EASTMED-2026-001',
            payment_method='wire_eft',
        )

    return {
        'packages': ModelPackage.objects.count(),
        'clients': ClientDeployment.objects.count(),
        'licenses': ModelLicenseCertificate.objects.count(),
        'devices': RegisteredEdgeDevice.objects.count(),
        'jobs': InferenceJob.objects.count(),
        'invoices': DeploymentInvoice.objects.count(),
    }
