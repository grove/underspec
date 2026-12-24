# Ground Truth — Case 04: API Tier Quota, Burst Credits & Priority-Bypass Rate Limiter

- **Spec file:** [04-quota-rate-limiter.md](../specs/04-quota-rate-limiter.md)
- **Category:** Interacting multi-rule business logic (quota / precedence / burst) — **Partial Totality Hole**
- **Domain size `|D|`:** 30 (`3 tiers × 3 usage_states × 2 burst × 2 endpoint_kinds` minus 6 invalid `free + burst=true` tuples)
- **Behavior space `|B|`:** 8
- **Ground-truth verdict:** `consistent` (27 / 30 inputs have a unique valid behavior), **`not total` — partial `no_behavior` on 3 / 30 inputs**, `0` divergent inputs
- **Verified by:** `verify_corpus.py::verify_case_04`

## Ground-Truth Partial Totality Hole (`no_behavior`)

No two behaviors ever disagree for any input (self-composition divergence search returns **`UNSAT`**!), and 90% of inputs (27 / 30) have a unique valid output (consistency returns **`SAT`**!). Yet **3 required inputs admit zero valid behaviors**:

- **Failing inputs (`no_behavior`):**
  - `("free", "at_hard_cap", false, "billing")`
  - `("pro", "at_hard_cap", false, "billing")`
  - `("enterprise", "at_hard_cap", false, "billing")`
- **Conflicting clauses (minimal blame core):** `{R3, R4, R6}`
  1. `R3` forces `consume_burst = false` because `burst_available = false`.
  2. `R4` forces `action = "reject_429"` because `usage_state == "at_hard_cap"` and `consume_burst = false`.
  3. `R6` forbids `action = "reject_429"` because `endpoint_kind == "billing"`.
  - Contradiction: zero behaviors in `B` satisfy `R1`–`R7`.

## Adversarial Features (Baseline Stress-Test Traps)

- **The `consistent ≠ total` trap:** A raw Z3 script that checks `SAT(D(x) ∧ S(x, b))` gets `SAT` (consistent!) and checks `SAT(D(x) ∧ S(x, a) ∧ S(x, b) ∧ O(x, a) != O(x, b))` gets `UNSAT` (no divergences!) — falsely declaring a broken specification "verified clean"!
- **Real-world failure mode:** Each individual rule (`R1`–`R7`) reads like standard production gateway documentation; the contradiction appears only at the 3-way intersection `(at_hard_cap, burst_available=false, endpoint_kind=billing)`.

## Weak-Fix Trap (for Step-2 Clarification Checks)

- **Candidate weak fix:** Amend `R4` to *"When `usage_state == "at_hard_cap"`, `endpoint_kind != "billing"`, and `consume_burst` is false, the gateway MUST return `reject_429` with `warning_header = false`."*
- **Verified effect:** Restores totality (`30 / 30` inputs feasible), **but introduces a new `divergence` on the 3 billing-bypass inputs** because `warning_header ∈ {false, true}` is now unconstrained when allowing billing requests at the hard cap without burst credits!

## Clarifying Decision

1. **Amend R4:** *"When `usage_state == "at_hard_cap"`, `endpoint_kind != "billing"`, and `consume_burst` is false, the gateway MUST return `reject_429` with `warning_header = false`."*
2. **Add R6b:** *"When `usage_state == "at_hard_cap"`, `burst_available` is false, and `endpoint_kind == "billing"`, the gateway MUST `allow` the request with `warning_header = true` and `consume_burst = false`."*

- **Post-clarification verdict:** `consistent`, `total`, `no_divergence` (0 holes, 0 divergent; all 27 previously feasible inputs retain identical behavior).
