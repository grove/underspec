# Case 04: API Tier Quota, Burst Credits & Priority-Bypass Rate Limiter

## Context

An API gateway enforces monthly request quotas across subscription tiers (`free`, `pro`, `enterprise`), emitting warning headers in a soft-limit band, consuming burst credits at the hard cap, and protecting billing endpoints so customers can always pay or upgrade.

## Scope & Modeling Assumptions (`W`)

- **Required input domain `D(x)`:** Every request state `x = (tier, usage_state, burst_available, endpoint_kind)` with:
  - `tier ∈ {"free", "pro", "enterprise"}`
  - `usage_state ∈ {"under_soft", "in_soft_warning", "at_hard_cap"}`
  - `burst_available ∈ {false, true}`
  - `endpoint_kind ∈ {"standard", "billing"}`
  - Subject to plan invariant: `tier == "free"` implies `burst_available == false` (Free-tier accounts do not receive burst credits).
- **Candidate behavior space `B`:** Every tuple `b = (action, warning_header, consume_burst)` with:
  - `action ∈ {"allow", "reject_429"}`
  - `warning_header ∈ {false, true}` (`X-Quota-Warning: true`)
  - `consume_burst ∈ {false, true}` (whether 1 burst credit is deducted)
- **W1 (Single-request evaluation):** Quota counters and burst credit balances do not change concurrently during evaluation of a single request.

## Specification Clauses (`R`)

- **R1 (Under soft limit):** When `usage_state == "under_soft"`, the gateway MUST `allow` the request, MUST NOT set `warning_header`, and MUST NOT consume a burst credit.
- **R2 (Soft warning band):** When `usage_state == "in_soft_warning"`, the gateway MUST `allow` the request, MUST set `warning_header = true`, and MUST NOT consume a burst credit.
- **R3 (Burst credit precondition):** The gateway MUST NOT set `consume_burst = true` unless `burst_available` is true and `action == "allow"`.
- **R4 (Hard cap rejection):** When `usage_state == "at_hard_cap"` and `consume_burst` is false, the gateway MUST return `reject_429` with `warning_header = false`.
- **R5 (Burst override at hard cap):** When `usage_state == "at_hard_cap"` and `burst_available` is true, the gateway MUST `allow` the request, set `consume_burst = true`, and set `warning_header = true`.
- **R6 (Billing endpoints never rate-limited):** Requests to `endpoint_kind == "billing"` MUST NEVER return `reject_429`.
- **R7 (No warning on rejection):** Whenever `action == "reject_429"`, `warning_header` MUST be `false`.

## Named Consumer / Observer (`O`)

- **Consumer:** Billing portal SPA and API usage metering pipeline.
- **Observation `O(x, b)`:** `(b.action, b.warning_header, b.consume_burst)` — whether the request succeeded or was rejected, whether the quota warning banner triggers, and whether a burst credit is billed.
