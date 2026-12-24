# Clinical Safety Case, Subgroup Bias Audit & Human-in-the-Loop (HITL) Protocol

**Organization**: Multition Health Tech
**Scope**: All Clinical AI Models (`CardioAI`, `MetabolicAI`, `VisionAI`, `Multi-Factor Lab Panel`) across Hosted Cloud and On-Premise Edge Deployments

---

## 1. Pre-Release Scientific & Bias Gates (Enforced in Code)

No `ModelVersion` can transition to `pilot_approved` in Multition's Model Registry (`research/models.py`) unless all three automated gates pass:

1. **100% Model Card Completeness**: Intended use, prohibited use, known limitations, SHA-256 artifact checksum, linked reproducible `ExperimentRun`, and signed `EvaluationReport` must all be populated.
2. **Zero Patient-Level Data Leakage (`leakage_check_passed = True`)**: `ml_pipelines/trainer.py` groups all encounters strictly by unique `patient_id` across Train (60%), Validation (20%), and Test (20%), asserting empty set intersections. Feature normalization (`mean`, `std`) is fitted strictly on Train; temperature scaling (`T`) and Youden operating threshold are fitted strictly on Validation.
3. **Subgroup Fairness & Calibration Audit (`subgroup_audit_passed = True`)**:
   - **Demographic Subgroups**: `sex` (`F`, `M`), `age_group` (`<45`, `45-64`, `65+`).
   - **Care-Setting Subgroups**: `facility_tier` (`rural_clinic`, `county_referral`, `tertiary_hospital`).
   - **Parity Policy**: Maximum cross-subgroup ROC-AUC gap must remain within `<= 0.12` (tightened to `<= 0.06` prior to formal regulatory clinical submission), and overall Expected Calibration Error (ECE) must be tracked alongside Brier score and 95% bootstrap confidence intervals.

---

## 2. Clinician-in-the-Loop (HITL) Workflow

```mermaid
sequenceDiagram
    participant EMR as Hospital EMR / Edge Device
    participant AI as Multition Model Engine
    participant DOC as Licensed Clinician
    participant GOV as Safety & Drift Governance

    EMR->>AI: Submit de-identified biosignal / lab / scan features
    AI-->>EMR: Preliminary Risk Tier + Score + Uncertainty Interval + Factors (FHIR R4)
    EMR->>DOC: Display assistive card with Safety Notice
    DOC->>DOC: Interpret alongside full patient history & confirmatory exams
    DOC->>EMR: Sign off clinical disposition (agreed / modified / overridden)
    EMR->>GOV: POST /api/v1/deployments/inference/<job_id>/feedback/
    GOV->>GOV: Track override rate & trigger recalibration if drift exceeds threshold
```

### Mandatory Display Elements for Every Partner Hospital UI / App
Any hospital EMR, mobile diabetes app, or hardware screen rendering Multition outputs MUST display:
1. The **Risk Tier** and **Calibrated Score** alongside its **Uncertainty Interval** (e.g. `[0.65, 0.79]`).
2. The **Top Contributing Clinical Factors** (never an unexplained black-box number).
3. Any **Quality Gate Warning** (e.g. low X-ray SNR or low CGM reading count).
4. The **Clinical Safety Disclaimer** (`Assistive analysis only; requires licensed clinician interpretation`).
5. A **Clinician Override / Feedback Control** posting `agreed`, `modified`, or `overridden` back to Multition governance.

---

## 3. Post-Deployment Drift & Safety Incident Escalation SOP

| Trigger Condition | Severity | Automated / Operational Response |
| --- | --- | --- |
| Clinician override rate > 15% over rolling 7-day window for a model package | Warning (P2) | Notify Clinical Safety Lead; audit overridden cases for population shift or unit mismatch; schedule recalibration |
| Any reported adverse clinical event or near-miss linked to an AI output | Critical (P0) | Immediate safety hold on affected model package/license (`ModelLicenseCertificate.revoked_at` or `RegisteredEdgeDevice.status = quarantined`); convene Clinical Safety Review Board within 24 hours |
| Edge artifact SHA-256 mismatch or license tamper attempt | Critical (P1) | Fail-closed edge block; quarantine device via heartbeat API; log `SecurityIncident` |
| Missing/degraded input quality rate > 10% at a hospital site | Operational (P3) | Alert Hospital Biomedical Engineering / IT Liaison to inspect sensor calibration or PACS export pipeline |
