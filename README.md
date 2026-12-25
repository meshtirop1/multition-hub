# Multition Health Tech Platform

Modular Django monolith implementing the **Multition Health Tech Complete Company, Website & Software Development Plan** across three logically separated domains:

1. **Public Corporate Website (`/`)**: Brand design system (`#102D43` navy, `#159A9C` teal), Homepage, About, Technologies/Products (all 4 proposed AI directions clearly labeled `Concept / Research Direction`), Research & Innovation, Partnerships, Careers, News/Insights, Contact, Legal notices, SEO metadata (`sitemap.xml`, `robots.txt`), and spam-protected validated inquiry forms.
2. **Multition Workspace (`/workspace/`)**: Authenticated internal company management portal featuring email login, RBAC roles (9 roles from Section 6.2), user invitation onboarding, MFA status tracking, Employee Directory & Departments, Projects & Milestones with approval flow, Tasks & Comments, Controlled Documents with classification/versioning/SHA-256 checksums/audited downloads, Public Inquiry triage, and immutable Audit Logs.
3. **AI Research & Model Governance Platform (`/workspace/research/`)**: Study Registry, Dataset Metadata & Provenance Catalogue (no raw PII ingestion), Reproducible Experiment Tracking (commit SHA, seed, split strategy, clinical metrics), Model Registry & Model Cards, Evaluation Reports, and Publication records.
4. **Clinical AI Model Distribution, Licensing & OEM Hardware Platform (`/workspace/deployments/`, `/partner-portal/integrations/`, `/api/v1/deployments/`)**: Multi-modality clinical analysis (CardioAI ECG, MetabolicAI Blood Sugar/CGM, VisionAI Chest X-Ray/Scans, Multi-Factor Lab Panels), HL7 FHIR R4 `DiagnosticReport` generation, hashed tenant API keys, cryptographically signed offline/online rent & perpetual buy license certificates, and OEM medical hardware fleet heartbeats. **No AI package is for sale yet**: the hosted answers come from fixed threshold rules, not trained or validated models, and are labelled as demonstrations.
5. **Multi-Layered Hospital Security, Recovery & Vulnerability Operations (`/workspace/security-ops/`)**: Nginx edge defense, Hospital WAF, PHI Data Loss Prevention (DLP), TOTP MFA enforcement, AES-256-GCM encrypted backup & recovery drills, cryptographic audit-log hash chain, and automated 6-domain vulnerability scanner.
6. **Versioned REST API (`/api/v1/`)**: Strict RBAC/tenant-key endpoints with health probe at `/api/v1/health/`. Interactive `/api/v1/docs/` is hidden (`404`) by default; onboarded hospital IT teams access private integration kits inside `/partner-portal/integrations/`.

## Quick Start (Local Development)

```bash
# 1. Install dependencies with uv
uv sync

# 2. Apply database migrations
uv run python manage.py migrate

# 3. Seed roles, proposed products, departments, and local synthetic demo data
uv run python manage.py seed_multition --demo

# 4. Run the development server
uv run python manage.py runserver
```

### Full Demo Data: Every Portal, Role and State (Development Only)

```bash
# Choose the password yourself; it is never stored in the repository.
DEMO_SEED_PASSWORD='choose-a-password' uv run python manage.py seed_demo
```

`seed_demo` runs the reference seeds above, then drives every workflow through the real views and
services so each portal has records in every state:

- **Workspace**: one account per RBAC role, projects in every status, tasks across the board,
  controlled documents, meetings, expenses, inquiries and recruitment.
- **Publishing**: authors, three reviewers, editor, editor-in-chief and publisher. Manuscripts
  sit in every editorial state, from draft through review and revision to published, corrected
  and retracted. Invoices are unpaid, paid, waived and refunded.
- **Internships**: recruiter, supervisor, mentor, coordinator and director. Applicants sit at
  every pipeline stage. Three interns cover onboarding, active work with a full task board, and
  an alumnus with one valid and one revoked certificate.
- **Research, partner portal and deployments**: paper submissions in every status, with
  payments pending, paid, waived, failed, expired and refunded. A partner has API keys, licences,
  devices, inference jobs and invoices in each state.
- **Services and labelling**: sample services with requests at every step, and one labelling project
  with drawn pictures, items in every state and a result the client can download
  (see `docs/ANNOTATION.md`).
- **Security and privacy**: incidents, IP rules (documentation ranges only), a scan, a verified
  backup with a recovery drill, and data subject requests, including one overdue.

All demo accounts use the `demo.multition.test` domain and share one password. That password
comes from `--password` or `DEMO_SEED_PASSWORD`, otherwise one is generated and printed once.
The older `seed_multition --demo` accounts (`admin@multitionhealth.com`,
`research@multitionhealth.com`, `partner@demo-hospital.org`, `editorial-seed@multitionhealth.com`)
are created with the same password. The command prints the full account list.

Safety:
- It refuses to run unless `DEBUG` is on.
- Email is captured, not sent, and payments use the local sandbox.
- Re-running is safe: finished scenarios are skipped and existing passwords are kept unless you
  pass `--reset-passwords`.
- Pass `--only publishing,internships` to run a subset.
- It writes one encrypted backup (to `BACKUP_STORAGE_DIR`) only when the database has none yet.

> Never use demo accounts or `DJANGO_DEBUG=true` in staging or production.

## Portals, Accounts and Search Visibility

- **Separate portals, separate sign-in.** The staff workspace, the publishing portal (`/publishing/`) and
  the internship portal (`/internships/`) each keep their own session cookie, so signing in to one does not
  sign anyone in to another. Every account belongs to one portal (`User.portal`): publishing and internship
  accounts cannot sign in anywhere else, while staff accounts can sign in to each portal separately. See
  `accounts/portals.py`.
- **Application layout.** Signed-in portal pages use `templates/base_app.html` (navigation rail, top bar,
  no marketing header or footer). `static/css/portal.css` gives every signed-in page one look; only the division
  colour differs.
- **Profile pictures.** Uploads are cropped to a square and re-encoded as JPEG, which removes camera metadata
  such as location (`accounts/profile_media.py`).
- **Public pages only when earned.** An author page (`/publishing/authors/<slug>/`) exists only once one of the
  author's articles is accepted and published; an intern page (`/internships/interns/<slug>/`) exists only for
  accepted interns. Until then the page is a 404, it is not in the sitemap and the picture stays private. People
  can switch their page off from their profile.
- **Article indexing.** Article pages carry Highwire `citation_*` tags (Google Scholar), Dublin Core,
  Open Graph article tags and schema.org `ScholarlyArticle` JSON-LD nested in issue, volume and `Periodical`.
  Journal archives, issues, author pages and intern pages are in `/sitemap.xml`.
- **Delete account.** Authors and internship users can delete their own account from their profile. It runs the
  same erasure engine as the privacy team's data subject requests and files a completed erasure request.
- **Download my data.** On the same profile page people get a copy of the personal data held about them: a readable page,
  JSON and their files. It needs a confirmed email address and the password. A model that names people must be in
  `security_ops.privacy._sources()` or in `NOT_IN_THE_COPY` with a reason, or a test fails.

## Running Automated Tests

```bash
uv run python manage.py test
```

## Architecture & Apps

- `accounts/`: Custom email `User`, RBAC `Role`, `UserRoleAssignment`, `AuditEvent`, `RequestIDMiddleware`, TOTP MFA, login/logout/invitation views.
- `website/`: Public corporate pages (zero-`<div>` semantic HTML), CMS models (`Product`, `NewsArticle`, `CareerRole`, `Inquiry`), sitemaps, `robots.txt`.
- `workspace/`: `Department`, `Employee`, `Project`, `ProjectMember`, `Milestone`, `Task`, `TaskComment`, `Document`, `DocumentVersion`, `Announcement`, plus `seed_multition` management command.
- `research/`: Full Research Institute Platform (Modules M1-M14: LIMS/ELN, Pipelines, Lineage Visuals, Grounded Assistant, Peer Review Desk, Approved Papers Library, Paystack USD Ledger, Partner Validation Portal).
- `deployments/`: Commercial AI model packaging (`ModelPackage`), Hospital/App/OEM tenant onboarding (`ClientDeployment`), hashed tenant API keys (`DeploymentApiKey`), cryptographic offline/online rent & buy licenses (`ModelLicenseCertificate`), hardware fleet (`RegisteredEdgeDevice`), rule-based demonstration engine + HL7 FHIR R4 (`InferenceJob`), live inference sandbox, and automated USD/KES commercial billing (`DeploymentInvoice`, `InvoiceLineItem`, Paystack checkout).
- `multition_edge/`: Standalone zero-PHI Hospital On-Premise & OEM Medical Hardware Edge Appliance (`Dockerfile`, `docker-compose.edge.yml`, fail-closed offline Ed25519 license guard, SHA-256 artifact verifier, local REST + HL7 FHIR R4 server, SQLite usage queue that stores no readings).
- `sdk/multition_sdk/`: Official Python client SDK (`MultitionClient`, HMAC-SHA256 webhook verifier, offline license verifier, artifact SHA-256 checker).
- `ml_pipelines/`: Reproducible clinical ML training (patient-level stratified splits, train-only standardization, validation temperature scaling, subgroup parity bias audits, pure-Python ONNX IR v8 binary export) + `manage.py register_ml_pipeline`.
- `security_ops/`: Hospital WAF, PHI DLP middleware, AES-256-GCM encrypted snapshots & recovery drills, cryptographic audit chain, and 6-domain vulnerability scanner.
- `api/`: Versioned `/api/v1/` serializers, RBAC permissions, ViewSets, throttling, admin-only OpenAPI schema.
- `scripts/` & `.github/workflows/ci.yml`: Automated CI pipeline, compliance guards (`ci_guards.py`), cryptographic production `.env` generator (`generate_prod_env.py`), and TLS 1.3 + Certbot production stack (`docker-compose.prod.yml`).

## Documentation

- [**Where the project stands: start here after a fresh clone**](docs/STATUS.md)
- [**Master Platform Technical, Operational & Commercial Documentation** (Full System, 9 Diagrams, Flows, 7 Use Cases, SDKs & Runbooks)](docs/MULTITION_PLATFORM_MASTER_DOCUMENTATION.md)
- [Clinical AI Distribution, Licensing, Flows & Hardware OEM Architecture](docs/CLINICAL_AI_DISTRIBUTION_AND_LICENSING.md)
- [Research Institute Platform Specification & Implementation (M1-M14)](docs/RESEARCH_INSTITUTE_PLATFORM.md)
- [Certificates for interns and reviewers](docs/CERTIFICATES.md)
- [Reading help from Gemini for reviewers](docs/READING_HELP.md)
- [Which desk handles papers, and the order of a release](docs/PAPER_DESKS.md)
- [Messages in the portals: who can write to whom, and what stays secret](docs/CHAT.md)
- [Multi-Layered Hospital Security, Data Recovery & Vulnerability Architecture](docs/SECURITY_AND_RECOVERY_ARCHITECTURE.md)
- [Kenya Regulatory & Hospital Pilot Pack](docs/regulatory/KENYA_DPA_2019_DPIA.md):
  - [Kenya DPA 2019 Data Protection Impact Assessment (DPIA)](docs/regulatory/KENYA_DPA_2019_DPIA.md)
  - [Kenya PPB & IMDRF SaMD Technical Readiness Annex](docs/regulatory/PPB_SAMD_READINESS_ANNEX.md)
  - [Hospital Clinical Validation Pilot MOU & Data Use Agreement (DUA)](docs/regulatory/HOSPITAL_PILOT_MOU_AND_DUA.md)
  - [Clinical Safety Case, Subgroup Bias Audit & HITL Protocol](docs/regulatory/CLINICAL_SAFETY_AND_BIAS_PROTOCOL.md)
- [Official Python SDK Guide](sdk/README.md) & [Hospital Edge Appliance Guide](multition_edge/README.md) & [Reproducible ML Pipelines Guide](ml_pipelines/README.md)
- [Security Policy](SECURITY.md)

