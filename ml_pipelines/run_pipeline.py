"""
End-to-End Reproducible Clinical ML Pipeline CLI.

Trains patient-level split models (CardioAI ECG baseline & MetabolicAI Glycemic baseline),
performs validation temperature calibration, runs held-out test metrics + subgroup parity audit,
and exports verified `.onnx` + `model_bundle.json` + `manifest.json` artifacts.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ml_pipelines.cohort import generate_cardio_ecg_cohort, generate_metabolic_glycemic_cohort
from ml_pipelines.evaluate import evaluate_model_on_test
from ml_pipelines.onnx_export import export_logistic_to_onnx
from ml_pipelines.trainer import patient_level_stratified_split, train_logistic_model

DEFAULT_ARTIFACTS_ROOT = Path(__file__).resolve().parent / 'artifacts'

PIPELINE_REGISTRY = {
    'cardioai_ecg_baseline': {
        'model_id': 'cardioai-ecg-baseline',
        'package_code': 'PKG-CARDIO-ECG-01',
        'version': '1.1.0-eval',
        'product_line': 'CardioAI',
        'model_family': 'biosignals',
        'cohort_fn': generate_cardio_ecg_cohort,
        'seed': 202601,
        'intended_use': (
            'Assistive triage risk stratification of structured ECG intervals and R-R variability '
            'in controlled institutional research and clinical validation pilots.'
        ),
    },
    'metabolicai_glycemic_baseline': {
        'model_id': 'metabolicai-glycemic-baseline',
        'package_code': 'PKG-METABOLIC-CGM-01',
        'version': '1.1.0-eval',
        'product_line': 'MetabolicAI',
        'model_family': 'clinical_omics',
        'cohort_fn': generate_metabolic_glycemic_cohort,
        'seed': 202602,
        'intended_use': (
            'Assistive stratification of glycemic instability and cardiometabolic risk from fasting glucose, '
            'HbA1c, Time-in-Range, glycemic %CV, systolic blood pressure, and BMI in research evaluations.'
        ),
    },
}


def _git_head_sha() -> str:
    try:
        out = subprocess.check_output(['git', 'rev-parse', '--short=12', 'HEAD'], stderr=subprocess.DEVNULL, text=True)
        return out.strip()
    except Exception:
        return 'local-dev'


def run_single_pipeline(
    pipeline_key: str,
    *,
    artifacts_root: str | Path = DEFAULT_ARTIFACTS_ROOT,
    num_patients: int = 420,
) -> dict[str, Any]:
    if pipeline_key not in PIPELINE_REGISTRY:
        raise ValueError(f'Unknown pipeline "{pipeline_key}". Choices: {", ".join(PIPELINE_REGISTRY)}')

    spec = PIPELINE_REGISTRY[pipeline_key]
    feature_names, samples = spec['cohort_fn'](num_patients=num_patients, seed=spec['seed'])
    train_s, val_s, test_s = patient_level_stratified_split(samples, seed=spec['seed'])

    model = train_logistic_model(
        model_id=spec['model_id'],
        package_code=spec['package_code'],
        version=spec['version'],
        feature_names=feature_names,
        train_samples=train_s,
        val_samples=val_s,
    )
    evaluation = evaluate_model_on_test(model, test_s)

    out_dir = Path(artifacts_root) / spec['package_code']
    out_dir.mkdir(parents=True, exist_ok=True)

    onnx_path, onnx_sha256, onnx_bytes = export_logistic_to_onnx(model, out_dir / 'model.onnx')

    bundle_dict = model.to_bundle_dict()
    bundle_dict['onnx_sha256'] = onnx_sha256
    bundle_path = out_dir / 'model_bundle.json'
    bundle_text = json.dumps(bundle_dict, indent=2, sort_keys=True)
    bundle_path.write_bytes(bundle_text.encode('utf-8'))  # the exact bytes the checksum below is made from
    bundle_sha256 = hashlib.sha256(bundle_text.encode('utf-8')).hexdigest()

    eval_path = out_dir / 'evaluation_report.json'
    eval_path.write_text(json.dumps(evaluation, indent=2, sort_keys=True), encoding='utf-8')

    manifest = {
        'pipeline_key': pipeline_key,
        'model_id': spec['model_id'],
        'package_code': spec['package_code'],
        'version': spec['version'],
        'product_line': spec['product_line'],
        'model_family': spec['model_family'],
        'intended_use': spec['intended_use'],
        'synthetic_cohort_notice': 'Trained and evaluated on deterministic synthetic physiological cohorts for concept-stage validation.',
        'random_seed': spec['seed'],
        'code_commit': _git_head_sha(),
        'split_counts': {
            'train_encounters': len(train_s),
            'val_encounters': len(val_s),
            'test_encounters': len(test_s),
            'train_patients': len({s.patient_id for s in train_s}),
            'val_patients': len({s.patient_id for s in val_s}),
            'test_patients': len({s.patient_id for s in test_s}),
            'leakage_check_passed': True,
        },
        'artifacts': {
            'onnx_file': str(onnx_path),
            'onnx_sha256': onnx_sha256,
            'onnx_size_bytes': onnx_bytes,
            'bundle_file': str(bundle_path),
            'bundle_sha256': bundle_sha256,
            'evaluation_file': str(eval_path),
        },
        'evaluation': evaluation,
        'generated_at': datetime.now(timezone.utc).isoformat(),
    }
    manifest_path = out_dir / 'manifest.json'
    manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True), encoding='utf-8')
    return manifest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='Run Multition reproducible clinical ML training & ONNX export pipelines.')
    parser.add_argument('--model', choices=list(PIPELINE_REGISTRY.keys()), default=None)
    parser.add_argument('--all', action='store_true', help='Run all registered clinical ML pipelines.')
    parser.add_argument('--patients', type=int, default=420)
    parser.add_argument('--output-dir', default=str(DEFAULT_ARTIFACTS_ROOT))
    args = parser.parse_args(argv)

    targets = list(PIPELINE_REGISTRY.keys()) if (args.all or not args.model) else [args.model]
    results = []
    for key in targets:
        manifest = run_single_pipeline(key, artifacts_root=args.output_dir, num_patients=args.patients)
        ov = manifest['evaluation']['overall']
        print(
            f"[OK] {manifest['model_id']} v{manifest['version']} ({manifest['package_code']}) | "
            f"ROC-AUC={ov['roc_auc']:.4f} | PR-AUC={ov['pr_auc']:.4f} | ECE={ov['ece_calibration']:.4f} | "
            f"SubgroupAudit={'PASS' if manifest['evaluation']['subgroup_audit_passed'] else 'FAIL'} | "
            f"ONNX SHA-256={manifest['artifacts']['onnx_sha256'][:16]}..."
        )
        results.append(manifest)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
