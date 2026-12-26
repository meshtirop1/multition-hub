# Multition Health Tech Platform: Master Technical, Operational & Commercial Documentation

**Version:** 2.0 (Unified Modular Monolith)  
**Scope:** Public Corporate Platform, Internal Workspace ERP, Research Institute (Modules M1-M14), Clinical AI Model Distribution & OEM Hardware Licensing, and Multi-Layered Hospital Security & Recovery Operations  
**Stack:** Django 6.1, Django REST Framework, PostgreSQL 16, Redis 7, Celery + Celery Beat, Nginx 1.27, Docker Compose, PT Sans Semantic Zero-Div Frontend

---

> **Current status: no AI package is for sale.** The hosted analysis answers from fixed threshold rules, not trained or validated models, and every report says it is a demonstration. Prices and commercial use cases in this document describe the design, not a current offer. See [the rules for selling a package](CLINICAL_AI_DISTRIBUTION_AND_LICENSING.md).

## Table of Contents

1. [Executive Overview & Platform Domain Map](#1-executive-overview--platform-domain-map)
2. [Production Infrastructure & Docker Network Topology](#2-production-infrastructure--docker-network-topology)
3. [7-Layer Hospital Security & Compliance Architecture](#3-7-layer-hospital-security--compliance-architecture)
4. [Role-Based Access Control (RBAC) & Tenant Isolation](#4-role-based-access-control-rbac--tenant-isolation)
5. [Master Data Architecture & Entity-Relationship Diagram](#5-master-data-architecture--entity-relationship-diagram)
6. [Core Lifecycles & State Machines](#6-core-lifecycles--state-machines)
7. [End-to-End Operational Sequence Flows](#7-end-to-end-operational-sequence-flows)
8. [Seven Concrete Real-World Use Cases](#8-seven-concrete-real-world-use-cases)
9. [Integration Reference & Ready-to-Use Code (EMR, App, Webhook, Offline Hardware)](#9-integration-reference--ready-to-use-code-emr-app-webhook-offline-hardware)
10. [Complete URL & API Route Directory](#10-complete-url--api-route-directory)
11. [Celery Queues, Redis Partitioning & Automated Schedules](#11-celery-queues-redis-partitioning--automated-schedules)
12. [Disaster Recovery, Security Runbooks & Production Checklist](#12-disaster-recovery-security-runbooks--production-checklist)

---

## 1. Executive Overview & Platform Domain Map

Multition Health Tech is architected as a **strictly layered Django modular monolith** combining **67 database models across 6 core apps plus a versioned REST API** (`api/`). Separating domains by app boundary, URL prefix, RBAC scope, and middleware policy allows one unified codebase to serve five completely distinct user groups safely:

| Platform Domain | App(s) | Models | Primary Audience | URL Boundary | Core Responsibility |
| :--- | :--- | :---: | :--- | :--- | :--- |
| **1. Public Corporate & Scientific Web** | `website`, `research` (public) | 4 | Hospitals, investors, regulators, researchers, job seekers | `/`, `/papers/`, `/calls/` | Huinno-inspired zero-`<div>` clinical site, interactive beating heart/ECG & 24h glucose demos, approved papers library, open research calls, inquiry intake |
| **2. Internal Company Workspace (ERP)** | `accounts`, `workspace` | 20 | Multition executives, engineering, ops, finance, HR | `/workspace/` | Email login, TOTP MFA, 10 RBAC roles, employee directory, projects, milestones, tasks, SHA-256 controlled documents, meetings, recruitment, budgets/expenses |
| **3. Research Institute Platform (M1-M14)** | `research` | 30 | Biomedical researchers, bioinformaticians, editors, peer reviewers | `/workspace/research/` | Study registry, LIMS biosamples & QR lineage, signed immutable ELN, dataset governance, two-person restricted access, reproducible workflows, grounded assistant, blind peer review, Paystack USD fee ledger |
| **4. Clinical AI Distribution & OEM Hardware** | `deployments` | 6 | Hospitals (EMR/PACS), health-tech app developers, medical device OEMs | `/workspace/deployments/`, `/partner-portal/integrations/`, `/api/v1/deployments/` | Multi-modality clinical analysis (ECG, Blood Sugar/CGM, Chest X-Ray/Scans, Multi-Factor Labs), HL7 FHIR R4 reports, hashed `mht_live_` API keys, signed offline/online rent & perpetual buy licenses, edge hardware fleet heartbeats |
| **5. Clinical Partner Validation Portal** | `research` (partner), `deployments` (partner) | Scoped | External hospital physicians, IRB ethics reviewers, hospital IT teams | `/partner-portal/` | Strictly tenant-scoped Model Cards, shared research protocols, clinical safety review notes, private API & offline license integration hub |
| **6. Hospital Security, Recovery & SOC** | `security_ops` | 7 | Security officers, DPO, compliance auditors, SREs | `/workspace/security-ops/` | WAF intrusion defense, real-time PHI DLP blocking, IP auto-banning, AES-256-GCM encrypted backups & dry-run recovery drills, SHA-256 audit hash chain, hourly 6-domain vulnerability scanner |

---

## 2. Production Infrastructure & Docker Network Topology

In production (`docker-compose.yml`), public traffic **never** touches PostgreSQL, Redis, or Celery directly. Two segregated Docker bridge networks enforce strict east-west isolation:
- **`edge` network**: connects `nginx` to `web` (`gunicorn`) only.
- **`internal` network (`internal: true`)**: completely air-gapped from the public internet; hosts `db` (PostgreSQL 16), `redis` (Redis 7 with password auth), `celery_worker`, and `celery_beat`.
- Every Python container runs with `no-new-privileges:true` and `cap_drop: [ALL]`.

```mermaid
flowchart TB
    subgraph Internet["External Traffic (TLS / HTTPS)"]
        PUB["Public Visitors & Researchers"]
        HOSP["Hospitals (EMR / PACS / FHIR)"]
        APPS["Diabetes & Health-Tech Apps"]
        HW["Medical Hardware OEMs\n(ECG Carts, X-Ray Boxes, Glucometers)"]
    end

    subgraph EdgeNet["Docker Network: edge (Public Entry Only)"]
        NGINX["nginx (1.27-alpine)\nPort 80/443 | Rate Limit | Exploit Block\nReturns 404 on /api/v1/docs/"]
    end

    subgraph AppTier["Application Tier (edge + internal)"]
        WEB["web (Gunicorn + Django 6.1)\nWAF + PHI DLP + MFA + RBAC\nAPI Gateway & Portals"]
    end

    subgraph InternalNet["Docker Network: internal (Air-Gapped, No Internet)"]
        WORKER["celery_worker\nAsync Inference, Backups, Scans, Billing"]
        WEBHOOKS["celery_webhooks\nIsolated Outbound Client Webhooks"]
        BEAT["celery_beat\nScheduled Backups, Scans, Audit Chain, Hygiene"]
        PG[("db: PostgreSQL 16\n67 Domain Tables\nmultition_pg_data")]
        REDIS[("redis: Redis 7\nDB 0: Cache & WAF Strikes\nDB 1: Broker | DB 2: Results")]
        VAULT[("Encrypted Backup Vault\nAES-256-GCM Snapshots\nmultition_backups")]
    end

    PUB --> NGINX
    HOSP --> NGINX
    APPS --> NGINX
    HW --> NGINX

    NGINX --> WEB
    WEB --> PG
    WEB --> REDIS
    WEB --> VAULT

    WORKER --> PG
    WORKER --> REDIS
    WORKER --> VAULT
    WEBHOOKS --> PG
    WEBHOOKS --> REDIS
    BEAT --> REDIS
```

---

## 3. 7-Layer Hospital Security & Compliance Architecture

Because the platform handles hospital governance, clinical validation protocols, and high-stakes assistive AI pipelines, security is enforced across seven independent layers so a bypass at one layer cannot compromise patient safety or hospital data.

```mermaid
flowchart LR
    REQ["Incoming HTTP Request"] --> L1["L1: Nginx Edge\nRate Limit, Probe Block,\n404 on /api/v1/docs/"]
    L1 --> L2["L2: Security Headers\nCSP, COOP/CORP, XFO,\nno-store Cache Control"]
    L2 --> L3["L3: Hospital WAF & DLP\nIP Auto-Ban, SQLi/XSS,\nBlocks Raw PHI Leaks"]
    L3 --> L4["L4: Auth, MFA & Isolation\nSession Timeout, TOTP MFA,\nPartner Portal Fence"]
    L4 --> L5["L5: RBAC / Tenant Key\n10 Roles OR SHA-256 Key\nIP CIDR, Scope & Quota"]
    L5 --> L6["L6: Cryptographic Audit\nTamper-Evident SHA-256\nAuditIntegrityRecord Chain"]
    L6 --> L7["L7: Recovery & Scanner\nAES-256-GCM Backups,\n6-Domain Vuln Scanner"]
```

| Security Layer | Implementation File | Concrete Protection |
| :--- | :--- | :--- |
| **Layer 1: Edge Reverse Proxy** | `docker/nginx/default.conf` | Hides server version (`server_tokens off`), caps request body (`15M`), rate-limits `/workspace/login/` (`10r/m`) and `/api/` (`120r/m`), blocks `.env`/`.git`/`phpmyadmin` (`403`), hides `/api/v1/docs/` (`404`) |
| **Layer 2: Browser & Cache Hardening** | `security_ops/middleware.py` (`SecurityHeadersAndCSPHeadersMiddleware`) | Enforces strict CSP, `Permissions-Policy`, `COOP=same-origin`, `CORP=same-origin`, and `Cache-Control: no-store, private` on `/workspace/`, `/partner-portal/`, `/admin/`, and all sensitive `/api/v1/*` paths including `/api/v1/deployments/` and `/api/v1/ai/` |
| **Layer 3: Hospital WAF & PHI DLP** | `security_ops/middleware.py` + `security_ops/dlp.py` | Blocks SQLi, XSS, path traversal, and OS command injection; tracks strikes in Redis and auto-creates `IPBlockRule` bans; scans mutating payloads to block raw patient National IDs, SSNs, or personal phone numbers before touching application views. The body of `/api/v1/ai/run` is not searched: that view checks the key first and refuses every field that is not declared |
| **Layer 4: Session, MFA & Portal Isolation** | `security_ops/middleware.py` + `accounts/middleware.py` | Enforces idle clinical session timeouts, privileged TOTP MFA for admins/security/research leads, and traps `partner_only` accounts inside `/partner-portal/` so they cannot reach `/workspace/` |
| **Layer 5: RBAC & Zero-Public-Docs API** | `accounts/permissions.py`, `api/urls.py`, `deployments/api_views.py` | Internal endpoints require Django RBAC roles; `/api/v1/docs/`, `/api/v1/schema/`, and `/api/v1/` return `404` to public visitors; hospital/app/OEM inference requires hashed `mht_live_` keys with IP CIDR allowlists, scopes, burst limits, and monthly quotas |
| **Layer 6: Immutable Audit Hash Chain** | `accounts/audit.py` + `security_ops/signals.py` | Every security, governance, inference, and licensing event creates an `AuditEvent` immediately linked into `AuditIntegrityRecord` (`record_hash = SHA256(previous_hash + canonical_event)`); tampering breaks verification |
| **Layer 7: Encrypted Recovery & Vuln Scanner** | `security_ops/recovery.py` + `security_ops/scanner.py` | Separate backup key encrypts database + metadata snapshots using `AES-256-GCM` with plaintext & ciphertext SHA-256 verification, automated non-destructive recovery drills, and an hourly 6-domain vulnerability posture scanner (score `0-100`) |

---

## 4. Role-Based Access Control (RBAC) & Tenant Isolation

### 4.1 Internal & Partner User Roles (10 Seeded Roles)

| Role Slug | Scope | Workspace & Projects | Finance & HR | Research M1-M14 & Licensing | Security SOC & Audit | Partner Portal |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: |
| `super-admin` | Organization | Full | Full | Full | Full | Full |
| `executive-leadership` | Organization | Approve Projects/Docs | Approve Expenses | Read/Manage | View Audit | View |
| `research-lead` | Research | Read/Manage | Read | Full (Approve Models, Two-Person Gate, Licensing) | View Audit | Full |
| `ml-researcher` | Research | Read | No | Studies, Datasets, Runs, Models, Sandbox | No | No |
| `software-engineer` | Engineering | Projects, Tasks, Docs | No | Research Read & Sandbox | No | No |
| `clinical-advisor` | Clinical | Read | No | Studies, Model Review | No | View |
| `operations-hr` | Operations | Directory, Recruitment, Docs | Read | No | No | No |
| `finance-admin` | Finance | Read | Budgets & Expenses | Paystack Ledger | No | No |
| `employee-intern` | Scoped | Assigned Tasks/Projects/Meetings | Blocked (`403`) | Blocked (`403`) | Blocked (`403`) | Blocked |
| `clinical-validation-partner` | **External Scoped** | **Isolated (`403`)** | **Isolated (`403`)** | **Only Explicitly Granted Studies & Models** | **Isolated (`403`)** | **Shared Studies + Own Org Integrations** |

### 4.2 External Tenant API Key Scopes (`DeploymentApiKey`)

External hospitals, apps, and hardware devices never receive staff accounts. Instead, they authenticate with scoped keys (`X-Multition-Key: mht_live_...`):
- `models:read`: Inspect only `ModelPackage`s contracted to that tenant + SHA-256 checksums.
- `inference:run`: Submit sync/async clinical payloads and log clinician-in-the-loop feedback.
- `inference:read`: Poll/retrieve only that tenant's own `InferenceJob` reports (cross-tenant IDs return `404`).
- `fhir:export`: Download pure `application/fhir+json` HL7 FHIR R4 `DiagnosticReport` bundles.
- `device:heartbeat`: Sync offline medical hardware inference counts and receive quarantine/update status.
- `license:verify`: Verify cryptographic model license certificates.

---

## 5. Master Data Architecture & Entity-Relationship Diagram

### 5.1 Complete Model Inventory (67 Models)

| Django App | Count | Models |
| :--- | :---: | :--- |
| `accounts` | 4 | `User`, `Role`, `UserRoleAssignment`, `AuditEvent` |
| `website` | 4 | `Product`, `NewsArticle`, `CareerRole`, `Inquiry` |
| `workspace` | 16 | `Department`, `Employee`, `Project`, `ProjectMember`, `Milestone`, `Task`, `TaskComment`, `Document`, `DocumentVersion`, `Announcement`, `Notification`, `Meeting`, `Decision`, `ActionItem`, `Applicant`, `BudgetCategory`, `ExpenseRecord` *(17 including Department)* |
| `research` | 30 | `ResearchStudy`, `Dataset`, `DatasetFile`, `ReferenceDataAsset`, `ExperimentRun`, `ModelVersion`, `EvaluationReport`, `ModelMonitoringSnapshot`, `Publication`, `PartnerOrganization`, `PartnerStudyAccess`, `PartnerReviewNote`, `ResearcherProfile`, `DataAccessRequest`, `Biosample`, `LabNotebookEntry`, `WorkflowPipeline`, `WorkflowRun`, `AnalysisSession`, `KnowledgeArticle`, `LiteratureReference`, `AssistantQueryLog`, `ResearchGrant`, `ResearchCall`, `ResearcherApplication`, `ManuscriptSubmission`, `PeerReviewAssignment`, `EditorialDecision`, `FeeRule`, `PaymentTransaction` |
| `deployments` | 6 | `ModelPackage`, `ClientDeployment`, `DeploymentApiKey`, `ModelLicenseCertificate`, `RegisteredEdgeDevice`, `InferenceJob` |
| `security_ops` | 7 | `AuditIntegrityRecord`, `BackupSnapshot`, `RecoveryDrillLog`, `VulnerabilityScan`, `VulnerabilityFinding`, `SecurityIncident`, `IPBlockRule` |

### 5.2 Core Research-to-Hospital-Deployment Entity-Relationship Diagram

```mermaid
erDiagram
    ResearchStudy ||--o{ Biosample : "collects"
    ResearchStudy ||--o{ ExperimentRun : "executes"
    ResearchStudy ||--o{ PartnerStudyAccess : "grants scoped review"
    Dataset ||--o{ ExperimentRun : "trains on"
    Dataset ||--o{ DataAccessRequest : "governed by 2-person rule"
    ExperimentRun ||--o{ ModelVersion : "produces"
    ModelVersion ||--o{ EvaluationReport : "validated by"
    ModelVersion ||--o{ ModelMonitoringSnapshot : "drift tracked"
    ModelVersion ||--o{ ModelPackage : "packaged for commercial use"

    PartnerOrganization ||--o{ PartnerStudyAccess : "hospital/IRB org"
    PartnerOrganization ||--o{ ClientDeployment : "links private integration hub"

    ClientDeployment }o--o{ ModelPackage : "licensed_packages"
    ClientDeployment ||--o{ DeploymentApiKey : "hashed mht_live_ keys"
    ClientDeployment ||--o{ ModelLicenseCertificate : "signed offline/online certs"
    ModelPackage ||--o{ ModelLicenseCertificate : "entitles model"
    ClientDeployment ||--o{ RegisteredEdgeDevice : "medical hardware fleet"
    ModelLicenseCertificate ||--o{ RegisteredEdgeDevice : "hardware-bound to"
    ClientDeployment ||--o{ InferenceJob : "metered clinical reports"
    ModelPackage ||--o{ InferenceJob : "executed by"
    DeploymentApiKey ||--o{ InferenceJob : "authorized by"
    RegisteredEdgeDevice ||--o{ InferenceJob : "originated from"

    AuditEvent ||--|| AuditIntegrityRecord : "SHA-256 hash chained"
    BackupSnapshot ||--o{ RecoveryDrillLog : "verified by drills"
    VulnerabilityScan ||--o{ VulnerabilityFinding : "produces findings"
```

---

## 6. Core Lifecycles & State Machines

### 6.1 Eight-Gate Clinical AI Model Maturity & Commercial Deployment Lifecycle

No current package has passed these gates, so all are marked not for sale.

```mermaid
stateDiagram-v2
    [*] --> ResearchDraft : Gate 1-2 (Need & IRB/Ethics)
    ResearchDraft --> InternalEval : Gate 3 (Reproducible Baseline & Patient-Level Split)
    InternalEval --> ExternalEval : Gate 4 (Calibration, Leakage & Subgroup Bias Audit)
    ExternalEval --> ClinicalReview : Gate 5 (Independent Physician Review in Partner Portal)
    ClinicalReview --> PilotApproved : Gate 6-7 (Security, Privacy & Controlled Hospital Pilot)
    PilotApproved --> CommercialPackage : Gate 8 (Package as ModelPackage: ONNX / TensorRT / Docker)

    state CommercialPackage {
        [*] --> ActiveServing
        ActiveServing --> HostedCloudRent : Hospitals & Mobile Apps (API Key)
        ActiveServing --> OnPremiseAppliance : Hospital Server (Rent or Buy Perpetual Cert)
        ActiveServing --> OEMHardwareEmbedded : Portable ECG / X-Ray / Glucometer (TPM Bound)
    }

    CommercialPackage --> PostMarketMonitoring : Clinician Feedback & Drift Alerts
    PostMarketMonitoring --> Deprecated : Retired / Superseded Version
    Deprecated --> [*]
```

### 6.2 Manuscript Peer Review, Paystack USD Fee Lock & Public Papers Library Lifecycle

```mermaid
stateDiagram-v2
    [*] --> Submitted : Researcher submits at /submit-research/
    Submitted --> DeskTriage : AI Pre-Screening Suggestion (Editor Must Confirm)
    DeskTriage --> UnderReview : Blind Peer Review Assignments (Private Only)
    DeskTriage --> DeskRejected : Out of Scope
    UnderReview --> RevisionRequested : Reviewer Scores & Comments
    RevisionRequested --> UnderReview : Revised Manuscript Uploaded
    UnderReview --> AcceptedFeeLocked : Editorial Decision = Accept
    AcceptedFeeLocked --> PaymentVerified : Paystack USD Webhook (Idempotent) or Waiver
    PaymentVerified --> PublishedApproved : Strictly Isolated Public Release at /papers/
    PublishedApproved --> [*]
```

---

## 7. End-to-End Operational Sequence Flows

### Flow 1: Hospital EMR / Diabetes App Clinical Inference, HL7 FHIR R4 & Clinician Feedback

```mermaid
sequenceDiagram
    autonumber
    participant Client as Hospital EMR / Diabetes App
    participant Guard as Nginx + WAF + PHI DLP
    participant Auth as Tenant Key Auth (SHA-256)
    participant Engine as Clinical Analysis Engine / Celery
    participant Audit as Audit Hash Chain
    participant Doctor as Attending Clinician

    Client->>Guard: POST /api/v1/deployments/inference/ (X-Multition-Key + JSON features)
    Guard->>Guard: Check WAF signatures + scan body for raw patient PII (National ID/SSN/phone)
    alt Raw PHI Detected
        Guard-->>Client: 403 Forbidden (Hospital DLP Violation + CRITICAL SecurityIncident logged)
    else Clean De-Identified Payload
        Guard->>Auth: Forward sanitized request
        Auth->>Auth: Hash key -> verify active, IP CIDR allowlist, scope, burst rate limit, monthly quota
        Auth->>Engine: Dispatch CardioAI / MetabolicAI / VisionAI / Multi-Factor Lab pipeline
        Engine->>Engine: Compute risk_score, risk_tier, factor drivers, uncertainty interval & FHIR R4 bundle
        Engine->>Audit: Append clinical_inference_executed to SHA-256 hash chain
        Engine-->>Client: 201 Created (Structured Clinical Report + HL7 FHIR R4 DiagnosticReport)
        opt Async Mode + Webhook Configured
            Engine-->>Client: POST webhook_url (X-Multition-Signature: t=...,v1=HMAC-SHA256)
        end
        Doctor->>Client: Reviews assistive findings with patient history
        Client->>Engine: POST /api/v1/deployments/inference/<job_id>/feedback/ (agreed / modified / overridden)
        Engine->>Audit: Log clinician disposition for clinical safety & drift monitoring
    end
```

### Flow 2: Perpetual Buy / Rent On-Premise Hospital Appliance & Offline Medical Hardware OEM

```mermaid
sequenceDiagram
    autonumber
    participant Admin as Multition Ops (/workspace/deployments/)
    participant Certs as Cryptographic License Authority
    participant Box as Hospital Docker / Portable ECG Hardware
    participant Fleet as Fleet Heartbeat API

    Admin->>Certs: Issue ModelLicenseCertificate (Rent OR Buy Perpetual + optional TPM/CPU fingerprint)
    Certs->>Certs: Canonical JSON claims + Ed25519 signature (MULTITION_LICENSE_PRIVATE_KEY)
    Certs-->>Box: Export <LICENSE_KEY>.json + SHA-256 verified ONNX/TensorRT/TFLite weights

    rect rgb(247, 250, 240)
        Note over Box: 100% Offline Operation Inside Hospital LAN or Rural Clinic
        Box->>Box: Verify Ed25519 signature locally with Multition's public key
        Box->>Box: Verify host TPM/CPU hardware_fingerprint matches hardware_binding
        Box->>Box: Verify model artifact SHA-256 before decrypting weights in RAM
        Box->>Box: Run local patient scans / ECGs (zero PHI leaves hospital or device)
    end

    Note over Box,Fleet: Periodic Re-Sync (within offline_grace_days)
    Box->>Certs: POST /api/v1/deployments/licenses/verify/ (license_key, hardware_fingerprint, signature_hex)
    Certs-->>Box: 200 OK (valid=true) OR 403 Forbidden (revoked / expired / cloned hardware)
    Box->>Fleet: POST /api/v1/deployments/devices/heartbeat/ (offline_inferences_since_last_sync)
    Fleet-->>Box: Updated cumulative metering + quarantine check + latest approved model SHA-256
```

### Flow 3: Research Institute Two-Person Restricted Data Access & Reproducible Pipeline Execution

```mermaid
sequenceDiagram
    autonumber
    participant Res as Researcher
    participant Gov as Data Access Governance (M3)
    participant PI as Principal Investigator (Approver 1)
    participant DPO as Data Governance / DPO (Approver 2)
    participant Pipe as Workflow Engine (M4)
    participant ELN as Signed Immutable ELN (M2)

    Res->>Gov: Submit DataAccessRequest for Restricted Dataset (DUA + Ethics Justification)
    Gov->>PI: Request First-Person Scientific Approval
    PI->>Gov: Approve (Step 1 of 2; access still locked)
    Gov->>DPO: Request Second-Person Privacy/Compliance Approval (Cannot be same user as Approver 1)
    DPO->>Gov: Approve with Expiry Date (Two-Person Rule Satisfied -> Time-Limited Grant Active)
    Res->>Pipe: Launch Containerized WorkflowPipeline (pinned git_tag + container_image_digest)
    Pipe->>ELN: Record reproducible run_id, parameters, checksums & cryptographically sign ELN entry
```

### Flow 4: Automated Hospital Backup, Non-Destructive Recovery Drill & Vulnerability Scan

```mermaid
sequenceDiagram
    autonumber
    participant Beat as Celery Beat Scheduler
    participant Worker as Celery Worker (recovery / security queues)
    participant DB as PostgreSQL 16
    participant Vault as Encrypted Backup Vault
    participant SOC as Security Center (/workspace/security-ops/)

    Beat->>Worker: 02:00 Daily -> run_scheduled_backup_task
    Worker->>DB: Serialize full platform dataset
    Worker->>Worker: Compute plaintext SHA-256 -> Encrypt AES-256-GCM (separate backup key) -> Compute ciphertext SHA-256
    Worker->>Vault: Write .enc snapshot & record BackupSnapshot
    Worker->>Worker: Run non-destructive dry-run decrypt + checksum verification (RecoveryDrillLog)
    Beat->>Worker: :15 Hourly -> run_vulnerability_scan_task (6 security domains)
    Worker->>SOC: Persist VulnerabilityScan posture score (0-100) + actionable VulnerabilityFindings
    Beat->>Worker: Every 30 min -> verify_audit_chain_task
    Worker->>SOC: Walk AuditIntegrityRecord chain; open CRITICAL SecurityIncident if any hash mismatch occurs
```

---

## 8. Seven Concrete Real-World Use Cases

Use cases 1 to 4 show planned commercial use. They are not available until validated models are running.

### Use Case 1: Referral Hospital Renting CardioAI & VisionAI via Hosted Cloud + HL7 FHIR R4
- **Who**: Major county or private referral hospital using KenyaEMR / OpenMRS and a radiology PACS.
- **Commercial Contract**: `client_type=hospital`, `delivery_mode=hosted_cloud`, `commercial_model=rent_subscription` (`$1,600/mo`, `25,000` calls/mo, pinned to hospital firewall CIDR).
- **What Happens**: Emergency department ECGs (`PKG-CARDIO-ECG-01`) and frontal chest X-rays (`PKG-VISION-CXR-01`) are submitted with de-identified encounter IDs. Multition returns triage urgency (`CRITICAL`/`HIGH`/`ELEVATED`/`MODERATE`/`LOW`), explainable drivers (QTc prolongation, ST shift, CTR > 0.50, pneumothorax probability, SNR quality gate), and a ready-to-ingest **HL7 FHIR R4 `DiagnosticReport`**. Clinicians record agreement/override feedback directly back into the API.

### Use Case 2: Diabetes & Telehealth Mobile App Renting MetabolicAI Pay-Per-Call
- **Who**: Health-tech startup building an Android/iOS diabetes companion app connected to glucometers or CGMs.
- **Commercial Contract**: `client_type=app_developer`, `delivery_mode=hosted_cloud`, `commercial_model=rent_pay_per_call` (`$15 / 1,000` calls).
- **What Happens**: The mobile backend sends 24-hour glucose series (`mmol/L` or `mg/dL`, named in `unit`), HbA1c, fasting glucose, resting heart rate, and blood pressure to `PKG-METABOLIC-CGM-01`. Multition returns **Time-in-Range (%)**, **Time-Below-Range (nocturnal hypoglycemia alerts)**, **Glycemic Variability (%CV)**, **Estimated GMI**, and a coupled cardiometabolic risk score.

### Use Case 3: Medical Hardware OEM Buying Perpetual Embedded CardioAI for Portable ECG Carts
- **Who**: Medical device company manufacturing portable 12-lead ECG carts or point-of-care X-ray edge boxes deployed in rural clinics with unreliable internet.
- **Commercial Contract**: `client_type=hardware_oem`, `delivery_mode=oem_embedded`, `commercial_model=buy_perpetual` (`$42,000` enterprise buy or `$45/device` OEM royalty, unlimited local inferences).
- **What Happens**: Each device receives an ONNX/TFLite bundle + hardware-bound `ModelLicenseCertificate` (`offline_grace_days=365`). It operates 100% offline in rural clinics, verifies its license locally at boot, and syncs cumulative local inference counts via `/api/v1/deployments/devices/heartbeat/` whenever cellular connectivity returns.

### Use Case 4: Diagnostic Laboratory Chain Running Multi-Factor Organ Risk Panels
- **Who**: Outpatient pathology and biochemistry lab network offering preventive cardiometabolic and renal health checkups.
- **Commercial Contract**: `client_type=diagnostic_lab`, `delivery_mode=hybrid_edge`, `commercial_model=rent_subscription`.
- **What Happens**: A lightweight local gateway strips patient names/IDs and sends renal (`egfr_ml_min`), inflammatory (`crp_mg_l`), lipid (`ldl_mmol_l`), glycemic (`hba1c_pct`), and vital (`spo2_pct`, `systolic_bp_mmhg`) markers to `PKG-LAB-RISK-01`, returning transparent per-factor risk attribution for pathologist review.

### Use Case 5: Teaching Hospital & IRB Ethics Committee Validating a Research Model
- **Who**: University teaching hospital cardiology team reviewing a pre-commercial model before pilot authorization.
- **Access Pattern**: Isolated `clinical-validation-partner` role logging into `/partner-portal/` with TOTP MFA.
- **What Happens**: Clinicians inspect only the studies explicitly granted to their hospital (`PartnerStudyAccess`), export the JSON Model Card, log formal clinical/safety review notes (`PartnerReviewNote`), and test their IT integration privately inside `/partner-portal/integrations/`.

### Use Case 6: Independent Researcher Submitting a Paper & Paying USD Publication Fee via Paystack
- **Who**: Biomedical researcher responding to an open call at `/calls/`.
- **What Happens**: Submits manuscript at `/submit-research/` -> blind peer review occurs privately inside `/workspace/research/` -> upon editorial acceptance, completes USD publication fee (or waiver) via idempotent Paystack webhook -> approved manuscript is published cleanly to the public searchable library at `/papers/` with BibTeX and RIS citations.

### Use Case 7: Security Officer Containing a PHI Leak Attempt & Verifying Disaster Recovery
- **Who**: Multition Data Protection Officer (DPO) / Security Operations Lead in `/workspace/security-ops/`.
- **What Happens**: A misconfigured hospital script accidentally sends a raw patient National ID in an inference call -> Layer 3 Hospital DLP immediately blocks the request (`403`) and logs a `CRITICAL` `SecurityIncident` without persisting the payload -> Security Officer audits the intact SHA-256 hash chain, reviews the latest hourly 6-domain vulnerability scan, and executes a one-click AES-256-GCM dry-run recovery drill to verify RPO/RTO readiness.

---

## 9. Integration Reference & Ready-to-Use Code (EMR, App, Webhook, Offline Hardware)

### 9.1 Python Client: Run Clinical Analysis, Export HL7 FHIR R4 & Log Clinician Review

```python
import requests

BASE_URL = "https://platform.multitionhealth.com"
API_KEY = "mht_test_YOUR_SCOPED_TENANT_KEY"  # live keys are refused while a package is not for sale
HEADERS = {
    "X-Multition-Key": API_KEY,
    "Content-Type": "application/json",
}

# 1. Submit de-identified Blood Sugar / CGM payload
resp = requests.post(
    f"{BASE_URL}/api/v1/deployments/inference/",
    headers=HEADERS,
    json={
        "package_code": "PKG-METABOLIC-CGM-01",
        "external_study_ref": "ENC-2026-0091",  # De-identified encounter ID only
        "include_fhir": True,
        "payload": {
            "unit": "mmol/L",
            "fasting_glucose_mmol": 7.4,
            "hba1c_pct": 7.8,
            "glucose_readings_24h": [3.3, 3.7, 6.4, 12.2, 9.8, 7.5, 13.1, 8.9, 5.2],
            "resting_hr_bpm": 92,
            "systolic_bp_mmhg": 142,
        },
    },
    timeout=15,
)
resp.raise_for_status()
report = resp.json()
print("Risk Tier:", report["risk_tier"], "Score:", report["risk_score"])
print("Summary:", report["clinical_report"]["summary"])

# Readings you did not send are named here ("bmi" in this example). A reading that cannot be used gets a 400
# with "detail" and "fields". Limits: docs/CLINICAL_AI_DISTRIBUTION_AND_LICENSING.md, section 6.
print("Not given:", report["clinical_report"].get("readings_not_given", []))

# 2. Fetch pure HL7 FHIR R4 DiagnosticReport for KenyaEMR / OpenMRS ingestion
job_id = report["job_id"]
fhir_bundle = requests.get(
    f"{BASE_URL}/api/v1/deployments/inference/{job_id}/fhir/",
    headers=HEADERS,
    timeout=10,
).json()
assert fhir_bundle["resourceType"] == "DiagnosticReport"

# 3. Record clinician-in-the-loop disposition after physician review
requests.post(
    f"{BASE_URL}/api/v1/deployments/inference/{job_id}/feedback/",
    headers=HEADERS,
    json={
        "disposition": "agreed",
        "clinician_label": "Dr. Amina Ochieng",
        "notes": "Nocturnal hypoglycemia flag confirmed; scheduled basal insulin review.",
    },
    timeout=10,
).raise_for_status()
```

### 9.2 Webhook Receiver: Verifying `X-Multition-Signature` (HMAC-SHA256)

Webhook addresses must start with `https://`, use port 443 or 8443, and resolve only to public internet addresses. Private networks are refused and redirects are not followed, so register the final address. Example: `https://emr.hospital.example/multition/webhook/`.

```python
import hashlib
import hmac
import json

def verify_multition_webhook(raw_body: bytes, signature_header: str, webhook_secret: str) -> bool:
    # Header format: "t=1763990400,v1=<64-char-hex>"
    parts = dict(item.split("=", 1) for item in signature_header.split(",") if "=" in item)
    timestamp = parts.get("t", "")
    received_sig = parts.get("v1", "")
    if not timestamp or not received_sig:
        return False
    canonical = json.dumps(json.loads(raw_body.decode("utf-8")), sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    expected = hmac.new(
        webhook_secret.encode("utf-8"),
        f"{timestamp}.{canonical}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(expected, received_sig)
```

### 9.3 Offline Medical Hardware / On-Premise Docker: Local License & Model Integrity Verifier

```python
import datetime
import hashlib
import hmac
import json
from pathlib import Path

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

def verify_offline_hardware_license(
    license_path: Path,
    model_artifact_path: Path,
    local_hardware_fingerprint: str,
    multition_public_key_hex: str,  # shown beside the license download in the Partner Portal
) -> tuple[bool, str]:
    bundle = json.loads(license_path.read_text(encoding="utf-8"))
    claims = bundle["certificate"]
    signature_hex = bundle["signature_hex"]

    # 1. Verify Ed25519 signature over canonical JSON claims. Always use your configured key and this
    #    algorithm, never one named inside the license file.
    if claims.get("schema") != "multition-license-v2":
        return False, "Old license format: ask Multition to reissue it."
    canonical = json.dumps(claims, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    try:
        public_key = Ed25519PublicKey.from_public_bytes(bytes.fromhex(multition_public_key_hex))
        public_key.verify(bytes.fromhex(signature_hex), canonical)
    except (InvalidSignature, ValueError):
        return False, "License signature invalid (tampering detected)."

    # 2. Verify hardware TPM / CPU binding (if bound)
    bound_hw = claims.get("hardware_binding", "ANY_AUTHORIZED_HOST")
    if bound_hw != "ANY_AUTHORIZED_HOST" and bound_hw != local_hardware_fingerprint:
        return False, "Hardware fingerprint mismatch."

    # 3. Verify expiry (PERPETUAL passes indefinitely)
    expires_at = claims.get("expires_at")
    if expires_at and expires_at != "PERPETUAL":
        exp_dt = datetime.datetime.fromisoformat(expires_at)
        if datetime.datetime.now(datetime.timezone.utc) >= exp_dt:
            return False, "Time-limited rental license expired."

    # 4. Verify model artifact SHA-256 checksum (model_bundle.json on the edge appliance)
    expected_sha = claims.get("artifact_sha256", "")
    if expected_sha:
        actual_sha = hashlib.sha256(model_artifact_path.read_bytes()).hexdigest()
        if not hmac.compare_digest(expected_sha, actual_sha):
            return False, "Model weights checksum mismatch."

    return True, f"Authorized for {claims['organization']} ({claims['package_code']})"
```

### 9.4 Edge Hardware Fleet Heartbeat (cURL)

```bash
curl -X POST "https://platform.multitionhealth.com/api/v1/deployments/devices/heartbeat/" \
  -H "Content-Type: application/json" \
  -H "X-Multition-Key: mht_live_YOUR_OEM_FLEET_KEY" \
  -d '{
    "device_id": "DEV-ECG-WARD4-01",
    "hardware_fingerprint": "TPM2-EASTMED-ECG-BOARD-8841A",
    "firmware_version": "2.4.1",
    "installed_model_version": "PKG-CARDIO-ECG-01 v1.0.0-eval",
    "offline_inferences_since_last_sync": 42
  }'
```

---

## 10. Complete URL & API Route Directory

### 10.1 Web Portals & Public Site

| Route Prefix | Access Level | Description |
| :--- | :--- | :--- |
| `/`, `/health/products/`, `/research/`, `/about/`, `/insights/`, `/careers/`, `/partnerships/`, `/contact/` | Public (Zero-`<div>` HTML) | Huinno-inspired clinical frontend, live anatomical beating heart & ECG, 24h diabetes glycemic explorer, product specs, inquiry forms |
| `/papers/`, `/calls/`, `/submit-research/` | Public (Strictly Filtered) | Approved Published Papers Library (BibTeX/RIS export), Open Calls for Researchers, Abstract/Manuscript Submission |
| `/workspace/` | Authenticated Staff (RBAC) | Company ERP: Dashboard, Directory, Projects, Tasks, Controlled Documents, Meetings, Recruitment, Finance, Audit Logs |
| `/workspace/research/` | Authenticated Research Staff | Research Institute M1-M14: Studies, Datasets, LIMS/ELN, Pipelines, Lineage Visuals, Grounded Assistant, Grants, Peer Review, Paystack Ledger |
| `/workspace/deployments/` | Authenticated Research/Ops Staff | Commercial Model Distribution Hub, Client Onboarding, Hashed API Keys, Cryptographic Offline/Online License Certificates, Hardware Fleet |
| `/workspace/deployments/sandbox/` | Authenticated Research/Ops Staff | Interactive Multi-Modality Clinical Analysis & HL7 FHIR R4 Sandbox |
| `/workspace/security-ops/` | Authenticated Security/Audit Staff | Security Operations Center (SOC), Vulnerability Scanner, Encrypted Data Recovery Vault, WAF Incidents & IP Blocklist |
| `/partner-portal/` | External Partner (`partner_only` fenced) | Scoped Shared Studies, Model Cards, Clinical Review Notes |
| `/partner-portal/integrations/` | External Partner (`partner_only` fenced) | Private Hospital/App/OEM Integration Hub (own licensed models, key prefixes, signed `.json` license downloads, copy-paste code snippets) |

### 10.2 REST API Endpoints (`/api/v1/`)

| Endpoint | Auth Method | Status / Behavior |
| :--- | :--- | :--- |
| `GET /api/v1/health/` | Public | Health probe (`{"status": "ok"}`) used by Docker & Nginx healthchecks |
| `GET /api/v1/public/{products,insights,papers,calls}/`, `POST /api/v1/public/inquiries/` | Public (Throttled) | Read-only public catalog & consent-enforced inquiry intake |
| `/api/v1/deployments/{models,inference,licenses/verify,devices/heartbeat}/` | `X-Multition-Key` (SHA-256) | External Hospital, Health-Tech App & OEM Medical Hardware APIs |
| `POST /api/v1/ai/run`, `GET /api/v1/ai/calls/<id>` | Test key (SHA-256) + approved contract | Technical test model only. **`404` unless `AI_GATEWAY_ENABLED=true`**. See [AI_CLIENT_API.md](AI_CLIENT_API.md) |
| `/api/v1/workspace/*`, `/api/v1/research/*`, `/api/v1/partner/*`, `/api/v1/security/*`, `/api/v1/audit/events/` | Session / DRF Token + RBAC | Internal & scoped partner REST endpoints, read only except `POST /api/v1/partner/reviews/`. Records change on the pages |
| `/api/v1/docs/` | **Hidden (`404` Default)** | Returns `404` at Nginx & Django unless `MULTITION_ENABLE_API_DOCS=true` AND authenticated `is_staff` admin |
| `/api/v1/schema/` | **Admin-Only (`404` to others)** | OpenAPI 3.0 YAML/JSON schema restricted strictly to authenticated staff/admins |
| `/api/v1/` | **Hidden (`404`)** | `SimpleRouter` disables public endpoint directory enumeration |

---

## 11. Celery Queues, Redis Partitioning & Automated Schedules

| Redis DB | Purpose |
| :---: | :--- |
| **DB 0** (`REDIS_URL`) | Django cache, WAF IP strike counters, IP blocklist lookup cache, atomic API rate limits and monthly quota reservations |
| **DB 1** (`CELERY_BROKER_URL`) | Celery task broker (`default`, `webhooks`, `security`, `recovery`, `research`, `publishing_verify`, `publishing_pdf` queues) |
| **DB 2** (`CELERY_RESULT_BACKEND`) | Celery async task execution results |

| Schedule (Celery Beat) | Queue | Task | Automated Action |
| :--- | :--- | :--- | :--- |
| **Daily at `02:00`** | `recovery` | `security_ops.tasks.run_scheduled_backup_task` | Creates AES-256-GCM encrypted backup snapshot + executes non-destructive recovery verification drill |
| **Hourly at `:15`** | `security` | `security_ops.tasks.run_vulnerability_scan_task` | Runs full 6-domain security posture scan (crypto, auth/MFA, DLP/WAF, headers, DB/backups, access hygiene) |
| **Every `30` minutes** | `security` | `security_ops.tasks.verify_audit_chain_task` | Walks SHA-256 `AuditIntegrityRecord` chain and alerts if any record was tampered with |
| **Daily at `03:30`** | `security` | `security_ops.tasks.enforce_retention_and_access_hygiene_task` | Auto-revokes expired `DataAccessRequest` grants and expires temporary `IPBlockRule` bans |
| **Every minute** | `default` | `ai_cloud.tasks.look_after_calls` | Deletes answers of `/api/v1/ai/` whose time is over and ends calls whose process died, so that they do not count |
| **On Demand (Async)** | `default` | `deployments.tasks.run_inference_job_task` | Runs heavy async clinical inference (the submitted data arrives encrypted in the queue message and is never stored) and queues webhook delivery |
| **On Demand (Async)** | `webhooks` (`CELERY_WEBHOOK_QUEUE`) | `deployments.tasks.deliver_inference_webhook_task` | Delivers HMAC-SHA256 signed hospital/app webhooks in an isolated `celery_webhooks` worker so slow client endpoints cannot hold up other queues |

> **Safe rollout for custom deployments:** `CELERY_WEBHOOK_QUEUE` defaults to `default` in `multition/settings.py` so a deployment that upgrades without adding a `celery_webhooks` worker (`-Q webhooks`) does not silently stop sending webhooks. `docker-compose.yml` starts `celery_webhooks` alongside `celery_worker` and sets `CELERY_WEBHOOK_QUEUE=webhooks` automatically; custom worker setups should start `docker/entrypoint.sh celery_webhooks` (or `celery -A multition worker -Q webhooks`) before setting `CELERY_WEBHOOK_QUEUE=webhooks`.

---

## 12. Disaster Recovery, Security Runbooks & Production Checklist

### 12.1 Production Key Isolation Rules (Mandatory Separate Secrets)
Never reuse the same secret across encryption domains. Provision four distinct 256-bit secrets via environment/secret manager:
1. `DJANGO_SECRET_KEY`: Session signing & CSRF protection.
2. `MULTITION_DATA_ENCRYPTION_KEY`: Field-level data encryption inside the database, encryption of queued analyses, and the fingerprints kept in place of submitted data. Analyses cannot run without it.
3. `MULTITION_BACKUP_ENCRYPTION_KEY`: Dedicated AES-256-GCM key for encrypted disaster recovery snapshots.
4. `MULTITION_LICENSE_PRIVATE_KEY`: Ed25519 private key for signing hospital on-premise & OEM hardware license certificates. It never leaves the Multition server; clients receive only the public key.

### 12.2 Operational CLI Commands

```bash
# Make new secrets once. The stack has no default secrets and does not start without them.
python scripts/generate_prod_env.py --domain <your-domain> --email <your-email>

# Bring up the full multi-container production stack (Nginx + Gunicorn + Celery + Beat + PostgreSQL + Redis)
docker compose -f docker-compose.yml -f docker-compose.prod.yml --env-file .env.production up -d --build

# Check the settings. It fails when a secret still has an example value from this repository
uv run python manage.py check --deploy

# Create an immediate AES-256-GCM encrypted backup snapshot
uv run python manage.py backup_data --label "pre-release-snapshot"

# Execute a 6-domain vulnerability posture scan from CLI
uv run python manage.py security_scan

# Validate OpenAPI 3.0 schema cleanly with zero warnings
uv run python manage.py spectacular --validate --fail-on-warn --file NUL

# Run the entire automated test suite across all 7 test modules
uv run python manage.py test --verbosity=2
```

### 12.3 Incident Containment & Recovery Runbook
1. **Suspected Compromised Hospital API Key**: Open `/workspace/deployments/clients/<id>/` -> click **Revoke** on the key (takes effect immediately; all subsequent calls return `401`) -> issue a fresh key and notify hospital IT via MFA-authenticated `/partner-portal/integrations/`.
2. **Stolen or Cloned Medical Hardware Device**: Open `/workspace/deployments/clients/<id>/` -> click **Revoke** on the bound `ModelLicenseCertificate` and mark the `RegisteredEdgeDevice` as `Quarantined` -> online verification and heartbeats immediately return `403`.
3. **Suspected Brute-Force or Exploit Probe**: Inspect `/workspace/security-ops/incidents/` -> review automatic WAF strike bans or add a manual `IPBlockRule` -> verify `AuditIntegrityRecord` chain integrity.
4. **Database Corruption or Ransomware Recovery**: Open `/workspace/security-ops/recovery-vault/` -> select the latest verified `BackupSnapshot` -> run **Dry-Run Drill** to confirm AES-256-GCM decryption & SHA-256 integrity -> execute **Full Restore** (needs the super administrator role and a new code from the authenticator app; automatically captures a pre-restore safety snapshot first).

### 12.4 Pre-Production Go-Live Checklist
- [ ] `DJANGO_DEBUG=false` and `DJANGO_SECURE_SSL_REDIRECT=true` behind TLS 1.3 termination
- [ ] `MULTITION_ENABLE_API_DOCS=false` verified (`/api/v1/docs/` returns `404`)
- [ ] All four cryptographic keys (`DJANGO_SECRET_KEY`, `MULTITION_DATA_ENCRYPTION_KEY`, `MULTITION_BACKUP_ENCRYPTION_KEY`, `MULTITION_LICENSE_PRIVATE_KEY`) made new for this server (`manage.py check --deploy` refuses the example values)
- [ ] `SECURITY_WAF_ENABLED=true`, `SECURITY_DLP_ENABLED=true`, `SECURITY_DLP_MODE=block`, `SECURITY_ENFORCE_PRIVILEGED_MFA=true`
- [ ] `CLINICAL_ANALYSIS_ENABLED` is not set, or `false`, until the clinical owner has approved the rules
- [ ] Off-site encrypted backup replication enabled for `multition_backups` volume
- [ ] All `35+` automated tests passing (`accounts`, `website`, `workspace`, `research`, `deployments`, `security_ops`, `api`) and `0` `<div>` tags across all `21` public templates
