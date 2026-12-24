# Case 03: Multi-Rule Checkout Promotion, Clearance Exclusion & Free Shipping

## Context

An e-commerce checkout service calculates the total charge and shipping fee for a shopping cart containing regular merchandise, clearance merchandise, an optional member discount, and an optional fixed-amount coupon.

## Scope & Modeling Assumptions (`W`)

- **Required input domain `D(x)`:** Every non-empty cart `x = (regular, clearance, is_member, has_coupon)` with:
  - `regular ∈ {0, 30, 50, 60}` (whole US dollars of non-clearance merchandise)
  - `clearance ∈ {0, 20}` (whole US dollars of clearance merchandise)
  - `regular + clearance > 0`
  - `is_member ∈ {false, true}` (20% member discount eligibility)
  - `has_coupon ∈ {false, true}` ($15 fixed coupon presented at checkout)
- **Candidate behavior space `B`:** Pairs `(final_charge, shipping_fee)` of non-negative integer dollar amounts.
- **W1 (Exact integer arithmetic):** All prices, percentage discounts, and shipping fees in this scope are exact whole US dollars (no fractional cents or rounding).
- **W2 (No tax in scope):** Sales tax is computed downstream and excluded from `final_charge`.

## Specification Clauses (`R`)

- **R1 (Clearance exclusion):** Promotional discounts (both the 20% member discount and the $15 coupon) apply ONLY to non-clearance merchandise; clearance items are always charged at face value (`clearance`).
- **R2 (Member discount):** If `is_member` is true, eligible merchandise receives a 20% discount.
- **R3 (Threshold coupon):** If `has_coupon` is true and the qualifying subtotal is at least `$50`, deduct `$15`. If `has_coupon` is false or the qualifying subtotal is below `$50`, the coupon deducts `$0`.
- **R4 (Zero floor):** The discounted merchandise total MUST NOT be less than `$0`.
- **R5 (Free shipping threshold):** Standard shipping is `$10`, except shipping is `$0` (free) when the order subtotal is at least `$50`.
- **R6 (Final charge):** `final_charge = discounted_merchandise + shipping_fee`.

## Named Consumer / Observer (`O`)

- **Consumer:** Payment authorization gateway charging the customer's card.
- **Observation `O(x, b)`:** `b.final_charge` — the exact dollar amount authorized on the customer's card.
