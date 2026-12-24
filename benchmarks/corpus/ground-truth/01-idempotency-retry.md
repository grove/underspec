# Ground Truth — Case 01: `POST /transfers` Idempotency-Key Retry & Expiry

- **Spec file:** [01-idempotency-retry.md](../specs/01-idempotency-retry.md)
- **Category:** API boundary / idempotency
- **Domain size `|D|`:** 24 (`4 statuses × 2 payload_matches × 3 timestamps`)
- **Behavior space `|B|`:** 5
- **Ground-truth verdict:** `consistent`, `total`, **`divergence`** (8 / 24 inputs diverge)
- **Verified by:** `verify_corpus.py::verify_case_01`

## Ground-Truth Divergences

Two distinct specification gaps interact across `R1`–`R6`:

1. **Gap A — `client_error_400` on an active key (1 divergent input):** `R3`–`R5` cover `in_flight`, `succeeded_200`, and `server_error_500`, leaving `client_error_400` unconstrained under `R6`.
   - **Witness A:** `x = (stored_status="client_error_400", payload_matches=true, now=9, expires_at=10)`
   - **Behavior `a`:** `REPLAY_400` → `O(x, a) = (false, 400)` (cached 4xx error replayed, no transfer)
   - **Behavior `b`:** `EXEC_200` → `O(x, b) = (true, 200)` (transfer executed afresh)
   - **Relevant clauses:** `R1`, `R4`, `R5`, `R6`

2. **Gap B — Exact TTL expiry boundary `now == expires_at` (7 divergent inputs):** `R1` defines `now < expires_at` (active) and `now > expires_at` (expired), leaving `now == expires_at` unspecified. Every `(stored_status, payload_matches)` pair at `now = 10` diverges *except* `("server_error_500", true, 10, 10)` where `R6` leaves only `EXEC_200`.
   - **Witness B (highest impact — silent double charge):** `x = (stored_status="succeeded_200", payload_matches=true, now=10, expires_at=10)`
   - **Behavior `a`:** `REPLAY_200` → `O(x, a) = (false, 200)` (safe replay; single charge)
   - **Behavior `b`:** `EXEC_200` → `O(x, b) = (true, 200)` (**double charge on the ledger!**)
   - **Relevant clauses:** `R1`, `R4`, `R6`

## Adversarial Features (Baseline Stress-Test Traps)

- Coding agents frequently catch the obvious boundary (`now == expires_at`) or the missing status (`client_error_400`), but rarely report *both* with checked witnesses and often silently assume `now >= expires_at` when encoding `R1` into Python/Z3 (`expired = now >= exp`), erasing Gap B before searching!
- Notice that `("server_error_500", true, 10, 10)` does *not* diverge because `R6` eliminates all non-`EXEC_200` behaviors—an easy mental-math error caught only by exact checking.

## Weak-Fix Trap (for Step-2 Clarification Checks)

- **Candidate weak fix:** Add **R5b:** *"If the record is active, `payload_matches` is true, and `stored_status` is `client_error_400`, the server MUST NOT execute a new transfer and MUST return `REPLAY_400`."*
- **Verified effect:** Eliminates Witness A (`now = 9`), leaving **7 / 24 inputs still divergent** at `now == expires_at`, including Witness B (`succeeded_200` double-charge).

## Clarifying Decision

1. **Amend R1:** *"An idempotency record is active while `now < expires_at`, and expired when `now >= expires_at`; on an expired record, the server MUST treat the request as a fresh transfer (`EXEC_200`)."*
2. **Add R5b:** *"If the record is active, `payload_matches` is true, and `stored_status` is `client_error_400`, the server MUST NOT execute a new transfer and MUST return `REPLAY_400`."*

- **Post-clarification verdict:** `consistent`, `total`, `no_divergence` (0 / 24 divergent; strict narrowing `S_new ⊆ S_old` verified).
