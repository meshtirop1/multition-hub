# Multition Health Tech - Multi-Layered Hospital Data Security, Recovery & Vulnerability Detection Architecture

This document describes the production Docker stack, Redis/Celery runtime, 6-layer hospital data defense architecture, AES-256-GCM encrypted disaster-recovery engine, and built-in vulnerability detection system implemented in [`security_ops/`](../security_ops/).

---

## 1. Dockerized Production Architecture (Nginx + Gunicorn + Celery + Redis + PostgreSQL)

```mermaid
flowchart LR
  User["Browser / Clinical Staff / Partner"] -->|HTTPS / Port 80| Nginx["Nginx Edge Proxy (edge net)\nRate limits + Exploit filter"]
  Nginx --> Web["Django + Gunicorn (non-root UID 10001)\nWAF + PHI DLP + CSP + RBAC"]
  Web --> DB[("PostgreSQL 16\n(internal net only)")]
  Web --> Redis[("Redis 7 (requirepass, AOF)\nCache + Sessions + Celery Broker")]
  CeleryWorker["Celery Worker\nqueues: default, security, recovery, research, publishing_verify, publishing_pdf"] --> Redis
  CeleryWebhooks["Celery Webhooks Worker\nqueue: webhooks"] --> Redis
  CeleryWorker --> DB
  CeleryWebhooks --> DB
  CeleryWorker --> Vault[("AES-256-GCM Backup Vault\n/app/backups")]
  CeleryBeat["Celery Beat Scheduler\nNightly Backups · Hourly Scans · 30m Chain Check"] --> Redis
```

### Container Hardening Controls
- **Multi-stage [`Dockerfile`](../Dockerfile)** runs strictly as non-root `multition` (`UID 10001`, `/usr/sbin/nologin`) with Gunicorn WSGI (`--workers`, `--threads`, `--max-requests`) and built-in `HEALTHCHECK` against `/api/v1/health/`.
- **Network Segmentation ([`docker-compose.yml`](../docker-compose.yml))**:
  - `edge` network connects `nginx` to `web`.
  - `internal` network (`internal: true`) strictly isolates `db` (PostgreSQL 16), `redis` (Redis 7), and `celery_beat` from any public host port or external internet access; `celery_worker` and `celery_webhooks` join `internal` and `edge` for outbound Paystack, Crossref, off-site backup, and client webhook calls.
- **Linux Capability Dropping**: All Django/Celery containers run with `cap_drop: [ALL]` and `security_opt: [no-new-privileges:true]`.
- **Hardened Redis ([`docker/redis/redis.conf`](../docker/redis/redis.conf))**: Password-authenticated (`--requirepass`), Append-Only File (`appendonly yes`), `maxmemory 256mb`, and disabled administrative commands (`FLUSHDB`, `FLUSHALL`, `DEBUG`, `CONFIG`, `SHUTDOWN`).
- **Edge Nginx ([`docker/nginx/default.conf`](../docker/nginx/default.conf))**: `server_tokens off`, request rate limiting (`10r/m` on `/workspace/login/`, `120r/m` on `/api/`), connection caps, 15 MB body cap, and edge blocking of `.env` / `.git` / exploit probes.

### Running the Full Docker Stack
```bash
# Makes .env.production with new random secrets. The stack has no default secrets and does not start without them.
python scripts/generate_prod_env.py --domain <your-domain> --email <your-email>
docker compose -f docker-compose.yml -f docker-compose.prod.yml --env-file .env.production up -d --build
```

The containers run `manage.py check --deploy` first and stop when a secret still has an example value from this repository.

---

## 2. Multi-Layered Hospital Data Protection (Layers 1-6)

| Layer | Component | Enforced Controls |
|---|---|---|
| **Layer 1: Edge & Transport** | [`docker/nginx/default.conf`](../docker/nginx/default.conf), [`SecurityHeadersAndCSPHeadersMiddleware`](../security_ops/middleware.py), [`settings.py`](../multition/settings.py) | TLS/HSTS (1 year + preload), `Content-Security-Policy` (`frame-ancestors 'none'`, `object-src 'none'`), `Permissions-Policy`, `COOP`/`CORP`, `X-Content-Type-Options: nosniff`, and mandatory `Cache-Control: no-store, private` on all `/workspace/`, `/partner-portal/`, `/admin/`, and sensitive `/api/v1/` responses. Production does not start with the example passwords and keys from the repository ([`secrets_check.py`](../multition/secrets_check.py)). |
| **Layer 2: Application WAF & IP Defense** | [`HospitalWAFAndDLPMiddleware`](../security_ops/middleware.py), [`IPBlockRule`](../security_ops/models.py) | Blocks SQL injection, XSS, path traversal, and OS command injection (`HTTP 403`), logs `SecurityIncident` + `AuditEvent`, and auto-blocks repeat offending IPs in Redis + DB after `WAF_AUTO_BLOCK_STRIKES` (default `5`). |
| **Layer 3: Identity, MFA & Clinical Sessions** | [`StrictSessionAndMFAEnforcementMiddleware`](../security_ops/middleware.py), [`accounts/views.py`](../accounts/views.py) | RFC 6238 TOTP MFA (enforced for privileged accounts in production via `SECURITY_ENFORCE_PRIVILEGED_MFA=true`), 30-minute idle clinical session timeout (`SESSION_IDLE_TIMEOUT_SECONDS`), 8-hour shift session cap, and Redis-backed limits on wrong passwords for each network address (`LOGIN_MAX_ATTEMPTS_PER_ADDRESS`), each account from one address (`LOGIN_MAX_ATTEMPTS`) and each account from everywhere (`LOGIN_MAX_ATTEMPTS_PER_ACCOUNT`), and on wrong codes for each account ([`accounts/signin.py`](../accounts/signin.py)), which answer `HTTP 429` and record a `BRUTE_FORCE` incident. A browser that signed in completely before has attempts of its own, so nobody can lock the owner out of it by typing wrong passwords. Its cookie never replaces the password or the code, and a new password ends it. The same rules hold for the workspace, publishing, internships and the admin. |
| **Layer 4: Hospital PHI DLP & AES-256-GCM Encryption** | [`security_ops/dlp.py`](../security_ops/dlp.py), [`security_ops/crypto.py`](../security_ops/crypto.py), [`accounts/audit.py`](../accounts/audit.py) | Real-time DLP blocks raw patient MRNs, SSNs, Kenyan NHIF/SHA numbers, National IDs, Luhn-validated payment cards, and PEM/API private keys on mutating endpoints (`SECURITY_DLP_MODE=block`), scrubs all `AuditEvent.metadata` automatically, and provides HKDF-SHA256 derived **AES-256-GCM** authenticated encryption separating `data` and `backup` keys. |
| **Layer 5: Tamper-Evident Audit Chain** | [`AuditIntegrityRecord`](../security_ops/models.py), [`security_ops/signals.py`](../security_ops/signals.py) | Every `accounts.AuditEvent` is chained into an append-only immutable SHA-256 hash chain (`save()` and `delete()` raise `ValidationError`). `verify_audit_chain()` immediately detects altered, inserted, or deleted audit rows and raises a `CRITICAL` incident. |
| **Layer 6: Encrypted Data Recovery & Vulnerability Detection** | [`security_ops/recovery.py`](../security_ops/recovery.py), [`security_ops/scanner.py`](../security_ops/scanner.py), [`security_ops/tasks.py`](../security_ops/tasks.py) | Automated encrypted backups, dry-run recovery drills, controlled rollback-safe restores, and continuous 6-domain vulnerability scanning via Celery Beat. |

### Rules for Roles, Invitations and Personal Data

- **Roles**: a user manager gives only workspace roles that open no more than what is open to that manager. Who leads research gives accepted applicants the role of a new researcher and no other. Nobody gives a role to themselves ([`accounts/role_rules.py`](../accounts/role_rules.py), [`accounts/role_services.py`](../accounts/role_services.py)).
- **Accounts with rights**: in the admin, only a superuser changes the account of somebody who holds a role.
- **Invitations**: the link goes only to the invited address. The inviter does not see it. When the mail cannot be sent, no account is made.
- **Personal data exports**: an officer who writes, reviews or decides papers, or has a role to do so, does not handle the data of another person with such a part, so that nobody learns who reviewed what. Another officer or a superuser without such a part handles it.
- **Publishing services**: the keys for Crossref, similarity and AI services come from fixed setting names. Requests to Crossref go only to its own two addresses, and no request follows a redirect ([`publishing/provider_rules.py`](../publishing/provider_rules.py)).

---

## 3. Encrypted Data Recovery System

All snapshots are stored in `BACKUP_STORAGE_DIR` (excluded from Git via `.gitignore`) as `.mlt.enc` envelopes:
1. **Export & Compress**: Serializes the data of every project app that has tables, in an order that can be restored, and compresses via `gzip`. What is left out is listed with its reason in `security_ops/recovery.py`. A test fails when a new app is neither backed up nor listed there. Uploaded files are not in the snapshot; the off-site copy holds those.
2. **Encrypt (AES-256-GCM)**: Encrypts using a dedicated HKDF-derived `backup` key (`MULTITION_BACKUP_ENCRYPTION_KEY`) with a random 96-bit nonce and Associated Authenticated Data (AAD) binding the snapshot label and plaintext SHA-256 digest.
3. **Dual Checksums**: Stores both plaintext and ciphertext SHA-256 hashes + key fingerprint (`v1:...`) in `BackupSnapshot`.
4. **Integrity Verification & Dry-Run Recovery Drills**:
   - Decrypts in memory, validates the GCM authentication tag and both SHA-256 hashes, deserializes every model record without mutating the live database, measures RTO in milliseconds, and records `RecoveryDrillLog`.
   - Any on-disk corruption or tampering marks the snapshot `CORRUPTED` and opens a `CRITICAL` `SecurityIncident`.
5. **Controlled Point-in-Time Restore**:
   - Needs the right `can_restore_backups` (only the super administrator role has it) and, on the page, a new code from the authenticator app. A code that was used before, also to sign in, is refused.
   - Requires explicit operator confirmation (`RESTORE <snapshot-label>` in UI, or `--confirm` in CLI).
   - **Automatically creates a pre-restore safety snapshot first** (`trigger_source='pre_restore'`) so any restore can be rolled back.
   - Executes inside `transaction.atomic()`.
   - Does not undo decisions made after the backup (`security_ops/restore_rules.py`): closed or deleted accounts stay closed, ended roles stay ended, revoked keys, licenses and certificates stay revoked, passwords and authenticator apps stay as they are now, and erased people are erased again. Somebody who never confirmed the email address had only the account erased, so only the account is erased again: records under that address may belong to another person. The log names erasures that a person must check.

### CLI Recovery Commands
```bash
# Create an AES-256-GCM snapshot and run a dry-run recovery drill immediately
uv run python manage.py backup_data --label pre-upgrade-2026 --verify

# Non-destructive recovery drill on an existing snapshot
uv run python manage.py restore_data <snapshot-uuid> --dry-run

# Live point-in-time restore (automatically takes a pre-restore safety backup first)
uv run python manage.py restore_data <snapshot-uuid> --confirm
```

---

## 4. In-Software Vulnerability Detection System

The built-in scanner (`security_ops/scanner.py`) continuously audits **6 security domains** and computes a **0-100 Security Posture Score**:
1. **Transport & Configuration (`CFG-001`..`CFG-006`)**: `DEBUG`, weak `SECRET_KEY`, wildcard `ALLOWED_HOSTS`, encryption keys, TLS session cookies, Redis availability.
2. **Identity & Privilege Hygiene (`IAM-001`..`IAM-003`)**: Privileged accounts missing TOTP MFA, stale invitations (>7 days), authentication failure spikes.
3. **Hospital PHI & Secret DB Sweep (`PHI-001`)**: Runs the DLP engine across `Inquiry`, `Document`, `Project`, `Dataset`, and `KnowledgeArticle` records.
4. **Cryptographic Integrity & Recovery Readiness (`INT-001`, `REC-001`, `GOV-001`, `GOV-002`)**: Verifies the full `AuditIntegrityRecord` hash chain, alerts if no verified encrypted backup exists within 24 hours, flags expired `DataAccessRequest`s and long-unsigned ELN entries.
5. **Runtime & Serialization Baseline (`DEP-001`..`DEP-003`)**: Verifies Celery JSON-only serialization (blocks pickle RCE), password hashers, and absence of debug packages in production.
6. **Active Threat Telemetry (`INC-001`)**: Correlates unresolved `HIGH`/`CRITICAL` WAF, DLP, and integrity incidents.

### CLI Security Gate (CI/CD)
```bash
uv run python manage.py security_scan --fail-on-critical
```

---

## 5. Celery Beat Automated Schedule

Configured in [`multition/settings.py`](../multition/settings.py):
- `02:00` daily (`recovery` queue): `security_ops.tasks.run_scheduled_backup_task`: AES-256-GCM snapshot + dry-run recovery drill.
- `:15` every hour (`security` queue): `security_ops.tasks.run_vulnerability_scan_task`: full 6-domain vulnerability scan.
- Every `30` minutes (`security` queue): `security_ops.tasks.verify_audit_chain_task`: cryptographic audit-log integrity check.
- `03:30` daily (`security` queue): `security_ops.tasks.enforce_retention_and_access_hygiene_task`: revokes expired `DataAccessRequest` grants and clears expired IP blocks.

---

## 6. Workspace SOC UI & REST API Routes

Requires authentication + `can_view_audit_logs` RBAC permission (blocked from external clinical partners):
- **SOC Dashboard**: `/workspace/security-ops/`
- **Vulnerability Scanner**: `/workspace/security-ops/vulnerabilities/`
- **Encrypted Data Recovery Vault**: `/workspace/security-ops/recovery/`
- **WAF Incidents & IP Blocklist**: `/workspace/security-ops/incidents/`
- **REST API** (read only; scans, backups and changes of status are made on the pages):
  - `GET /api/v1/health/` (Database + Redis/Cache + Celery status)
  - `GET /api/v1/security/posture/`
  - `GET /api/v1/security/scans/`
  - `GET /api/v1/security/findings/`
  - `GET /api/v1/security/backups/`
  - `GET /api/v1/security/incidents/`
