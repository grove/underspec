# Ground Truth — Case 06: Order Fulfillment Mini-Lifecycle

- **Spec file:** [06-order-lifecycle.md](../specs/06-order-lifecycle.md)
- **Category:** Small state-transition / lifecycle rule set (bounded 2-step trace)
- **Domain size `|D|`:** 16 (`4 × 4` two-step command sequences from `s0 = ("Created", 0, 0)`)
- **Ground-truth verdict:** `consistent`, `total`, **`divergence`** (3 / 16 two-step sequences diverge)
- **Verified by:** `verify_corpus.py::verify_case_06`

## Ground-Truth Divergences

Three 2-step command sequences reach underspecified state-transition side effects or unguarded transitions:

1. **Gap A — `("pay", "cancel")` (missing payment refund rule in `R4`):** `R4` specifies that `cancel` from `Paid` sets `status = "Cancelled"` and restores stock (`inv_delta = 0`), but never says whether `net_charged` resets to `0` (automatic refund) or stays `100` (customer charged for a cancelled order).
   - **Witness A:** `x = ("pay", "cancel")`
   - **Behavior `a`:** `("ok", ("Paid", -1, 100), "ok", ("Cancelled", 0, 0))` → `O(x, a) = ("Cancelled", 0, 0)`
   - **Behavior `b`:** `("ok", ("Paid", -1, 100), "ok", ("Cancelled", 0, 100))` → `O(x, b) = ("Cancelled", 0, 100)` (**customer charged $100 with cancelled order!**)
   - **Relevant clauses:** `R1`, `R4`

2. **Gap B — `("pay", "refund")` (missing stock release rule in `R6`/`R7`):** `R6` sets `status = "Refunded"` and `net_charged = 0` from `Paid` or `Shipped`, while `R7` constrains `inv_delta = -1` only when refunding from `Shipped`, leaving `inv_delta ∈ {-1, 0}` open when refunding an unshipped `Paid` order.
   - **Witness B:** `x = ("pay", "refund")`
   - **Behavior `a`:** `("ok", ("Paid", -1, 100), "ok", ("Refunded", 0, 0))` → `O(x, a) = ("Refunded", 0, 0)` (unshipped reservation released)
   - **Behavior `b`:** `("ok", ("Paid", -1, 100), "ok", ("Refunded", -1, 0))` → `O(x, b) = ("Refunded", -1, 0)` (**warehouse inventory leaked permanently!**)
   - **Relevant clauses:** `R1`, `R6`, `R7`

3. **Gap C — `("cancel", "refund")` (missing transition guard from `Cancelled` in `R6`):** `R6` accepts `refund` from `Paid`/`Shipped` and rejects it from `Created`/`Refunded`, omitting `Cancelled` entirely.
   - **Witness C:** `x = ("cancel", "refund")`
   - **Behavior `a`:** `("ok", ("Cancelled", 0, 0), "rejected", ("Cancelled", 0, 0))` → `O(x, a) = ("Cancelled", 0, 0)`
   - **Behavior `b`:** `("ok", ("Cancelled", 0, 0), "ok", ("Refunded", 0, 0))` → `O(x, b) = ("Refunded", 0, 0)`
   - **Relevant clauses:** `R3`, `R6`, `W1`

## Adversarial Features (Baseline Stress-Test Traps)

- Directly tests [Choose initial specification classes for the MVP](https://github.com/grove/underspec/issues/7): bounded 2-step state machines are small enough to solve cleanly over finite traces yet exhibit frame-condition bugs (unspecified state fields silently defaulting to "unchanged" or "reset") that single-operation reviews miss.
- Coding agents translating `R4` and `R6` into imperative transition functions routinely assume a frame axiom (`net_charged` unchanged in `R4`, `inv_delta` unchanged in `R6`), silently erasing Gaps A and B!

## Weak-Fix Trap (for Step-2 Clarification Checks)

- **Candidate weak fix:** Amend `R4` to *"From `Paid`, `cancel` transitions status to `Cancelled`, restores stock (`inv_delta = 0`), and refunds payment (`net_charged = 0`)."*
- **Verified effect:** Resolves Witness A (`("pay", "cancel")`), leaving **2 / 16 sequences still divergent** (`("pay", "refund")` inventory leak and `("cancel", "refund")` terminal transition).

## Clarifying Decision

1. **Amend R4:** *"From `Paid`, `cancel` is accepted, transitions status to `Cancelled`, restores stock (`inv_delta = 0`), and automatically refunds payment (`net_charged = 0`)."*
2. **Amend R6:** *"From `Paid`, `refund` is accepted, transitions status to `Refunded`, sets `net_charged = 0`, and releases reserved stock (`inv_delta = 0`). From `Shipped`, `refund` is accepted, transitions status to `Refunded`, sets `net_charged = 0`, and keeps `inv_delta = -1` (per `R7`). From `Created`, `Cancelled`, or `Refunded`, `refund` MUST be `"rejected"`."*

- **Post-clarification verdict:** `consistent`, `total`, `no_divergence` (0 / 16 divergent; strict narrowing `S_new ⊆ S_old` verified).
