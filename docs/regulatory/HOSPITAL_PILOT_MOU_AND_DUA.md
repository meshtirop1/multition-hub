# Hospital Clinical Validation Pilot MOU & Data Use Agreement (DUA) Template

**Between**:
1. **Multition Health Tech** ("Technology & Research Partner"), Nairobi, Kenya; and
2. **[INSERT HOSPITAL / HEALTHCARE INSTITUTION NAME]** ("Clinical Partner" / "Data Controller"), [County, Kenya].

**Effective Date**: [DD Month YYYY]
**Pilot Duration**: [6 / 12] Months (renewable by mutual written consent)

---

## PART A: MEMORANDUM OF UNDERSTANDING (CLINICAL VALIDATION PILOT)

### 1. Pilot Objective & Scope
The Parties agree to collaborate on a controlled, non-autonomous **Clinical Evaluation & Validation Pilot** of selected Multition Health Tech assistive AI models:
- [ ] `CardioAI` (`PKG-CARDIO-ECG-01`): Structured ECG rhythm & interval triage
- [ ] `MetabolicAI` (`PKG-METABOLIC-CGM-01`): Glycemic/CGM & cardiometabolic risk analysis
- [ ] `VisionAI` (`PKG-VISION-CXR-01`): Chest X-Ray & medical scan worklist triage
- [ ] `Multi-Factor Clinical Lab Panel` (`PKG-LAB-RISK-01`): Multi-biomarker risk stratification

### 2. Deployment Architecture (Select One)
- [ ] **Mode 1 (Recommended for Zero-PHI Compliance): On-Premise Hospital Edge Appliance (`multition_edge/`)** installed strictly inside the Hospital LAN. Zero patient data leaves hospital premises.
- [ ] **Mode 2: Multition Hosted Cloud Evaluation API** receiving strictly de-identified physiological features under pseudonymized encounter IDs (`external_study_ref`).

### 3. Clinical Safety & Non-Autonomous Boundary
1. During the Pilot, all outputs are strictly **research / evaluation assistive outputs** (`status: preliminary`).
2. Licensed clinicians of the Clinical Partner retain **100% clinical authority and responsibility** for diagnosis, triage, and patient treatment.
3. Initial deployment shall operate in **Silent / Shadow Mode** (minimum 30 days or 500 adjudicated cases) before any clinician-assistive display is enabled, subject to joint Clinical Safety Committee sign-off.

### 4. Responsibilities of the Parties
**Multition Health Tech agrees to**:
- Provision scoped Partner Portal credentials (`/partner-portal/integrations/`), signed license certificates, and technical integration support (HL7 FHIR R4 / REST / Edge Docker).
- Maintain 7-layer security controls, tamper-evident audit logging, and Model Cards documenting known limitations.
- Share full retrospective and prospective evaluation reports, calibration curves, and subgroup parity audits with the Clinical Partner.

**Clinical Partner agrees to**:
- Designate a **Clinical Principal Investigator (PI)** and **Hospital IT/Security Liaison**.
- Obtain or co-submit Institutional Research Ethics Committee (IREC/ERC) approval and NACOSTI research permit where applicable.
- Ensure no direct patient identifiers (names, National IDs, phone numbers, residential addresses) are transmitted to any cloud endpoint.
- Provide clinician ground-truth adjudication and structured feedback (`agreed`, `modified`, `overridden`) for safety evaluation.

### 5. Intellectual Property & Joint Academic Publication
- Background IP (Multition model architectures, software platform, hospital clinical records) remains the exclusive property of its respective owner.
- De-identified validation findings may be co-authored and published in peer-reviewed venues (including the Multition Open Research Library) subject to mutual review and ethics compliance.

---

## PART B: DATA USE & DE-IDENTIFICATION AGREEMENT (DUA)

### 6. Data Protection Roles (Kenya DPA 2019)
- The **Clinical Partner** is the **Data Controller** for all clinical records.
- **Multition Health Tech** acts strictly as a **Data Processor** (or Joint Research Collaborator for ethically approved de-identified research cohorts) and shall process data solely for the documented Pilot purpose.

### 7. Mandatory De-Identification Standard (Safe Harbor + Technical DLP)
Prior to leaving the Hospital EMR/PACS (when using Cloud Mode), all records MUST be stripped of:
1. Patient full name, next-of-kin name, and clinician personal phone numbers.
2. Kenya National ID, Passport, Birth Certificate, NHIF/SHA number, and Hospital MRN (replaced with one-way pseudonym `ENC-YYYY-XXXX` whose linkage key stays exclusively inside the Hospital).
3. Exact street address, phone number, email address, and facial/identifying DICOM burned-in pixels.

### 8. Security, Audit & Breach Notification
- Multition enforces TLS 1.3 in transit, AES-256-GCM encrypted backups, IP allowlisting, TOTP MFA for staff, and automated PHI DLP blocking.
- Either Party shall notify the other within **24 hours** (supporting the statutory **72-hour ODPC notification rule**) of any confirmed or suspected personal data security incident.

### 9. Data Return & Destruction
Upon termination or completion of the Pilot, Multition shall securely erase or return all Pilot-specific de-identified datasets within **30 days** and issue a written Certificate of Destruction (retaining only anonymized aggregate evaluation metrics and statutory audit logs).

---

## PART C: KENYA ETHICS & PILOT READINESS CHECKLIST

- [ ] Institutional Research Ethics Committee (IREC / ERC) protocol submitted & approved
- [ ] NACOSTI research license obtained (for multi-site / publishable human health research)
- [ ] County / Hospital Medical Superintendent administrative clearance signed
- [ ] Kenya DPA 2019 DPIA (`KENYA_DPA_2019_DPIA.md`) reviewed by Hospital DPO
- [ ] Edge hardware fingerprint verified & signed `.json` pilot license issued
- [ ] Clinician safety briefing completed (understanding uncertainty intervals & override buttons)

---

## Signatures

| For Multition Health Tech | For Clinical Partner (Hospital) |
| --- | --- |
| Name: ___________________________ | Name: ___________________________ |
| Title: ___________________________ | Title (Medical Superintendent / PI): ___________________________ |
| Signature: _______________________ | Signature: _______________________ |
| Date: ___________________________ | Date: ___________________________ |
