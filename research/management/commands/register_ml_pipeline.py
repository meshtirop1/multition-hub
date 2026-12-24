"""
Run reproducible Multition ML pipelines and automatically register governance records:
  - research.ExperimentRun (records the exported ONNX file and both checksums)
  - research.ModelVersion (records model_bundle.json path & SHA-256 checksum so it matches ModelPackage.sale_blockers)
  - research.EvaluationReport (ROC-AUC, PR-AUC, Sensitivity, Specificity, F1, Brier, ECE, Subgroup Audit)
  - The leakage check and the signature under the evaluation stay open: a person has to give them, not this command.
  - deployments.ModelPackage (links ModelVersion and updates artifact_format, artifact_sha256, artifact_uri & release_tag)
"""

from __future__ import annotations

import json
import sys
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand

from deployments.models import ModelPackage
from divisions.models import Division
from ml_pipelines.run_pipeline import PIPELINE_REGISTRY, run_single_pipeline
from research import release_rules
from research.models import Dataset, EvaluationReport, ExperimentRun, ModelVersion, ResearchStudy


def _dec4(val: float) -> Decimal:
    return Decimal(f'{float(val):.4f}')


class Command(BaseCommand):
    help = 'Train, calibrate, audit, export ONNX artifacts, and register ModelVersion + ModelPackage records.'

    def add_arguments(self, parser):
        parser.add_argument('--model', choices=list(PIPELINE_REGISTRY.keys()), default=None)
        parser.add_argument('--all', action='store_true', help='Run and register all registered clinical ML pipelines.')
        parser.add_argument('--patients', type=int, default=420, help='Synthetic patient count for reproducible cohort.')

    def handle(self, *args, **options):
        User = get_user_model()
        owner = (
            User.objects.filter(is_superuser=True).first()
            or User.objects.filter(is_staff=True).first()
            or User.objects.first()
        )
        if not owner:
            owner = User.objects.create_superuser(
                email='ml-pipeline-bot@multitionhealth.com',
                password=None,
                full_name='Multition ML Pipeline System',
            )

        study = ResearchStudy.objects.first()
        if not study:
            study = ResearchStudy.objects.create(
                division=Division.objects.get(slug='health'),
                study_id='MHT-STD-ML-001',
                title='Reproducible Clinical AI Baseline Evaluation Study (Synthetic Cohort)',
                objective='Concept-stage reproducible benchmarking of CardioAI and MetabolicAI ONNX baselines.',
                status=ResearchStudy.Status.ACTIVE,
                principal_investigator=owner,
            )

        dataset = Dataset.objects.first()
        if not dataset:
            dataset = Dataset.objects.create(
                dataset_id='MHT-DS-SYN-001',
                name='Multition Synthetic Multi-Encounter Clinical Cohort',
                source='Multition Health Tech Deterministic Synthetic Generator (ml_pipelines/cohort.py)',
                modality='Structured ECG & Cardiometabolic Biomarkers',
                file_format=Dataset.FileFormat.CSV,
                license_terms='Internal Concept-Stage Synthetic Benchmark License',
                permission_status='Approved synthetic benchmark (zero real patient data)',
                access_class=Dataset.AccessClass.INTERNAL,
                deidentified_confirmed=True,
                patient_split_enforced=True,
                subgroup_representation_documented=True,
                data_owner=owner,
            )

        targets = list(PIPELINE_REGISTRY.keys()) if (options['all'] or not options['model']) else [options['model']]

        for key in targets:
            manifest = run_single_pipeline(key, num_patients=options['patients'])
            ev = manifest['evaluation']
            ov = ev['overall']
            art = manifest['artifacts']
            run_id = f"EXP-ML-{manifest['package_code']}-{manifest['version']}".replace('.', '_')[:48]

            known = ModelVersion.objects.filter(model_id=manifest['model_id'], version=manifest['version']).first()
            is_signed = known is not None and known.evaluation_reports.exclude(signed_off_at=None).exists()
            is_same = known is not None and known.artifact_checksum == art['bundle_sha256']
            if known and (release_rules.was_approved(known) or (is_signed and not is_same)):
                self.stdout.write(self.style.WARNING(
                    f'{known} is approved or its evaluation is signed, so nothing was changed. '
                    'Raise the version of the pipeline to register a new model.'
                ))
                continue

            exp_run, _ = ExperimentRun.objects.update_or_create(
                run_id=run_id,
                defaults={
                    'study': study,
                    'dataset': dataset,
                    'dataset_version': 'synthetic-v1.0',
                    'code_commit': manifest['code_commit'],
                    'random_seed': manifest['random_seed'],
                    'split_strategy': 'Patient-level stratified 60/20/20 train/val/test split (zero patient overlap verified)',
                    'environment_spec': f'Python {sys.version_info.major}.{sys.version_info.minor} (deterministic ONNX IR v8 exporter)',
                    'configuration': {
                        'pipeline_key': key,
                        'split_counts': manifest['split_counts'],
                        'calibration_temperature': ev['calibration_temperature'],
                        'decision_threshold': ev['decision_threshold'],
                        'onnx_sha256': art['onnx_sha256'],
                        'bundle_sha256': art['bundle_sha256'],
                    },
                    'metrics': ov,
                    'artifact_reference': art['onnx_file'],
                    'notes': manifest['synthetic_cohort_notice'],
                    'status': ExperimentRun.Status.COMPLETED,
                    'created_by': owner,
                },
            )

            mv, _ = ModelVersion.objects.update_or_create(
                model_id=manifest['model_id'],
                version=manifest['version'],
                defaults={
                    'product_line': manifest['product_line'],
                    'model_family': manifest['model_family'],
                    'architecture': 'Standardized L2-Regularized Logistic Regression + Temperature Scaling (model_bundle.json / ONNX IR v8)',
                    'training_run': exp_run,
                    'artifact_reference': art['bundle_file'],
                    'artifact_checksum': art['bundle_sha256'],
                    'serving_endpoint': '/api/v1/deployments/inference/',
                    'intended_use': manifest['intended_use'],
                    'known_limitations': (
                        'Trained on deterministic synthetic physiological cohorts for concept-stage verification. '
                        'Requires IRB/ERC-approved external hospital clinical validation before clinical deployment.'
                    ),
                    'evaluation_summary': (
                        f"Held-out patient-level test ROC-AUC {ov['roc_auc']:.4f} "
                        f"(95% CI {ev['roc_auc_95ci'][0]:.4f}-{ev['roc_auc_95ci'][1]:.4f}), "
                        f"PR-AUC {ov['pr_auc']:.4f}, ECE {ov['ece_calibration']:.4f}, "
                        f"max subgroup AUROC gap {ev['max_subgroup_auroc_gap']:.4f}."
                    ),
                    **({} if is_same else {
                        'leakage_check_passed': False, 'leakage_checked_by': None, 'leakage_checked_at': None,
                    }),
                    'owner': known.owner if known else owner,
                    'release_state': ModelVersion.ReleaseState.INTERNAL_EVAL,
                },
            )

            # A signed report of this same model is left as it is.
            evaluation = {
                'cohort_description': (
                    f"Held-out synthetic cohort: {ev['test_samples']} encounters across "
                    f"{ev['unique_test_patients']} unique patients (zero overlap with train/val)."
                ),
                'roc_auc': _dec4(ov['roc_auc']),
                'pr_auc': _dec4(ov['pr_auc']),
                'sensitivity': _dec4(ov['sensitivity']),
                'specificity': _dec4(ov['specificity']),
                'f1_score': _dec4(ov['f1_score']),
                'brier_score': _dec4(ov['brier_score']),
                'ece_calibration': _dec4(ov['ece_calibration']),
                'subgroup_audit_passed': bool(ev['subgroup_audit_passed']),
                'calibration_notes': (
                    f"Validation-set Platt temperature scaling T={ev['calibration_temperature']:.2f}, "
                    f"Youden threshold={ev['decision_threshold']:.2f}, test ECE={ov['ece_calibration']:.4f}."
                ),
                'metrics': ov,
                'confidence_intervals': f"ROC-AUC 95% bootstrap CI: [{ev['roc_auc_95ci'][0]:.4f}, {ev['roc_auc_95ci'][1]:.4f}]",
                'subgroup_results': json.dumps(ev['subgroup_breakdown'], indent=2),
                'failure_analysis': f"False negatives={ov['fn']}, false positives={ov['fp']} at operating threshold {ev['decision_threshold']:.2f}.",
                'limitations': 'Synthetic physiological cohort; external hospital multi-site validation required.',
            }
            if not is_signed:
                EvaluationReport.objects.update_or_create(
                    model_version=mv,
                    test_protocol='Patient-Level Stratified Held-Out Evaluation + Subgroup Parity Audit',
                    defaults=evaluation,
                )

            pkg = ModelPackage.objects.filter(code=manifest['package_code']).first()
            if pkg:
                pkg.model_version = mv
                pkg.release_tag = manifest['version']
                pkg.artifact_format = ModelPackage.ArtifactFormat.JSON_BUNDLE
                pkg.artifact_sha256 = art['bundle_sha256']
                pkg.artifact_uri = art['bundle_file']
                pkg.save(
                    update_fields=[
                        'model_version',
                        'release_tag',
                        'artifact_format',
                        'artifact_sha256',
                        'artifact_uri',
                        'updated_at',
                    ]
                )

            self.stdout.write(
                self.style.SUCCESS(
                    f"Registered {mv} -> Run {exp_run.run_id} | ROC-AUC={ov['roc_auc']:.4f} | "
                    f"ECE={ov['ece_calibration']:.4f} | Bundle SHA-256={art['bundle_sha256'][:16]}..."
                )
            )
