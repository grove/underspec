# Case 05: Multi-Layer RBAC, Resource Ownership, Team Deny & Break-Glass Policy

## Context

An enterprise authorization service evaluates requests by combining RBAC role grants, direct resource ownership, team-level explicit Deny policies, incident break-glass tokens, and account suspension status.

## Scope & Modeling Assumptions (`W`)

- **Required input domain `D(x)`:** Every authorization query `x = (action, role_allow, is_owner, team_deny, break_glass, is_suspended)` with:
  - `action ∈ {"read", "write", "export"}`
  - `role_allow ∈ {false, true}` (the caller's RBAC role grants `action`)
  - `is_owner ∈ {false, true}` (the caller owns the target resource)
  - `team_deny ∈ {false, true}` (an explicit team-level Deny policy matches)
  - `break_glass ∈ {false, true}` (the caller presents a valid incident break-glass token)
  - `is_suspended ∈ {false, true}` (the caller's account is currently suspended)
- **Candidate behavior space `B`:** Every pair `b = (decision, audit_alert)` with:
  - `decision ∈ {"permit", "deny"}`
  - `audit_alert ∈ {false, true}` (whether a high-severity SOC security alert is emitted)
- **W1 (Verified attributes):** All boolean attributes in `x` have already been cryptographically verified by the identity provider prior to policy evaluation.

## Specification Clauses (`R`)

- **R1 (Default deny):** If neither `role_allow` nor `is_owner` nor `break_glass` is true, `decision` MUST be `deny`.
- **R2 (Base grant):** If `is_suspended` is false, `team_deny` is false, and (`role_allow` or `is_owner` is true), `decision` MUST be `permit`.
- **R3 (Explicit team deny overrides normal grants):** If `team_deny` is true and `break_glass` is false, `decision` MUST be `deny` (even if `role_allow` or `is_owner` is true).
- **R4 (Suspended accounts cannot mutate or exfiltrate):** If `is_suspended` is true and `action ∈ {"write", "export"}`, `decision` MUST be `deny`.
- **R5 (Break-glass override):** If `break_glass` is true and `is_suspended` is false, `decision` MUST be `permit` (overriding `team_deny` and lack of `role_allow` or `is_owner`).
- **R6 (Break-glass auditing):** Whenever `decision == "permit"` and `break_glass` is true, `audit_alert` MUST be `true`. Whenever `break_glass` is false, `audit_alert` MUST be `false`.
- **R7 (Denied audit suppression on normal accounts):** Whenever `decision == "deny"` and `is_suspended` is false, `audit_alert` MUST be `false`.

## Named Consumer / Observer (`O`)

- **Consumer:** API enforcement gateway and SOC alerting pipeline.
- **Observation `O(x, b)`:** `(b.decision, b.audit_alert)` — whether access is permitted and whether the on-call security team is paged.
