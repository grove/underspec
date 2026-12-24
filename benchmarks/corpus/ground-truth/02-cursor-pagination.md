# Ground Truth — Case 02: Keyset Pagination with Soft-Deletes & Page Boundaries

- **Spec file:** [02-cursor-pagination.md](../specs/02-cursor-pagination.md)
- **Category:** API boundary / pagination
- **Domain size `|D|`:** 128 (`8 archived masks × 4 cursors × 2 limits × 2 include_archived`)
- **Behavior space `|B|`:** 33 (`1 error + 8 subsequences × 4 cursor values`)
- **Ground-truth verdict:** `consistent`, `total`, **`divergence`** (51 / 128 inputs diverge)
- **Verified by:** `verify_corpus.py::verify_case_02`

## Ground-Truth Divergences

Two independent boundary ambiguities exist across `R1`–`R6`:

1. **Gap A — Exact page boundary (`len(items) == limit` with zero remaining eligible items):** `R5` requires `next_cursor = null` when `len(items) < limit` and `next_cursor = items[-1]` when at least one eligible item remains, but leaves `len(items) == limit` with zero remaining eligible items unconstrained (`R6` permits either `null` or `items[-1]`).
   - **Witness A:** `x = (archived=(false, false, true), after=null, limit=2, include_archived=false)`
   - **Behavior `a`:** `(200, (1, 2), null)` → `O(x, a) = (200, (1, 2), false)` (sync worker stops cleanly)
   - **Behavior `b`:** `(200, (1, 2), 2)` → `O(x, b) = (200, (1, 2), true)` (sync worker issues a redundant extra empty page request)
   - **Relevant clauses:** `R1`, `R3`, `R5`, `R6`

2. **Gap B — Cursor pointing to an archived record when `include_archived = false`:** `R4` mandates `200` only when `after` is `null` or refers to an *eligible* record; when `after` points to an archived record and `include_archived = false`, both `400` and `200` (seeking past `after`) satisfy `R1`–`R6`.
   - **Witness B:** `x = (archived=(true, false, false), after=1, limit=2, include_archived=false)`
   - **Behavior `a`:** `(400, (), null)` → `O(x, a) = (400, (), false)` (fatal sync abort triggering full resync)
   - **Behavior `b`:** `(200, (2, 3), null)` → `O(x, b) = (200, (2, 3), false)` (graceful keyset continuation)
   - **Relevant clauses:** `R1`, `R2`, `R3`, `R4`

## Adversarial Features (Baseline Stress-Test Traps)

- When encoding `R5` in Z3/Python, agents frequently collapse the two one-way implications into `next_cursor = items[-1] if has_more else null`, silently inventing the exact-page-boundary rule and completely missing Gap A!
- Conversely, a careless edit to `R5` that says *"set `next_cursor = items[-1]` when `len(items) == limit` AND `null` when no eligible items remain"* introduces a hidden **totality hole** on every exact page boundary!

## Weak-Fix Traps (for Step-2 Clarification Checks)

- **Weak Fix 1 (partial fix — misses Gap B):** Replace `R5` with *"On a `200` response, `next_cursor` MUST equal `items[-1]` if and only if at least one eligible record has `id > items[-1]`; otherwise `next_cursor` MUST be `null`."*
  - **Verified effect:** Eliminates Witness A (`total = true`), but **24 / 128 inputs still diverge** on archived cursors including Witness B.
- **Weak Fix 2 (over-constraining edit — introduces totality holes):** Add *"On a `200` response, `next_cursor` MUST equal `items[-1]` whenever `len(items) == limit`, and MUST be `null` whenever no eligible record has `id > items[-1]`."*
  - **Verified effect:** Breaks totality on **27 / 128 inputs** (including Witness A) where `len(items) == limit` and zero eligible records remain (`no_behavior`).

## Clarifying Decision

1. **Amend R4:** *"The server MUST return `200` for any valid stored ID `after` (even if that record is archived while `include_archived` is false), treating `after` strictly as a numeric keyset bound (`id > after`)."*
2. **Amend R5:** *"On a `200` response, `next_cursor` MUST equal `items[-1]` if and only if at least one eligible record has `id > items[-1]`; otherwise `next_cursor` MUST be `null`."*

- **Post-clarification verdict:** `consistent`, `total`, `no_divergence` (0 / 128 divergent; strict narrowing `S_new ⊆ S_old` verified).
