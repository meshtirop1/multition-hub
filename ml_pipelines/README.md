# Multition Reproducible Clinical ML Pipelines (`ml_pipelines/`)

Deterministic, zero-external-dependency ML training, validation temperature calibration, subgroup bias auditing, and standards-compliant ONNX IR v8 binary export pipelines integrated with Multition's `research` governance models and `deployments` commercial catalog.

## Included Baselines

1. **`cardioai_ecg_baseline`** (`PKG-CARDIO-ECG-01`): 6-feature structured ECG interval & R-R variability arrhythmia/ischemia triage classifier.
2. **`metabolicai_glycemic_baseline`** (`PKG-METABOLIC-CGM-01`): 6-feature fasting glucose, HbA1c, Time-in-Range, glycemic %CV, SBP, and BMI cardiometabolic risk classifier.

## Governance Guarantees

- **Patient-Level Stratified Splits**: All encounters belonging to a patient are strictly isolated into Train (60%), Validation (20%), or Test (20%) with explicit assertion checks preventing leakage.
- **Train-Only Standardization**: Feature z-score means and standard deviations are fitted strictly on the training split.
- **Validation-Only Calibration & Thresholding**: Temperature scaling (`T`) and Youden operating threshold are fitted strictly on the validation split.
- **Subgroup Fairness Audit**: Evaluates ROC-AUC, sensitivity, specificity, and ECE across `sex`, `age_group`, and `facility_tier`.
- **ONNX IR v8 / Opset 13 & JSON Bundle Export**: Produces verifiable `.onnx` binary artifacts plus `model_bundle.json` and `manifest.json`. `multition_edge` runs `model_bundle.json` (not `.onnx`), so `register_ml_pipeline` stores `model_bundle.json`'s path and SHA-256 on `ModelVersion` and `ModelPackage` (`artifact_format=json_bundle`).

## Running & Registering into Django

```bash
# Run standalone CLI
uv run python -m ml_pipelines.run_pipeline --all

# Run and register ExperimentRun + ModelVersion + EvaluationReport + ModelPackage
uv run python manage.py register_ml_pipeline --all
```

> **Scientific Honesty Notice**: Built-in cohorts are deterministic synthetic physiological simulations for concept-stage verification and pipeline testing. Registering one of these models does not make its package saleable. Real clinical deployment requires IRB/ERC-approved external hospital validation datasets.
