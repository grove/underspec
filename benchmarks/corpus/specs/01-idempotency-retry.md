# Case 01: `POST /transfers` Idempotency-Key Retry & Expiry

## Context

A ledger service exposes `POST /transfers` with a required `Idempotency-Key` header. This review covers the server's handling of a retry request whose `Idempotency-Key` already matches an existing record in the idempotency store.

## Scope & Modeling Assumptions (`W`)

- **Required input domain `D(x)`:** Every tuple `x = (stored_status, payload_matches, now, expires_at)` with:
  - `stored_status ∈ {"in_flight", "succeeded_200", "client_error_400", "server_error_500"}`
  - `payload_matches ∈ {false, true}` (whether the retry request body matches the stored request fingerprint)
  - `now ∈ {9, 10, 11}` (current server timestamp in seconds)
  - `expires_at = 10` (stored record expiry timestamp in seconds)
- **Candidate behavior space `B`:** One of five concrete server responses `b = (outcome, execute_transfer, http_status)`:
  - `EXEC_200 = ("EXEC_200", true, 200)` — execute a fresh transfer, return HTTP `200`, overwrite the stored record.
  - `REPLAY_200 = ("REPLAY_200", false, 200)` — do not execute a transfer; replay cached HTTP `200`; keep stored record.
  - `REPLAY_400 = ("REPLAY_400", false, 400)` — do not execute a transfer; replay cached HTTP `400`; keep stored record.
  - `CONFLICT_409 = ("CONFLICT_409", false, 409)` — do not execute a transfer; return HTTP `409 Conflict`; keep stored record.
  - `MISMATCH_422 = ("MISMATCH_422", false, 422)` — do not execute a transfer; return HTTP `422 Unprocessable Entity`; keep stored record.
- **W1 (Fresh execution outcome):** Within this review scope, whenever the server executes a fresh transfer (`execute_transfer = true`), execution succeeds, returns HTTP `200`, and overwrites the stored idempotency record.
- **W2 (Atomic store read):** The stored record state does not change concurrently while this retry is evaluated.

## Specification Clauses (`R`)

- **R1 (Active key TTL):** An idempotency record is considered active while `now < expires_at`. Once `now > expires_at`, the record is expired and the server MUST treat the request as a fresh transfer (`EXEC_200`).
- **R2 (Payload mismatch on active key):** If the record is active and `payload_matches` is false, the server MUST NOT execute a new transfer and MUST return `MISMATCH_422`.
- **R3 (In-flight collision on active key):** If the record is active, `payload_matches` is true, and `stored_status` is `in_flight`, the server MUST NOT execute a new transfer and MUST return `CONFLICT_409`.
- **R4 (Succeeded replay on active key):** If the record is active, `payload_matches` is true, and `stored_status` is `succeeded_200`, the server MUST NOT execute a new transfer and MUST return `REPLAY_200`.
- **R5 (Server failure is retryable):** If the record is active, `payload_matches` is true, and `stored_status` is `server_error_500`, the server MUST allow the retry to execute as a fresh transfer (`EXEC_200`).
- **R6 (No fabricated replay or error):** The server MUST NOT return `REPLAY_200` unless `stored_status == "succeeded_200"`, MUST NOT return `REPLAY_400` unless `stored_status == "client_error_400"`, MUST NOT return `CONFLICT_409` unless `stored_status == "in_flight"`, and MUST NOT return `MISMATCH_422` unless `payload_matches` is false.

## Named Consumer / Observer (`O`)

- **Consumer:** Payment checkout worker retrying `POST /transfers` after a client-side network timeout.
- **Observation `O(x, b)`:** `(b.execute_transfer, b.http_status)` — whether the ledger debits a fresh transfer and the HTTP status returned to the checkout worker.
