# Security Policy - Multition Health Tech

## Multi-Layered Hospital Data Protection Principles

1. **No Secrets in Source Control:** Never commit production `DJANGO_SECRET_KEY`, `MULTITION_DATA_ENCRYPTION_KEY`, `MULTITION_BACKUP_ENCRYPTION_KEY`, database/Redis passwords, Paystack keys, or TLS private keys to Git. Use environment variables or a managed secret manager.
2. **Strict Hospital PHI / PII Data Loss Prevention (DLP):** Local development and general databases must use synthetic or formally approved de-identified records only. `HospitalWAFAndDLPMiddleware` actively blocks raw patient MRNs, SSNs, NHIF/SHA numbers, payment card numbers, and private keys (`SECURITY_DLP_MODE=block`), and `accounts.audit` auto-redacts sensitive metadata before persistence.
3. **Defense-in-Depth Infrastructure:** Production runs via hardened multi-stage Docker containers (non-root `UID 10001`, `cap_drop: [ALL]`, `no-new-privileges`), Nginx edge rate-limiting, isolated `internal: true` Docker networks for PostgreSQL 16 and authenticated Redis 7, and JSON-only Celery workers (pickle disabled).
4. **Tamper-Evident Audit Chain & Strict RBAC:** Every endpoint enforces server-side RBAC, partner portal boundary isolation, clinical idle timeouts, brute-force lockouts, and TOTP MFA for privileged users. Every `AuditEvent` is sealed into an immutable SHA-256 hash chain (`security_ops.AuditIntegrityRecord`) verified every 30 minutes.
5. **Encrypted Disaster Recovery & Continuous Vulnerability Detection:** Automated nightly AES-256-GCM encrypted backups with SHA-256 verification and dry-run RTO drills protect against data loss or tampering, paired with an hourly 6-domain vulnerability & compliance scanner (`manage.py security_scan`).

See [`docs/SECURITY_AND_RECOVERY_ARCHITECTURE.md`](docs/SECURITY_AND_RECOVERY_ARCHITECTURE.md) for the full technical architecture and operational runbooks.

## Reporting a Security Vulnerability

If you discover a security issue, please report it confidentially to `privacy@multition.com` (or the designated Security Officer) with reproduction details rather than opening a public issue.
