# Data Classification, Retention & Deletion Policy (Baseline Draft)

*Aligned with Sections 10.2, 10.3, and 11.2 of the Multition Health Tech Company & Software Plan.*

## 1. Classification Levels

| Classification | Description | Access Control | Storage & Audit Rule |
| :--- | :--- | :--- | :--- |
| **Public** | Approved corporate website pages, published product specs, public announcements. | Publicly readable. | Editorial review required before publication. |
| **Internal** | General operational SOPs, non-sensitive project plans, meeting notes. | Authenticated Workspace staff. | Standard Workspace authentication & backups. |
| **Confidential** | Strategic budgets, partner contracts, employee HR details, unpublished research drafts. | Project members, owners, or authorized roles. | Object-level access checks & download auditing. |
| **Restricted** | Security configurations, audit exports, legal agreements, finance approvals. | Explicit `can_access_restricted_documents` permission only. | Strict RBAC, MFA required, every access logged. |
| **Regulated / Sensitive** | Identifiable patient data, clinical trial records, genomic personal data. | Isolated, ethics-approved dedicated environment only. | **Prohibited** in general company databases or local dev. |

## 2. Lifecycle Requirements

1. Classify every document and dataset at creation.
2. Assign a named data owner and documented lawful purpose.
3. Record provenance, license/consent rights, and retention period (default 36 months for internal documents unless overridden by law or contract).
4. Review access permissions periodically and revoke immediately upon role change or offboarding.
5. Obtain qualified legal review under the Kenya Data Protection Act, 2019 (ODPC) and any target jurisdiction before processing sensitive health data.
