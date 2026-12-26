# Multition Research Institute Platform - Implementation & Architecture Documentation

This document records the complete implementation of the **Multition Research Institute Platform** inside the Multition Health Tech Django modular monolith (`C:/important  in the pc/multition`), built directly against **Research Institute Platform: System Specification.pdf** (Modules **M1 through M14**).

---

## 1. Platform Overview & Architecture

The Research Institute Platform unifies wet-lab provenance, computational bioinformatics, clinical AI model governance, internal knowledge management, researcher recruitment, peer review, open-access publishing, and Paystack USD fee management into a single auditable platform.

### Core Codebase Structure

| Component | Path | Responsibility |
| --- | --- | --- |
| Data Models | `research/models.py` | All core + M1-M14 models, immutability invariants (`LabNotebookEntry`, `EditorialDecision`), Responsible AI gate (`ModelVersion.approve_for_release`), and 6-check manuscript validation |
| Migration | `research/migrations/0003_feerule_referencedataasset_researchcall_and_more.py` | Schema migration adding all M1-M14 tables and Dataset/ModelVersion extensions |
| Paystack Service | `research/paystack.py` | Fees of the papers on the old desk: checkout, applying a verified Paystack event once, receipt emails, fee-lock guards, and refunds. Signatures and API verification are in `payments/paystack.py` |
| Grounded Assistant | `research/assistant.py` | RBAC-safe retrieval engine over internal Wiki, Literature, Pipelines, Studies, and **permitted Datasets only** (strictly excludes controlled/restricted data without an approved, non-expired DAR) |
| Citations & QR | `research/citations.py` | `segno` inline SVG QR label generator for LIMS biosamples + BibTeX & RIS citation exporters |
| Internal Views | `research/views.py` & `research/institute_views.py` | Authenticated Research Institute workspace views (`/workspace/research/...`) |
| Public Views | `research/public_views.py` & `research/public_urls.py` | Public Approved Papers Library (`/papers/`), Open Calls (`/research/calls/`), the old submission address (`/research/submit/`, which leads to the journals), and Paystack Checkout Status |
| Forms | `research/forms.py` & `research/institute_forms.py` | Validated Django ModelForms across all 14 modules |
| REST API & Webhook | `api/research_institute.py` & `api/urls.py` | OpenAPI-validated DRF endpoints (`/api/v1/research/...`, `/api/v1/public/papers/`, `/api/v1/public/calls/`) + CSRF-exempt HMAC-SHA512 Paystack webhook |
| Demo Seeder | `research/seed_institute.py` & `workspace/management/commands/seed_multition.py` | Idempotent synthetic demo data & extra institute RBAC roles. Sample papers only with `DEBUG` on |
| Automated Tests | `research/tests.py` | Unit + integration tests verifying every governance, immutability, RBAC, and payment invariant |

---

## 2. End-to-End Provenance Lineage (Spec Section 5)

Every scientific output can be traced end-to-end and exported as structured JSON from `/workspace/research/lineage/?format=json`:

```mermaid
flowchart LR
  S["M2 Biosample (LIMS + QR)"] --> E["M2 Lab Notebook (Signed ELN SHA-256)"]
  S --> D["M3 Dataset & Checksummed Files"]
  E --> D
  R["M3 Reference Genome (GRCh38.p14)"] --> W["M4 Workflow Run (Nextflow/Snakemake/CWL)"]
  D --> W
  W --> X["Experiment Run (Seed + Git SHA)"]
  X --> M["M6 AI Model Version (Model Card + Gate)"]
  W --> P["M12 Manuscript Submission (6 Validation Checks)"]
  M --> P
  P --> DEC["M12 Immutable Editorial Decision"]
  DEC --> PAY["M14 Paystack USD Fee / Waiver"]
  PAY --> PUB["M13 Public Approved Papers Library (DOI + BibTeX/RIS)"]
```

---

## 3. Module-by-Module Implementation (M1-M14)

### M1. Identity, Researcher Profiles & Controlled Data Access
- **Models**: `ResearcherProfile`, `DataAccessRequest` (+ 5 new institute RBAC roles seeded via `seed_institute_roles`: *Data Steward*, *Wet-Lab Scientist*, *Computational Scientist*, *Journal Editor*, *Peer Reviewer*).
- **Workspace Route**: `/workspace/research/access-requests/`
- **Governance Rules Enforced**:
  - Four-tier dataset classification: **Public Research Benchmark**, **Internal Research**, **Controlled Research Access**, and **Restricted / Institutional DUA**.
  - Controlled datasets require an approved `DataAccessRequest` tied to a `ResearchStudy` and an explicit `expires_at` date.
  - **Two-Person Approval Rule**: Restricted datasets require two *distinct* approvers (`reviewed_by` and `second_approver`) before `DataAccessRequest.is_currently_valid` returns `True`.
  - Admin rights do not bypass controlled-data audit logging or assistant access isolation.

### M2. Sample & Experiment Management (LIMS + ELN)
- **Models**: `Biosample`, `LabNotebookEntry`
- **Workspace Route**: `/workspace/research/lims/`
- **Capabilities**:
  - Unique `sample_id` and `barcode` with automatic inline SVG QR code labels generated via `segno` (`research/citations.py`).
  - Parent-child aliquot/extract lineage (`parent_sample` self-FK), NCBI Taxonomy organism tags, UBERON tissue tags, freezer/box/slot location, plate/batch reference, consent scope & expiry, and biosafety levels (`BSL-1` through `Dual-Use / Flagged Pathogen`).
  - Versioned Electronic Lab Notebook (`LabNotebookEntry`) linked to samples, datasets, and experiment runs.
  - **Immutability Invariant**: Calling `sign_and_lock(user)` computes and stores `content_hash_sha256` and sets `signed_at`; any subsequent attempt to call `.save()` on a signed entry raises `ValidationError`.

### M3. Data Ingestion, Storage Tiers, Checksums & Reference Data Manager
- **Models**: Extended `Dataset`, `DatasetFile`, `ReferenceDataAsset`
- **Workspace Routes**: `/workspace/research/datasets/`, `/workspace/research/datasets/<uuid>/`, `/workspace/research/access-requests/`
- **Capabilities**:
  - Supports bioinformatics & clinical formats: `FASTQ`, `BAM/CRAM`, `VCF`, `BED/GFF`, `FASTA`, `mzML`, `HDF5/AnnData`, `Parquet`, `CSV`, `DICOM`, `WFDB`, `Image`.
  - Storage lifecycle tiers (`hot`, `warm`, `archive`), retention dates (`retention_until`), consent withdrawal counter, QC summaries (`qc_summary` JSON), and per-file SHA-256 checksums (`DatasetFile`).
  - **Reference Data Manager** (`ReferenceDataAsset`) tracks versioned genomes (e.g., `REF-GRCH38-P14`), gene annotations (`REF-GENCODE-V46`), aligner indexes, and public databases with checksums.

### M4. Workflow & Pipeline Engine
- **Models**: `WorkflowPipeline`, `WorkflowRun`
- **Workspace Route**: `/workspace/research/pipelines/`
- **Capabilities**:
  - Curated pipeline library supporting **Nextflow**, **Snakemake**, **CWL**, and **OCI Containers** with pinned `container_image_digest` (`@sha256:...`), git tags, JSON parameter schemas, and estimated USD cost per run.
  - Execution runner supporting queues (`cpu-standard`, `gpu-a100`, `hpc-slurm`, `sandbox`), priority tiers, CPU/GPU hours, estimated USD cost, energy consumption (kWh), execution logs, and **1-click Retry / Resume (`-cached`)** creating a child `WorkflowRun` linked via `parent_run`.

### M5. Interactive Analysis Workspace
- **Model**: `AnalysisSession`
- **Workspace Route**: `/workspace/research/pipelines/`
- **Capabilities**:
  - Provision and stop managed **JupyterLab** (Python/PyTorch/Scanpy) and **RStudio Server** (Bioconductor/Tidyverse) sessions pinned to reproducible container images, configurable CPU/RAM/GPU profiles, mounted study storage URIs, and publishable read-only notebook report links.

### M6. AI/ML Platform & Responsible AI Release Gate
- **Models**: Extended `ModelVersion`, `EvaluationReport`, `ModelMonitoringSnapshot`
- **Workspace Route**: `/workspace/research/models/<uuid>/`
- **Capabilities**:
  - Categorized across 8 biomedical model families (`Biosignals/ECG`, `Genomics`, `Single-Cell`, `Proteins`, `Drug Discovery`, `Imaging`, `Clinical & Multi-Omics`, `Biomedical Language`).
  - **Enforced Responsible AI Release Gate** (`ModelVersion.approve_for_release(approver)`): blocks promotion to `pilot_approved` unless:
    1. Model Card completeness is `100%` (intended use, prohibited use, limitations, SHA-256 artifact checksum, training run, evaluation report),
    2. `leakage_check_passed` was ticked by a named person who does not own the version, and
    3. At least one `EvaluationReport` with `subgroup_audit_passed=True` is signed by a person who does not own the version.
  - What was approved (artifact, checksum, architecture, training run, owner, limits, intended use) cannot be changed again. A change is registered as a new version. `register_ml_pipeline` leaves the leakage check and the signature open for a person.
  - Records named `approved_by` and `approved_at`, plus post-deployment `ModelMonitoringSnapshot` tracking input drift PSI (auto-triggers alert when `>= 0.20`), p95 latency, request volume, and accuracy on newly labelled data.

### M7. Visualization, Lineage Explorer & Dashboards
- **Workspace Route**: `/workspace/research/lineage/` (plus `?format=json` export)
- **Capabilities**:
  - Interactive 7-stage study provenance explorer (`Biosamples -> ELN -> Datasets -> Pipelines -> Experiments -> AI Models -> Manuscripts`).
  - Lightweight built-in SVG science viewers: **Genome & Variant Track Viewer** (synthetic `SCN5A` chr3 coverage & variants) and **Differential Expression Volcano Plot & Cohort Heatmap**.
  - Institute-wide KPI summary for samples, signed ELNs, datasets, runs, approved models, published papers, and compute cost.

### M8. Knowledge Base, Literature Library & Grounded Research Assistant
- **Models**: `KnowledgeArticle`, `LiteratureReference`, `AssistantQueryLog`
- **Workspace Route**: `/workspace/research/knowledge/` (+ `/workspace/research/knowledge/literature/<uuid>/cite.bib`)
- **Capabilities**:
  - Internal versioned Wiki for wet-lab protocols, SOPs, pipeline guides, onboarding, and governance policies.
  - Literature library storing PMID, DOI, authors, abstracts, tags, and 1-click BibTeX export.
  - **RBAC-Safe Grounded Research Assistant**:
    - Retrieves from internal Wiki, Literature, Pipelines, Studies, and **only permitted Datasets** (public, internal, user-owned, or covered by a valid non-expired approved `DataAccessRequest`).
    - Always displays clickable source citations and labels outputs as **`Unverified Research Suggestion`**.
    - Logs every prompt & response in `AssistantQueryLog` and provides a **Flag Inaccurate** button for scientific review.

### M9 & M10. Research Grants, Compute Quotas & Operations
- **Model**: `ResearchGrant` (+ existing `AuditEvent` log)
- **Workspace Route**: `/workspace/research/grants/`
- **Capabilities**:
  - Tracks grant codes, funders, linked studies, PIs, internal compute billing codes, total USD budgets, compute quotas vs. spend progress bars, and upcoming funder reporting deadlines.

### M11. Researcher Recruitment & 1-Click Onboarding
- **Models**: `ResearchCall`, `ResearcherApplication`, `ResearcherProfile`
- **Public Routes**: `/research/calls/` and `/research/calls/<slug>/apply/`
- **Internal Route**: `/workspace/research/calls/`
- **Capabilities**:
  - Public application form capturing ORCID, institutional affiliation, research interests, CV link, and referees.
  - Internal screening board (`Applied -> Shortlisted -> Interview -> Accepted / Rejected`) with 1-10 screener scores and notes.
  - **1-Click Accept & Onboard**: creates/activates the user account, generates an invitation token, provisions their `ResearcherProfile` with ORCID & expertise tags, assigns their RBAC role, and writes an `AuditEvent`.

### M12. Abstract Submission, Six Validation Checks, Peer Review & Immutable Editorial Decisions
- **Models**: `ManuscriptSubmission`, `PeerReviewAssignment`, `EditorialDecision`
- **Public Route**: `/research/submit/` leads to the form of the journals (`/publishing/portal/author/submit/`). New papers go to a journal, by its review rules and fees. The desk below only finishes the papers that were sent to it before.
- **Calls and journals** (`research/calls.py`): a call for papers names the journal that takes its papers. `CallPaper` remembers which paper answers which call. A call without a journal lets the author choose one. The old fee and review fields of a call count only for papers already on the desk.
- **Internal Routes**: `/workspace/research/submissions/` and `/workspace/research/submissions/<uuid>/`
- **Capabilities**:
  - Strictly private **Under-Review Editorial Desk** (never publicly visible).
  - Tracks **6 mandatory validation checks**:
    1. Plagiarism & similarity percentage,
    2. References & DOI verification,
    3. Ethics & participant consent,
    4. Data & code availability,
    5. Authorship & conflict-of-interest declaration,
    6. Platform reproducibility verification (linked `WorkflowRun`).
  - Optional automated pre-screening suggestion box requiring named editor confirmation (`ai_screening_confirmed_by`).
  - Structured peer review (`PeerReviewAssignment`) with 1-5 scores (originality, methodology, reproducibility, clarity), comments to author, confidential comments to editor, and recommendation.
  - **Immutable Editorial Decision Rule**: `EditorialDecision.save()` rejects updates to existing rows and `EditorialDecision.delete()` raises `ValidationError`. A paper can only be published if the last decision is an `accept` by an editor who is not an author.
  - **Desk rules** (`research/desk_rules.py`):
    - Nobody handles, reviews, waives or refunds their own paper, not even a superuser. The account, the address and the ORCID iD of a person are compared with the author data. If only the name looks the same, or the account has no name, another person has to do it. Every attempt is written to the audit log.
    - Accepting needs 2 completed reviews by different people. The review of the person who decides, of a possible author, or with a declared conflict does not count. An exception needs a written reason, which stays in the decision and in the audit log.
    - The status form moves a paper only between submitted, screening, under review and revision requested. A decision, a payment or a notice sets every other status.
    - A reviewer sees only the assigned papers, without authors in a double-blind review and without the reviews of others.
    - A paper that waits for its submission fee is not on the desk, and no editorial page shows payments.
  - `python manage.py check_research_move` counts the research papers for their planned move into the journals. It prints only numbers. The move itself, and the way back, are in [MOVING_RESEARCH_PAPERS.md](MOVING_RESEARCH_PAPERS.md).

### M13. Publication & Public Approved Papers Library
- **Public Routes**:
  - `/papers/`: Searchable & filterable Approved Papers Library (field, year, author, keyword, DOI)
  - `/papers/<slug>/`: Full Approved Paper record
  - `/papers/<slug>/cite.bib`: BibTeX citation download
  - `/papers/<slug>/cite.ris`: RIS citation download
  - `/sitemap.xml`: Includes `ApprovedPaperSitemap` for search indexing
- **Capabilities**:
  - **No invented DOI**: publishing no longer makes a DOI. Older ones under 10.5555, a prefix for tests, stay stored but are not shown on any page, citation, feed or API.
  - **Strict Isolation**: Only papers with `status in ('published', 'retracted')` and `published_at IS NOT NULL` are returned by public views, sitemap, and `/api/v1/public/papers/`. Under-review, draft, rejected, and approved-unpaid manuscripts return `404`.
  - **Google Scholar / Highwire Press Meta Tags**: `citation_title`, `citation_author`, `citation_publication_date`, `citation_journal_title`, `citation_doi`, `citation_pdf_url`.
  - **Validation Badge** listing each of the 6 passed verification checks.
  - **Correction & Retraction Notices**: Published records are never silently deleted; editors post a prominent public Correction, Retraction, or Withdrawal banner.

### M14. Paystack USD Payments, Waivers, Webhooks & Refunds
- **Models**: `FeeRule`, `PaymentTransaction`
- **Service**: `research/paystack.py`
- **Routes**:
  - Internal Ledger & CSV Export: `/workspace/research/payments/` and `/workspace/research/payments/export.csv`
  - Author Checkout Tracker: `/research/submissions/<code>/checkout/`
  - Webhook Endpoint: `POST /api/v1/research/payments/paystack/webhook/`
- **Security & Financial Integrity Rules**:
  - **Finance only**: the payments, the CSV file, waivers, refunds and fee rules need the finance permission. A finance person does not see the payments of an undecided paper that they review or have decided about.
  - **Zero Card Storage**: All card processing occurs on Paystack; only transaction references, access codes, authorization URLs, and statuses are stored.
  - **HMAC-SHA512 Verification**: Webhook endpoint validates `X-Paystack-Signature` via `hmac.compare_digest` (rejects invalid signatures with HTTP `403`).
  - **Strict Idempotency**: Duplicate webhook deliveries (matching `webhook_event_id` or already-`paid` reference) return HTTP `200` without double-crediting.
  - **Fee Locks**: Publication remains locked until the publication fee is `paid` or `waived` (or `$0.00`). Optional abstract submission fees hold manuscripts in `fee_pending` until paid or waived.
  - **Waivers & Refunds**: Editors/admins can grant audited fee waivers (low-income country, student lead, invited papers) or issue refunds via Paystack Refund API (with sandbox support locally when `PAYSTACK_SECRET_KEY` is unset).

---

## 4. REST API Endpoints Added (`/api/v1/`)

Research records are read only here; they change on the pages. All endpoints are OpenAPI 3.0 documented at `/api/v1/docs/` and validated with `drf-spectacular --validate --fail-on-warn`.

| Endpoint | Access | Module |
| --- | --- | --- |
| `GET /api/v1/public/papers/` & `/{slug}/` | Public (Published/Retracted ONLY) | M13 |
| `GET /api/v1/public/calls/` & `/{slug}/` | Public (Open Calls) | M11 |
| `GET /api/v1/research/samples/` | Research Staff | M2 |
| `GET /api/v1/research/eln/` | Research Staff | M2 |
| `GET /api/v1/research/access-requests/` | Research Staff | M1 |
| `GET /api/v1/research/references/` | Research Staff | M3 |
| `GET /api/v1/research/pipelines/` | Research Staff | M4 |
| `GET /api/v1/research/workflow-runs/` | Research Staff | M4 |
| `GET /api/v1/research/sessions/` | Research Staff | M5 |
| `GET /api/v1/research/knowledge/` | Research Staff | M8 |
| `GET /api/v1/research/literature/` | Research Staff | M8 |
| `GET /api/v1/research/grants/` | Research Staff | M9 |
| `GET /api/v1/research/submissions/` | Research Staff (Private Queue) | M12 |
| `GET /api/v1/research/payments/` | Research Staff | M14 |
| `POST /api/v1/research/payments/paystack/webhook/` | Paystack Signed Webhook (HMAC-SHA512) | M14 |

---

## 5. Local Demo Credentials & Verification Commands

### Seeded Demo Accounts (`--demo`)
The password comes from `--password` or `DEMO_SEED_PASSWORD`. Otherwise one is generated and printed once.
- **Admin / Editor / Data Steward**: `admin@multitionhealth.com`
- **Research Lead / PI**: `research@multitionhealth.com`
- **Clinical Validation Partner (Isolated)**: `partner@demo-hospital.org`

### Verification Commands (Windows PowerShell)
```powershell
uv run python manage.py migrate
uv run python manage.py seed_multition --demo
uv run python manage.py check
uv run python manage.py spectacular --validate --fail-on-warn --file NUL
uv run python manage.py test --verbosity=2
uv run python manage.py collectstatic --noinput
```

### Environment Variables for Live Paystack Mode
Set in `.env` (leave unset for local sandbox checkout simulation):
```env
PAYSTACK_SECRET_KEY=sk_live_or_sk_test_...
PAYSTACK_PUBLIC_KEY=pk_live_or_pk_test_...
PAYSTACK_WEBHOOK_SECRET=sk_live_or_sk_test_...
PAYSTACK_CURRENCY=USD
```
