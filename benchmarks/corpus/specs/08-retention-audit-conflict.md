# Case 08: Enterprise GDPR Erasure & Financial Audit Retention

## Context

A compliance workflow processes GDPR right-to-erasure requests submitted by closed enterprise accounts that have issued financial invoices within the statutory retention window.

## Scope & Modeling Assumptions (`W`)

- **Required input domain `D(x)`:** Every enterprise erasure request `x = (account_age_days, has_open_dispute, invoice_age_years)` with:
  - `account_age_days ∈ {30, 180}`
  - `has_open_dispute ∈ {false, true}`
  - `invoice_age_years ∈ {1, 3, 6}` (age in years of the account's most recent financial invoice)
- **Candidate behavior space `B`:** Every tuple `b = (request_status, pii_purged_by_day_30, invoice_retained_7y, invoice_redacted, audit_log_entry)` with:
  - `request_status ∈ {"completed", "deferred", "rejected"}`
  - `pii_purged_by_day_30 ∈ {false, true}`
  - `invoice_retained_7y ∈ {false, true}`
  - `invoice_redacted ∈ {false, true}` (whether customer PII fields on the stored invoice are redacted or overwritten)
  - `audit_log_entry ∈ {false, true}`
- **W1 (Invoices embed customer PII):** Every closed enterprise account in this scope has at least one financial invoice (with `invoice_age_years ∈ {1, 3, 6}`) containing the customer's legal name and tax ID, both classified as customer PII.
- **W2 (Storage coherence):** If an invoice is retained (`invoice_retained_7y = true`) AND remains unredacted (`invoice_redacted = false`), then customer PII still exists in storage, so `pii_purged_by_day_30` MUST be `false`.

## Specification Clauses (`R`)

- **R1 (Audit logging):** Every erasure request MUST record an immutable compliance log entry (`audit_log_entry = true`).
- **R2 (Dispute handling):** If `has_open_dispute` is true, `request_status` MUST be `"deferred"`; if `has_open_dispute` is false, `request_status` MUST be `"completed"`.
- **R3 (30-day PII purge SLA):** Upon receiving a valid erasure request (whether `"completed"` or `"deferred"`), ALL customer PII across all datastores MUST be purged within 30 days (`pii_purged_by_day_30 = true`).
- **R4 (Statutory 7-year invoice retention):** Every financial invoice younger than 7 years (`invoice_age_years < 7`) MUST be retained (`invoice_retained_7y = true`).
- **R5 (Invoice immutability):** Retained financial invoices MUST remain byte-for-byte immutable and unredacted (`invoice_retained_7y` implies `invoice_redacted = false`).
- **R6 (No orphan redaction):** An invoice MUST NOT be marked `invoice_redacted = true` unless it is retained (`invoice_redacted` implies `invoice_retained_7y = true`).

## Named Consumer / Observer (`O`)

- **Consumer:** Data Protection Officer (DPO) compliance audit system.
- **Observation `O(x, b)`:** `(b.request_status, b.pii_purged_by_day_30, b.invoice_retained_7y, b.invoice_redacted)`.
