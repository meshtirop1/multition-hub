# Kenya Data Protection Act (2019) Data Protection Impact Assessment (DPIA)

**Organization**: Multition Health Tech (Nairobi, Kenya)
**Statutory Basis**: Data Protection Act, No. 24 of 2019 (Section 31, Section 46, Section 48, Section 43) and Data Protection (General) Regulations, 2021 (Regulations 49-51)
**Supervisory Authority**: Office of the Data Protection Commissioner (ODPC), Kenya
**Document Status**: Pilot & Regulatory Readiness Pack (v1.0)

---

## 1. Processing Overview & Purpose

Multition Health Tech operates a governed clinical research platform and modular clinical AI inference ecosystem (`CardioAI`, `MetabolicAI`, `VisionAI`, and `Multi-Factor Clinical Lab Panel`) supporting:
1. **Academic & Hospital Clinical Validation Research** (Modules M1-M14: de-identified cohorts, reproducible ML pipelines, blind peer review).
2. **Hosted Cloud Assistive AI Inference** (`/api/v1/deployments/inference/`): strictly de-identified physiological and clinical feature payloads generating clinician-assistive risk reports and HL7 FHIR R4 `DiagnosticReport` outputs.
3. **On-Premise Hospital Edge Appliances & OEM Hardware** (`multition_edge/`): 100% local LAN execution where **zero patient health information (PHI) leaves the hospital network**.

---

## 2. Architecture & Data Minimization Flow

```mermaid
flowchart LR
    HOSP["Hospital EMR / PACS / Medical Device"] -->|"Option A: On-Premise Edge (Zero PHI Egress)"| EDGE["multition-edge Local LAN Appliance"]
    EDGE -->|"HL7 FHIR R4 DiagnosticReport"| HOSP
    EDGE -.->|"Zero-PHI Aggregate Counter Heartbeat Only"| CLOUD["Multition Cloud Control Plane"]
    HOSP -->|"Option B: Hosted Cloud (De-Identified Features Only)"| DLP["Layer 3 Hospital WAF + PHI DLP Middleware"]
    DLP -->|"Blocks Raw National IDs, Names, Phones, MRNs"| API["Multition Inference API"]
    API -->|"Structured Report + FHIR R4"| HOSP
```

### Technical Data Minimization Enforced in Code
- **De-Identification Gate (`security_ops/middleware.py`)**: `HospitalWAFAndDLPMiddleware` inspects inbound API/inference requests in `block` mode (`SECURITY_DLP_MODE=block`), rejecting raw Kenya National ID patterns, phone numbers, email PII, and unmasked patient identifiers before persistence.
- **No Raw Patient Identity Fields**: `InferenceJob` stores only a pseudonymized `external_study_ref` (e.g. `ENC-2026-0091`), the analysis result and a keyed fingerprint of the input. The submitted measurements are not stored unless the client opts in to retention.
- **On-Premise Zero-PHI Guarantee**: Hospitals running `multition_edge/` keep all physiological payloads and FHIR reports strictly on their local LAN. The appliance does not store the submitted readings or the study reference, only a result without them; optional heartbeat sync transmits only device ID, hardware fingerprint, firmware version, integer inference count, and the number and signature of each license.
- **Payment Card Isolation**: Paystack handles all card and mobile money credentials directly; Multition servers never receive or store PAN/CVV data.

---

## 3. Lawful Basis & Sensitive Personal Data Conditions (Sections 30 & 46)

| Processing Activity | Data Category | Lawful Basis (DPA 2019) | Safeguards |
| --- | --- | --- | --- |
| Hospital Clinical Validation Pilot | De-identified physiological & lab metrics | Explicit institutional consent + scientific/statistical research (Section 30(1)(b)(vii), Section 46) | Hospital DUA, IREC/ERC approval, pseudonymization prior to transfer |
| Hosted Clinical Assistive API | Pseudonymized encounter metrics (`external_study_ref`) | Data Processor acting under Hospital Data Controller DPA & clinician-supervised healthcare delivery (Section 46(a)) | TLS 1.3, IP CIDR allowlisting, scoped SHA-256 API keys, `Cache-Control: no-store` |
| On-Premise Hospital Edge Appliance | Local hospital LAN clinical data | Processed exclusively within Hospital Data Controller premises | Air-gapped execution, fail-closed Ed25519 license, zero PHI egress |
| Staff & Partner Accounts | Work email, name, RBAC role, MFA metadata | Contractual necessity & security compliance (Section 30(1)(b)(i)) | TOTP MFA enforcement, 30-min idle timeout, SHA-256 audit hash chain |

---

## 4. Cross-Border Data Transfer Controls (Section 48)

- **Primary Principle**: Prefer Kenya-resident hosting or **Hospital On-Premise Edge (`multition_edge/`)** so health data never crosses national borders.
- **Where Cloud Hosting Outside Kenya Is Evaluated**: Only de-identified / pseudonymized feature payloads are permitted, subject to written Data Controller authorization, adequate data protection safeguards under Section 48(a)-(b), and contractual standard data protection clauses.

---

## 5. Data Subject Rights & Retention Schedule

| Data Class | Storage Location | Encryption | Retention Period | Deletion / Disposal |
| --- | --- | --- | --- | --- |
| Staff & Partner Accounts | Isolated PostgreSQL (`internal` Docker network) | Volume + TLS 1.3 + Argon2/PBKDF2 passwords | Duration of relationship + 1 year audit window | Anonymization on verified erasure request (preserving legal audit hash chain) |
| Inference inputs (submitted measurements) | Not stored by default. Encrypted queue message while an asynchronous job waits | AES-256-GCM | None by default. If the client opts in in writing: until their chosen date, at most one year ahead | Daily retention purge (`apply_retention_schedule_task`) |
| De-Identified Inference Jobs (results, without the measurements) | Isolated PostgreSQL | AES-256-GCM encrypted backups | 90 days configurable per hospital DPA (or 0 days in pure edge mode) | Automated retention purge (`enforce_retention_and_access_hygiene_task`) |
| On-Premise Edge results (without the measurements or study reference) | SQLite file on the hospital's own appliance | Hospital disk encryption | Until the hospital deletes the file | Deleted by the hospital. Readings saved by earlier versions are removed on the first start after the update |
| Tamper-Evident Audit Chain | `AuditEvent` + `AuditIntegrityRecord` | SHA-256 cryptographic chain verified every 30 min | 5 years (statutory / clinical safety traceability) | Append-only governance archive |
| Encrypted Database Backups | Isolated backup volume | AES-256-GCM (`MULTITION_BACKUP_ENCRYPTION_KEY`) | Rolling 30 snapshots (`BACKUP_RETENTION_COUNT=30`) | Secure automated rotation + nightly dry-run verification |

---

## 6. Risk Register & Mitigations

| Risk ID | Risk Description | Likelihood (Pre) | Impact | Technical & Organizational Mitigation | Residual Risk |
| --- | --- | --- | --- | --- | --- |
| DPIA-01 | Accidental transmission of identifiable patient names or National IDs to cloud API | Medium | High | `HospitalWAFAndDLPMiddleware` blocks PHI patterns; hospital training; On-Premise Edge option eliminates cloud transmission completely | Low |
| DPIA-02 | Cross-tenant data exposure between hospitals or mobile apps | Low | Critical | Scoped `X-Multition-Key` tenant isolation (`deployment=api_key.deployment`), Partner Portal `PartnerPortalIsolationMiddleware`, automated cross-tenant 404 unit tests | Very Low |
| DPIA-03 | Unauthorized access to restricted research cohorts | Low | High | Two-person approval workflow (`DataAccessRequest`), time-limited grants, TOTP MFA enforcement, hourly 6-domain vulnerability scans | Low |
| DPIA-04 | Database breach or ransomware loss | Low | Critical | Docker `internal: true` network isolation for DB/Redis, nightly AES-256-GCM encrypted backups + automated restore drills | Low |
| DPIA-05 | Unauthorized model weight extraction on hospital/OEM hardware | Medium | Medium | Hardware-bound Ed25519 signed license certificates, SHA-256 model artifact verification, device quarantine via heartbeat API | Low |

---

## 7. 72-Hour Data Breach Notification SOP (Section 43)

1. **Detection & Containment (0-2 hours)**: `SecurityIncident` logged automatically by WAF/DLP or audit chain verification; affected API keys revoked, suspicious IPs auto-blocked, and edge devices quarantined.
2. **Impact Triage (2-12 hours)**: DPO and Security Lead determine affected tenant scope, confirm whether any identifiable personal data was exposed, and preserve immutable `AuditIntegrityRecord` evidence.
3. **ODPC & Hospital Controller Notification (Within 72 hours)**: Formal breach notice submitted to the Office of the Data Protection Commissioner (ODPC) and affected Hospital Data Controllers detailing nature of breach, categories affected, containment actions, and remediation plan.
4. **Post-Incident Review (Within 14 days)**: Root-cause analysis, regression test addition, and updated DPIA sign-off.

---

## 8. Sign-Off Block

- **Data Protection Officer (DPO)**: ___________________________ Date: ______________
- **Chief Clinical / Safety Officer**: ___________________________ Date: ______________
- **Engineering & Security Lead**: ___________________________ Date: ______________
