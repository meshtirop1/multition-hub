# Multition Clinical AI Model Distribution, Licensing, Inference & Hardware OEM Architecture

This document describes the architecture, end-to-end flows, commercial models, real-world clinical use cases, API contracts, and hospital-grade security controls of the **Multition Clinical AI Distribution & Licensing Platform** (`deployments` module).

It enables hospitals, diagnostic laboratories, health-tech app developers, and medical hardware OEMs to consume Multition AI models through **Hosted Cloud SaaS (Rent)**, **Metered Pay-Per-Analysis**, **On-Premise Hospital Appliances (Rent or Buy Perpetual)**, and **Embedded Offline Medical Hardware Licenses** while keeping internal API documentation (`/api/v1/docs/`) strictly hidden from the public internet.

All of it is about medical packages. The kinds of data of other divisions are in [AI_RELEASES.md](AI_RELEASES.md). For a package of theirs `POST /api/v1/deployments/inference/` answers 400, no licence can be issued, and `GET /api/v1/deployments/models/` says `"is_medical": false`.

> **Current status: no AI package is for sale.** The hosted service answers from fixed threshold rules in `deployments/engine.py`. No trained or validated model is loaded, and every report says it is a demonstration that must not be used for diagnosis, triage or treatment. The commercial flows, prices and use cases below describe how the platform is designed to work once validated models are running.
>
> - A package can be sold only when `ModelPackage.can_be_sold` is true: `is_for_sale` is ticked **and** `sale_blockers()` is empty (trained runtime loaded, model version approved by a named person, matching file checksum, regulatory stage past research).
> - Until then: live keys get `403` on inference and test keys (`mht_test_`) still work; only `pilot_trial` clients and pilot licences with an end date can use the package; no invoice is made for it; the catalogue returns `"for_sale": false`.

---

## 1. Strategic Overview: Rent, Buy, Host, or Embed

Every clinical AI model is meant to begin inside the governed Research Institute (`research.ModelVersion`) and pass the Eight-Gate Clinical Maturity Pathway and leakage/bias audits before its `deployments.ModelPackage` can be sold. No current package has done so. From that single governed release, Multition supports four delivery architectures:

| Delivery Mode | Commercial Model | Where Inference Runs | Where Patient Data Lives | How IP & Billing Are Enforced |
| :--- | :--- | :--- | :--- | :--- |
| **Multition-Hosted Cloud API (`hosted_cloud`)** | Rent: Monthly Subscription or Pay-Per-Analysis | Multition Cloud (Django + Celery + Redis workers) | De-identified features in transit over TLS (`no-store`) | Scoped hashed `mht_live_` API keys, monthly quotas, burst rate limits, IP allowlists |
| **Hybrid Edge + Cloud (`hybrid_edge`)** | Rent: Subscription | Local pseudonymization gateway + Multition Cloud inference | Direct patient PII stays inside hospital LAN | Active tenant API key + hospital IP CIDR pinning |
| **On-Premise Hospital Appliance (`on_prem_appliance`)** | Rent (Annual Renewal) or **Buy Perpetual** | Hospital server room or private VPC (Signed Docker OCI / ONNX / TensorRT) | **100% inside hospital network** (zero PHI leaves premises) | Cryptographically signed `.json` License Certificate (optional hardware/TPM binding + offline grace window) |
| **OEM Medical Hardware (`oem_embedded`)** | **Buy Perpetual** or OEM Per-Device Royalty | Embedded inside portable ECG carts, X-ray edge boxes, ultrasound probes, glucometer hubs, or mobile SDKs | On-device / local clinic storage | Hardware-bound HMAC-SHA256 license verified offline + periodic fleet heartbeat syncing local run counts |

---

## 2. High-Level System Architecture

```mermaid
flowchart TB
    subgraph Clients["External Consumers (Hospitals, Apps & Medical Hardware)"]
        HOSP["Hospital EMR / HMIS & PACS\n(KenyaEMR, OpenMRS, DICOM)"]
        APP["Health-Tech & Diabetes Apps\n(Mobile CGM / Telehealth)"]
        OEM["Medical Hardware OEMs\n(Portable ECG, X-Ray Box, Glucometer)"]
        PARTNER["Hospital IT & Clinicians\n(Authenticated Partner Portal)"]
    end

    subgraph Edge["Layer 1 & 2 Defense Perimeter"]
        NGINX["Nginx Edge Proxy\n(TLS, Rate Limit, 404 on /api/v1/docs/)"]
        WAF["Hospital WAF & PHI DLP Middleware\n(Blocks SQLi/XSS & Raw Patient PII Leaks)"]
    end

    subgraph Core["Multition Clinical AI Platform (deployments)"]
        AUTH["Tenant Key Auth & Guardrails\n(SHA-256 Key, IP CIDR, Scope, Quota)"]
        GW["Clinical Inference API\n(/api/v1/deployments/inference/)"]
        LIC["Cryptographic License Authority\n(Ed25519 Sign & Verify)"]
        FLEET["Hardware Fleet & Heartbeat API\n(/api/v1/deployments/devices/heartbeat/)"]
        PORTAL["Private Partner Integration Hub\n(/partner-portal/integrations/)"]
        ADMIN["Staff Licensing & Sandbox Console\n(/workspace/deployments/)"]
    end

    subgraph Engine["Async Compute & Clinical Report Engine"]
        CELERY["Celery + Redis Workers\n(Sync or Async Execution)"]
        MOD1["CardioAI\n(ECG Rhythm & Intervals)"]
        MOD2["MetabolicAI\n(Blood Sugar / CGM / HbA1c)"]
        MOD3["VisionAI\n(Chest X-Ray & Scan Triage)"]
        MOD4["Multi-Factor Lab Panel\n(Renal, Lipid, CRP, Vitals)"]
        FHIR["HL7 FHIR R4 Builder\n(DiagnosticReport + Observations)"]
        HOOK["HMAC-SHA256 Signed Webhook"]
    end

    subgraph Gov["Governance & Security Ledger"]
        REG["Governed Model Registry\n(research.ModelVersion)"]
        AUDIT["Immutable Audit Hash Chain\n(AuditEvent + security_ops)"]
    end

    HOSP --> NGINX
    APP --> NGINX
    OEM --> NGINX
    PARTNER --> NGINX

    NGINX --> WAF
    WAF --> AUTH
    WAF --> LIC
    WAF --> PORTAL
    WAF --> ADMIN

    AUTH --> GW
    AUTH --> FLEET

    GW --> CELERY
    CELERY --> MOD1
    CELERY --> MOD2
    CELERY --> MOD3
    CELERY --> MOD4

    MOD1 --> FHIR
    MOD2 --> FHIR
    MOD3 --> FHIR
    MOD4 --> FHIR
    FHIR --> HOOK
    HOOK -. "Signed Callback" .-> HOSP
    HOOK -. "Signed Callback" .-> APP

    REG --> GW
    REG --> LIC
    GW --> AUDIT
    LIC --> AUDIT
    FLEET --> AUDIT
```

---

## 3. Data Model & Entity Relationships

```mermaid
erDiagram
    ResearchModelVersion ||--o{ ModelPackage : "packaged as"
    PartnerOrganization ||--o{ ClientDeployment : "links portal access"
    ClientDeployment }o--o{ ModelPackage : "licensed_packages"
    ClientDeployment ||--o{ DeploymentApiKey : "authenticates via"
    ClientDeployment ||--o{ ModelLicenseCertificate : "holds signed certs"
    ModelPackage ||--o{ ModelLicenseCertificate : "entitles"
    ClientDeployment ||--o{ RegisteredEdgeDevice : "operates fleet"
    ModelLicenseCertificate ||--o{ RegisteredEdgeDevice : "binds hardware"
    ClientDeployment ||--o{ InferenceJob : "metered usage"
    ModelPackage ||--o{ InferenceJob : "executed by"
    DeploymentApiKey ||--o{ InferenceJob : "authorized by"
    RegisteredEdgeDevice ||--o{ InferenceJob : "originated from"

    ModelPackage {
        uuid id PK
        string code UK
        string modality
        string artifact_format
        string artifact_sha256
        decimal monthly_rent_usd
        decimal perpetual_buy_usd
        decimal oem_per_device_usd
    }
    ClientDeployment {
        uuid id PK
        string client_code UK
        string client_type
        string delivery_mode
        string commercial_model
        int monthly_call_quota
        int max_registered_devices
    }
    DeploymentApiKey {
        uuid id PK
        string key_prefix
        string key_hash UK
        json scopes
        int rate_limit_per_minute
        bool is_active
    }
    ModelLicenseCertificate {
        uuid id PK
        string license_key UK
        string license_type
        string hardware_binding
        int offline_grace_days
        datetime expires_at
        string signature_hex
    }
    RegisteredEdgeDevice {
        uuid id PK
        string device_id UK
        string device_category
        string hardware_fingerprint
        string runtime_target
        int local_inference_count
    }
    InferenceJob {
        uuid id PK
        string reference_code UK
        string status
        string risk_tier
        float risk_score
        json clinical_report
        json fhir_diagnostic_report
        string input_fingerprint
        string clinician_disposition
    }
```

---

## 4. End-to-End Operational Flows

### Flow A: Hosted Cloud / Pay-Per-Call Clinical Inference, FHIR R4 Export & Clinician Feedback

Used by hospitals integrating KenyaEMR/OpenMRS/PACS and by health-tech apps analyzing blood sugar logs, ECG traces, or X-ray triage features.

```mermaid
sequenceDiagram
    autonumber
    participant Client as Hospital EMR / Health App
    participant Guard as WAF + PHI DLP + Key Auth
    participant API as Inference API (/api/v1/deployments/inference/)
    participant Worker as Clinical Engine (Sync or Celery/Redis)
    participant Audit as Immutable Audit Chain
    participant Doctor as Reviewing Clinician

    Client->>Guard: POST /inference/ (X-Multition-Key + de-identified payload)
    Guard->>Guard: Check WAF rules & block raw PHI (National ID / SSN / phone)
    Guard->>Guard: SHA-256 hash key -> check active, IP allowlist, scope, rate limit
    Guard->>API: Authorized Tenant Context
    API->>API: Verify package is licensed, refuse unusable readings (400), then check monthly quota
    API->>Worker: Execute ECG / Glycemic / X-Ray / Lab model pipeline
    Worker->>Worker: Compute risk_score, risk_tier, factor drivers & HL7 FHIR R4 bundle
    Worker->>Worker: Store the result and a keyed fingerprint of the input, never the input
    Worker->>Audit: Record clinical_inference_executed event
    API-->>Client: 201 Created (Clinical Report + HL7 FHIR R4 DiagnosticReport)
    opt Webhook Configured (Async Mode)
        Worker-->>Client: POST webhook_url (X-Multition-Signature: HMAC-SHA256)
    end
    Doctor->>Client: Reviews assistive report alongside patient record
    Client->>API: POST /inference/<job_id>/feedback/ (agreed / modified / overridden)
    API->>Audit: Log clinician disposition for safety & drift monitoring
```

### Flow B: Buying or Renting Models for On-Premise Hospital Servers & Offline Medical Hardware

Used by referral hospitals that cannot send patient data off-premise and by medical hardware OEMs shipping portable ECG carts, portable X-ray edge boxes, ultrasound probes, or glucometer hubs to clinics with intermittent connectivity.

```mermaid
sequenceDiagram
    autonumber
    participant Ops as Multition Operations (/workspace/deployments/)
    participant Lic as Cryptographic License Authority
    participant OEM as Hospital Docker / Portable Medical Hardware
    participant Fleet as Heartbeat API (/devices/heartbeat/)

    Ops->>Lic: Issue ModelLicenseCertificate (Rent or Buy Perpetual + Hardware Binding)
    Lic->>Lic: Build canonical JSON claims & sign with the Ed25519 private key
    Lic-->>OEM: Download signed <LICENSE_KEY>.json + SHA-256 verified model_bundle.json artifact

    rect rgb(247, 250, 240)
        Note over OEM: Offline Clinic Operation (within offline_grace_days)
        OEM->>OEM: Verify certificate signature with Multition's public key & hardware TPM/CPU fingerprint locally
        OEM->>OEM: Verify model artifact SHA-256 before loading weights into memory
        OEM->>OEM: Run local clinical inference (zero PHI leaves hospital/device)
    end

    Note over OEM,Fleet: When connectivity is available (online re-check & OEM metering)
    OEM->>Lic: POST /licenses/verify/ (license_key, hardware_fingerprint, signature_hex)
    Lic-->>OEM: 200 OK (valid=true, expires_at) OR 403 (revoked / expired / cloned hardware)
    OEM->>Fleet: POST /devices/heartbeat/ (device_id, offline_inferences_since_last_sync)
    Fleet-->>OEM: Synced cumulative count + latest approved model release checksums
```

### Flow C: Secure Partner Onboarding Without Exposing Public API Docs

```mermaid
flowchart LR
    A["Public Internet Visitor\nGET /api/v1/docs/"] --> B["Nginx Edge + HiddenApiDocsView\n404 Not Found"]
    C["Multition Admin\n/workspace/deployments/"] --> D["Onboard Hospital / App / OEM\nAssign Licensed ModelPackages"]
    D --> E["Issue Hashed API Key\n(Shown Once) + Signed .json License"]
    E --> F["Hospital IT Logs In with MFA\n/partner-portal/integrations/"]
    F --> G["Tenant-Scoped View Only:\nLicensed Models, Usage Quota,\nLicense Downloads & Private Code Snippets"]
```

---

## 5. Concrete Real-World Use Cases

### Use Case 1: Referral Hospital Renting CardioAI & VisionAI via Hosted Cloud + HL7 FHIR R4
- **Customer**: Tertiary or regional hospital running OpenMRS / KenyaEMR and a radiology PACS.
- **Commercial Setup**: `client_type=hospital`, `delivery_mode=hosted_cloud`, `commercial_model=rent_subscription` (e.g. `$1,600/month` for `25,000` monthly analyses, IP-pinned to hospital static firewall CIDR).
- **Workflow**:
  1. Emergency ward records an ECG or frontal chest X-ray and assigns a de-identified encounter code (`ENC-NBO-9041`).
  2. Hospital integration layer posts features to `POST /api/v1/deployments/inference/` with `package_code: "PKG-CARDIO-ECG-01"` or `"PKG-VISION-CXR-01"`.
  3. Multition returns a structured triage priority (`CRITICAL` / `HIGH` / `ELEVATED` / `MODERATE` / `LOW`), per-factor attribution (e.g. QTc prolongation, ST deviation, cardiothoracic ratio > 0.50, pneumothorax signal), image SNR quality gate status, and an **HL7 FHIR R4 `DiagnosticReport`** ready for EMR import.
  4. Attending physician confirms or overrides the flag via `POST /api/v1/deployments/inference/<job_id>/feedback/`.

### Use Case 2: Diabetes & Telehealth Mobile App Renting MetabolicAI Pay-Per-Call
- **Customer**: Startup building a mobile app for patients logging glucometer readings or connecting continuous glucose monitors (CGMs).
- **Commercial Setup**: `client_type=app_developer`, `delivery_mode=hosted_cloud`, `commercial_model=rent_pay_per_call` (metered `$15 / 1,000` analyses).
- **Workflow**:
  1. App backend sends 24-hour glucose series (in `mmol/L` or `mg/dL`, named in `unit`), HbA1c, fasting glucose, resting heart rate, and blood pressure to `PKG-METABOLIC-CGM-01`.
  2. Engine computes **Time-in-Range (TIR %)**, **Time-Below-Range (TBR %)**, **Time-Above-Range (TAR %)**, **Glycemic Variability (%CV)**, **Estimated GMI**, and flags dangerous nocturnal hypoglycemia dips that average HbA1c alone hides.
  3. App renders the explainable factor breakdown and clinician review alert to the care team.

### Use Case 3: Medical Hardware OEM Buying Perpetual Embedded Models for Portable ECG Carts
- **Customer**: Medical device manufacturer building battery-powered portable 12-lead ECG carts or point-of-care X-ray edge boxes for rural clinics across East Africa.
- **Commercial Setup**: `client_type=hardware_oem`, `delivery_mode=oem_embedded`, `commercial_model=buy_perpetual` (one-time enterprise purchase or per-device OEM royalty, `monthly_call_quota=0` unlimited local runs).
- **Workflow**:
  1. Multition issues a hardware-bound `ModelLicenseCertificate` (`license_type=buy_perpetual`, `hardware_binding=TPM2-BOARD-SERIAL`, `offline_grace_days=365`).
  2. Device verifies the Ed25519 certificate with Multition's public key and `model_bundle.json` SHA-256 locally at boot with zero internet dependency.
  3. Whenever the clinic reconnects to cellular/Wi-Fi, the device calls `POST /api/v1/deployments/devices/heartbeat/` to report cumulative offline inferences, verify it has not been quarantined, and discover newer validated model releases.

### Use Case 4: Diagnostic Lab Running Multi-Factor Organ Risk Stratification
- **Customer**: High-throughput pathology and biochemistry lab chain offering preventive cardiometabolic and renal screening panels.
- **Commercial Setup**: `client_type=diagnostic_lab`, `delivery_mode=hybrid_edge`, `commercial_model=rent_subscription`.
- **Workflow**:
  1. Lab LIMS submits de-identified renal (`egfr_ml_min`), inflammatory (`crp_mg_l`), lipid (`ldl_mmol_l`), glycemic (`hba1c_pct`), and vital (`spo2_pct`, `systolic_bp_mmhg`) markers to `PKG-LAB-RISK-01`.
  2. Engine returns a holistic multi-organ risk score, individual biomarker contributions, an uncertainty interval (a fixed band today, not calibrated), and structured clinician action prompts.

### Use Case 5: Controlled Academic / Clinical Validation Pilot
- **Customer**: Teaching hospital or university clinical research team evaluating a model prior to commercial adoption.
- **Commercial Setup**: `client_type=research_partner`, `commercial_model=pilot_trial`, time-limited `pilot_trial` license linked to `PartnerOrganization`.
- **Workflow**:
  1. Clinical investigators review the Model Card, evaluation metrics, and bias audit in `/partner-portal/`.
  2. Hospital IT accesses `/partner-portal/integrations/` to run test inferences and log structured clinician agreement/override rates to feed directly back into Multition's Eight-Gate clinical validation dossier.

---

## 6. External API Reference (`/api/v1/deployments/`)

All client endpoints authenticate via `X-Multition-Key: mht_live_<secret>` (or `Authorization: Bearer mht_live_<secret>`; sandbox keys start with `mht_test_`), except `/licenses/verify/` which validates the signed certificate directly.

Calls made with a sandbox key and staff sandbox runs use no quota and are never billed.

| Method & Path | Required Scope | Purpose | Key Status Codes |
| :--- | :--- | :--- | :--- |
| `GET /api/v1/deployments/models/` | `models:read` | List only the `ModelPackage`s licensed to the caller's tenant + quota, artifact SHA-256 & `for_sale` | `200`, `401`, `403`, `429` |
| `POST /api/v1/deployments/inference/` | `inference:run` | Run sync (`"async": false`) or async Celery (`"async": true`) clinical analysis across ECG, Glycemic, X-Ray, or Lab models | `201`, `202`, `400` (also for [readings that cannot be used](#readings-what-is-accepted)), `401`, `402` (quota), `403` (unlicensed/not for sale with a live key/IP/DLP), `429`, `503` (also while the [analysis is paused](#pausing-the-analysis)) |
| `GET /api/v1/deployments/inference/<job_id>/` | `inference:read` | Retrieve tenant-scoped job status, clinical report, and risk factor breakdown | `200`, `401`, `404` |
| `GET /api/v1/deployments/inference/<job_id>/fhir/` | `fhir:export` | Export pure `application/fhir+json` HL7 FHIR R4 `DiagnosticReport` bundle | `200`, `401`, `404`, `409` (no result) |
| `POST /api/v1/deployments/inference/<job_id>/feedback/` | `inference:run` | Record clinician disposition (`agreed`, `modified`, `overridden`) and clinical notes | `200`, `400`, `401`, `404`, `409` (no result) |
| `POST /api/v1/deployments/licenses/verify/` | Signed License | Online verification of signature, expiry, revocation, and hardware fingerprint binding. Send `signature_hex` from the license file to get the license details and the reason for a refusal; without it the answer is only `valid` | `200` (valid), `403` (invalid/revoked/expired/mismatch), `404` |
| `POST /api/v1/deployments/devices/heartbeat/` | `device:heartbeat` | Register/heartbeat medical hardware, sync offline inference counts, check quarantine & model updates | `200`, `400` (missing field, device cannot be registered, or `offline_inferences_since_last_sync` is not a whole number from 0 to 10000000; nothing is changed), `401`, `403` (limit/quarantined/decommissioned/mismatch) |

Until an analysis has the status `completed`, `risk_tier`, `risk_score` and `confidence_score` are `null` in every answer, also in the `inference.failed` webhook. The FHIR export and the feedback call then answer `409` with the `status`.

### What we store

We do not store the data you submit. For each analysis we keep the result (risk tier, score, confidence, which factors counted, recommended actions) and a keyed fingerprint that identifies the input without revealing it.

- **Readings come back once.** A synchronous call returns the full report, including `metrics`, each factor's `measured` value and the FHIR `valueString`. Save it on your side. `GET /inference/<job_id>/`, the FHIR export, webhooks and asynchronous jobs return the stored report, which leaves those out. Its `summary` holds the conclusion without readings, and each stored factor's `impact` is kept as a broad band (`low`, `moderate`, or `high`), not a number. The stored risk score keeps its full precision. When a single reading raised it, someone who knows the scoring rules can still estimate that reading, so protect stored reports like any other clinical record.
- **Asynchronous jobs** cross our queue encrypted (AES-256-GCM) and are not written to the database. If a job ends as `failed`, submit it again: we have no copy to run it from.
- **Do not put health data in `external_study_ref` or in feedback `notes`.** Those are stored as you send them.
- **Keeping submitted data is optional.** If a client asks us in writing, staff set "Keep submitted data until" on the client, at most one year ahead. From then on we keep an encrypted copy of new submissions. It stops being readable on that date and the daily retention task deletes it. Clearing the date has the same effect. Copies inside database backups go when those backups are rotated out.

### Readings: what is accepted

A reading that cannot be used is refused. It is never replaced by a normal value.

- **What counts as a number.** A JSON number, or text that holds one, such as `"72"`. `true`, `false`, empty text, `"nan"`, `NaN` and `Infinity` are not numbers. In a list, one bad item refuses the whole list, and the message gives its position.
- **Limits.** Each reading has limits for what can be measured at all (table below). They are not normal ranges. Zero is accepted where it is possible, such as ST deviation or a score, and refused where it is not, such as a heart rate.
- **Refused requests** get `400` with `detail` and `fields`, the names of the readings at fault. They use no quota, are not billed and nothing is stored. The answer and our logs never repeat the value. A body that contains `NaN` or `Infinity` is not valid JSON, so that `400` has only `detail`.
- **Main readings.** At least one reading marked "main" is needed, otherwise the request is refused.
- **Readings you leave out.** Leave out a reading that was not measured, or send `null`. The rules then use a reference value for the score, and the report says so: `clinical_report.readings_not_given` lists the names, the summary repeats them, and the FHIR report has them in its `conclusion` and in the extension `https://multition.com/fhir/StructureDefinition/readings-not-given`. Their `metrics` are `null` and no risk factor quotes them as measured. When nothing is missing, `readings_not_given` is absent.
- **Readings that do not count.** A reading that was sent but is not used in the score is named in `clinical_report.readings_not_scored`, in the summary, and in the FHIR extension `https://multition.com/fhir/StructureDefinition/readings-not-scored`. On the hosted service these are a fasting glucose within its limits when a glucose series is sent, the second form when both forms of a reading are sent, and readings of another package type. The edge appliance has more, see its README.
- **Unknown names.** Fields with a name we do not know, such as a misspelled reading, are counted in `clinical_report.unknown_fields_count`, in the summary, and in the FHIR extension `https://multition.com/fhir/StructureDefinition/unknown-fields-count`. Their names are not repeated. `unit`, `scan_type` and `modality` are known.
- **Worked out values.** Without `heart_rate_bpm`, the rate is worked out from `rr_intervals_ms` and the summary says so. Without `rr_intervals_ms` and `irregular_rhythm`, the report says "rhythm not given" and does not call the rhythm normal. Without a glucose series, time in range, mean glucose and variability are `null`.
- **Flags.** `irregular_rhythm` takes `true`, `false`, `1`, `0`, `"true"` or `"false"`. Anything else is refused.

| Package type | Reading | Limits | Main |
| :--- | :--- | :--- | :--- |
| ECG | `heart_rate_bpm` | 10 to 400 BPM | yes |
| ECG | `rr_intervals_ms` | list of 3 or more, each 200 to 10000 ms | yes |
| ECG | `pr_interval_ms` | 20 to 1000 ms | |
| ECG | `qrs_duration_ms` | 20 to 500 ms | |
| ECG | `qtc_ms` | 100 to 1000 ms | |
| ECG | `st_deviation_mm` | -30 to 30 mm | |
| ECG | `irregular_rhythm` | true or false | |
| Glycemic | `fasting_glucose_mmol` or `fasting_glucose_mgdl` | 0.1 to 150 mmol/L or 2 to 2700 mg/dL | yes |
| Glycemic | `hba1c_pct` | 1 to 30 % | yes |
| Glycemic | `glucose_readings_24h` or `glucose_readings` | list, see [glucose units](#always-send-the-unit-of-glucose-readings) | yes |
| Glycemic | `resting_hr_bpm` | 10 to 400 BPM | |
| Glycemic | `systolic_bp_mmhg` | 20 to 400 mmHg | |
| Glycemic | `bmi` | 5 to 250 kg/m2 | |
| X-ray | `cardiothoracic_ratio` | 0.1 to 1 | yes |
| X-ray | `pulmonary_opacity_score`, `pleural_effusion_score`, `pneumothorax_score` | 0 to 1 | yes |
| X-ray | `suspicious_nodule_mm` | 0 to 500 mm | |
| X-ray | `image_quality_snr_db` | -50 to 150 dB | |
| X-ray | `scan_type` | text; without it the report says "Scan (type not given)" | |
| Lab, multimodal | `egfr_ml_min` | 0 to 300 mL/min/1.73m2 | yes |
| Lab, multimodal | `crp_mg_l` | 0 to 1500 mg/L | yes |
| Lab, multimodal | `spo2_pct` | 1 to 100 % | yes |
| Lab, multimodal | `systolic_bp_mmhg` | 20 to 400 mmHg | yes |
| Lab, multimodal | `ldl_mmol_l` | 0 to 50 mmol/L | |
| Lab, multimodal | `hba1c_pct` | 1 to 30 % | |

#### Always send the unit of glucose readings

`unit` must be `mg/dL` or `mmol/L` (also `mgdl` and `mmol`; upper case and spaces do not matter). Any other value is refused. We do not guess: 32 is a severe low in mg/dL and a severe high in mmol/L.

| `unit` | `glucose_readings_24h`, `glucose_readings` | `fasting_glucose_mmol` |
| :--- | :--- | :--- |
| `mg/dL` | every item is mg/dL, 2 to 2700 | over 30 is read as mg/dL. 30 or less is refused, because the field is named for mmol/L: use `fasting_glucose_mgdl` |
| `mmol/L` | every item is mmol/L, 0.1 to 35. An item over 35 refuses the list | mmol/L, 0.1 to 150 |
| not sent | always refused, and `fields` names `unit` | up to 35 is read as mmol/L. Above 35 is refused, and `fields` names `unit`: send it, or use `fasting_glucose_mgdl` |

`fasting_glucose_mgdl` is always mg/dL and needs no unit.

The edge appliance has the same table and gives the same refusals.

#### What the rules do not judge

**Interim limits, not confirmed by a clinician.** The rules do not score how severe an extreme reading is. As a safeguard, a reading at or beyond a limit in this table is never below the tier `elevated` (score 0.42 or more). Its factor comes first, such as "Glucose Above Range (severity not scored)", `clinical_report.readings_beyond_limits` names it, and the first action is a prompt review by a clinician. The edge appliance does the same, with trained weights too. The limits are in one table, `LIMITS` in `deployments/readings.py`. All sources were read on 2026-12-24.

| Reading | Low | High | Source |
| :--- | :--- | :--- | :--- |
| `fasting_glucose_mmol` or `fasting_glucose_mgdl` | below 3.0 mmol/L | above 10.0 mmol/L | [1]. It gives no target for one fasting value, so the top of its range is used |
| `glucose_readings_24h` or `glucose_readings` | any reading below 3.0 mmol/L | 25% or more of the readings above 10.0 mmol/L, or any reading of 13.9 mmol/L (250 mg/dL) or more | [1], and [2] for the single reading |
| `systolic_bp_mmhg` | 90 mmHg or less | 220 mmHg or more | [3] |
| `heart_rate_bpm` (also worked out from `rr_intervals_ms`), `resting_hr_bpm` | 40 BPM or less | 131 BPM or more | [3] |
| `spo2_pct` | 91% or less | none needed | [3], scale 1 |
| `qtc_ms` | below 360 ms | above 500 ms | [4] for low: 350 ms for men and 360 ms for women. A request does not say which, so the more careful one is used. [5] for high |
| `bmi` | no limit yet | 40 or more | [6] |
| `egfr_ml_min` | below 15 | no limit yet | [7] |
| `crp_mg_l` | none needed | above 100 mg/L | [8] |
| `suspicious_nodule_mm` | none needed | above 8 mm | [9] |

1. Battelino T, et al. *Diabetes Care* 2019;42(8):1593-1603, table 3 ([doi:10.2337/dci19-0028](https://doi.org/10.2337/dci19-0028)).
2. CDC, [About Diabetic Ketoacidosis](https://www.cdc.gov/diabetes/about/diabetic-ketoacidosis.html), May 15, 2024: the level at which people with diabetes are told to test for ketones.
3. Royal College of Physicians, National Early Warning Score (NEWS) 2, 2017, chart 1: values that score 3.
4. *Cleveland Clinic Journal of Medicine* 2020;87(7):398.
5. Drew BJ, et al. Prevention of torsade de pointes in hospital settings, AHA/ACCF 2010 ([PMC3057430](https://pmc.ncbi.nlm.nih.gov/articles/PMC3057430/)).
6. CDC, Adult BMI Categories: class 3 obesity.
7. KDIGO 2024 Clinical Practice Guideline for the Evaluation and Management of CKD, table 2: G5, kidney failure.
8. NICE CG191, as given by the Royal College of Physicians, April 27, 2017: offer antibiotics above this value, for adults with lower respiratory symptoms in primary care. The NICE page itself was not read.
9. Fleischner Society 2017, as given in *American Family Physician*, March 2023, table 5: solid nodules. The original article was not read.

**Readings without a limit.** Some extreme values have no limit, because no source was found or the clinical owner has to choose one: a very low `pr_interval_ms`, `qrs_duration_ms`, `hba1c_pct`, `bmi`, `cardiothoracic_ratio` or `ldl_mmol_l`, and a very high `egfr_ml_min`. The tier can then be `low`. When such a reading was sent, `clinical_report.readings_without_limit`, the summary ("No limit in these rules for: ...") and the FHIR extension `https://multition.com/fhir/StructureDefinition/readings-without-limit` say so, whatever its value is.

**When no rule reacts,** the report says "No Limit Reached in These Rules", in the title too. That does not mean that the person is well.

### Example Request (`POST /api/v1/deployments/inference/`)

```json
{
  "package_code": "PKG-METABOLIC-CGM-01",
  "external_study_ref": "ENC-2026-0091",
  "include_fhir": true,
  "async": false,
  "payload": {
    "unit": "mmol/L",
    "fasting_glucose_mmol": 7.4,
    "hba1c_pct": 7.8,
    "glucose_readings_24h": [3.3, 3.7, 6.4, 12.2, 9.8, 7.5, 13.1, 8.9, 5.2],
    "resting_hr_bpm": 92,
    "systolic_bp_mmhg": 142,
    "bmi": 30.8
  }
}
```

### Example Response (`201 Created`)

```json
{
  "job_id": "a91f7f04-...",
  "reference_code": "INF-20261124-9C2E1A",
  "status": "completed",
  "package_code": "PKG-METABOLIC-CGM-01",
  "model_reference": "Fixed threshold rules (demonstration, no trained model)",
  "demonstration": true,
  "modality": "glycemic_metabolic",
  "external_study_ref": "ENC-2026-0091",
  "risk_tier": "critical",
  "risk_score": 0.98,
  "confidence_score": 0.9,
  "latency_ms": 2,
  "clinician_disposition": "pending",
  "clinical_report": {
    "summary": "DEMONSTRATION ONLY: Glycemic & Cardiometabolic Assessment: TIR 55.6%, Mean 7.8 mmol/L (140 mg/dL), Risk Tier CRITICAL. Sent but not used in the score: fasting_glucose_mmol. No limit in these rules for: very low hba1c_pct, very low bmi.",
    "primary_classification": "Hypoglycemia Alert Pattern",
    "metrics": {
      "time_in_range_pct": 55.6,
      "time_below_range_pct": 22.2,
      "time_above_range_pct": 22.2,
      "estimated_gmi_pct": 6.67,
      "glycemic_variability_cv_pct": 42.5
    },
    "risk_factors": [
      {
        "factor": "Diabetic-Range HbA1c",
        "measured": "7.8%",
        "impact": 0.22,
        "direction": "risk_up"
      },
      {
        "factor": "Hypoglycemia Exposure (<3.9 mmol/L)",
        "measured": "TBR 22.2% (min 3.3 mmol/L)",
        "impact": 0.26,
        "direction": "risk_up"
      }
    ],
    "readings_not_scored": ["fasting_glucose_mmol"],
    "readings_without_limit": ["very low hba1c_pct", "very low bmi"],
    "uncertainty_interval": [0.92, 1.0],
    "recommended_clinical_actions": [
      "Review nocturnal and pre-prandial hypoglycemia safety protocol immediately.",
      "Correlate automated glycemic metrics with laboratory HbA1c and clinical medication history."
    ],
    "safety_disclaimer": "Demonstration output from fixed threshold rules. No trained or validated model produced it. It must not be used for diagnosis, triage or treatment."
  },
  "fhir_url": "/api/v1/deployments/inference/a91f7f04-.../fhir/",
  "fhir_diagnostic_report": {
    "resourceType": "DiagnosticReport",
    "status": "preliminary"
  }
}
```

---

## 7. Multi-Layered Security & Clinical Safety Controls

1. **Zero Public API Surface Discovery**:
   - `/api/v1/docs/` returns `404` at both Nginx (`docker/nginx/default.conf`) and Django (`HiddenApiDocsView`) unless `MULTITION_ENABLE_API_DOCS=true` **and** caller is an authenticated admin.
   - `/api/v1/schema/` returns `404` to anonymous and non-staff callers.
   - `/api/v1/` uses `SimpleRouter` so no public endpoint directory is listed.
2. **Hospital PHI Data Loss Prevention (DLP)**:
   - `HospitalWAFAndDLPMiddleware` inspects mutating JSON payloads on `/api/v1/deployments/*` and blocks accidental transmission of raw patient National IDs, SSNs, or personal phone numbers before hitting the inference engine, recording a `CRITICAL` `SecurityIncident`.
3. **Strict Cache Isolation**:
   - `/api/v1/deployments/` is in `SENSITIVE_PATH_PREFIXES`, enforcing `Cache-Control: no-store, no-cache, must-revalidate, max-age=0, private`.
4. **Hashed Credentials & Constant-Time Cryptography**:
   - Tenant API keys (`mht_live_...`) are stored strictly as SHA-256 digests (`DeploymentApiKey.key_hash`).
   - License certificates are signed with an Ed25519 private key (`MULTITION_LICENSE_PRIVATE_KEY`) that stays on the Multition server. Clients check them with the public key (`MULTITION_LICENSE_PUBLIC_KEY`), which cannot create a license. The checker always uses Ed25519 and its own configured key, never an algorithm or key named inside the license.
   - Outbound webhooks are signed with HMAC-SHA256 using a separate secret for each client, and verified with `hmac.compare_digest`.
5. **Tenant Isolation**:
   - Every inference job, FHIR bundle, clinician feedback call, hardware heartbeat, and Partner Portal view is strictly filtered by `deployment=api_key.deployment` or the partner's authorized `PartnerOrganization`.
6. **Safe Outbound Webhooks**:
   - Webhook addresses must start with `https://`, use port 443 or 8443, and resolve only to public internet addresses. Private networks are refused and redirects are not followed, so register the final address. Refused and failed deliveries are written to the audit log as `deployment.webhook.refused` and `deployment.webhook.failed`.
   - Deliveries run in a separate task (`deployments.tasks.deliver_inference_webhook_task`) routed to `CELERY_WEBHOOK_QUEUE`. `docker-compose.yml` sets `CELERY_WEBHOOK_QUEUE=webhooks` and runs a dedicated `celery_webhooks` worker (`-Q webhooks`) so slow client addresses cannot block inference or other background work. When `CELERY_WEBHOOK_QUEUE` is left unset, it defaults to `default` so a deployment that has not added the dedicated worker does not silently stop sending webhooks.
7. **Clinical Oversight Boundary**:
   - Every report carries an uncertainty interval, image/signal quality flags, and an explicit safety notice. While the threshold rules answer, the interval is a fixed band, not calibrated, and the notice says the report is a demonstration that must not be used for diagnosis, triage or treatment.

---

## 8. Operations & Local Quickstart

### Seed Local Demo Data (4 Model Packages + 3 Client Modes + Signed Licenses + Devices)
```bash
uv run python manage.py migrate
uv run python manage.py seed_multition --demo
```

### Explore the Consoles Locally
- **Staff Distribution, Licensing & Hardware Hub**: `http://127.0.0.1:8000/workspace/deployments/` (login as `admin@multitionhealth.com`, password printed by the seed command)
- **Live Clinical Analysis & HL7 FHIR R4 Sandbox**: `http://127.0.0.1:8000/workspace/deployments/sandbox/`
- **Private Partner Integration Hub**: `http://127.0.0.1:8000/partner-portal/integrations/` (login as `partner@demo-hospital.org`, password printed by the seed command)

### Monthly Invoices

On the 1st at 04:00 (Nairobi time) every client is billed for the month before. Staff can do the same for all clients or for one on the billing page, or with `python manage.py generate_deployment_invoices --year 2026 --month 11`.

- A month can be billed only when it is over. Calls count in the month in which they were accepted, in Nairobi time.
- There is one invoice for a client and a period, not counting void ones, so a run can be repeated.
- A client who left during the month is billed when they made calls in it, or when their contract end date is in it. A client record has no date of leaving. When neither is known, the client is not billed and is listed for staff to decide.
- When one client fails, the others are still billed. The billing page names the client and the reason under "Last monthly run".
- Demo data is the only exception for a running month. Its invoices carry a line that says "SAMPLE DATA, not a bill".

### Run Verification Tests
```bash
uv run python manage.py test deployments api --verbosity=2
uv run python manage.py spectacular --validate --fail-on-warn --file NUL
```

### Production Environment Variables
```env
MULTITION_ENABLE_API_DOCS=false
MULTITION_LICENSE_PRIVATE_KEY=<private key from generate_license_keys>
CELERY_WEBHOOK_QUEUE=webhooks
CLINICAL_ANALYSIS_ENABLED=false
```

### Pausing the Analysis
`CLINICAL_ANALYSIS_ENABLED` switches the hosted analysis of health readings. Without the setting it is on with `DJANGO_DEBUG=true` and off otherwise. Set it for the site and for the Celery workers, then restart both. Turn it on in production only when the clinical owner has approved the rules (HAZ-08 and HAZ-09 in the [PPB annex](regulatory/PPB_SAMD_READINESS_ANNEX.md)).

While it is off:
- A new request gets `503` with a plain message after the key check. No job is stored, and no quota or invoice changes.
- A job that was already waiting fails without a result when a worker picks it up. It costs nothing, and its quota is given back.
- The sandbox shows the message instead of a result, and the sample data has no analysed jobs.
- Earlier results can still be read. The API answer has a `notice` and the report page a warning not to rely on them. The FHIR export has no such warning.

**An edge appliance has its own switch with the same name.** It is off unless `CLINICAL_ANALYSIS_ENABLED=true` is set on the appliance, and gives the same `503` without saving anything. The setting of the site does not reach it: it runs at the client and does not ask Multition before it answers. It has these limits instead:

- **Days without contact.** An appliance that has not reached Multition for more than the `offline_grace_days` of its license refuses the analysis and says why. This holds for rented and for perpetual licenses. The days run from the last sync in which our server called the license valid, or from the issue date when there was none, so a new appliance with an old license needs a sync first. Nothing syncs by itself: the client calls `POST /v1/sync` or runs `python -m multition_edge sync`, for example every day.
- **Clock.** The appliance remembers the latest time it ever had and refuses a clock that is more than 5 minutes earlier. A sync counts only when both clocks agree within an hour. It also ends the refusal after a clock that once ran ahead.
- **Revoked, quarantined or decommissioned.** Once a sync says that the license is not valid or the device is quarantined or decommissioned, the analysis stays off, also after a restart, until a later sync says otherwise. An appliance that does not sync learns of it only when its days are over.
- **State file.** All this is in `edge_license_state.sqlite3` beside the usage database. When the file is damaged the analysis is refused, and a sync with complete answers creates it again.

These checks run on a machine of the client, and the answers of our server are not signed. They do not stop somebody who changes the program, the clock and the file on purpose. Deleting the file forgets a refusal until the next sync, but then the days run from the issue date again. The SDK function `verify_offline_license` checks only the license file, not these limits.

### License Keys and Reissuing
1. Create a key pair with `uv run python manage.py generate_license_keys`. It prints the pair and saves nothing. `scripts/generate_prod_env.py` also creates a private key.
2. Set `MULTITION_LICENSE_PRIVATE_KEY` on the Multition server only, keep a copy in a password vault, and restart the site. Until it is set, the site runs normally but licenses cannot be issued or checked.
3. Reissue existing licenses with `uv run python manage.py reissue_licenses --dry-run`, then again without `--dry-run`. This also signs licenses that were never signed. License numbers and terms stay the same. Valid, revoked and expired licenses are left alone, and each reissue is recorded in the audit log. The command lists any license it will not sign, because its terms were changed after signing or because it breaks the not-for-sale rule. Revoke those and issue new ones.
4. Each client updates its edge appliance or SDK, downloads the new license file, and sets `MULTITION_LICENSE_PUBLIC_KEY` to the public key shown beside the download in the Partner Portal.

Licenses signed in the old format (`multition-license-v1`) are refused everywhere until they are reissued. Changing the private key later also means repeating steps 3 and 4.
