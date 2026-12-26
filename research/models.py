import hashlib
import secrets
import uuid
from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.urls import reverse
from django.utils import timezone
from django.utils.text import slugify

from divisions.visibility import DivisionRecordQuerySet, in_public_division
from research import release_rules
from research.doi import is_invented


class ResearchStudyQuerySet(DivisionRecordQuerySet):
    def public(self):
        return self.in_public_division().filter(is_public=True)


class ResearchStudy(models.Model):
    """Study registry record (Section 8.2 & 10.1)."""

    class Status(models.TextChoices):
        PROPOSED = 'proposed', 'Proposal / Ethics Review'
        ACTIVE = 'active', 'Active Research'
        VALIDATION = 'validation', 'External Validation'
        COMPLETED = 'completed', 'Completed'
        PAUSED = 'paused', 'Paused / Archived'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    division = models.ForeignKey(
        'divisions.Division',
        on_delete=models.PROTECT,
        related_name='research_studies',
    )
    study_id = models.CharField(max_length=40, unique=True, help_text='e.g. STD-CARDIO-001')
    title = models.CharField(max_length=200)
    product_line = models.CharField(
        max_length=80,
        blank=True,
        help_text='e.g. Multition CardioAI, ImagingAI, MetabolicAI, BioAI',
    )
    objective = models.TextField()
    hypothesis = models.TextField(blank=True)
    principal_investigator = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='led_studies',
    )
    protocol_reference = models.CharField(max_length=120, blank=True)
    ethics_approval_ref = models.CharField(max_length=120, blank=True)
    ethics_approval_date = models.DateField(null=True, blank=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PROPOSED)
    is_public = models.BooleanField(
        default=False,
        help_text='Only approved summaries marked public appear on the corporate website.',
    )
    start_date = models.DateField(null=True, blank=True)
    end_date = models.DateField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    objects = ResearchStudyQuerySet.as_manager()

    class Meta:
        verbose_name_plural = 'Research studies'
        ordering = ['-updated_at']

    def __str__(self):
        return f'{self.study_id} - {self.title}'

    def get_absolute_url(self):
        return reverse('research:study_detail', kwargs={'pk': self.pk})


class Dataset(models.Model):
    """
    Dataset metadata & provenance catalogue (Section 8.2 & 10.2).
    Stores metadata and controlled storage references rather than raw patient records.
    """

    class AccessClass(models.TextChoices):
        PUBLIC_BENCHMARK = 'public_benchmark', 'Public Research Benchmark'
        INTERNAL = 'internal', 'Internal Research'
        CONTROLLED = 'controlled', 'Controlled Research Access'
        RESTRICTED = 'restricted', 'Restricted / Institutional DUA'

    class StorageTier(models.TextChoices):
        HOT = 'hot', 'Hot (Active Compute)'
        WARM = 'warm', 'Warm (Standard Object Storage)'
        ARCHIVE = 'archive', 'Cold Archive (Glacier / Long-term)'

    class FileFormat(models.TextChoices):
        FASTQ = 'FASTQ', 'FASTQ (Sequencing Reads)'
        BAM_CRAM = 'BAM/CRAM', 'BAM / CRAM (Alignments)'
        VCF = 'VCF', 'VCF (Genomic Variants)'
        BED_GFF = 'BED/GFF', 'BED / GFF (Intervals & Annotations)'
        FASTA = 'FASTA', 'FASTA (Sequences)'
        MZML = 'mzML', 'mzML (Mass Spectrometry / Proteomics)'
        HDF5_ANNDATA = 'HDF5/AnnData', 'HDF5 / AnnData (Single-Cell)'
        PARQUET = 'Parquet', 'Parquet (Columnar / Tabular)'
        CSV = 'CSV', 'CSV / TSV (Tabular)'
        DICOM = 'DICOM', 'DICOM / NIfTI (Medical Imaging)'
        WFDB = 'WFDB', 'WFDB / EDF (ECG & Biosignals)'
        IMAGE = 'Image', 'TIFF / PNG (Microscopy / Pathology)'
        OTHER = 'Other', 'Other Structured Format'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    dataset_id = models.CharField(max_length=40, unique=True, help_text='e.g. DS-ECG-001')
    name = models.CharField(max_length=180)
    source = models.CharField(max_length=200)
    modality = models.CharField(max_length=80, help_text='e.g. 12-lead ECG, Brain MRI, Tabular Longitudinal, Genomics')
    file_format = models.CharField(max_length=24, choices=FileFormat.choices, default=FileFormat.OTHER)
    storage_tier = models.CharField(max_length=16, choices=StorageTier.choices, default=StorageTier.WARM)
    organism_taxon = models.CharField(max_length=120, blank=True, help_text='e.g. Homo sapiens (NCBI:txid9606)')
    assay_type = models.CharField(max_length=120, blank=True, help_text='e.g. 12-lead ECG, Bulk RNA-seq, WGS, CGM')
    tags = models.CharField(max_length=240, blank=True, help_text='Comma-separated search tags')
    record_count = models.PositiveIntegerField(null=True, blank=True)
    size_description = models.CharField(max_length=80, blank=True, help_text='e.g. 21,837 records / 18 GB')
    license_terms = models.CharField(max_length=180)
    permission_status = models.CharField(max_length=120, default='Pending governance review')
    collection_period = models.CharField(max_length=100, blank=True)
    retention_until = models.DateField(null=True, blank=True, help_text='Scheduled retention / deletion review date.')
    consent_withdrawn_count = models.PositiveIntegerField(default=0)
    qc_summary = models.JSONField(
        default=dict,
        blank=True,
        help_text='Automated QC summary (e.g. FastQC pass rate, missingness, SNR, Q30 %).',
    )
    label_schema = models.TextField(blank=True)
    quality_notes = models.TextField(blank=True)
    provenance_notes = models.TextField(blank=True)
    access_class = models.CharField(max_length=24, choices=AccessClass.choices, default=AccessClass.CONTROLLED)
    storage_reference = models.CharField(
        max_length=255,
        blank=True,
        help_text='Controlled object-storage URI or repository reference (never raw PII).',
    )
    deidentified_confirmed = models.BooleanField(
        default=True,
        help_text='Confirms dataset metadata contains no directly identifiable patient information.',
    )
    irb_ethics_verified = models.BooleanField(
        default=False,
        help_text='Ethics / IRB approval or exemption verified and documented.',
    )
    dua_signed = models.BooleanField(
        default=False,
        help_text='Data Use Agreement or open license compliance verified.',
    )
    patient_split_enforced = models.BooleanField(
        default=False,
        help_text='Strict patient/subject-level separation verified to prevent data leakage.',
    )
    subgroup_representation_documented = models.BooleanField(
        default=False,
        help_text='Age, sex, site, and acquisition hardware representation documented.',
    )
    bias_risks_notes = models.TextField(
        blank=True,
        help_text='Documented sampling biases, missingness patterns, or domain shift risks.',
    )
    data_owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='owned_datasets',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['dataset_id']

    def __str__(self):
        return f'{self.dataset_id} - {self.name}'

    def get_absolute_url(self):
        return reverse('research:dataset_detail', kwargs={'pk': self.pk})

    @property
    def readiness_score(self) -> int:
        checks = [
            self.deidentified_confirmed,
            self.irb_ethics_verified,
            self.dua_signed,
            self.patient_split_enforced,
            self.subgroup_representation_documented,
        ]
        return int(round((sum(1 for c in checks if c) / len(checks)) * 100))


class ExperimentRun(models.Model):
    """Reproducible experiment tracking record (Section 8.2 & 10.1)."""

    class Status(models.TextChoices):
        PLANNED = 'planned', 'Planned'
        RUNNING = 'running', 'Running'
        COMPLETED = 'completed', 'Completed'
        FAILED = 'failed', 'Failed'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    run_id = models.CharField(max_length=48, unique=True, help_text='e.g. EXP-2026-001')
    study = models.ForeignKey(ResearchStudy, on_delete=models.CASCADE, related_name='experiments')
    dataset = models.ForeignKey(Dataset, on_delete=models.PROTECT, related_name='experiments')
    dataset_version = models.CharField(max_length=64, default='v1.0')
    code_commit = models.CharField(max_length=64, blank=True, help_text='Git commit SHA')
    random_seed = models.IntegerField(default=42)
    split_strategy = models.CharField(
        max_length=160,
        default='Patient-level stratified train/val/test split',
    )
    environment_spec = models.CharField(max_length=200, blank=True, help_text='e.g. Python 3.12, PyTorch 2.x')
    configuration = models.JSONField(default=dict, blank=True)
    metrics = models.JSONField(
        default=dict,
        blank=True,
        help_text='Clinical/task metrics such as sensitivity, specificity, F1, ROC-AUC, PR-AUC, calibration.',
    )
    artifact_reference = models.CharField(max_length=255, blank=True)
    notes = models.TextField(blank=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PLANNED)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name='experiments',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.run_id} ({self.study.study_id})'

    def clean(self):
        super().clean()
        release_rules.check_training_run(self)

    def save(self, *args, **kwargs):
        release_rules.check_training_run(self)
        super().save(*args, **kwargs)


class ModelVersionQuerySet(models.QuerySet):
    def update(self, **values):
        release_rules.refuse_update(self, values)
        return super().update(**values)

    update.alters_data = True


class ModelVersion(models.Model):
    """Controlled model registry with Model Card documentation (Section 8.2 & 8.4)."""

    class ReleaseState(models.TextChoices):
        DRAFT = 'draft', 'Research Draft'
        INTERNAL_EVAL = 'internal_eval', 'Internal Validation'
        EXTERNAL_EVAL = 'external_eval', 'External Validation'
        CLINICAL_REVIEW = 'clinical_review', 'Clinical / Safety Review'
        PILOT_APPROVED = 'pilot_approved', 'Controlled Pilot Approved'
        DEPRECATED = 'deprecated', 'Deprecated / Retired'

    class ModelFamily(models.TextChoices):
        BIOSIGNALS = 'biosignals', 'Biosignals & ECG (CardioAI)'
        GENOMICS = 'genomics', 'Genomics & Variant Calling'
        SINGLE_CELL = 'single_cell', 'Single-Cell & Transcriptomics'
        PROTEINS = 'proteins', 'Proteins & Structure Prediction'
        DRUG_DISCOVERY = 'drug_discovery', 'Drug Discovery & Molecular Docking'
        IMAGING = 'imaging', 'Medical Imaging & Pathology'
        CLINICAL_OMICS = 'clinical_omics', 'Clinical & Multi-Omics Integration'
        LANGUAGE = 'language', 'Biomedical Language & Literature'
        OTHER = 'other', 'Not medical, such as fields, roads or travel'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    model_id = models.CharField(max_length=60, help_text='e.g. cardioai-ecg-baseline')
    version = models.CharField(max_length=32, default='0.1.0')
    product_line = models.CharField(max_length=80, blank=True)
    model_family = models.CharField(max_length=24, choices=ModelFamily.choices, default=ModelFamily.BIOSIGNALS)
    architecture = models.CharField(max_length=160)
    training_run = models.ForeignKey(
        ExperimentRun,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='model_versions',
    )
    artifact_reference = models.CharField(max_length=255, blank=True)
    artifact_checksum = models.CharField(max_length=64, blank=True, help_text='SHA-256 checksum of model artifact')
    serving_endpoint = models.CharField(
        max_length=255,
        blank=True,
        help_text='Controlled inference endpoint URI or batch workflow reference.',
    )
    intended_use = models.TextField()
    prohibited_use = models.TextField(
        default='Not for autonomous clinical diagnosis, triage, or treatment decisions without authorized validation and clinician oversight.'
    )
    known_limitations = models.TextField(blank=True)
    evaluation_summary = models.TextField(blank=True)
    leakage_check_passed = models.BooleanField(
        default=False,
        help_text='Confirms patient/subject-level split & train/test leakage audit passed.',
    )
    leakage_checked_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='model_leakage_checks',
    )
    leakage_checked_at = models.DateTimeField(null=True, blank=True)
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='owned_models',
    )
    release_state = models.CharField(max_length=24, choices=ReleaseState.choices, default=ReleaseState.DRAFT)
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='approved_model_releases',
    )
    approved_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    objects = ModelVersionQuerySet.as_manager()

    class Meta:
        unique_together = ('model_id', 'version')
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.model_id} v{self.version}'

    def clean(self):
        super().clean()
        if release_rules.is_newly_approved(self):
            raise ValidationError({'release_state': release_rules.APPROVE_ON_ITS_PAGE})
        release_rules.check_before_saving(self)

    def save(self, *args, **kwargs):
        try:
            with transaction.atomic():
                release_rules.check_before_saving(self, kwargs.get('update_fields'), lock=True)
                super().save(*args, **kwargs)
        except release_rules.SignedStays:
            release_rules.write_down_refusal(self)
            raise

    def get_absolute_url(self):
        return reverse('research:model_detail', kwargs={'pk': self.pk})

    @property
    def model_card_completeness(self) -> int:
        checks = [
            bool(self.intended_use.strip()),
            bool(self.prohibited_use.strip()),
            bool(self.known_limitations.strip()),
            bool(self.artifact_checksum.strip()),
            bool(self.training_run_id),
            self.evaluation_reports.exists(),
        ]
        return int(round((sum(1 for c in checks if c) / len(checks)) * 100))

    def approval_blockers(self) -> list[str]:
        """Responsible AI release gate (Spec Section 6): checks required before named human sign-off."""
        blockers = []
        if self.model_card_completeness < 100:
            blockers.append(f'Model card completeness is {self.model_card_completeness}% (100% required).')
        if not self.leakage_check_passed:
            blockers.append('Data leakage / patient-level split check has not been signed off.')
        return blockers + release_rules.signature_blockers(self)

    def approve_for_release(self, approver) -> None:
        """The only way to an approved version. Nobody approves their own work, see ``research.release_rules``."""
        release_rules.refuse_own_work(self, approver)
        blockers = self.approval_blockers()
        if blockers:
            raise ValidationError(' '.join(blockers))
        self.release_state = self.ReleaseState.PILOT_APPROVED
        self.approved_by = approver
        self.approved_at = timezone.now()
        self.save(update_fields=['release_state', 'approved_by', 'approved_at'])


class EvaluationReport(models.Model):
    """Formal technical or clinical evaluation report linked to a ModelVersion (Section 8.2-8.4)."""

    model_version = models.ForeignKey(ModelVersion, on_delete=models.CASCADE, related_name='evaluation_reports')
    test_protocol = models.CharField(max_length=180)
    cohort_description = models.TextField()
    roc_auc = models.DecimalField(max_digits=5, decimal_places=4, null=True, blank=True)
    pr_auc = models.DecimalField(max_digits=5, decimal_places=4, null=True, blank=True)
    sensitivity = models.DecimalField(max_digits=5, decimal_places=4, null=True, blank=True)
    specificity = models.DecimalField(max_digits=5, decimal_places=4, null=True, blank=True)
    f1_score = models.DecimalField(max_digits=5, decimal_places=4, null=True, blank=True)
    brier_score = models.DecimalField(max_digits=5, decimal_places=4, null=True, blank=True)
    ece_calibration = models.DecimalField(
        max_digits=5,
        decimal_places=4,
        null=True,
        blank=True,
        help_text='Expected Calibration Error (lower is better calibrated).',
    )
    subgroup_audit_passed = models.BooleanField(
        default=False,
        help_text='Confirms demographic/site subgroup parity audit was reviewed.',
    )
    calibration_notes = models.TextField(blank=True)
    metrics = models.JSONField(default=dict, blank=True)
    confidence_intervals = models.TextField(blank=True)
    subgroup_results = models.TextField(blank=True)
    failure_analysis = models.TextField(blank=True)
    limitations = models.TextField()
    reviewer = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='reviewed_evaluations',
    )
    signed_off_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f'Evaluation for {self.model_version} ({self.test_protocol})'

    def clean(self):
        super().clean()
        release_rules.check_evaluation(self)

    def save(self, *args, **kwargs):
        release_rules.check_evaluation(self)
        merged = dict(self.metrics or {})
        structured = {
            'roc_auc': self.roc_auc,
            'pr_auc': self.pr_auc,
            'sensitivity': self.sensitivity,
            'specificity': self.specificity,
            'f1_score': self.f1_score,
            'brier_score': self.brier_score,
            'ece_calibration': self.ece_calibration,
        }
        for key, val in structured.items():
            if val is not None:
                merged[key] = float(val)
        self.metrics = merged
        super().save(*args, **kwargs)


class PublicationQuerySet(DivisionRecordQuerySet):
    division_path = 'related_study__division'

    def public(self):
        """A published paper is permanent. Anything earlier follows the division of its study."""
        published = models.Q(submission_status=Publication.SubmissionStatus.PUBLISHED)
        return self.filter(in_public_division(self.division_path) | published, is_public=True)


class Publication(models.Model):
    """Scientific manuscript and publication record (Section 8.2 & 10.1)."""

    class SubmissionStatus(models.TextChoices):
        DRAFT = 'draft', 'Manuscript Draft'
        PREPRINT = 'preprint', 'Preprint'
        UNDER_REVIEW = 'under_review', 'Peer Review'
        ACCEPTED = 'accepted', 'Accepted'
        PUBLISHED = 'published', 'Published'

    title = models.CharField(max_length=240)
    authors = models.CharField(max_length=300)
    affiliations = models.CharField(max_length=300, blank=True)
    abstract = models.TextField()
    venue = models.CharField(max_length=180, blank=True)
    doi = models.CharField(max_length=120, blank=True)
    submission_status = models.CharField(
        max_length=20,
        choices=SubmissionStatus.choices,
        default=SubmissionStatus.DRAFT,
    )
    related_study = models.ForeignKey(
        ResearchStudy,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='publications',
    )
    file_link = models.URLField(blank=True)
    published_date = models.DateField(null=True, blank=True)
    is_public = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    objects = PublicationQuerySet.as_manager()

    @property
    def public_doi(self) -> str:
        """For public pages, see ``ManuscriptSubmission.public_doi``."""
        return '' if is_invented(self.doi) else self.doi.strip()

    class Meta:
        ordering = ['-published_date', '-created_at']

    def __str__(self):
        return self.title


# =============================================================================
# Phase 4: Clinical Partner & Pilot Validation Portal Models
# =============================================================================


class PartnerOrganization(models.Model):
    """Approved external clinical, academic, ethics, or regulatory validation partner."""

    class InstitutionType(models.TextChoices):
        HOSPITAL = 'hospital', 'Hospital / Clinical Site'
        UNIVERSITY = 'university', 'University / Academic Lab'
        RESEARCH_INSTITUTE = 'research_institute', 'Research Institute'
        ETHICS_BOARD = 'ethics_board', 'Ethics / IRB Committee'
        REGULATORY = 'regulatory', 'Regulatory Advisory Partner'
        OTHER = 'other', 'Company or other organization'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=180, unique=True)
    institution_type = models.CharField(max_length=30, choices=InstitutionType.choices, default=InstitutionType.HOSPITAL)
    country = models.CharField(max_length=80, default='Kenya')
    dua_reference = models.CharField(max_length=120, blank=True, help_text='Signed Data Use / Confidentiality Agreement ID')
    ethics_reference = models.CharField(max_length=120, blank=True, help_text='Institutional ethics / IRB reference')
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['name']

    def __str__(self):
        return f'{self.name} ({self.get_institution_type_display()})'


class PartnerStudyAccess(models.Model):
    """Explicitly scoped external partner grant to view a specific ResearchStudy and its Model Cards."""

    class AccessRole(models.TextChoices):
        REVIEWER = 'reviewer', 'Clinical / Ethics Reviewer'
        VALIDATOR = 'validator', 'External Validation Lead'
        OBSERVER = 'observer', 'Protocol Observer'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(PartnerOrganization, on_delete=models.CASCADE, related_name='study_grants')
    partner_user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='partner_study_grants',
    )
    study = models.ForeignKey(ResearchStudy, on_delete=models.CASCADE, related_name='partner_grants')
    access_role = models.CharField(max_length=24, choices=AccessRole.choices, default=AccessRole.REVIEWER)
    nda_confirmed = models.BooleanField(default=True)
    is_active = models.BooleanField(default=True)
    expires_at = models.DateField(null=True, blank=True)
    granted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='granted_partner_accesses',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ('partner_user', 'study')
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.partner_user} -> {self.study.study_id} ({self.organization.name})'


class PartnerReviewNote(models.Model):
    """Structured external clinical, safety, bias, or ethics review note submitted through the Partner Portal."""

    class Category(models.TextChoices):
        CLINICAL_SAFETY = 'clinical_safety', 'Clinical Safety'
        PROTOCOL_ETHICS = 'protocol_ethics', 'Protocol & Ethics'
        SUBGROUP_BIAS = 'subgroup_bias', 'Subgroup Parity & Bias'
        USABILITY = 'usability', 'Clinical Workflow & Usability'
        REGULATORY = 'regulatory', 'Regulatory Readiness'

    class Severity(models.TextChoices):
        INFO = 'info', 'Informational'
        ADVISORY = 'advisory', 'Advisory Recommendation'
        BLOCKER = 'blocker', 'Safety / Governance Blocker'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    study = models.ForeignKey(ResearchStudy, on_delete=models.CASCADE, related_name='partner_reviews')
    model_version = models.ForeignKey(
        ModelVersion,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='partner_reviews',
    )
    organization = models.ForeignKey(
        PartnerOrganization,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='review_notes',
    )
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='partner_review_notes',
    )
    category = models.CharField(max_length=24, choices=Category.choices, default=Category.CLINICAL_SAFETY)
    severity = models.CharField(max_length=16, choices=Severity.choices, default=Severity.ADVISORY)
    summary = models.CharField(max_length=200)
    details = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f'[{self.get_severity_display()}] {self.summary}'



# =============================================================================
# Research Institute Platform Models - Modules M1 through M14
# (Per Research Institute Platform: System Specification)
# =============================================================================


class ResearcherProfile(models.Model):
    """M1 & M11: Researcher identity, ORCID, expertise, COI, and reviewer registry."""

    class Track(models.TextChoices):
        PI = 'pi', 'Principal Investigator'
        COMPUTATIONAL = 'computational', 'Computational Scientist'
        WET_LAB = 'wet_lab', 'Wet-Lab Scientist'
        ML_ENGINEER = 'ml_engineer', 'ML Engineer'
        DATA_STEWARD = 'data_steward', 'Data Steward'
        COLLABORATOR = 'collaborator', 'External Collaborator'
        STUDENT = 'student', 'Student / Trainee'
        EDITOR = 'editor', 'Journal Editor'
        REVIEWER = 'reviewer', 'Peer Reviewer'
        COMPLIANCE = 'compliance', 'Compliance / Ethics Officer'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='researcher_profile',
    )
    orcid = models.CharField(max_length=40, blank=True, help_text='e.g. 0000-0002-1825-0097')
    affiliation = models.CharField(max_length=200, blank=True)
    track = models.CharField(max_length=24, choices=Track.choices, default=Track.COMPUTATIONAL)
    expertise_tags = models.CharField(max_length=300, blank=True, help_text='Comma-separated keywords')
    bio = models.TextField(blank=True)
    conflict_of_interest = models.TextField(
        blank=True,
        default='None declared.',
        help_text='Declared financial, institutional, or personal conflicts of interest.',
    )
    is_verified_reviewer = models.BooleanField(default=False)
    reviewer_workload_limit = models.PositiveSmallIntegerField(default=3)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['user__full_name', 'user__email']

    def __str__(self):
        orcid_part = f' ({self.orcid})' if self.orcid else ''
        return f'{self.user}{orcid_part}'


class DataAccessRequest(models.Model):
    """
    M1: Controlled / restricted dataset access request tied to a project/study and expiry date.
    Admin rights do not bypass controlled-data access governance.
    """

    class Status(models.TextChoices):
        PENDING = 'pending', 'Pending Data Steward Review'
        APPROVED = 'approved', 'Approved'
        DENIED = 'denied', 'Denied'
        EXPIRED = 'expired', 'Expired'
        REVOKED = 'revoked', 'Revoked'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    request_code = models.CharField(max_length=40, unique=True, help_text='e.g. DAR-2026-001')
    dataset = models.ForeignKey(Dataset, on_delete=models.CASCADE, related_name='access_requests')
    study = models.ForeignKey(ResearchStudy, on_delete=models.CASCADE, related_name='data_access_requests')
    requester = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='data_access_requests',
    )
    justification = models.TextField(help_text='Scientific justification & intended analysis scope.')
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.PENDING)
    expires_at = models.DateField(help_text='Mandatory expiry date for controlled/restricted data access.')
    dua_verified = models.BooleanField(default=False)
    ethics_verified = models.BooleanField(default=False)
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='reviewed_data_access_requests',
    )
    second_approver = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='second_approved_data_access_requests',
        help_text='Required for Restricted (re-identifiable) datasets (two-person rule).',
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    review_notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.request_code} ({self.dataset.dataset_id} -> {self.requester})'

    @property
    def is_currently_valid(self) -> bool:
        if self.status != self.Status.APPROVED:
            return False
        if self.expires_at and self.expires_at < timezone.localdate():
            return False
        if self.requester_id in {self.reviewed_by_id, self.second_approver_id}:
            return False  # Nobody approves their own request.
        if self.dataset.access_class == Dataset.AccessClass.RESTRICTED:
            return bool(self.second_approver_id) and self.second_approver_id != self.reviewed_by_id
        return True


class Biosample(models.Model):
    """M2 (LIMS): Biological & clinical sample registry with barcode, freezer location, lineage & consent."""

    class BiosafetyLevel(models.TextChoices):
        BSL1 = 'bsl1', 'BSL-1 (Standard Low Risk)'
        BSL2 = 'bsl2', 'BSL-2 (Human Blood / Clinical Specimens)'
        BSL3 = 'bsl3', 'BSL-3 (High-Containment Pathogen)'
        DUAL_USE = 'dual_use', 'Flagged Pathogen / Dual-Use (Extra Approval)'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    sample_id = models.CharField(max_length=48, unique=True, help_text='e.g. SMP-CARDIO-001')
    barcode = models.CharField(max_length=64, unique=True, blank=True)
    study = models.ForeignKey(ResearchStudy, on_delete=models.CASCADE, related_name='biosamples')
    parent_sample = models.ForeignKey(
        'self',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='child_aliquots',
        help_text='Parent specimen for aliquot/extract/library lineage.',
    )
    organism_taxon = models.CharField(max_length=140, default='Homo sapiens (NCBI:txid9606)')
    tissue_source = models.CharField(max_length=140, help_text='e.g. Peripheral whole blood (UBERON:0000178)')
    sample_type = models.CharField(max_length=80, default='Aliquot / Extract')
    collection_date = models.DateField(null=True, blank=True)
    freezer_location = models.CharField(max_length=140, blank=True, help_text='e.g. Freezer-B2 / Rack-4 / Box-12 / Slot-A3')
    plate_batch_ref = models.CharField(max_length=80, blank=True, help_text='e.g. PLATE-2026-04-SEQ')
    consent_verified = models.BooleanField(default=True)
    consent_allowed_uses = models.CharField(
        max_length=240,
        default='General biomedical & cardiometabolic research (de-identified)',
    )
    consent_expires_at = models.DateField(null=True, blank=True)
    biosafety_level = models.CharField(max_length=16, choices=BiosafetyLevel.choices, default=BiosafetyLevel.BSL2)
    biosafety_flagged = models.BooleanField(default=False, help_text='Requires Biosafety Officer approval before use.')
    biosafety_approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='biosafety_approved_samples',
    )
    linked_datasets = models.ManyToManyField(Dataset, blank=True, related_name='source_samples')
    notes = models.TextField(blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='created_biosamples',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['sample_id']

    def save(self, *args, **kwargs):
        if not self.barcode:
            self.barcode = f'MLT-{self.sample_id}'
        if self.biosafety_level in {self.BiosafetyLevel.BSL3, self.BiosafetyLevel.DUAL_USE}:
            self.biosafety_flagged = True
        super().save(*args, **kwargs)

    def __str__(self):
        return f'{self.sample_id} ({self.tissue_source})'


class LabNotebookEntry(models.Model):
    """M2 (ELN): Versioned Electronic Lab Notebook with SHA-256 digital sign-off lock (immutable once signed)."""

    class TemplateType(models.TextChoices):
        WET_LAB_ASSAY = 'wet_lab_assay', 'Wet-Lab Assay Protocol'
        SEQUENCING_PREP = 'sequencing_prep', 'Library Prep & Sequencing'
        COMPUTATIONAL = 'computational', 'Computational Analysis Log'
        CLINICAL_SOP = 'clinical_sop', 'Clinical Cohort & Biosignal SOP'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    entry_id = models.CharField(max_length=48, unique=True, help_text='e.g. ELN-2026-001')
    title = models.CharField(max_length=200)
    study = models.ForeignKey(ResearchStudy, on_delete=models.CASCADE, related_name='notebook_entries')
    protocol_version = models.CharField(max_length=40, default='v1.0')
    template_type = models.CharField(max_length=24, choices=TemplateType.choices, default=TemplateType.COMPUTATIONAL)
    content = models.TextField()
    samples = models.ManyToManyField(Biosample, blank=True, related_name='notebook_entries')
    datasets = models.ManyToManyField(Dataset, blank=True, related_name='notebook_entries')
    experiment_run = models.ForeignKey(
        ExperimentRun,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='notebook_entries',
    )
    version = models.PositiveIntegerField(default=1)
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='notebook_entries',
    )
    signed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='signed_notebook_entries',
    )
    signed_at = models.DateTimeField(null=True, blank=True)
    content_hash_sha256 = models.CharField(max_length=64, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name_plural = 'Lab notebook entries'
        ordering = ['-updated_at']

    def compute_content_hash(self) -> str:
        raw = f'{self.entry_id}|{self.title}|{self.protocol_version}|{self.version}|{self.content}'.encode('utf-8')
        return hashlib.sha256(raw).hexdigest()

    def sign_and_lock(self, signer) -> None:
        if self.signed_at is not None:
            raise ValidationError('This ELN entry is already signed and locked.')
        self.signed_by = signer
        self.signed_at = timezone.now()
        self.content_hash_sha256 = self.compute_content_hash()
        super().save(update_fields=['signed_by', 'signed_at', 'content_hash_sha256', 'updated_at'])

    def save(self, *args, **kwargs):
        if not self._state.adding:
            existing = LabNotebookEntry.objects.filter(pk=self.pk).values('signed_at').first()
            if existing and existing['signed_at'] is not None:
                raise ValidationError('Signed ELN entries are immutable and cannot be modified.')
        super().save(*args, **kwargs)

    def __str__(self):
        lock = ' [SIGNED]' if self.signed_at else ''
        return f'{self.entry_id} - {self.title}{lock}'


class DatasetFile(models.Model):
    """M3: Individual checksummed bioinformatics/medical files belonging to a Dataset."""

    class QCStatus(models.TextChoices):
        PENDING = 'pending', 'Pending QC'
        PASSED = 'passed', 'QC Passed'
        WARNING = 'warning', 'QC Warning'
        FAILED = 'failed', 'QC Failed'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    dataset = models.ForeignKey(Dataset, on_delete=models.CASCADE, related_name='files')
    filename = models.CharField(max_length=200)
    path_uri = models.CharField(max_length=320, help_text='Immutable object-storage URI (e.g. s3://...)')
    file_format = models.CharField(max_length=24, choices=Dataset.FileFormat.choices, default=Dataset.FileFormat.OTHER)
    size_bytes = models.BigIntegerField(default=0)
    checksum_sha256 = models.CharField(max_length=64, help_text='SHA-256 verification digest')
    storage_tier = models.CharField(
        max_length=16,
        choices=Dataset.StorageTier.choices,
        default=Dataset.StorageTier.WARM,
    )
    qc_status = models.CharField(max_length=16, choices=QCStatus.choices, default=QCStatus.PASSED)
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='uploaded_dataset_files',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['filename']

    def __str__(self):
        return f'{self.dataset.dataset_id} / {self.filename}'


class ReferenceDataAsset(models.Model):
    """M3: Versioned reference genomes (GRCh38), gene annotations, aligner indexes, and public DBs."""

    class Category(models.TextChoices):
        GENOME = 'genome', 'Reference Genome Assembly'
        ANNOTATION = 'annotation', 'Gene / Transcript Annotation'
        INDEX = 'index', 'Aligner / Index Bundle'
        DATABASE = 'database', 'Public Biological / Clinical Database'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    asset_id = models.CharField(max_length=48, unique=True, help_text='e.g. REF-GRCH38-P14')
    name = models.CharField(max_length=180)
    version = models.CharField(max_length=48)
    category = models.CharField(max_length=20, choices=Category.choices, default=Category.GENOME)
    organism = models.CharField(max_length=140, default='Homo sapiens (NCBI:txid9606)')
    source_url = models.URLField(blank=True)
    storage_uri = models.CharField(max_length=300, blank=True)
    checksum_sha256 = models.CharField(max_length=64, blank=True)
    description = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['category', 'name']

    def __str__(self):
        return f'{self.asset_id} - {self.name} ({self.version})'


class WorkflowPipeline(models.Model):
    """M4: Curated bioinformatics & AI workflow library (Nextflow, Snakemake, CWL, OCI containers)."""

    class Engine(models.TextChoices):
        NEXTFLOW = 'nextflow', 'Nextflow'
        SNAKEMAKE = 'snakemake', 'Snakemake'
        CWL = 'cwl', 'Common Workflow Language (CWL)'
        CONTAINER = 'container', 'OCI Container Job'

    class Category(models.TextChoices):
        RNA_SEQ = 'rna_seq', 'RNA-seq Expression'
        VARIANT_CALLING = 'variant_calling', 'Variant Calling (WGS/WES)'
        SINGLE_CELL = 'single_cell', 'Single-Cell Transcriptomics'
        METAGENOMICS = 'metagenomics', 'Metagenomics & Pathogen ID'
        PROTEOMICS = 'proteomics', 'Proteomics (Mass Spec)'
        STRUCTURE = 'structure', 'Protein Structure Prediction'
        ECG_SIGNAL = 'ecg_signal', 'ECG & Biosignal Processing'
        CLINICAL_ML = 'clinical_ml', 'Clinical / Metabolic ML Training'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    pipeline_id = models.CharField(max_length=48, unique=True, help_text='e.g. PIPE-NF-RNASEQ')
    name = models.CharField(max_length=160)
    version = models.CharField(max_length=32, default='1.0.0')
    engine = models.CharField(max_length=20, choices=Engine.choices, default=Engine.NEXTFLOW)
    category = models.CharField(max_length=24, choices=Category.choices, default=Category.ECG_SIGNAL)
    description = models.TextField()
    git_repository = models.CharField(max_length=240, blank=True)
    git_tag = models.CharField(max_length=64, default='v1.0.0')
    container_image_digest = models.CharField(
        max_length=140,
        help_text='Pinned OCI image with sha256 digest for bit-reproducible execution.',
    )
    parameter_schema = models.JSONField(default=dict, blank=True)
    est_cost_usd_per_run = models.DecimalField(max_digits=8, decimal_places=2, default=Decimal('4.50'))
    is_curated = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['category', 'name']

    def __str__(self):
        return f'{self.name} v{self.version} ({self.get_engine_display()})'


class WorkflowRun(models.Model):
    """M4: Tracked pipeline execution run with pinned container, queue, compute cost, and retry/resume lineage."""

    class Status(models.TextChoices):
        QUEUED = 'queued', 'Queued'
        RUNNING = 'running', 'Running'
        COMPLETED = 'completed', 'Completed'
        FAILED = 'failed', 'Failed'
        CACHED = 'cached', 'Completed (Cached)'

    class QueueName(models.TextChoices):
        CPU_STANDARD = 'cpu-standard', 'CPU Standard Pool'
        GPU_A100 = 'gpu-a100', 'GPU Accelerator Pool'
        HPC_SLURM = 'hpc-slurm', 'Institutional HPC / Slurm'
        SANDBOX = 'sandbox', 'Restricted Data Sandbox'

    class Priority(models.TextChoices):
        LOW = 'low', 'Low / Spot'
        NORMAL = 'normal', 'Normal'
        HIGH = 'high', 'High Priority'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    run_id = models.CharField(max_length=48, unique=True, help_text='e.g. WFR-2026-001')
    pipeline = models.ForeignKey(WorkflowPipeline, on_delete=models.PROTECT, related_name='runs')
    study = models.ForeignKey(ResearchStudy, on_delete=models.CASCADE, related_name='workflow_runs')
    parent_run = models.ForeignKey(
        'self',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='retry_runs',
        help_text='Original run when launched via Resume / Retry.',
    )
    launched_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='workflow_runs',
    )
    queue_name = models.CharField(max_length=24, choices=QueueName.choices, default=QueueName.CPU_STANDARD)
    priority = models.CharField(max_length=12, choices=Priority.choices, default=Priority.NORMAL)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.QUEUED)
    parameters = models.JSONField(default=dict, blank=True)
    container_digest_used = models.CharField(max_length=140, blank=True)
    input_datasets = models.ManyToManyField(Dataset, blank=True, related_name='workflow_inputs')
    output_datasets = models.ManyToManyField(Dataset, blank=True, related_name='workflow_outputs')
    cpu_hours = models.DecimalField(max_digits=8, decimal_places=2, default=Decimal('0.00'))
    gpu_hours = models.DecimalField(max_digits=8, decimal_places=2, default=Decimal('0.00'))
    est_cost_usd = models.DecimalField(max_digits=8, decimal_places=2, default=Decimal('0.00'))
    energy_kwh = models.DecimalField(max_digits=8, decimal_places=3, default=Decimal('0.000'))
    execution_log = models.TextField(blank=True)
    started_at = models.DateTimeField(default=timezone.now)
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-started_at']

    def save(self, *args, **kwargs):
        if not self.container_digest_used and self.pipeline_id:
            self.container_digest_used = self.pipeline.container_image_digest
        super().save(*args, **kwargs)

    def __str__(self):
        return f'{self.run_id} ({self.pipeline.name} - {self.get_status_display()})'


class AnalysisSession(models.Model):
    """M5: Managed JupyterLab / RStudio interactive analysis sessions with reproducible environments."""

    class Tool(models.TextChoices):
        JUPYTERLAB = 'jupyterlab', 'JupyterLab (Python / PyTorch / Scanpy)'
        RSTUDIO = 'rstudio', 'RStudio Server (Bioconductor / Tidyverse)'

    class Status(models.TextChoices):
        RUNNING = 'running', 'Running'
        STOPPED = 'stopped', 'Stopped'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    session_id = models.CharField(max_length=48, unique=True, help_text='e.g. SES-2026-001')
    study = models.ForeignKey(ResearchStudy, on_delete=models.CASCADE, related_name='analysis_sessions')
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='analysis_sessions',
    )
    tool = models.CharField(max_length=20, choices=Tool.choices, default=Tool.JUPYTERLAB)
    environment_image = models.CharField(
        max_length=160,
        default='ghcr.io/multition/bio-jupyter:py312-2026.04',
    )
    cpu_cores = models.PositiveSmallIntegerField(default=4)
    memory_gb = models.PositiveSmallIntegerField(default=16)
    gpu_enabled = models.BooleanField(default=False)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.RUNNING)
    workspace_mount_uri = models.CharField(max_length=240, blank=True)
    notebook_report_url = models.CharField(
        max_length=240,
        blank=True,
        help_text='Published read-only HTML/PDF notebook report link.',
    )
    started_at = models.DateTimeField(auto_now_add=True)
    stopped_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-started_at']

    def __str__(self):
        return f'{self.session_id} ({self.get_tool_display()})'


class ModelMonitoringSnapshot(models.Model):
    """M6: Post-deployment / pilot monitoring for input drift, latency, and ongoing labelled accuracy."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    model_version = models.ForeignKey(ModelVersion, on_delete=models.CASCADE, related_name='monitoring_snapshots')
    recorded_at = models.DateTimeField(default=timezone.now)
    input_drift_score = models.DecimalField(
        max_digits=5,
        decimal_places=4,
        help_text='Population Stability Index (PSI) or Wasserstein drift score (alert > 0.20).',
    )
    eval_accuracy = models.DecimalField(max_digits=5, decimal_places=4, null=True, blank=True)
    latency_p95_ms = models.DecimalField(max_digits=7, decimal_places=2, default=Decimal('42.00'))
    request_count = models.PositiveIntegerField(default=0)
    alert_triggered = models.BooleanField(default=False)
    notes = models.TextField(blank=True)

    class Meta:
        ordering = ['-recorded_at']

    def save(self, *args, **kwargs):
        if self.input_drift_score is not None and self.input_drift_score >= Decimal('0.2000'):
            self.alert_triggered = True
        super().save(*args, **kwargs)

    def __str__(self):
        return f'{self.model_version} @ {self.recorded_at:%Y-%m-%d} (drift={self.input_drift_score})'


class KnowledgeArticle(models.Model):
    """M8: Internal institute wiki for protocols, SOPs, tool guides, onboarding, and governance policies."""

    class Category(models.TextChoices):
        PROTOCOL = 'protocol', 'Wet-Lab / Clinical Protocol'
        SOP = 'sop', 'Standard Operating Procedure (SOP)'
        TOOL_GUIDE = 'tool_guide', 'Pipeline & Tool Guide'
        ONBOARDING = 'onboarding', 'Researcher Onboarding'
        POLICY = 'policy', 'Data Governance & Ethics Policy'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    slug = models.SlugField(max_length=120, unique=True)
    title = models.CharField(max_length=200)
    category = models.CharField(max_length=20, choices=Category.choices, default=Category.SOP)
    version = models.CharField(max_length=24, default='v1.0')
    tags = models.CharField(max_length=240, blank=True)
    body = models.TextField()
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='knowledge_articles',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['category', 'title']

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = slugify(self.title)[:110]
        super().save(*args, **kwargs)

    def __str__(self):
        return f'{self.title} ({self.version})'


class LiteratureReference(models.Model):
    """M8: Institute literature library (PubMed / bioRxiv / DOI references with BibTeX export)."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    pmid = models.CharField(max_length=32, blank=True, help_text='PubMed ID if available')
    doi = models.CharField(max_length=120, blank=True)
    title = models.CharField(max_length=260)
    authors = models.CharField(max_length=320)
    journal = models.CharField(max_length=180, blank=True)
    year = models.PositiveSmallIntegerField(default=2026)
    abstract = models.TextField(blank=True)
    pdf_url = models.URLField(blank=True)
    tags = models.CharField(max_length=240, blank=True)
    related_study = models.ForeignKey(
        ResearchStudy,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='literature_references',
    )
    added_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='added_literature',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-year', 'title']

    def __str__(self):
        return f'{self.title} ({self.year})'


class AssistantQueryLog(models.Model):
    """
    M8: Audit log for the RBAC-safe grounded Research Assistant.
    Every prompt, grounded response, source citation, and user accuracy flag is logged.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='assistant_queries',
    )
    query_text = models.TextField()
    response_text = models.TextField()
    citations = models.JSONField(default=list, blank=True)
    unverified_notice_shown = models.BooleanField(default=True)
    flagged_inaccurate = models.BooleanField(default=False)
    flag_reason = models.CharField(max_length=240, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f'Assistant query by {self.user} @ {self.created_at:%Y-%m-%d %H:%M}'


class ResearchGrant(models.Model):
    """M9 & M10: Grants tracker linking funders, budgets, compute quotas, and reporting deadlines."""

    class Status(models.TextChoices):
        PENDING = 'pending', 'Application Pending'
        ACTIVE = 'active', 'Active Grant'
        COMPLETED = 'completed', 'Completed'
        CLOSED = 'closed', 'Closed / Archived'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    grant_code = models.CharField(max_length=48, unique=True, help_text='e.g. GRT-WELLCOME-2026')
    title = models.CharField(max_length=220)
    funder = models.CharField(max_length=180)
    study = models.ForeignKey(
        ResearchStudy,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='grants',
    )
    principal_investigator = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='grants_led',
    )
    billing_code = models.CharField(max_length=64, blank=True, help_text='Internal compute cost-center code')
    total_budget_usd = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'))
    compute_quota_usd = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0.00'))
    compute_spend_usd = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0.00'))
    start_date = models.DateField(null=True, blank=True)
    end_date = models.DateField(null=True, blank=True)
    next_report_due = models.DateField(null=True, blank=True)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.ACTIVE)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    @property
    def compute_utilization_pct(self) -> int:
        if not self.compute_quota_usd or self.compute_quota_usd <= 0:
            return 0
        return min(100, int(round((self.compute_spend_usd / self.compute_quota_usd) * 100)))

    def __str__(self):
        return f'{self.grant_code} - {self.title}'


class ResearchCall(models.Model):
    """M11 & M12: Open calls for researchers, fellowships, and abstract/manuscript submissions."""

    class CallType(models.TextChoices):
        RESEARCHER_POSITION = 'researcher_position', 'Open Researcher Position'
        FELLOWSHIP = 'fellowship', 'Visiting Fellowship / Studentship'
        ABSTRACT_CALL = 'abstract_call', 'Call for Research Abstracts & Papers'

    class ReviewMode(models.TextChoices):
        SINGLE_BLIND = 'single_blind', 'Single-Blind Peer Review'
        DOUBLE_BLIND = 'double_blind', 'Double-Blind Peer Review'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    slug = models.SlugField(max_length=120, unique=True)
    title = models.CharField(max_length=220)
    call_type = models.CharField(max_length=24, choices=CallType.choices, default=CallType.ABSTRACT_CALL)
    field = models.CharField(max_length=140, default='Cardiometabolic & Biomedical AI')
    description = models.TextField()
    journal = models.ForeignKey(
        'publishing.Journal',
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='research_calls',
        help_text='The journal that takes the papers of a call for papers. Its review rules and fees apply.',
    )
    review_mode = models.CharField(max_length=20, choices=ReviewMode.choices, default=ReviewMode.DOUBLE_BLIND)
    submission_fee_usd = models.DecimalField(
        max_digits=8,
        decimal_places=2,
        default=Decimal('0.00'),
        help_text='Optional abstract submission fee in USD (0.00 = free submission).',
    )
    publication_fee_usd = models.DecimalField(
        max_digits=8,
        decimal_places=2,
        default=Decimal('150.00'),
        help_text='Article publication fee in USD charged after editorial acceptance (waivers available).',
    )
    deadline = models.DateField(null=True, blank=True)
    is_open = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = slugify(self.title)[:110]
        super().save(*args, **kwargs)

    def __str__(self):
        return f'{self.title} ({self.get_call_type_display()})'


class CallPaper(models.Model):
    """A journal paper that was sent as an answer to a call."""

    call = models.ForeignKey(ResearchCall, on_delete=models.CASCADE, related_name='papers')
    manuscript = models.OneToOneField('publishing.Manuscript', on_delete=models.CASCADE, related_name='call_answer')
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f'{self.manuscript.manuscript_number} for {self.call.title}'


class ResearcherApplication(models.Model):
    """M11: Candidate application from the public Call for Researchers with screening & 1-click onboarding."""

    class Stage(models.TextChoices):
        APPLIED = 'applied', 'Applied'
        SHORTLISTED = 'shortlisted', 'Shortlisted'
        INTERVIEW = 'interview', 'Interview'
        ACCEPTED = 'accepted', 'Accepted & Onboarded'
        REJECTED = 'rejected', 'Rejected'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    call = models.ForeignKey(ResearchCall, on_delete=models.CASCADE, related_name='applications')
    full_name = models.CharField(max_length=160)
    email = models.EmailField()
    orcid = models.CharField(max_length=40, blank=True)
    affiliation = models.CharField(max_length=200)
    research_interests = models.TextField()
    cv_url = models.URLField(blank=True, help_text='Link to CV, Google Scholar, or portfolio PDF')
    referees = models.TextField(blank=True, help_text='Names & institutional emails of 2 referees')
    cover_note = models.TextField(blank=True)
    stage = models.CharField(max_length=16, choices=Stage.choices, default=Stage.APPLIED)
    screener_score = models.PositiveSmallIntegerField(null=True, blank=True, help_text='Internal score (1-10)')
    screener_notes = models.TextField(blank=True)
    onboarded_user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='researcher_applications',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.full_name} -> {self.call.title} ({self.get_stage_display()})'


def generate_submission_access_token() -> str:
    """Unguessable secret that grants an author (who may have no account) access to their checkout page."""
    return secrets.token_urlsafe(24)


class ManuscriptSubmissionQuerySet(models.QuerySet):
    def public(self):
        """Published and retracted papers. One that moved to a journal is as public as that journal."""
        shown = models.Q(moved_to__isnull=True) | models.Q(moved_to__manuscript__journal__is_active=True)
        states = (ManuscriptSubmission.Status.PUBLISHED, ManuscriptSubmission.Status.RETRACTED)
        return self.filter(shown, status__in=states, published_at__isnull=False)


class ManuscriptSubmission(models.Model):
    """
    M12 & M13: Abstract/manuscript submission, 6-check validation, peer review, and publication lifecycle.
    Strict Rule: Only papers with status='published' (or 'retracted' with visible notice) AND an immutable
    named-editor 'accept' EditorialDecision appear in the Public Approved Papers Library.
    """

    class Status(models.TextChoices):
        DRAFT = 'draft', 'Draft'
        FEE_PENDING = 'fee_pending', 'Submission Fee Pending'
        SUBMITTED = 'submitted', 'Submitted'
        SCREENING = 'screening', 'Editorial Screening'
        UNDER_REVIEW = 'under_review', 'Under Peer Review'
        REVISION_REQUESTED = 'revision_requested', 'Revision Requested'
        APPROVED = 'approved', 'Approved (Pending Copy-Edit / Publication Fee)'
        REJECTED = 'rejected', 'Rejected'
        PUBLISHED = 'published', 'Published (Approved Papers Library)'
        RETRACTED = 'retracted', 'Retracted (Visible Notice)'

    class CopyeditingStatus(models.TextChoices):
        PENDING = 'pending', 'Pending'
        IN_PROGRESS = 'in_progress', 'Copy-Editing & Typesetting'
        PROOF_SENT = 'proof_sent', 'Author Proof Sent'
        COMPLETED = 'completed', 'Final Typeset Ready'

    class NoticeType(models.TextChoices):
        NONE = 'none', 'No Notice'
        CORRECTION = 'correction', 'Published Correction / Erratum'
        RETRACTION = 'retraction', 'Formal Retraction Notice'
        WITHDRAWAL = 'withdrawal', 'Author Withdrawal Notice'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    submission_code = models.CharField(max_length=40, unique=True, help_text='e.g. MS-2026-001')
    slug = models.SlugField(max_length=150, unique=True, blank=True)
    call = models.ForeignKey(
        ResearchCall,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='submissions',
    )
    title = models.CharField(max_length=260)
    abstract = models.TextField()
    keywords = models.CharField(max_length=280, blank=True)
    authors_text = models.TextField(help_text='Author list with affiliations & ORCIDs (one per line or semicolon-separated).')
    corresponding_author = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='manuscript_submissions',
    )
    corresponding_email = models.EmailField()
    access_token = models.CharField(
        max_length=64,
        default=generate_submission_access_token,
        editable=False,
        help_text='Secret token in the private author status & payment link emailed to the corresponding author.',
    )
    field = models.CharField(max_length=140, default='Cardiometabolic AI')
    ethics_statement = models.TextField(blank=True)
    data_availability_statement = models.TextField(blank=True)
    code_availability_statement = models.TextField(blank=True)
    coi_declaration = models.TextField(default='The authors declare no competing financial interests.')
    related_study = models.ForeignKey(
        ResearchStudy,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='manuscript_submissions',
    )
    linked_workflow_run = models.ForeignKey(
        WorkflowRun,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='manuscript_submissions',
        help_text='Attached reproducible pipeline run for platform reproducibility check.',
    )
    pdf_url = models.URLField(blank=True, help_text='Hosted manuscript or typeset PDF link.')
    status = models.CharField(max_length=24, choices=Status.choices, default=Status.SUBMITTED)
    review_mode = models.CharField(
        max_length=20,
        choices=ResearchCall.ReviewMode.choices,
        default=ResearchCall.ReviewMode.DOUBLE_BLIND,
    )
    revision_round = models.PositiveSmallIntegerField(default=1)

    # M12: Six mandatory validation checks
    validation_plagiarism_passed = models.BooleanField(default=False)
    validation_similarity_pct = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    validation_references_passed = models.BooleanField(default=False)
    validation_ethics_passed = models.BooleanField(default=False)
    validation_data_code_passed = models.BooleanField(default=False)
    validation_coi_passed = models.BooleanField(default=False)
    validation_reproducibility_passed = models.BooleanField(default=False)

    # Optional AI pre-screening suggestion (must be editor-confirmed)
    ai_screening_note = models.TextField(blank=True)
    ai_screening_confirmed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='confirmed_ai_screenings',
    )

    # M13: Publication metadata
    copyediting_status = models.CharField(
        max_length=16,
        choices=CopyeditingStatus.choices,
        default=CopyeditingStatus.PENDING,
    )
    author_proof_approved = models.BooleanField(default=False)
    doi = models.CharField(max_length=120, blank=True)
    license_spdx = models.CharField(max_length=60, default='CC-BY-4.0')
    version_label = models.CharField(max_length=24, default='v1.0')
    notice_type = models.CharField(max_length=16, choices=NoticeType.choices, default=NoticeType.NONE)
    notice_text = models.TextField(blank=True)
    approved_at = models.DateTimeField(null=True, blank=True)
    published_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    objects = ManuscriptSubmissionQuerySet.as_manager()

    class Meta:
        ordering = ['-updated_at']

    def save(self, *args, **kwargs):
        if not self.slug:
            base = slugify(self.title)[:110] or self.submission_code.lower()
            candidate = base
            idx = 2
            while ManuscriptSubmission.objects.filter(slug=candidate).exclude(pk=self.pk).exists():
                candidate = f'{base[:100]}-{idx}'
                idx += 1
            self.slug = candidate
        super().save(*args, **kwargs)

    @property
    def article(self):
        """The published article in a journal, once the paper has moved there. Fetch ``moved_to__manuscript__publication_record`` with lists."""
        moved = getattr(self, 'moved_to', None)
        return moved.manuscript.publication_record if moved else None

    def show_what_the_journal_says(self) -> None:
        """A moved paper gets its notices and its DOI in the journal. Put them on this copy, which must not be saved."""
        article = self.article
        if article:
            self.notice_type, self.notice_text = article.notice_type, article.notice_text
            self.doi = article.doi if article.doi_url else ''

    def get_absolute_url(self):
        if self.article:
            return self.article.get_absolute_url()
        return reverse('research_public:paper_detail', kwargs={'slug': self.slug})

    def get_checkout_url(self) -> str:
        """Private author status & payment page link (contains the secret access token)."""
        return reverse(
            'research_public:submission_checkout_private',
            kwargs={'code': self.submission_code, 'token': self.access_token},
        )

    def validation_checks_summary(self) -> list[dict]:
        return [
            {
                'key': 'plagiarism',
                'label': 'Plagiarism & Similarity Check',
                'passed': self.validation_plagiarism_passed,
                'detail': f'{self.validation_similarity_pct}% similarity' if self.validation_similarity_pct is not None else 'Pending scan',
            },
            {
                'key': 'references',
                'label': 'References & DOI Resolution',
                'passed': self.validation_references_passed,
                'detail': 'Verified' if self.validation_references_passed else 'Pending',
            },
            {
                'key': 'ethics',
                'label': 'Ethics & Participant Consent',
                'passed': self.validation_ethics_passed,
                'detail': 'Verified' if self.validation_ethics_passed else 'Pending',
            },
            {
                'key': 'data_code',
                'label': 'Data & Code Availability',
                'passed': self.validation_data_code_passed,
                'detail': 'Verified' if self.validation_data_code_passed else 'Pending',
            },
            {
                'key': 'coi',
                'label': 'Authorship & COI Declaration',
                'passed': self.validation_coi_passed,
                'detail': 'Verified' if self.validation_coi_passed else 'Pending',
            },
            {
                'key': 'reproducibility',
                'label': 'Platform Reproducibility Run',
                'passed': self.validation_reproducibility_passed,
                'detail': self.linked_workflow_run.run_id if self.linked_workflow_run_id else 'No run linked',
            },
        ]

    @property
    def passed_validations_count(self) -> int:
        return sum(1 for item in self.validation_checks_summary() if item['passed'])

    @property
    def public_doi(self) -> str:
        """The DOI without the ones that were made up. Show this one, never ``doi``."""
        return '' if is_invented(self.doi) else self.doi.strip()

    @property
    def is_publicly_visible(self) -> bool:
        return self.status in {self.Status.PUBLISHED, self.Status.RETRACTED} and self.published_at is not None

    def author_list(self) -> list[str]:
        raw = self.authors_text.replace(';', '\n')
        return [line.strip() for line in raw.splitlines() if line.strip()]

    def __str__(self):
        return f'{self.submission_code} - {self.title}'


class PeerReviewAssignment(models.Model):
    """M12: Structured peer review assigned to independent reviewers (2+ required)."""

    SHOWN_IN_EXPORT = frozenset({'confidential_to_editor'})

    class Recommendation(models.TextChoices):
        PENDING = 'pending', 'Review Pending'
        ACCEPT = 'accept', 'Accept'
        MINOR_REVISION = 'minor_revision', 'Minor Revision'
        MAJOR_REVISION = 'major_revision', 'Major Revision'
        REJECT = 'reject', 'Reject'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    submission = models.ForeignKey(ManuscriptSubmission, on_delete=models.CASCADE, related_name='peer_reviews')
    reviewer = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='peer_review_assignments',
    )
    round_number = models.PositiveSmallIntegerField(default=1)
    score_originality = models.PositiveSmallIntegerField(null=True, blank=True, help_text='1-5')
    score_methodology = models.PositiveSmallIntegerField(null=True, blank=True, help_text='1-5')
    score_reproducibility = models.PositiveSmallIntegerField(null=True, blank=True, help_text='1-5')
    score_clarity = models.PositiveSmallIntegerField(null=True, blank=True, help_text='1-5')
    comments_to_author = models.TextField(blank=True)
    confidential_to_editor = models.TextField(blank=True)
    recommendation = models.CharField(max_length=20, choices=Recommendation.choices, default=Recommendation.PENDING)
    coi_declared_none = models.BooleanField(default=True)
    assigned_at = models.DateTimeField(auto_now_add=True)
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        unique_together = ('submission', 'reviewer', 'round_number')
        ordering = ['-assigned_at']

    def __str__(self):
        return f'{self.submission.submission_code} review by {self.reviewer} (R{self.round_number})'


class EditorialDecision(models.Model):
    """
    M12 Rule: A paper reaches 'approved' ONLY via a named editor's decision.
    Every EditorialDecision is strictly IMMUTABLE once written (no edits or deletions).
    """

    class Decision(models.TextChoices):
        ACCEPT = 'accept', 'Accept / Approve for Publication'
        REVISE = 'revise', 'Request Revisions'
        REJECT = 'reject', 'Reject Manuscript'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    submission = models.ForeignKey(ManuscriptSubmission, on_delete=models.CASCADE, related_name='editorial_decisions')
    editor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='editorial_decisions',
    )
    round_number = models.PositiveSmallIntegerField(default=1)
    decision = models.CharField(max_length=16, choices=Decision.choices)
    rationale = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValidationError('Editorial decisions are immutable audit records and cannot be modified.')
        if self.submission.article:
            raise ValidationError('This paper has moved to a journal, so decisions about it are made there.')
        super().save(*args, **kwargs)
        # Apply decision state transition to submission
        sub = self.submission
        if self.decision == self.Decision.ACCEPT:
            sub.status = ManuscriptSubmission.Status.APPROVED
            sub.approved_at = timezone.now()
            sub.save(update_fields=['status', 'approved_at', 'updated_at'])
        elif self.decision == self.Decision.REVISE:
            sub.status = ManuscriptSubmission.Status.REVISION_REQUESTED
            sub.revision_round = max(sub.revision_round, self.round_number) + 1
            sub.save(update_fields=['status', 'revision_round', 'updated_at'])
        elif self.decision == self.Decision.REJECT:
            sub.status = ManuscriptSubmission.Status.REJECTED
            sub.save(update_fields=['status', 'updated_at'])

    def delete(self, *args, **kwargs):
        raise ValidationError('Editorial decisions are immutable audit records and cannot be deleted.')

    def __str__(self):
        return f'{self.submission.submission_code}: {self.get_decision_display()} by {self.editor}'


class FeeRule(models.Model):
    """M14: Configurable USD fee rules for publication fees and optional abstract submission fees."""

    class FeeType(models.TextChoices):
        ABSTRACT_SUBMISSION = 'abstract_submission', 'Abstract Submission Fee (Optional)'
        PUBLICATION_FEE = 'publication_fee', 'Publication Fee (Post-Acceptance)'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=160)
    fee_type = models.CharField(max_length=24, choices=FeeType.choices, default=FeeType.PUBLICATION_FEE)
    amount_usd = models.DecimalField(max_digits=8, decimal_places=2)
    currency = models.CharField(max_length=8, default='USD')
    call = models.ForeignKey(
        ResearchCall,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='fee_rules',
        help_text='Leave blank for institute-wide default rule.',
    )
    waiver_policy = models.TextField(
        default='Full waivers available for authors from low-income countries, student leads, or invited papers.',
    )
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['fee_type', 'name']

    def __str__(self):
        return f'{self.name} ({self.currency} {self.amount_usd})'


class PaymentTransaction(models.Model):
    """
    M14: Paystack payment & waiver ledger for USD submission/publication fees.
    Card details are NEVER stored locally; Paystack webhook verification & idempotency govern status.
    """

    class Status(models.TextChoices):
        PENDING = 'pending', 'Pending Checkout'
        PAID = 'paid', 'Paid (Verified)'
        WAIVED = 'waived', 'Waived by Editor/Admin'
        FAILED = 'failed', 'Failed'
        REFUNDED = 'refunded', 'Refunded'
        EXPIRED = 'expired', 'Expired (Checkout Abandoned)'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    reference = models.CharField(max_length=64, unique=True)
    submission = models.ForeignKey(ManuscriptSubmission, on_delete=models.CASCADE, related_name='payments')
    fee_rule = models.ForeignKey(
        FeeRule,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='transactions',
    )
    fee_type = models.CharField(
        max_length=24,
        choices=FeeRule.FeeType.choices,
        default=FeeRule.FeeType.PUBLICATION_FEE,
    )
    payer_email = models.EmailField()
    payer_user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='research_payments',
    )
    amount_usd = models.DecimalField(max_digits=8, decimal_places=2)
    currency = models.CharField(max_length=8, default='USD')
    paid_amount = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    paid_currency = models.CharField(max_length=8, blank=True)
    exchange_rate = models.DecimalField(
        max_digits=18,
        decimal_places=8,
        null=True,
        blank=True,
        help_text='Units of the paid currency for one unit of the fee currency.',
    )
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.PENDING)
    waiver_reason = models.CharField(max_length=240, blank=True)
    waived_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='waived_payments',
    )
    paystack_reference = models.CharField(max_length=100, blank=True, db_index=True)
    paystack_access_code = models.CharField(max_length=100, blank=True)
    paystack_authorization_url = models.URLField(blank=True)
    webhook_event_id = models.CharField(
        max_length=100,
        unique=True,
        null=True,
        blank=True,
        help_text='Idempotency key preventing duplicate webhook credits.',
    )
    verified_via_api = models.BooleanField(default=False)
    receipt_sent_at = models.DateTimeField(null=True, blank=True)
    paid_at = models.DateTimeField(null=True, blank=True)
    refund_reference = models.CharField(max_length=100, blank=True)
    refunded_at = models.DateTimeField(null=True, blank=True)
    refund_reason = models.CharField(max_length=240, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.reference} - {self.currency} {self.amount_usd} ({self.get_status_display()})'
