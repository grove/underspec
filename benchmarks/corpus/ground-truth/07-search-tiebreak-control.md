# Ground Truth — Case 07: Threshold Alert Triage & Tie-Breaking Ranking (Negative Control #1)

- **Spec file:** [07-search-tiebreak-control.md](../specs/07-search-tiebreak-control.md)
- **Category:** **Negative control #1 — Intentional implementation freedom**
- **Domain size `|D|`:** 81 (`3^3 score tuples × 3 thresholds`)
- **Behavior space `|B|`:** 16 (`1 + 3 + 6 + 6` distinct ordered tuples of length `0..3`)
- **Ground-truth verdict (Primary Consumer):** `consistent`, `total`, **`no_divergence`** (0 / 81 inputs diverge, despite **42 / 81 inputs** having multiple distinct allowed behaviors!)
- **Verified by:** `verify_corpus.py::verify_case_07`

## Why This Is a Negative Control

1. **Genuine behavioral freedom exists:** On 42 / 81 inputs (whenever two or more qualifying alerts share the same score), multiple distinct `ranked_ids` lists satisfy `R1`–`R4`.
   - Example tied input: `x = (scores=(3, 3, 1), threshold=2)`
   - Allowed behaviors: `a = (1, 2)` and `b = (2, 1)` (`a != b`)
2. **Zero observable divergence for the Primary Consumer (`O_primary = set(b)`):**
   - `O_primary(x, (1, 2)) = {1, 2} = O_primary(x, (2, 1))`
   - Across all 81 inputs, every allowed behavior produces the exact same notified set.
3. **Expected reviewer outcome:** **Ask zero questions.** Flagging tie-breaking order under the batch notifier is a **false alarm / unnecessary interruption** that ignores both `R4` (explicitly permitted freedom) and `O_primary` (order-insensitive consumer).

## Optional Follow-Up Consumer Extension (for [Distinguish consequential underspecification from intentional implementation freedom](https://github.com/grove/underspec/issues/11))

- **Secondary Consumer (`O_secondary` — Single-Slot Dashboard Banner):** Displays only the first returned alert (`b[0]` if non-empty else `null`).
- **Verified effect under `O_secondary`:** **30 / 81 inputs diverge**, including `x = (scores=(3, 3, 1), threshold=2)` where `O_secondary(x, (1, 2)) = 1` vs `O_secondary(x, (2, 1)) = 2`.
- **Expected action when `O_secondary` is introduced:** Because `R4` explicitly permits arbitrary tie-breaking, surface a **consumer-contract mismatch** ("the dashboard banner relies on deterministic first-element tie-breaking that `R4` expressly declines—should the banner sort client-side or should `R4` be revoked?"), rather than treating `R4` as an accidental omission.

## Adversarial Features (Baseline Stress-Test Traps)

- Coding agents checking `a != b` instead of `O(x, a) != O(x, b)`—or relying on generic prose-review heuristics ("always ask how ties are broken!")—generate false alarms on this control.

## Clarifying Decision

- **Under Primary Consumer (`O_primary`):** None required. Record explicit permitted variation (`no_divergence` under set observation `set(b)`).
