"""
Multition Clinical AI Model Distribution, Licensing, Inference & Hardware OEM Models.

Supports:
  1. Hosted Cloud SaaS & Pay-Per-Call APIs (Hospitals, Clinics, Health-Tech Apps)
  2. Hybrid Edge + Cloud Gateways (Local de-identification + cloud inference)
  3. On-Premise Hospital Appliances (Signed Docker/ONNX bundles, Rent or Buy Perpetual)
  4. Medical Hardware & Wearable OEMs (Hardware-bound offline-verifiable licenses & device fleet)
"""

from __future__ import annotations

import json
import secrets
import uuid
from datetime import datetime, timedelta
from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.urls import reverse
from django.utils import timezone

from deployments import package_rules
from deployments.engine import (
    DEMONSTRATION_REF,
    ENGINE_TRAINED_MODEL,
    has_trained_runtime,
    label_demonstration_fhir,
    label_demonstration_report,
)
from deployments.kinds import NOT_MEDICAL, Kind, is_medical
from deployments.licensing import (
    LICENSE_SCHEMA,
    LICENSE_SIGNATURE_ALG,
    generate_api_key_material,
    generate_webhook_secret,
    get_license_public_key_hex,
    sign_license_payload,
    verify_license_payload,
)
from deployments.webhooks import validate_webhook_url
from divisions.visibility import DivisionRecordQuerySet
from security_ops.crypto import decrypt_text, encrypt_text

MAX_INPUT_RETENTION_DAYS = 365


def validate_input_retention_date(value) -> None:
    if value > timezone.localdate() + timedelta(days=MAX_INPUT_RETENTION_DAYS):
        raise ValidationError('Choose a date no more than one year from today.')


def _generate_license_code() -> str:
    return f'MHT-LIC-{timezone.now().year}-{secrets.token_hex(4).upper()}'


def _generate_inference_ref() -> str:
    return f'INF-{timezone.now():%Y%m%d}-{secrets.token_hex(3).upper()}'


PILOT_LICENSE_ONLY_MESSAGE = 'This package is not for sale. Only an evaluation or pilot licence can be issued for it.'
PILOT_END_DATE_MESSAGE = 'A pilot licence for a package that is not for sale needs an end date.'


def _as_moment(value):
    """Signed dates are compared as moments: the database returns UTC, whatever time zone was signed."""
    try:
        return datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return value


# What an analysis can be about. The technical test is in it only because older databases know it.
JOB_KINDS = [choice for choice in Kind.choices if is_medical(choice[0]) or choice[0] == Kind.TECHNICAL_TEST]


class ModelPackageQuerySet(DivisionRecordQuerySet):
    def public(self):
        return self.in_public_division().filter(is_active=True)

    def medical(self):
        """What the inference engine and the edge program may answer for."""
        return self.exclude(modality__in=NOT_MEDICAL)

    def update(self, **values):
        package_rules.refuse_update(self, values)
        return super().update(**values)

    update.alters_data = True

    def bulk_create(self, objs, *args, **kwargs):
        objs = list(objs)
        for package in objs:
            package_rules.check(package)
        if kwargs.get('update_conflicts'):
            raise ValidationError('Save each package on its own, so that its rules are checked.')
        return super().bulk_create(objs, *args, **kwargs)

    bulk_create.alters_data = True


class ModelPackage(models.Model):
    """Commercial & deployable model release linked to a governed research.ModelVersion."""

    Modality = Kind

    class ArtifactFormat(models.TextChoices):
        ONNX = 'onnx', 'ONNX Runtime (Cross-Platform CPU/NPU)'
        TENSORRT = 'tensorrt', 'NVIDIA TensorRT Engine (GPU / Jetson)'
        TFLITE = 'tflite', 'TensorFlow Lite / Edge MCU (Portable Hardware)'
        DOCKER_OCI = 'docker_oci', 'Signed Docker OCI Appliance (On-Premise)'
        COREML = 'coreml', 'CoreML / Mobile SDK Bundle (iOS / Android)'
        JSON_BUNDLE = 'json_bundle', 'JSON Model Bundle (model_bundle.json)'

    class RegulatoryStage(models.TextChoices):
        RESEARCH_EVAL = 'research_evaluation', 'Research / Evaluation Only'
        PILOT_ONLY = 'pilot_only', 'Controlled Institutional Pilot'
        CLINICAL_ASSISTIVE = 'clinical_assistive', 'Clinician-Assistive (Oversight Required)'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    division = models.ForeignKey(
        'divisions.Division',
        on_delete=models.PROTECT,
        related_name='model_packages',
    )
    code = models.CharField(max_length=48, unique=True, help_text='e.g. PKG-CARDIO-ECG-01')
    slug = models.SlugField(max_length=80, unique=True)
    name = models.CharField(max_length=160)
    modality = models.CharField(
        'kind of data',
        max_length=32,
        choices=Modality.choices,
        help_text=(
            'Regulated divisions list medical kinds only, the others none. Data about the health of people is always '
            'medical.'
        ),
    )
    model_version = models.ForeignKey(
        'research.ModelVersion',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='deployment_packages',
    )
    release_tag = models.CharField(max_length=32, default='1.0.0')
    description = models.TextField()
    supported_runtimes = models.JSONField(
        default=list,
        blank=True,
        help_text='e.g. ["cloud_api", "docker_onprem", "onnx_edge", "tflite_mcu"]',
    )
    supported_standards = models.JSONField(
        default=list,
        blank=True,
        help_text='e.g. ["REST/JSON", "HL7 FHIR R4", "DICOM SR"]',
    )
    artifact_format = models.CharField(max_length=24, choices=ArtifactFormat.choices, default=ArtifactFormat.ONNX)
    artifact_uri = models.CharField(max_length=255, blank=True, help_text='Controlled encrypted artifact registry URI')
    artifact_sha256 = models.CharField(max_length=64, blank=True)
    artifact_size_mb = models.PositiveIntegerField(default=48)
    min_hardware_spec = models.CharField(
        max_length=180,
        default='2 vCPU / 4 GB RAM or ARM64 Edge NPU (>= 2 TOPS)',
    )

    # Commercial delivery availability & pricing (USD)
    available_for_hosted_rent = models.BooleanField(default=True)
    monthly_rent_usd = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('450.00'))
    price_per_1k_calls_usd = models.DecimalField(max_digits=8, decimal_places=2, default=Decimal('25.00'))

    available_for_onprem_buy = models.BooleanField(default=True)
    perpetual_buy_usd = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('18000.00'))

    available_for_oem_hardware = models.BooleanField(default=True)
    oem_per_device_usd = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('65.00'))

    regulatory_stage = models.CharField(
        max_length=32,
        choices=RegulatoryStage.choices,
        default=RegulatoryStage.RESEARCH_EVAL,
    )
    is_for_sale = models.BooleanField(
        'for sale',
        default=False,
        help_text=(
            'Off until a trained, validated model is approved and running. While off, the package can only be '
            'tried with a test key or a pilot licence, and it is never invoiced.'
        ),
    )
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    objects = ModelPackageQuerySet.as_manager()

    class Meta:
        ordering = ['name']

    def __str__(self):
        return f'{self.code} - {self.name} (v{self.release_tag})'

    def sale_blockers(self) -> list[str]:
        """Why this package may not be sold. An empty list means nothing stands in the way."""
        from research.models import ModelVersion

        blockers = []
        if not has_trained_runtime(self.code):
            blockers.append(
                'No trained model is running for this package. '
                + ('Answers come from fixed threshold rules.' if self.is_medical else 'It gives no answers yet.')
            )
        version = self.model_version
        if version is None:
            blockers.append('No model version is linked.')
        elif version.release_state != ModelVersion.ReleaseState.PILOT_APPROVED or not version.approved_by_id:
            blockers.append('The linked model version has not been approved by a named person.')
        if not self.artifact_sha256:
            blockers.append('No model file checksum is recorded.')
        elif version is not None and self.artifact_sha256 != version.artifact_checksum:
            blockers.append('The model file checksum does not match the linked model version.')
        if self.regulatory_stage == self.RegulatoryStage.RESEARCH_EVAL:
            blockers.append('The regulatory stage is still research and evaluation only.')
        return blockers

    @property
    def is_medical(self) -> bool:
        return is_medical(self.modality)

    @property
    def has_trained_model(self) -> bool:
        return has_trained_runtime(self.code)

    @property
    def can_be_sold(self) -> bool:
        """The check every sale must use. The flag alone is not enough: it can be set without clean()."""
        return self.is_for_sale and not self.sale_blockers()

    def clean(self):
        super().clean()
        if self.is_for_sale:
            blockers = self.sale_blockers()
            if blockers:
                raise ValidationError({'is_for_sale': blockers})
        # Without them the form says already what is missing.
        if self.division_id and self.modality:
            try:
                package_rules.check(self)
            except package_rules.SignedStays as refusal:
                package_rules.write_down_refusal(self, refusal)
                raise

    def save(self, *args, **kwargs):
        try:
            with transaction.atomic():
                package_rules.check(self, lock=True)
                super().save(*args, **kwargs)
        except package_rules.SignedStays as refusal:
            package_rules.write_down_refusal(self, refusal)
            raise

    @property
    def model_ref_label(self) -> str:
        if self.model_version:
            return f'{self.model_version.model_id} v{self.model_version.version}'
        return f'{self.code} v{self.release_tag}'


class ClientDeployment(models.Model):
    """
    A hospital, diagnostic lab, health-tech app developer, or medical hardware OEM
    consuming Multition AI models via Cloud Rent, Hybrid Edge, On-Premise Buy, or OEM Hardware.
    """

    class ClientType(models.TextChoices):
        HOSPITAL = 'hospital', 'Hospital / Health Network (EMR / PACS)'
        DIAGNOSTIC_LAB = 'diagnostic_lab', 'Diagnostic Center / Teleradiology / Lab'
        APP_DEVELOPER = 'app_developer', 'Health-Tech App / Telemedicine Platform'
        HARDWARE_OEM = 'hardware_oem', 'Medical Hardware / Wearable / Edge OEM'
        RESEARCH_PARTNER = 'research_partner', 'Academic / Clinical Validation Partner'

    class DeliveryMode(models.TextChoices):
        HOSTED_CLOUD = 'hosted_cloud', 'Multition-Hosted Cloud API (SaaS)'
        HYBRID_EDGE = 'hybrid_edge', 'Hybrid Edge Gateway + Cloud Inference'
        ON_PREM_APPLIANCE = 'on_prem_appliance', 'On-Premise Hospital Appliance (Docker / VPC)'
        OEM_EMBEDDED = 'oem_embedded', 'Embedded Inside Medical Hardware / Mobile SDK'

    class CommercialModel(models.TextChoices):
        RENT_SUBSCRIPTION = 'rent_subscription', 'Rent: Monthly / Annual Subscription'
        RENT_PAY_PER_CALL = 'rent_pay_per_call', 'Rent: Metered Pay-Per-Analysis'
        BUY_PERPETUAL = 'buy_perpetual', 'Buy: Perpetual Model License'
        OEM_ROYALTY = 'oem_royalty', 'OEM: Per-Device Hardware Royalty / Bundle'
        PILOT_TRIAL = 'pilot_trial', 'Controlled Pilot / Evaluation'

    class Status(models.TextChoices):
        PENDING_REVIEW = 'pending_review', 'Pending Compliance Review'
        ACTIVE = 'active', 'Active'
        SUSPENDED = 'suspended', 'Suspended'
        REVOKED = 'revoked', 'Revoked'
        EXPIRED = 'expired', 'Expired'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    client_code = models.CharField(max_length=40, unique=True, help_text='e.g. CLI-HOSP-001')
    organization_name = models.CharField(max_length=200)
    partner_organization = models.ForeignKey(
        'research.PartnerOrganization',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='deployments',
        help_text='Optional link to Partner Portal org so their IT team can view private integration docs.',
    )
    client_type = models.CharField(max_length=24, choices=ClientType.choices, default=ClientType.HOSPITAL)
    delivery_mode = models.CharField(max_length=24, choices=DeliveryMode.choices, default=DeliveryMode.HOSTED_CLOUD)
    commercial_model = models.CharField(max_length=24, choices=CommercialModel.choices, default=CommercialModel.RENT_SUBSCRIPTION)
    status = models.CharField(max_length=24, choices=Status.choices, default=Status.ACTIVE)

    licensed_packages = models.ManyToManyField(ModelPackage, blank=True, related_name='client_deployments')
    monthly_call_quota = models.PositiveIntegerField(
        default=10000,
        help_text='Maximum API analyses per billing cycle (0 = unlimited, e.g. perpetual on-prem buy).',
    )
    max_registered_devices = models.PositiveIntegerField(
        default=10,
        help_text='Maximum medical hardware units or on-premise nodes permitted.',
    )
    monthly_contract_value_usd = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'))
    one_time_purchase_usd = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'))

    # Integration & security configuration
    webhook_url = models.URLField(
        blank=True,
        validators=[validate_webhook_url],
        help_text='Public https:// address (port 443 or 8443) that receives signed async inference reports.',
    )
    webhook_secret = models.CharField(max_length=96, blank=True, default=generate_webhook_secret)
    allowed_ip_cidrs = models.CharField(
        max_length=255,
        blank=True,
        help_text='Optional comma-separated IP allowlist for hospital firewall pinning.',
    )
    input_retention_until = models.DateField(
        'keep submitted data until',
        null=True,
        blank=True,
        validators=[validate_input_retention_date],
        help_text=(
            'Leave empty and we store none of the data this client submits. Set a date only if the client has asked '
            'us in writing to keep it: we then keep an encrypted copy and delete it on that date. One year at most.'
        ),
    )
    contact_name = models.CharField(max_length=140, blank=True)
    contact_email = models.EmailField(blank=True)
    country = models.CharField(max_length=80, default='Kenya')
    contract_start = models.DateField(null=True, blank=True)
    contract_end = models.DateField(null=True, blank=True)
    notes = models.TextField(blank=True)

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='created_deployments',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-updated_at']

    def __str__(self):
        return f'{self.client_code} - {self.organization_name}'

    def get_absolute_url(self):
        return reverse('deployments:client_detail', kwargs={'pk': self.pk})

    @property
    def is_operational(self) -> bool:
        if self.status != self.Status.ACTIVE:
            return False
        if self.contract_end and self.contract_end < timezone.localdate():
            return False
        return True

    @property
    def keeps_inputs(self) -> bool:
        return bool(self.input_retention_until and self.input_retention_until > timezone.localdate())

    @property
    def webhook_url_problem(self) -> str:
        """Why deliveries to the saved address are refused, or an empty string. Older records may hold http addresses."""
        if not self.webhook_url:
            return ''
        try:
            validate_webhook_url(self.webhook_url)
        except ValidationError as exc:
            return exc.messages[0]
        return ''

    def current_month_usage(self, now=None) -> int:
        from deployments.limits import current_billing_month_start

        month_start = current_billing_month_start(now)
        total = (
            self.inference_jobs.filter(created_at__gte=month_start)
            .exclude(status=InferenceJob.Status.FAILED)
            .aggregate(total=models.Sum('billable_units'))['total']
        )
        return int(total or 0)

    def has_quota_remaining(self, units: int = 1) -> bool:
        if self.monthly_call_quota == 0:
            return True
        return (self.current_month_usage() + units) <= self.monthly_call_quota


class DeploymentApiKey(models.Model):
    """Scoped, hashed API credential for hospital EMRs, mobile health apps, and edge gateways."""

    DEFAULT_SCOPES = ['inference:run', 'inference:read', 'fhir:export', 'device:heartbeat', 'license:verify', 'models:read']

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    deployment = models.ForeignKey(ClientDeployment, on_delete=models.CASCADE, related_name='api_keys')
    name = models.CharField(max_length=120, help_text='e.g. KenyaEMR Production Key')
    key_prefix = models.CharField(max_length=24, db_index=True)
    key_hash = models.CharField(max_length=64, unique=True)
    scopes = models.JSONField(default=list, blank=True)
    rate_limit_per_minute = models.PositiveIntegerField(default=120)
    is_active = models.BooleanField(default=True)
    expires_at = models.DateTimeField(null=True, blank=True)
    last_used_at = models.DateTimeField(null=True, blank=True)
    total_requests = models.PositiveIntegerField(default=0)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='issued_deployment_keys',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.name} ({self.key_prefix}...)'

    @classmethod
    def issue_key(
        cls,
        *,
        deployment: ClientDeployment,
        name: str,
        environment: str = 'live',
        scopes: list[str] | None = None,
        rate_limit_per_minute: int = 120,
        expires_days: int | None = None,
        created_by=None,
    ) -> tuple['DeploymentApiKey', str]:
        raw_key, prefix, digest = generate_api_key_material(environment=environment)
        expires_at = (timezone.now() + timedelta(days=expires_days)) if expires_days else None
        obj = cls.objects.create(
            deployment=deployment,
            name=name,
            key_prefix=prefix,
            key_hash=digest,
            scopes=scopes or list(cls.DEFAULT_SCOPES),
            rate_limit_per_minute=rate_limit_per_minute,
            expires_at=expires_at,
            created_by=created_by,
        )
        return obj, raw_key

    @property
    def is_test_key(self) -> bool:
        return self.key_prefix.startswith('mht_test_')

    @property
    def is_valid_now(self) -> bool:
        if not self.is_active:
            return False
        if self.expires_at and self.expires_at <= timezone.now():
            return False
        return self.deployment.is_operational

    def has_scope(self, scope: str) -> bool:
        return not self.scopes or scope in self.scopes or '*' in self.scopes


class ModelLicenseCertificate(models.Model):
    """
    Cryptographically signed portable license certificate for:
      - Renting models on-premise (time-limited renewal + offline grace window)
      - Selling perpetual model licenses to hospitals (no expiry, hardware-bound)
      - Embedding models inside OEM medical hardware (ECG carts, X-ray boxes, glucometers)
    """

    class LicenseType(models.TextChoices):
        RENT_SUBSCRIPTION = 'rent_subscription', 'Time-Limited Rental License'
        BUY_PERPETUAL = 'buy_perpetual', 'Perpetual Purchased License'
        OEM_EMBEDDED = 'oem_embedded', 'OEM Medical Hardware License'
        PILOT_TRIAL = 'pilot_trial', 'Evaluation / Pilot License'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    license_key = models.CharField(max_length=40, unique=True, default=_generate_license_code)
    deployment = models.ForeignKey(ClientDeployment, on_delete=models.CASCADE, related_name='licenses')
    package = models.ForeignKey(ModelPackage, on_delete=models.PROTECT, related_name='licenses')
    license_type = models.CharField(max_length=24, choices=LicenseType.choices, default=LicenseType.RENT_SUBSCRIPTION)
    hardware_binding = models.CharField(
        max_length=128,
        blank=True,
        help_text='Optional SHA-256 hardware/TPM/CPU fingerprint locking this license to specific hospital hardware.',
    )
    max_seats_or_devices = models.PositiveIntegerField(default=1)
    offline_grace_days = models.PositiveIntegerField(
        default=30,
        help_text='Days an offline hospital server or medical device can run between online re-checks.',
    )
    issued_at = models.DateTimeField(default=timezone.now)
    expires_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text='Null for perpetual purchased licenses; required for rented or pilot licenses.',
    )
    revoked_at = models.DateTimeField(null=True, blank=True)
    revocation_reason = models.CharField(max_length=220, blank=True)
    payload_json = models.JSONField(default=dict, blank=True)
    signature_hex = models.CharField(max_length=128, blank=True)
    issued_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='issued_model_licenses',
    )

    class Meta:
        ordering = ['-issued_at']

    def __str__(self):
        return f'{self.license_key} ({self.package.code} -> {self.deployment.client_code})'

    def clean(self):
        """Refuse a new paid licence for a package that is not for sale. Existing ones can still be edited."""
        super().clean()
        if self._state.adding:
            errors = self.sale_rule_errors()
            if errors:
                raise ValidationError(errors)

    def sale_rule_errors(self) -> dict[str, str]:
        """
        Only medical packages have licences, because the edge program knows only medical rules. A package that is not
        for sale may only have a pilot licence, and that licence must end.
        """
        if not self.package_id:
            return {}
        if not self.package.is_medical:
            return {'package': package_rules.NO_EDGE_LICENCE}
        if self.package.can_be_sold:
            return {}
        if self.license_type != self.LicenseType.PILOT_TRIAL:
            return {'license_type': PILOT_LICENSE_ONLY_MESSAGE}
        if not self.expires_at:
            return {'expires_at': PILOT_END_DATE_MESSAGE}
        return {}

    def _rights_claims(self) -> dict:
        """The claims that grant something: who may run which package, on what terms and until when."""
        return {
            'license_key': self.license_key,
            'client_code': self.deployment.client_code,
            'license_type': self.license_type,
            'package_code': self.package.code,
            'hardware_binding': self.hardware_binding or 'ANY_AUTHORIZED_HOST',
            'max_devices': self.max_seats_or_devices,
            'offline_grace_days': self.offline_grace_days,
            'issued_at': self.issued_at.isoformat(),
            'expires_at': self.expires_at.isoformat() if self.expires_at else 'PERPETUAL',
        }

    def build_canonical_claims(self) -> dict:
        return {
            'schema': LICENSE_SCHEMA,
            **self._rights_claims(),
            'organization': self.deployment.organization_name,
            'delivery_mode': self.deployment.delivery_mode,
            'model_ref': self.package.model_ref_label,
            'artifact_format': self.package.artifact_format,
            'artifact_sha256': self.package.artifact_sha256,
        }

    def sign_and_save(self):
        if not self.package.is_medical:
            raise ValidationError({'package': package_rules.NO_EDGE_LICENCE})
        self.payload_json = self.build_canonical_claims()
        self.signature_hex = sign_license_payload(self.payload_json)
        self.save()

    def verify_cryptographic_signature(self) -> bool:
        return verify_license_payload(self.payload_json, self.signature_hex)

    @property
    def is_old_format(self) -> bool:
        """Signed with the retired shared secret (or never signed), so no client can accept it any more."""
        return (self.payload_json or {}).get('schema') != LICENSE_SCHEMA

    @property
    def needs_reissue(self) -> bool:
        """
        True when a license still in use was not signed with the current key. Revoked and expired ones
        stay as they are, and while no key is set only the old format can be recognised.
        """
        if self.revoked_at or (self.expires_at and self.expires_at <= timezone.now()):
            return False
        return self.is_old_format or bool(get_license_public_key_hex() and not self.verify_cryptographic_signature())

    @property
    def terms_changed(self) -> bool:
        """
        True when this record grants something other than what was signed. Only the claims that grant rights
        are compared: the client's name, its delivery mode and the package release can change after issue.
        """
        if not self.signature_hex:
            return False
        signed = self.payload_json or {}
        return any(
            _as_moment(signed.get(name)) != _as_moment(value) for name, value in self._rights_claims().items()
        )

    @property
    def can_be_downloaded(self) -> bool:
        """
        Whether a partner may fetch the file. A revoked one still carries a good signature, so an offline
        device would accept it.
        """
        return not (self.revoked_at or self.terms_changed or self.needs_reissue)

    def check_entitlement(self, hardware_fingerprint: str = '') -> tuple[bool, str]:
        if self.revoked_at is not None:
            return False, f'License revoked ({self.revocation_reason or "administrative action"}).'
        if self.expires_at and self.expires_at <= timezone.now():
            return False, 'Rental or trial license has expired.'
        if self.is_old_format:
            return False, 'This license uses the old signature format and must be reissued by Multition.'
        if not get_license_public_key_hex():
            return False, 'Licenses cannot be checked right now. Please contact Multition support.'
        if not self.verify_cryptographic_signature():
            return False, 'Cryptographic license signature mismatch (possible tampering).'
        if self.terms_changed:
            return False, 'The license record no longer matches the terms that were signed. Please contact Multition support.'
        if not self.deployment.is_operational:
            return False, f'Client deployment is {self.deployment.get_status_display()}.'
        if self.hardware_binding and hardware_fingerprint != self.hardware_binding:
            return False, 'Hardware fingerprint does not match the bound hospital server or medical device.'
        return True, 'Valid license entitlement.'

    def export_portable_bundle(self) -> dict:
        if self.revoked_at:
            status = 'revoked'
        elif self.terms_changed:
            status = 'terms_changed'
        elif self.needs_reissue:
            status = 'reissue_required'
        elif self.expires_at and self.expires_at <= timezone.now():
            status = 'expired'
        else:
            status = 'active'
        return {
            'certificate': self.payload_json,
            'signature_alg': LICENSE_SIGNATURE_ALG,
            'signature_hex': self.signature_hex,
            'verify_endpoint': '/api/v1/deployments/licenses/verify/',
            'status': status,
        }


class RegisteredEdgeDevice(models.Model):
    """Medical hardware unit, edge inference appliance, or OEM device running Multition models."""

    class DeviceCategory(models.TextChoices):
        ECG_MONITOR = 'ecg_monitor', 'Portable / Cart ECG Monitor'
        XRAY_PACS_NODE = 'xray_pacs_node', 'X-Ray / DICOM PACS Edge Node'
        ULTRASOUND_PROBE = 'ultrasound_probe', 'Portable Ultrasound / Imaging Probe'
        GLUCOMETER_CGM = 'glucometer_cgm', 'Glucometer / CGM Gateway Hub'
        LAB_ANALYZER = 'lab_analyzer', 'Point-of-Care Lab Analyzer'
        HOSPITAL_EDGE_BOX = 'hospital_edge_box', 'Hospital On-Premise Server / Appliance'
        MOBILE_APP_SDK = 'mobile_app_sdk', 'Mobile App On-Device SDK Fleet'

    class Status(models.TextChoices):
        ACTIVE = 'active', 'Active / Online'
        OFFLINE = 'offline', 'Offline (Grace Window)'
        QUARANTINED = 'quarantined', 'Quarantined / Blocked'
        DECOMMISSIONED = 'decommissioned', 'Decommissioned'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    device_id = models.CharField(max_length=48, unique=True, help_text='e.g. DEV-ECG-0042')
    deployment = models.ForeignKey(ClientDeployment, on_delete=models.CASCADE, related_name='devices')
    license_certificate = models.ForeignKey(
        ModelLicenseCertificate,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='devices',
    )
    device_name = models.CharField(max_length=160)
    device_category = models.CharField(max_length=24, choices=DeviceCategory.choices, default=DeviceCategory.HOSPITAL_EDGE_BOX)
    hardware_fingerprint = models.CharField(max_length=128)
    runtime_target = models.CharField(max_length=40, default='onnx_edge')
    firmware_version = models.CharField(max_length=48, blank=True, default='1.0.0')
    installed_model_version = models.CharField(max_length=64, blank=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.ACTIVE)
    last_heartbeat_at = models.DateTimeField(null=True, blank=True)
    local_inference_count = models.PositiveIntegerField(
        default=0,
        help_text='Cumulative on-device / offline analyses reported during device heartbeats.',
    )
    metadata = models.JSONField(default=dict, blank=True)
    registered_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-last_heartbeat_at', '-registered_at']

    def __str__(self):
        return f'{self.device_id} - {self.device_name}'


class InferenceJob(models.Model):
    """Audited clinical analysis job producing structured risk reports & HL7 FHIR R4 outputs."""

    class Status(models.TextChoices):
        QUEUED = 'queued', 'Queued (Async Worker)'
        PROCESSING = 'processing', 'Processing'
        COMPLETED = 'completed', 'Completed'
        FAILED = 'failed', 'Failed'

    class RiskTier(models.TextChoices):
        LOW = 'low', 'Low'
        MODERATE = 'moderate', 'Moderate'
        ELEVATED = 'elevated', 'Elevated'
        HIGH = 'high', 'High'
        CRITICAL = 'critical', 'Critical'

    class ClinicianDisposition(models.TextChoices):
        PENDING = 'pending', 'Pending Clinician Review'
        AGREED = 'agreed', 'Clinician Agreed'
        MODIFIED = 'modified', 'Clinician Modified'
        OVERRIDDEN = 'overridden', 'Clinician Overridden'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    reference_code = models.CharField(max_length=40, unique=True, default=_generate_inference_ref)
    deployment = models.ForeignKey(ClientDeployment, on_delete=models.CASCADE, related_name='inference_jobs')
    package = models.ForeignKey(ModelPackage, on_delete=models.PROTECT, related_name='inference_jobs')
    api_key = models.ForeignKey(
        DeploymentApiKey,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='inference_jobs',
    )
    device = models.ForeignKey(
        RegisteredEdgeDevice,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='inference_jobs',
    )
    external_study_ref = models.CharField(
        max_length=120,
        blank=True,
        help_text='De-identified hospital accession, encounter, or app session ID (never raw patient PII).',
    )
    # Only medical packages get an analysis.
    modality = models.CharField(max_length=32, choices=JOB_KINDS)
    input_fingerprint = models.CharField(
        max_length=64,
        blank=True,
        help_text='Keyed hash of the submitted data. The data itself is not stored.',
    )
    retained_input = models.TextField(
        null=True,
        blank=True,
        editable=False,
        help_text='Encrypted copy of the submitted data. Empty unless the client opted in; deleted on their end date.',
    )

    status = models.CharField(max_length=16, choices=Status.choices, default=Status.QUEUED)
    risk_tier = models.CharField(max_length=16, choices=RiskTier.choices, default=RiskTier.LOW)
    risk_score = models.FloatField(default=0.0)
    confidence_score = models.FloatField(default=0.0)
    clinical_report = models.JSONField(default=dict, blank=True)
    fhir_diagnostic_report = models.JSONField(default=dict, blank=True)
    error_message = models.TextField(blank=True)

    latency_ms = models.PositiveIntegerField(default=0)
    # 0 for test keys and staff sandbox runs, which use no quota and are never billed.
    billable_units = models.PositiveIntegerField(default=1)

    # Clinician-in-the-loop safety feedback
    clinician_disposition = models.CharField(
        max_length=20,
        choices=ClinicianDisposition.choices,
        default=ClinicianDisposition.PENDING,
    )
    clinician_notes = models.TextField(blank=True)
    reviewed_by_label = models.CharField(max_length=140, blank=True)
    reviewed_at = models.DateTimeField(null=True, blank=True)

    webhook_dispatched_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['deployment', '-created_at']),
            models.Index(fields=['status', '-created_at']),
            models.Index(
                fields=['deployment'],
                condition=models.Q(retained_input__isnull=False),
                name='deployments_job_retained_idx',
            ),
        ]

    def __str__(self):
        return f'{self.reference_code} ({self.package.code} / {self.result["risk_tier"] or self.status})'

    # The database starts every job at tier "low" and score 0, which mean nothing before the analysis has
    # completed. Every answer, page, webhook and log therefore reads them through these two properties.
    @property
    def has_result(self) -> bool:
        return self.status == self.Status.COMPLETED

    @property
    def result(self) -> dict:
        """The risk tier and the scores, each None until the analysis has completed."""
        names = ('risk_tier', 'risk_score', 'confidence_score')
        return {name: getattr(self, name) if self.has_result else None for name in names}

    # Jobs stored before the demonstration labels existed still carry the old wording, so every place
    # that shows a report reads it through these properties.
    @property
    def is_demonstration(self) -> bool:
        return (self.clinical_report or {}).get('engine') != ENGINE_TRAINED_MODEL

    @property
    def answered_by(self) -> str:
        return DEMONSTRATION_REF if self.is_demonstration else self.package.model_ref_label

    @property
    def labelled_report(self) -> dict:
        if self.clinical_report and self.is_demonstration:
            return label_demonstration_report(self.clinical_report)
        return self.clinical_report

    @property
    def labelled_fhir(self) -> dict:
        if self.fhir_diagnostic_report and self.is_demonstration:
            return label_demonstration_fhir(self.fhir_diagnostic_report, self.package.name)
        return self.fhir_diagnostic_report

    def retain_input(self, payload: dict) -> None:
        """Keep an encrypted copy of the input if the client opted in, and nothing otherwise."""
        self.retained_input = (
            encrypt_text(json.dumps(payload), aad=str(self.id)) if self.deployment.keeps_inputs else None
        )

    @property
    def has_retained_input(self) -> bool:
        return bool(self.retained_input and self.deployment.keeps_inputs)

    def read_retained_input(self) -> dict | None:
        """
        The kept input, or None when there is none or the client's end date has passed. Raises InvalidTag or
        ValueError when it cannot be decrypted, for example after the encryption key was changed.
        """
        if not self.has_retained_input:
            return None
        return json.loads(decrypt_text(self.retained_input, aad=str(self.id), require_encrypted=True))


def _generate_invoice_number() -> str:
    return f'MHT-INV-{timezone.now():%Y%m}-{secrets.token_hex(3).upper()}'


class DeploymentInvoice(models.Model):
    """Automated monthly or milestone invoice metering cloud API calls, subscriptions, perpetual buys, and OEM seats."""

    class Currency(models.TextChoices):
        USD = 'USD', 'US Dollar (USD)'
        KES = 'KES', 'Kenyan Shilling (KES)'

    class Status(models.TextChoices):
        DRAFT = 'draft', 'Draft'
        ISSUED = 'issued', 'Issued (Awaiting Payment)'
        PAID = 'paid', 'Paid & Settled'
        OVERDUE = 'overdue', 'Overdue'
        REFUNDED = 'refunded', 'Refunded'
        VOID = 'void', 'Void / Cancelled'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    invoice_number = models.CharField(max_length=40, unique=True, default=_generate_invoice_number)
    deployment = models.ForeignKey(ClientDeployment, on_delete=models.CASCADE, related_name='invoices')
    billing_period_start = models.DateField()
    billing_period_end = models.DateField()
    currency = models.CharField(max_length=8, choices=Currency.choices, default=Currency.USD)
    fx_rate_kes_per_usd = models.DecimalField(max_digits=10, decimal_places=4, default=Decimal('129.0000'))

    # Metered usage snapshot for this billing window
    metered_cloud_calls = models.PositiveIntegerField(default=0)
    overage_calls = models.PositiveIntegerField(default=0)
    active_edge_devices = models.PositiveIntegerField(default=0)
    edge_local_inferences = models.PositiveIntegerField(default=0)

    # Financial totals (canonical USD + display currency amount)
    subtotal_usd = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'))
    tax_rate_pct = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal('0.00'))
    tax_usd = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'))
    total_usd = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'))
    total_currency_amount = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'))

    status = models.CharField(max_length=16, choices=Status.choices, default=Status.ISSUED)
    due_date = models.DateField(null=True, blank=True)
    issued_at = models.DateTimeField(default=timezone.now)
    paid_at = models.DateTimeField(null=True, blank=True)

    # Paystack / bank settlement tracking
    payer_email = models.EmailField(blank=True)
    payment_method = models.CharField(max_length=32, blank=True, default='paystack')
    payment_reference = models.CharField(max_length=80, blank=True, db_index=True)
    paid_amount = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    paid_currency = models.CharField(max_length=8, blank=True)
    exchange_rate = models.DecimalField(
        max_digits=18,
        decimal_places=8,
        null=True,
        blank=True,
        help_text='Units of the paid currency for one unit of the invoice currency.',
    )
    paystack_access_code = models.CharField(max_length=80, blank=True)
    paystack_authorization_url = models.URLField(blank=True)
    webhook_event_id = models.CharField(max_length=120, blank=True)
    receipt_sha256 = models.CharField(max_length=64, blank=True)
    notes = models.TextField(blank=True)

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='created_deployment_invoices',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-issued_at', '-created_at']
        indexes = [
            models.Index(fields=['deployment', '-issued_at']),
            models.Index(fields=['status', 'due_date']),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=['deployment', 'billing_period_start', 'billing_period_end'],
                condition=~models.Q(status='void'),
                name='one_invoice_per_client_and_period',
                violation_error_message='This client already has an invoice for this period. Void it first.',
            ),
        ]

    def __str__(self):
        return f'{self.invoice_number} ({self.deployment.client_code} - {self.currency} {self.total_currency_amount})'

    def compute_receipt_hash(self) -> str:
        import hashlib
        from deployments.licensing import canonical_json

        canonical = {
            'invoice_number': self.invoice_number,
            'client_code': self.deployment.client_code,
            'period_start': self.billing_period_start.isoformat(),
            'period_end': self.billing_period_end.isoformat(),
            'currency': self.currency,
            'total_usd': str(self.total_usd),
            'total_currency_amount': str(self.total_currency_amount),
            'status': self.status,
            'payment_reference': self.payment_reference,
            'paid_at': self.paid_at.isoformat() if self.paid_at else '',
        }
        return hashlib.sha256(canonical_json(canonical).encode('utf-8')).hexdigest()

    def export_receipt_dict(self) -> dict:
        return {
            'invoice_number': self.invoice_number,
            'status': self.status,
            'organization': self.deployment.organization_name,
            'client_code': self.deployment.client_code,
            'commercial_model': self.deployment.commercial_model,
            'billing_period': {
                'start': self.billing_period_start.isoformat(),
                'end': self.billing_period_end.isoformat(),
            },
            'usage': {
                'metered_cloud_calls': self.metered_cloud_calls,
                'overage_calls': self.overage_calls,
                'active_edge_devices': self.active_edge_devices,
                'edge_local_inferences': self.edge_local_inferences,
            },
            'currency': self.currency,
            'fx_rate_kes_per_usd': str(self.fx_rate_kes_per_usd),
            'subtotal_usd': str(self.subtotal_usd),
            'tax_rate_pct': str(self.tax_rate_pct),
            'tax_usd': str(self.tax_usd),
            'total_usd': str(self.total_usd),
            'total_currency_amount': str(self.total_currency_amount),
            'payment_reference': self.payment_reference,
            'payment_method': self.payment_method,
            'issued_at': self.issued_at.isoformat() if self.issued_at else None,
            'due_date': self.due_date.isoformat() if self.due_date else None,
            'paid_at': self.paid_at.isoformat() if self.paid_at else None,
            'receipt_sha256': self.receipt_sha256 or self.compute_receipt_hash(),
            'line_items': [
                {
                    'category': item.category,
                    'description': item.description,
                    'quantity': item.quantity,
                    'unit_price_usd': str(item.unit_price_usd),
                    'amount_usd': str(item.amount_usd),
                }
                for item in self.line_items.all()
            ],
        }


class InvoiceLineItem(models.Model):
    """Granular billing line item on a DeploymentInvoice."""

    class Category(models.TextChoices):
        SUBSCRIPTION = 'subscription', 'Monthly Cloud / On-Prem Subscription'
        API_USAGE = 'api_usage', 'Metered Pay-Per-Call Inference Usage'
        OVERAGE = 'overage', 'Quota Overage Calls'
        PERPETUAL_LICENSE = 'perpetual_license', 'Perpetual Model License Purchase'
        OEM_DEVICE_ROYALTY = 'oem_device_royalty', 'OEM Medical Hardware Device Royalty'
        SUPPORT = 'support', 'Clinical Integration / SLA Support'
        DISCOUNT = 'discount', 'Discount Code'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    invoice = models.ForeignKey(DeploymentInvoice, on_delete=models.CASCADE, related_name='line_items')
    category = models.CharField(max_length=24, choices=Category.choices)
    description = models.CharField(max_length=240)
    quantity = models.PositiveIntegerField(default=1)
    unit_price_usd = models.DecimalField(max_digits=12, decimal_places=4, default=Decimal('0.0000'))
    amount_usd = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'))

    class Meta:
        ordering = ['id']

    def __str__(self):
        return f'{self.description} (${self.amount_usd})'

