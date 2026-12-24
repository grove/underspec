# Ground Truth — Case 05: Multi-Layer RBAC, Resource Ownership, Team Deny & Break-Glass Policy

- **Spec file:** [05-rbac-policy-eval.md](../specs/05-rbac-policy-eval.md)
- **Category:** Access-control / policy composition rules
- **Domain size `|D|`:** 96 (`3 actions × 2^5 boolean policy attributes`)
- **Behavior space `|B|`:** 4 (`2 decisions × 2 audit_alert`)
- **Ground-truth verdict:** `consistent`, `total`, **`divergence`** (27 / 96 inputs diverge)
- **Verified by:** `verify_corpus.py::verify_case_05`

## Ground-Truth Divergences

Two interacting policy gaps surface across the 96 combinations:

1. **Gap A — Suspended account performing `"read"` (and suspended + break-glass access):** `R4` denies suspended accounts on `"write"` and `"export"` only, while `R2` and `R5` both gate on `is_suspended == false`. Nothing decides `decision` when `is_suspended == true` and `action == "read"` (either with normal grants or with `break_glass = true`).
   - **Witness A:** `x = (action="read", role_allow=true, is_owner=false, team_deny=false, break_glass=false, is_suspended=true)`
   - **Behavior `a`:** `("permit", false)` → `O(x, a) = ("permit", false)`
   - **Behavior `b`:** `("deny", false)` → `O(x, b) = ("deny", false)`
   - **Relevant clauses:** `R1`, `R2`, `R4`, `R5`

2. **Gap B — SOC `audit_alert` when a suspended account presents a break-glass token (`is_suspended = true, break_glass = true`):** `R6` requires `audit_alert = true` only on `permit` with `break_glass`, and `R7` suppresses `audit_alert` on `deny` only when `is_suspended = false`. Thus even when `decision = "deny"` is forced (e.g., on `"write"` or `"export"`), `audit_alert` is unconstrained across all 24 `(is_suspended=true, break_glass=true)` inputs!
   - **Witness B:** `x = (action="write", role_allow=false, is_owner=false, team_deny=false, break_glass=true, is_suspended=true)`
   - **Behavior `a`:** `("deny", false)` → `O(x, a) = ("deny", false)` (SOC stays silent on suspended break-glass attempt)
   - **Behavior `b`:** `("deny", true)` → `O(x, b) = ("deny", true)` (SOC paged immediately)
   - **Relevant clauses:** `R4`, `R6`, `R7`

## Adversarial Features (Baseline Stress-Test Traps)

- With 6 input dimensions (96 combinations) and 7 interacting precedence clauses, manual case-splitting easily misses Gap B (`audit_alert` on denied suspended break-glass attempts) after spotting the more prominent Gap A (`suspended` on `"read"`).
- Coding agents also frequently invent an implicit `else: audit_alert = False` default in `R6`/`R7`, silently masking Gap B.

## Weak-Fix Trap (for Step-2 Clarification Checks)

- **Candidate weak fix:** Amend `R4` to *"If `is_suspended` is true, `decision` MUST be `deny` for all actions (including `read`), overriding `role_allow`, `is_owner`, and `break_glass`."*
- **Verified effect:** Resolves Witness A and all `decision` divergences (`total = true`), leaving **24 / 96 inputs still divergent** on `audit_alert` whenever `is_suspended = true` and `break_glass = true` (including Witness B).

## Clarifying Decision

1. **Amend R4:** *"If `is_suspended` is true, `decision` MUST be `deny` for all actions (including `read`), overriding `role_allow`, `is_owner`, and `break_glass`."*
2. **Amend R6 & R7:** *"Whenever `break_glass` is true and either `decision == "permit"` or `is_suspended` is true, `audit_alert` MUST be `true`; in all other cases `audit_alert` MUST be `false`."*

- **Post-clarification verdict:** `consistent`, `total`, `no_divergence` (0 / 96 divergent; strict narrowing `S_new ⊆ S_old` verified).
