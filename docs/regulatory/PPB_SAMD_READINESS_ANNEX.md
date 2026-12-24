# Kenya Pharmacy and Poisons Board (PPB) & IMDRF SaMD Technical Readiness Annex

**Organization**: Multition Health Tech (Nairobi, Kenya)
**Applicable Frameworks**: Kenya Pharmacy and Poisons Board (PPB) Medical Devices & Diagnostics Guidelines, IMDRF/SaMD WG/N12 & N41, IEC 62304 (Medical Device Software Lifecycle), ISO 14971 (Risk Management), ISO 13485 (QMS)
**Document Status**: Concept-Stage & Institutional Pilot Technical Annex (v1.0)

---

## 1. Regulatory Boundary & Current Product Status (Honesty Statement)

All Multition Health Tech AI modules (`CardioAI`, `MetabolicAI`, `VisionAI`, `Multi-Factor Clinical Lab Panel`) are currently in **Research / Evaluation and Controlled Institutional Pilot** stages (`regulatory_stage = research_evaluation | pilot_only`). No trained or validated model is running in the hosted service: its answers come from fixed threshold rules, are labelled as demonstrations, and no package is for sale (`ModelPackage.can_be_sold` is false for all of them).

- **Intended Use (Current Stage)**: Clinician-assistive research triage, structured quantitative feature extraction, and workflow prioritization under direct supervision of licensed physicians, cardiologists, endocrinologists, or radiologists.
- **Strictly Prohibited Use**: Autonomous clinical diagnosis, unsupervised screening, automated medication dosing, or replacement of standard-of-care 12-lead ECG, laboratory HbA1c, or radiologist film interpretation.
- **Mandatory UI & API Safety Disclaimer**: Every API response, HL7 FHIR R4 `DiagnosticReport` extension, web interface, and edge appliance report embeds `CLINICAL_SAFETY_NOTICE` and sets FHIR `status: "preliminary"`.

---

## 2. IMDRF SaMD Risk Categorization Matrix

Under IMDRF/SaMD WG/N12 (*Possible Framework for Risk Categorization*):

| Module | Healthcare Situation | Significance of Information to Clinical Decision | Proposed IMDRF Category | Required Pre-Market Evidence |
| --- | --- | --- | --- | --- |
| `CardioAI` (`PKG-CARDIO-ECG-01`) | Serious / Critical (arrhythmia & ST-deviation triage) | Inform clinical management / Drive triage prioritization (clinician confirms on 12-lead ECG) | Class II / III (PPB Class B/C equivalent) | Multi-site retrospective + prospective silent clinical validation, cardiologist gold-standard adjudication |
| `MetabolicAI` (`PKG-METABOLIC-CGM-01`) | Non-serious to Serious (glycemic instability & nocturnal hypo flags) | Inform clinical management & lifestyle/follow-up review | Class II (PPB Class B equivalent) | Longitudinal CGM/HbA1c cohort calibration & sensitivity audit on hypoglycemia events |
| `VisionAI` (`PKG-VISION-CXR-01`) | Serious / Critical (pneumothorax, opacity, effusion PACS worklist prioritization) | Drive worklist prioritization (radiologist reads all images) | Class II / III (PPB Class B/C equivalent) | Multi-vendor X-ray hardware validation, SNR image quality gate, radiologist reader study |
| `Multi-Factor Lab Panel` (`PKG-LAB-RISK-01`) | Serious (multi-organ risk stratification) | Inform clinical management | Class II (PPB Class B equivalent) | External hospital lab cohort calibration & subgroup fairness validation |

---

## 3. IEC 62304 Software Lifecycle Traceability in This Repository

| IEC 62304 Process | Multition Platform Implementation | Verification Artifact |
| --- | --- | --- |
| **5.1 Software Development Planning** | Modular Django monolith + isolated `ml_pipelines/` + `multition_edge/` + `sdk/` | `docs/MULTITION_PLATFORM_MASTER_DOCUMENTATION.md` |
| **5.3 Architecture & Segregation** | Strict separation between public web, internal ERP, Research Institute, Commercial Deployments, and Security Ops; zero-PHI edge runtime | `multition/settings.py`, `docker-compose.yml`, `docker-compose.edge.yml` |
| **5.5-5.7 Verification & CI** | Automated GitHub Actions CI running Django tests, OpenAPI schema validation, JS checks, compliance guards, security scans, and Docker builds | `.github/workflows/ci.yml`, `scripts/ci_guards.py` |
| **8.0 Configuration & Model Lineage** | Every release links `Dataset` -> `ExperimentRun` (git commit, random seed, split strategy) -> `ModelVersion` (`model_bundle.json` SHA-256 checksum) -> `EvaluationReport` -> `ModelPackage` | `research/models.py`, `ml_pipelines/run_pipeline.py` |
| **Release Gate Sign-Off** | `ModelVersion.approve_for_release()` blocks promotion unless Model Card = 100%, `leakage_check_passed = True`, and `subgroup_audit_passed = True` | `research/models.py:314-333` |

---

## 4. ISO 14971 Clinical Hazard & Risk Management Matrix

| Hazard ID | Potential Clinical Hazard | Hazardous Situation | Control Measure Built Into System | Verification Method |
| --- | --- | --- | --- | --- |
| HAZ-01 | False Negative on Acute ECG / Pneumothorax | Clinician delays review relying exclusively on low risk score | Explicit `preliminary` FHIR status, mandatory safety disclaimer, uncertainty interval displayed, clinician sign-off required | Clinician-in-the-loop audit & sensitivity threshold calibration |
| HAZ-02 | Corrupted / Tampered Model Weights on Hospital Edge | Erroneous inference probabilities generated silently | Fail-closed SHA-256 artifact checksum verification (`EdgeLicenseGuard.verify_package_artifact`) & signed HMAC-SHA256 license | Automated unit tests in `deployments/tests_ecosystem.py` |
| HAZ-03 | Unit Confusion (Blood Sugar `mg/dL` vs `mmol/L`) | Incorrect glycemic risk calculation across devices | The request names the `unit`, and values that contradict it are refused. The unit is never guessed: a glucose series without a unit is always refused, and so is a `fasting_glucose_mmol` above 35. Outputs show `mean_glucose_mmol_l` and `mean_glucose_mg_dl`. Open: without a unit, a `fasting_glucose_mmol` of 35 or less is read as mmol/L, as the field is named | Unit tests in `deployments/tests_unreadable_readings.py` |
| HAZ-04 | Low-Quality Scan Input (X-Ray Exposure / Motion) | Unreliable radiographic triage score | Built-in SNR quality gate (`image_quality_snr_db < 16.0` triggers `quality_warn` flag and lowers confidence score) | Unit tests in `deployments/tests.py` |
| HAZ-05 | Demographic / Facility-Tier Performance Disparity | Under-performance in rural clinics or older patients | Mandatory subgroup parity audit (`sex`, `age_group`, `facility_tier`) in `ml_pipelines/evaluate.py` blocking release if gap exceeds policy | Automated ML pipeline evaluation report |
| HAZ-06 | Silent Model Drift Post-Deployment | Shift in clinical population degrades calibration | Clinician feedback loop (`/api/v1/deployments/inference/<id>/feedback/`) tracking `agreed` / `modified` / `overridden` dispositions + quarterly recalibration | `InferenceJob.clinician_disposition` telemetry & audit log |
| HAZ-07 | Unreadable, impossible or missing reading taken as normal | Low risk reported for a patient whose reading never arrived | Readings that are not finite numbers or lie outside measurable limits are refused with their names (`deployments/readings.py`, same file on the edge appliance). Readings that were not given are named in the report, its summary and the FHIR report, and never shown as measured. Readings that were sent but not scored are named too, and fields with unknown names are counted | Unit tests in `deployments/tests_unreadable_readings.py` |
| HAZ-08 | High blood glucose reported as low risk | Clinician delays review of a hyperglycemic crisis | **Open: needs a decision by the clinical owner.** Interim safeguard, not confirmed by a clinician: glucose above range is never below the tier `elevated`, the first factor says that its severity is not scored, and the first action is a prompt review by a clinician. Above range means a fasting value above 10.0 mmol/L, or a series with 25% or more of its readings above 10.0 mmol/L or with any reading of 13.9 mmol/L (250 mg/dL) or more (the 25% is from table 3 of Battelino T, et al. *Diabetes Care* 2019;42(8):1593-1603, doi:10.2337/dci19-0028; the single reading is the level at which the CDC tells people with diabetes to test for ketones, [About Diabetic Ketoacidosis](https://www.cdc.gov/diabetes/about/diabetic-ketoacidosis.html), May 15, 2024). The first source is for time in range over about 14 days in adults with diabetes and has other targets for older people and pregnancy. It gives no target for one fasting value | Unit tests in `deployments/tests_reassuring_words.py` |
| HAZ-09 | Dangerous value that no rule scores, such as a systolic pressure of 50 mmHg | Low tier taken as a sign that the person is well | **Open: the missing limits need a decision by the clinical owner.** Until then the tier can still be `low` for such a value. No report calls readings normal, within range or routine: when no rule reacts it says "No Limit Reached in These Rules" | A test in `deployments/tests_reassuring_words.py` sends every reading from its lowest to its highest value to both engines and to the trained weights, and fails on a new reassuring text |

---

## 5. Pre-Submission Roadmap for Formal PPB Kenya Registration

1. **Phase 1 (Current)**: Complete synthetic & retrospective benchmark verification, freeze QMS SOPs, execute Hospital Clinical Validation Pilot MOUs & IREC/ERC + NACOSTI ethics approvals.
2. **Phase 2 (Silent Prospective Clinical Pilot)**: Run `multition_edge` in shadow/silent mode across 2-3 Kenyan partner hospitals (tertiary + county referral + rural clinic) with zero impact on clinical care while collecting adjudicated clinician ground truth.
3. **Phase 3 (Clinical Evaluation Report & QMS Audit)**: Compile external multi-site Clinical Evaluation Report (CER), finalize ISO 13485 QMS documentation, and submit PPB Medical Device / SaMD dossier.
4. **Phase 4 (Controlled Commercial Clinical Assistive Rollout)**: Promote validated models from `pilot_only` to `clinical_assistive` with active post-market surveillance and clinician override monitoring.
