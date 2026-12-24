"""
Idempotent synthetic demo seeder for Modules M1-M14 of the Research Institute Platform.
All records are explicitly labelled as synthetic/demo data for local verification and demonstration.
"""

from datetime import date, timedelta
from decimal import Decimal

from django.conf import settings
from django.utils import timezone

from accounts.models import Role
from research.models import (
    AnalysisSession,
    Biosample,
    DataAccessRequest,
    Dataset,
    DatasetFile,
    EditorialDecision,
    FeeRule,
    KnowledgeArticle,
    LabNotebookEntry,
    LiteratureReference,
    ManuscriptSubmission,
    ModelMonitoringSnapshot,
    ModelVersion,
    PaymentTransaction,
    PeerReviewAssignment,
    ReferenceDataAsset,
    ResearchCall,
    ResearcherApplication,
    ResearcherProfile,
    ResearchGrant,
    ResearchStudy,
    WorkflowPipeline,
    WorkflowRun,
)


EXTRA_INSTITUTE_ROLES = [
    {
        'slug': 'data-steward',
        'name': 'Data Steward',
        'description': 'Approves time-bounded controlled/restricted Data Access Requests, manages retention & consent governance.',
        'can_access_research': True,
        'can_manage_research': True,
        'can_view_audit_logs': True,
    },
    {
        'slug': 'wet-lab-scientist',
        'name': 'Wet-Lab Scientist',
        'description': 'Manages LIMS biosamples, plate layouts, biosafety protocols, and Electronic Lab Notebook entries.',
        'can_access_research': True,
    },
    {
        'slug': 'computational-scientist',
        'name': 'Computational Scientist',
        'description': 'Runs curated Nextflow/Snakemake/CWL pipelines, JupyterLab/RStudio sessions, and lineage visualisations.',
        'can_access_research': True,
    },
    {
        'slug': 'journal-editor',
        'name': 'Journal Editor',
        'description': 'Oversees manuscript screening, assigns peer reviewers, records immutable editorial decisions, and manages fee waivers.',
        'can_access_research': True,
        'can_manage_research': True,
    },
    {
        'slug': 'peer-reviewer',
        'name': 'Peer Reviewer',
        'description': 'Conducts structured single/double-blind peer review of assigned manuscripts.',
        'can_access_research': True,
    },
]


def seed_institute_roles() -> dict[str, Role]:
    created = {}
    for spec in EXTRA_INSTITUTE_ROLES:
        role, _ = Role.objects.update_or_create(slug=spec['slug'], defaults=spec)
        created[role.slug] = role
    return created


def seed_research_institute_demo(admin_user, research_user, study: ResearchStudy, dataset: Dataset, exp, model_ver: ModelVersion):
    """Populate realistic synthetic records spanning Modules M1 through M14."""
    today = date.today()
    seed_institute_roles()

    # M1: Researcher Profiles
    ResearcherProfile.objects.get_or_create(
        user=research_user,
        defaults={
            'orcid': '0000-0002-1825-0097',
            'affiliation': 'Multition Research Institute, Nairobi',
            'track': ResearcherProfile.Track.PI,
            'expertise_tags': 'ECG biosignals, cardiometabolic AI, reproducible pipelines, clinical validation',
            'is_verified_reviewer': True,
        },
    )
    ResearcherProfile.objects.get_or_create(
        user=admin_user,
        defaults={
            'orcid': '0000-0001-5109-3700',
            'affiliation': 'Multition Research Institute, Nairobi',
            'track': ResearcherProfile.Track.EDITOR,
            'expertise_tags': 'Clinical AI governance, editorial oversight, data stewardship',
            'is_verified_reviewer': True,
        },
    )

    # Enrich existing synthetic dataset with M3 metadata
    dataset.file_format = Dataset.FileFormat.WFDB
    dataset.storage_tier = Dataset.StorageTier.HOT
    dataset.organism_taxon = 'Homo sapiens (NCBI:txid9606)'
    dataset.assay_type = '12-lead ECG Synthetic Benchmark'
    dataset.tags = 'ecg, synthetic, cardioai, benchmark'
    dataset.retention_until = today + timedelta(days=365)
    dataset.qc_summary = {'records_checked': 1000, 'qc_pass_pct': 99.8, 'snr_db_median': 24.1}
    dataset.save()

    DatasetFile.objects.get_or_create(
        dataset=dataset,
        filename='synth_ecg_cohort_v1.parquet',
        defaults={
            'path_uri': 's3://multition-research-vault/ds-ecg-000/synth_ecg_cohort_v1.parquet',
            'file_format': Dataset.FileFormat.PARQUET,
            'size_bytes': 48_240_120,
            'checksum_sha256': 'a1b2c3d4e5f60718293a4b5c6d7e8f90123456789abcdef0123456789abcdef0',
            'storage_tier': Dataset.StorageTier.HOT,
            'qc_status': DatasetFile.QCStatus.PASSED,
            'uploaded_by': research_user,
        },
    )

    # M1: Controlled Dataset + Approved Data Access Request
    controlled_ds, _ = Dataset.objects.get_or_create(
        dataset_id='DS-GEN-001-SYNTH',
        defaults={
            'name': 'Synthetic Cardiometabolic RNA-seq Cohort (Controlled Fixture)',
            'source': 'Multition Synthetic Omics Generator',
            'modality': 'Bulk RNA-seq',
            'file_format': Dataset.FileFormat.FASTQ,
            'storage_tier': Dataset.StorageTier.WARM,
            'organism_taxon': 'Homo sapiens (NCBI:txid9606)',
            'assay_type': 'Illumina Paired-End RNA-seq (Synthetic)',
            'tags': 'rna-seq, diabetes, metabolic, controlled, synthetic',
            'record_count': 240,
            'size_description': '240 synthetic FASTQ pairs / 12 GB',
            'license_terms': 'Institutional Controlled Research DUA (Synthetic Demo)',
            'permission_status': 'Controlled: Requires Approved Data Access Request',
            'access_class': Dataset.AccessClass.CONTROLLED,
            'storage_reference': 's3://multition-controlled-vault/ds-gen-001-synth/',
            'deidentified_confirmed': True,
            'irb_ethics_verified': True,
            'dua_signed': True,
            'patient_split_enforced': True,
            'subgroup_representation_documented': True,
            'data_owner': admin_user,
        },
    )

    DataAccessRequest.objects.get_or_create(
        request_code='DAR-2026-001',
        defaults={
            'dataset': controlled_ds,
            'study': study,
            'requester': research_user,
            'justification': 'Differential expression benchmark for cardiometabolic pathway verification (synthetic fixture).',
            'status': DataAccessRequest.Status.APPROVED,
            'expires_at': today + timedelta(days=180),
            'dua_verified': True,
            'ethics_verified': True,
            'reviewed_by': admin_user,
            'reviewed_at': timezone.now(),
            'review_notes': 'Approved with 180-day expiry under institutional DUA.',
        },
    )

    # M2: LIMS Biosamples with Parent -> Child Lineage & Signed ELN
    parent_sample, _ = Biosample.objects.get_or_create(
        sample_id='SMP-CARDIO-001',
        defaults={
            'barcode': 'MLT-SMP-CARDIO-001',
            'study': study,
            'organism_taxon': 'Homo sapiens (NCBI:txid9606)',
            'tissue_source': 'Peripheral whole blood (UBERON:0000178) - Synthetic Fixture',
            'sample_type': 'Primary Blood Tube (EDTA)',
            'collection_date': today - timedelta(days=30),
            'freezer_location': 'Freezer-B2 / Rack-1 / Box-04 / Slot-A1',
            'plate_batch_ref': 'BATCH-2026-CARDIO-01',
            'consent_verified': True,
            'consent_allowed_uses': 'Cardiometabolic & genomic research (de-identified synthetic demo)',
            'consent_expires_at': today + timedelta(days=730),
            'biosafety_level': Biosample.BiosafetyLevel.BSL2,
            'created_by': research_user,
        },
    )
    parent_sample.linked_datasets.add(dataset)

    child_aliquot, _ = Biosample.objects.get_or_create(
        sample_id='SMP-CARDIO-001-RNA',
        defaults={
            'barcode': 'MLT-SMP-CARDIO-001-RNA',
            'study': study,
            'parent_sample': parent_sample,
            'organism_taxon': 'Homo sapiens (NCBI:txid9606)',
            'tissue_source': 'PBMC Total RNA Extract (UBERON:0000178) - Synthetic Fixture',
            'sample_type': 'RNA Sequencing Library Aliquot',
            'collection_date': today - timedelta(days=25),
            'freezer_location': 'Freezer-B2 / Rack-1 / Box-04 / Slot-A2',
            'plate_batch_ref': 'PLATE-2026-RNA-01',
            'consent_verified': True,
            'consent_allowed_uses': 'Transcriptomic pathway analysis (synthetic demo)',
            'consent_expires_at': today + timedelta(days=730),
            'biosafety_level': Biosample.BiosafetyLevel.BSL1,
            'created_by': research_user,
        },
    )
    child_aliquot.linked_datasets.add(controlled_ds)

    eln_entry, eln_created = LabNotebookEntry.objects.get_or_create(
        entry_id='ELN-2026-001',
        defaults={
            'title': 'Synthetic ECG & Cardiometabolic Cohort Preprocessing SOP Log',
            'study': study,
            'protocol_version': 'v1.2',
            'template_type': LabNotebookEntry.TemplateType.CLINICAL_SOP,
            'content': (
                '1. Verified de-identification & zero PII headers across 1,000 synthetic ECG waveforms.\n'
                '2. Linked parent sample SMP-CARDIO-001 and RNA extract SMP-CARDIO-001-RNA.\n'
                '3. Executed patient-level stratified 70/15/15 split with deterministic seed 42.\n'
                '4. Confirmed calibration & subgroup audit metrics recorded in Model Card.'
            ),
            'experiment_run': exp,
            'version': 1,
            'author': research_user,
        },
    )
    if eln_created:
        eln_entry.samples.add(parent_sample, child_aliquot)
        eln_entry.datasets.add(dataset, controlled_ds)
        eln_entry.sign_and_lock(research_user)

    # M3: Reference Data Manager (GRCh38 + GENCODE)
    ReferenceDataAsset.objects.get_or_create(
        asset_id='REF-GRCH38-P14',
        defaults={
            'name': 'Human Reference Genome GRCh38.p14 (Primary Assembly)',
            'version': 'GRCh38.p14',
            'category': ReferenceDataAsset.Category.GENOME,
            'organism': 'Homo sapiens (NCBI:txid9606)',
            'source_url': 'https://www.ncbi.nlm.nih.gov/datasets/genome/GCF_000001405.40/',
            'storage_uri': 's3://multition-references/genomes/GRCh38.p14/GRCh38.primary_assembly.fa.gz',
            'checksum_sha256': '5f4dcc3b5aa765d61d8327deb882cf990123456789abcdef0123456789abcdef',
            'description': 'Standard versioned human reference genome bundle pinned for all variant calling & RNA-seq pipelines.',
        },
    )
    ReferenceDataAsset.objects.get_or_create(
        asset_id='REF-GENCODE-V46',
        defaults={
            'name': 'GENCODE Human Comprehensive Gene Annotation',
            'version': 'Release 46',
            'category': ReferenceDataAsset.Category.ANNOTATION,
            'organism': 'Homo sapiens (NCBI:txid9606)',
            'source_url': 'https://www.gencodegenes.org/human/',
            'storage_uri': 's3://multition-references/annotations/gencode.v46.annotation.gtf.gz',
            'checksum_sha256': '9e107d9d372bb6826bd81d3542a419d60123456789abcdef0123456789abcdef',
            'description': 'Pinned GTF transcript annotation matched to GRCh38.p14 for STAR/Salmon quantification.',
        },
    )

    # M4 & M5: Curated Pipelines, WorkflowRun & Interactive Session
    pipe_rnaseq, _ = WorkflowPipeline.objects.get_or_create(
        pipeline_id='PIPE-NF-RNASEQ',
        defaults={
            'name': 'Multition RNA-seq Quantification & QC',
            'version': '2.4.0',
            'engine': WorkflowPipeline.Engine.NEXTFLOW,
            'category': WorkflowPipeline.Category.RNA_SEQ,
            'description': 'End-to-end FastQC, Trim Galore, STAR alignment to GRCh38.p14, Salmon quantification, and MultiQC reporting.',
            'git_repository': 'https://github.com/multition-health/nf-rnaseq',
            'git_tag': 'v2.4.0',
            'container_image_digest': 'ghcr.io/multition/nf-rnaseq@sha256:8d969eef6ecad3c29a3a629280e686cf0c3f5d5a86aff3ca12020c923adc6c92',
            'parameter_schema': {'reference': 'GRCh38.p14', 'strandedness': 'auto', 'min_q30': 30},
            'est_cost_usd_per_run': Decimal('6.40'),
        },
    )
    pipe_ecg, _ = WorkflowPipeline.objects.get_or_create(
        pipeline_id='PIPE-SMK-ECG-QC',
        defaults={
            'name': 'CardioAI 12-Lead ECG Signal QC & Feature Pipeline',
            'version': '1.1.0',
            'engine': WorkflowPipeline.Engine.SNAKEMAKE,
            'category': WorkflowPipeline.Category.ECG_SIGNAL,
            'description': 'Bandpass filtering (0.5-40 Hz), R-peak detection, baseline wander removal, and patient-level split verification.',
            'git_repository': 'https://github.com/multition-health/smk-ecg-qc',
            'git_tag': 'v1.1.0',
            'container_image_digest': 'ghcr.io/multition/smk-ecg-qc@sha256:4b227777d4dd1fc61c6f884f48641d02b4d121d3fd328cb08b5531fcacdabf8a',
            'parameter_schema': {'sampling_hz': 500, 'leads': 12, 'seed': 42},
            'est_cost_usd_per_run': Decimal('3.25'),
        },
    )

    wfr, wfr_created = WorkflowRun.objects.get_or_create(
        run_id='WFR-2026-001',
        defaults={
            'pipeline': pipe_ecg,
            'study': study,
            'launched_by': research_user,
            'queue_name': WorkflowRun.QueueName.CPU_STANDARD,
            'priority': WorkflowRun.Priority.NORMAL,
            'status': WorkflowRun.Status.COMPLETED,
            'parameters': {'sampling_hz': 500, 'leads': 12, 'seed': 42},
            'container_digest_used': pipe_ecg.container_image_digest,
            'cpu_hours': Decimal('8.40'),
            'gpu_hours': Decimal('0.00'),
            'est_cost_usd': Decimal('3.25'),
            'energy_kwh': Decimal('0.280'),
            'execution_log': 'All 1,000 synthetic ECG waveforms passed SNR QC; patient-level split verified with 0 overlap.',
            'completed_at': timezone.now(),
        },
    )
    if wfr_created:
        wfr.input_datasets.add(dataset)

    AnalysisSession.objects.get_or_create(
        session_id='SES-2026-001',
        defaults={
            'study': study,
            'user': research_user,
            'tool': AnalysisSession.Tool.JUPYTERLAB,
            'environment_image': 'ghcr.io/multition/bio-jupyter:py312-2026.04',
            'cpu_cores': 4,
            'memory_gb': 16,
            'gpu_enabled': False,
            'status': AnalysisSession.Status.RUNNING,
            'workspace_mount_uri': 's3://multition-research/std-cardio-000-synth/notebooks/',
        },
    )

    # M6: Enrich ModelVersion + Monitoring Snapshot
    if not model_ver.serving_endpoint:
        model_ver.model_family = ModelVersion.ModelFamily.BIOSIGNALS
        model_ver.serving_endpoint = 'https://internal-ml.multitionhealth.com/v1/cardioai-pipeline-check'
        model_ver.save(update_fields=['model_family', 'serving_endpoint'])

    ModelMonitoringSnapshot.objects.get_or_create(
        model_version=model_ver,
        notes='Synthetic baseline drift & latency check (healthy)',
        defaults={
            'input_drift_score': Decimal('0.0420'),
            'eval_accuracy': Decimal('0.8950'),
            'latency_p95_ms': Decimal('38.40'),
            'request_count': 1250,
            'alert_triggered': False,
        },
    )

    # M8: Knowledge Wiki & Literature Library
    KnowledgeArticle.objects.get_or_create(
        slug='sop-controlled-clinical-data-governance',
        defaults={
            'title': 'SOP-001: Controlled & Restricted Clinical Data Access Governance',
            'category': KnowledgeArticle.Category.SOP,
            'version': 'v2.0',
            'tags': 'sop, governance, dua, controlled-data, kenya-dpa',
            'body': (
                'All Controlled human/clinical datasets require an approved Data Access Request tied to an active '
                'ResearchStudy and an explicit expiry date (maximum 12 months). Restricted re-identifiable datasets '
                'require two-person sign-off from both a Data Steward and a Compliance/Ethics Officer. '
                'All exports and queries are logged in the immutable AuditEvent ledger.'
            ),
            'author': admin_user,
        },
    )
    KnowledgeArticle.objects.get_or_create(
        slug='guide-nextflow-snakemake-reproducibility',
        defaults={
            'title': 'Tool Guide: Pinned Container Digests in Nextflow & Snakemake',
            'category': KnowledgeArticle.Category.TOOL_GUIDE,
            'version': 'v1.1',
            'tags': 'nextflow, snakemake, containers, reproducibility, pipelines',
            'body': (
                'Every curated pipeline in the Multition Research Institute MUST reference a pinned OCI container '
                'image digest (@sha256:...) and versioned reference genome (e.g. GRCh38.p14) so any manuscript '
                'figure can be reproduced bit-for-bit via the -resume workflow lineage record.'
            ),
            'author': research_user,
        },
    )

    LiteratureReference.objects.get_or_create(
        title='Best Practices for Reproducible Clinical Machine Learning and Subgroup Calibration Audits',
        defaults={
            'pmid': '39011234',
            'doi': '10.1038/s41591-026-00001-x',
            'authors': 'Ochieng A, Tirop M, Kamau W',
            'journal': 'Journal of Biomedical AI Governance (Illustrative Demo Reference)',
            'year': 2026,
            'tags': 'ecg, calibration, subgroup-fairness, reproducibility',
            'abstract': 'Illustrative literature record demonstrating BibTeX export and grounded assistant citations.',
            'related_study': study,
            'added_by': research_user,
        },
    )

    # M9 & M10: Research Grant
    ResearchGrant.objects.get_or_create(
        grant_code='GRT-AFRICA-AI-2026',
        defaults={
            'title': 'Cardiometabolic Biosignal & Multi-Omics Reproducibility Initiative (Demo Grant)',
            'funder': 'East African Health Innovation Fund (Illustrative)',
            'study': study,
            'principal_investigator': research_user,
            'billing_code': 'CC-RES-CARDIO-2026',
            'total_budget_usd': Decimal('125000.00'),
            'compute_quota_usd': Decimal('15000.00'),
            'compute_spend_usd': Decimal('2840.00'),
            'start_date': today - timedelta(days=90),
            'end_date': today + timedelta(days=275),
            'next_report_due': today + timedelta(days=45),
            'status': ResearchGrant.Status.ACTIVE,
        },
    )

    # M11: Open Calls for Researchers & Abstract Call
    fellowship_call, _ = ResearchCall.objects.get_or_create(
        slug='2026-cardiometabolic-ai-fellowship',
        defaults={
            'title': '2026 Visiting Fellowship in Cardiometabolic & Clinical AI',
            'call_type': ResearchCall.CallType.FELLOWSHIP,
            'field': 'Cardiovascular & Metabolic AI',
            'description': (
                'Open call for computational scientists, biomedical engineers, and clinician-researchers to join '
                'reproducible ECG and glycemic modeling cohorts at Multition Research Institute.'
            ),
            'review_mode': ResearchCall.ReviewMode.DOUBLE_BLIND,
            'submission_fee_usd': Decimal('0.00'),
            'publication_fee_usd': Decimal('0.00'),
            'deadline': today + timedelta(days=60),
            'is_open': True,
        },
    )
    abstract_call, _ = ResearchCall.objects.get_or_create(
        slug='2026-annual-biomedical-ai-papers',
        defaults={
            'title': '2026 Call for Validated Biomedical & Clinical AI Papers',
            'call_type': ResearchCall.CallType.ABSTRACT_CALL,
            'field': 'Biomedical AI, Genomics & Biosignals',
            'description': (
                'Send original research on biomedical and clinical AI. Papers go to one of our journals, and the review '
                'rules and fees of that journal apply.'
            ),
            'review_mode': ResearchCall.ReviewMode.DOUBLE_BLIND,
            'submission_fee_usd': Decimal('0.00'),
            'publication_fee_usd': Decimal('150.00'),
            'deadline': today + timedelta(days=90),
            'is_open': True,
        },
    )

    ResearcherApplication.objects.get_or_create(
        call=fellowship_call,
        email='amina.demo@university.ac.ke',
        defaults={
            'full_name': 'Dr. Amina Ochieng (Synthetic Applicant)',
            'orcid': '0000-0003-1415-9265',
            'affiliation': 'University of Nairobi - Dept. of Biomedical Engineering',
            'research_interests': '12-lead ECG arrhythmia detection, calibration across African clinical cohorts, Nextflow pipelines.',
            'cv_url': 'https://orcid.org/0000-0003-1415-9265',
            'referees': 'Prof. J. Mwangi <mwangi@example.ac.ke>; Dr. S. Patel <patel@example.org>',
            'stage': ResearcherApplication.Stage.SHORTLISTED,
            'screener_score': 9,
            'screener_notes': 'Strong reproducible ML portfolio; ready for interview or onboarding.',
        },
    )

    # M14: Fee Rules
    pub_fee_rule, _ = FeeRule.objects.get_or_create(
        name='Standard Approved Paper Publication Fee (USD)',
        defaults={
            'fee_type': FeeRule.FeeType.PUBLICATION_FEE,
            'amount_usd': Decimal('150.00'),
            'currency': 'USD',
            'call': None,
            'waiver_policy': 'Full waiver available for low-income country corresponding authors, student leads, or invited papers.',
            'is_active': True,
        },
    )

    # Papers go to the journals. Only a developer's computer gets these samples of papers of the old desk.
    if not settings.DEBUG:
        return

    # M12 & M13: One Published Approved Paper (Public!) + One Strictly Private Under-Review Paper
    published_paper, pub_created = ManuscriptSubmission.objects.get_or_create(
        submission_code='MS-2026-001',
        defaults={
            'slug': 'reproducible-patient-level-ecg-and-glycemic-validation-framework',
            'call': abstract_call,
            'title': 'A Reproducible Patient-Level Validation Framework for Cardiometabolic ECG and Glycemic AI Benchmarks (Synthetic Demo Paper)',
            'abstract': (
                'Background: Unverified clinical AI claims and patient-level data leakage undermine trust in biomedical '
                'machine learning. Methods: We present a container-pinned Snakemake and Nextflow validation framework '
                'enforcing subject-level splitting, expected calibration error (ECE) audits, and subgroup parity checks '
                'on synthetic benchmark fixtures. Results: End-to-end lineage from LIMS sample identifiers to signed ELN '
                'records and reproducible workflow runs eliminates silent preprocessing drift. Note: This seeded paper '
                'is an illustrative synthetic demonstration of the Multition Approved Papers Library.'
            ),
            'keywords': 'ECG, diabetes, reproducibility, calibration, model cards, clinical AI',
            'authors_text': (
                'Dr. Research Lead, Multition Research Institute (ORCID: 0000-0002-1825-0097)\n'
                'Meshack Tirop, Multition Health Tech, Nairobi (ORCID: 0000-0001-5109-3700)'
            ),
            'corresponding_author': research_user,
            'corresponding_email': research_user.email,
            'field': 'Cardiometabolic AI',
            'ethics_statement': 'Synthetic benchmark fixture only; no real patient PHI was used. Reviewed under internal protocol IRB-SYNTH-2026-00.',
            'data_availability_statement': 'Synthetic dataset metadata & checksummed Parquet fixture catalogued as DS-ECG-000-SYNTH.',
            'code_availability_statement': 'Pinned Snakemake pipeline PIPE-SMK-ECG-QC v1.1.0 with OCI digest archived on platform.',
            'coi_declaration': 'Authors are affiliated with Multition Health Tech. No external commercial funding conflicts.',
            'related_study': study,
            'linked_workflow_run': wfr,
            'status': ManuscriptSubmission.Status.PUBLISHED,
            'review_mode': ResearchCall.ReviewMode.DOUBLE_BLIND,
            'revision_round': 1,
            'validation_plagiarism_passed': True,
            'validation_similarity_pct': Decimal('4.20'),
            'validation_references_passed': True,
            'validation_ethics_passed': True,
            'validation_data_code_passed': True,
            'validation_coi_passed': True,
            'validation_reproducibility_passed': True,
            'copyediting_status': ManuscriptSubmission.CopyeditingStatus.COMPLETED,
            'author_proof_approved': True,
            'license_spdx': 'CC-BY-4.0',
            'version_label': 'v1.0',
            'approved_at': timezone.now() - timedelta(days=3),
            'published_at': timezone.now() - timedelta(days=1),
        },
    )
    if pub_created:
        PeerReviewAssignment.objects.get_or_create(
            submission=published_paper,
            reviewer=admin_user,
            round_number=1,
            defaults={
                'score_originality': 5,
                'score_methodology': 5,
                'score_reproducibility': 5,
                'score_clarity': 5,
                'comments_to_author': 'Clear reproducibility architecture and explicit synthetic claim boundaries.',
                'recommendation': PeerReviewAssignment.Recommendation.ACCEPT,
                'completed_at': timezone.now() - timedelta(days=4),
            },
        )
        # Create immutable editorial decision without overwriting published status afterwards
        if not published_paper.editorial_decisions.exists():
            dec = EditorialDecision(
                submission=published_paper,
                editor=admin_user,
                round_number=1,
                decision=EditorialDecision.Decision.ACCEPT,
                rationale='All 6 validation checks and independent peer review passed; approved for public repository.',
            )
            dec.save()
            published_paper.status = ManuscriptSubmission.Status.PUBLISHED
            published_paper.published_at = timezone.now() - timedelta(days=1)
            published_paper.save(update_fields=['status', 'published_at'])

        PaymentTransaction.objects.get_or_create(
            reference='MLT-PAY-20260001',
            defaults={
                'submission': published_paper,
                'fee_rule': pub_fee_rule,
                'fee_type': FeeRule.FeeType.PUBLICATION_FEE,
                'payer_email': research_user.email,
                'payer_user': research_user,
                'amount_usd': Decimal('150.00'),
                'currency': 'USD',
                'status': PaymentTransaction.Status.PAID,
                'paystack_reference': 'MLT-PAY-20260001',
                'webhook_event_id': 'evt_demo_ms2026001',
                'verified_via_api': True,
                'paid_at': timezone.now() - timedelta(days=2),
                'receipt_sent_at': timezone.now() - timedelta(days=2),
            },
        )

    # Strictly Private Under-Review Manuscript (must NEVER appear on /papers/)
    ManuscriptSubmission.objects.get_or_create(
        submission_code='MS-2026-002',
        defaults={
            'slug': 'glycemic-variability-biomarker-cohort-under-review',
            'call': abstract_call,
            'title': 'Longitudinal Glycemic Variability Modeling in East African Cohorts (Under Review, Private Demo)',
            'abstract': 'Manuscript currently in double-blind peer review; strictly restricted to the internal editorial desk.',
            'keywords': 'diabetes, HbA1c, glycemic variability, longitudinal modeling',
            'authors_text': 'Dr. Amina Ochieng, University of Nairobi (ORCID: 0000-0003-1415-9265)',
            'corresponding_email': 'amina.demo@university.ac.ke',
            'field': 'Metabolic & Diabetes AI',
            'ethics_statement': 'IRB review documentation attached.',
            'data_availability_statement': 'Controlled cohort metadata registered under DUA.',
            'status': ManuscriptSubmission.Status.UNDER_REVIEW,
            'review_mode': ResearchCall.ReviewMode.DOUBLE_BLIND,
            'validation_plagiarism_passed': True,
            'validation_similarity_pct': Decimal('6.10'),
            'validation_references_passed': True,
            'validation_ethics_passed': True,
        },
    )
