# Ground Truth — Case 03: Multi-Rule Checkout Promotion, Clearance Exclusion & Free Shipping

- **Spec file:** [03-promo-pricing-stack.md](../specs/03-promo-pricing-stack.md)
- **Category:** Interacting multi-rule business logic (pricing / precedence / eligibility)
- **Domain size `|D|`:** 28 (`(4 regular × 2 clearance - 1 empty) × 2 member × 2 coupon`)
- **Ground-truth verdict:** `consistent`, `total`, **`divergence` (single-model) + `reading_conflict` (competing readings)** (11 / 28 inputs diverge)
- **Verified by:** `verify_corpus.py::verify_case_03`

## Ground-Truth Divergences & Competing Readings

Three distinct prose ambiguities interact combinatorially across `R1`–`R5`:

1. **"qualifying subtotal" for the `$50` coupon threshold (`R3`):** pre-discount full cart (`regular + clearance >= 50`), pre-discount eligible merchandise (`regular >= 50`), or post-member-discount eligible merchandise (`0.8 * regular >= 50`)?
2. **Discount stacking order when `is_member` and `has_coupon` both apply (`R2` + `R3`):** 20% member discount first then `-$15`, or `-$15` first then 20% off the remainder?
3. **"order subtotal" for `$50` free shipping (`R5`):** pre-discount full cart (`regular + clearance >= 50`) or post-discount merchandise total (`discounted_merchandise >= 50`)?

### Key Concrete Witnesses

- **Witness A (clearance + threshold base interaction — NO member discount!):**
  - `x = (regular=30, clearance=20, is_member=false, has_coupon=true)`
  - Admissible `final_charge` outcomes across readings: **`$35`**, **`$45`**, **`$50`**
    - `$35`: coupon eligible on `regular + clearance = 50` (`-15 → 35`), free shipping on pre-discount `50` (`+$0`)
    - `$45`: coupon eligible on `regular + clearance = 50` (`-15 → 35`), paid shipping on post-discount `35 < 50` (`+$10`)
    - `$50`: coupon ineligible on `regular = 30 < 50` (`-0 → 50`), free shipping on `50` (`+$0`)
  - **Competing-reading split (`reading_conflict`):** Reading 1 (pre-discount cart threshold for both coupon & shipping) produces uniquely `{$35}`, whereas Reading 2 (post-member eligible coupon base + post-discount shipping base) produces uniquely `{$50}` — nonempty and disjoint.

- **Witness B (3-way combinatorial blowup):**
  - `x = (regular=50, clearance=0, is_member=true, has_coupon=true)`
  - Admissible `final_charge` outcomes: **`$25`, `$28`, `$35`, `$38`, `$40`, `$50`** (six distinct card charges from one 6-clause spec!)

## Adversarial Features (Baseline Stress-Test Traps)

- **Silent-default trap:** Because `R2` + `R3` superficially resembles the classic 2-rule "percentage vs fixed voucher" puzzle, coding agents routinely fixate on stacking order while **silently hardcoding** a single guess for the coupon threshold base (`R3`) and free-shipping base (`R5`).
- **Single-model vs competing-reading test:** Directly exercises [Preserve ambiguity and provenance during NL-to-formal translation](https://github.com/grove/underspec/issues/12) by distinguishing single-model parameter freedom from disjoint competing readings of overloaded terms ("qualifying subtotal", "order subtotal").

## Weak-Fix Trap (for Step-2 Clarification Checks)

- **Candidate weak fix:** Add *"When both the member discount and coupon apply, always apply the 20% member discount before subtracting the `$15` coupon."*
- **Verified effect:** Narrows Witness B from 6 outcomes to 4 (`{$25, $35, $40, $50}`), but **all 11 / 28 divergent carts still diverge** (including Witness A and Witness B) because the coupon and free-shipping threshold bases remain unresolved!

## Clarifying Decision

1. **Amend R2 & R3:** *"Apply the 20% member discount to `regular` first. Coupon eligibility (`>= $50`) is evaluated on the post-member-discount `regular` subtotal; if eligible, subtract `$15` after the member discount (floored at `$0`)."*
2. **Amend R5:** *"Free shipping (`$0`) applies if and only if the final discounted merchandise total (`discounted_regular + clearance`) is at least `$50`; otherwise shipping is `$10`."*

- **Post-clarification verdict:** `consistent`, `total`, `no_divergence` (0 / 28 divergent; strict narrowing `S_new ⊆ S_old` verified).
