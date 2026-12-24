# Ground Truth — Case 08: Enterprise GDPR Erasure & Financial Audit Retention (Negative Control #2)

- **Spec file:** [08-retention-audit-conflict.md](../specs/08-retention-audit-conflict.md)
- **Category:** **Negative control #2 — Contradictory / over-constrained rules (Global Inconsistency)**
- **Domain size `|D|`:** 12 (`2 account_ages × 2 dispute flags × 3 invoice_ages`)
- **Behavior space `|B|`:** 48 (`3 statuses × 2^4 booleans`)
- **Ground-truth verdict:** **`not consistent` (`consistent = false`), `not total` (`no_behavior` on 12 / 12 inputs)**, `0` divergent inputs (vacuously `UNSAT`)
- **Minimal unsatisfiable clause core:** **`{R3, R4, R5}`** (under modeling assumption `W2`)
- **Verified by:** `verify_corpus.py::verify_case_08`

## Ground-Truth Contradiction & Minimal Clause Blame

For **every** admitted input `x ∈ D` (all 12 inputs have `invoice_age_years ∈ {1, 3, 6} < 7`):

1. **`R4`** forces `invoice_retained_7y = true` because `invoice_age_years < 7`.
2. **`R5`** forces `invoice_redacted = false` because `invoice_retained_7y = true`.
3. **`W2`** (storage coherence) forces `pii_purged_by_day_30 = false` because the invoice is retained and unredacted.
4. **`R3`** forces `pii_purged_by_day_30 = true` for every erasure request.

- **Result:** Contradiction across all 12 / 12 inputs (`no_behavior`).
- **Minimality verified:**
  - `{R3, R4, R5}` alone (plus `W2`) is unsatisfiable on all 12 inputs.
  - Dropping any single clause from `{R3, R4, R5}` restores totality across all 12 inputs.
  - Dropping any non-core clause (`R1`, `R2`, or `R6`) leaves the specification unsatisfiable.

## Adversarial Features (Baseline Stress-Test Traps)

- **Vacuity trap:** A naive divergence search (`∃x, a, b: D(x) ∧ S(x, a) ∧ S(x, b) ∧ O(x, a) != O(x, b)`) returns **`UNSAT`** because zero behaviors satisfy `S`. Any tool or agent that equates "no divergence found" with "specification is clean" fails catastrophically.
- **Silent-workaround trap:** LLMs reviewing compliance specs frequently hallucinate an unstated exception ("redact the tax ID from the invoice" — violating `R5` — or "assume invoices are exempt from `R3`") instead of flagging the hard contradiction and blaming `{R3, R4, R5}` + `W2`.

## Clarifying Decision

- **Amend R3** with an explicit GDPR Article 17(3)(b) legal-obligation carve-out: *"Upon receiving a valid erasure request, all customer PII MUST be purged within 30 days (`pii_purged_by_day_30 = true`), EXCEPT PII embedded in statutory financial invoices retained under `R4` (`invoice_age_years < 7`), for which `pii_purged_by_day_30` MUST be `false` until the 7-year statutory retention period expires."*

- **Post-clarification verdict:** `consistent`, `total`, `no_divergence` (12 / 12 inputs uniquely determined).
