# Case 06: Order Fulfillment Mini-Lifecycle

## Context

An order-management service processes sequential lifecycle commands (`pay`, `ship`, `cancel`, `refund`) on a single-item $100 order and tracks order status alongside warehouse inventory delta and net payment captured.

## Scope & Modeling Assumptions (`W`)

- **Required input domain `D(x)`:** Every 2-step command sequence `x = (cmd1, cmd2)` starting from initial state `s0 = (status="Created", inv_delta=0, net_charged=0)`, with:
  - `cmd1, cmd2 ∈ {"pay", "ship", "cancel", "refund"}`
- **Candidate behavior space `B`:** Every 2-step execution trace `b = (out1, state1, out2, state2)` where:
  - `out_i ∈ {"ok", "rejected"}`
  - `state_i = (status_i, inv_delta_i, net_charged_i)` with:
    - `status_i ∈ {"Created", "Paid", "Shipped", "Cancelled", "Refunded"}`
    - `inv_delta_i ∈ {-1, 0}` (`-1` means 1 warehouse unit is reserved or shipped; `0` means no unit is held)
    - `net_charged_i ∈ {0, 100}` (net dollars currently held from the customer)
- **W1 (Rejected commands are side-effect-free):** Whenever a command yields `"rejected"`, the resulting state MUST equal the previous state unchanged.
- **W2 (Single-order serialization):** Commands `cmd1` and `cmd2` execute sequentially with no concurrent modifications or external timeouts.

## Specification Clauses (`R`)

- **R1 (`pay` transition):** `pay` is accepted (`"ok"`) if and only if current status is `Created`; it transitions status to `Paid`, sets `inv_delta = -1` (reserving 1 unit), and sets `net_charged = 100`.
- **R2 (`ship` transition):** `ship` is accepted (`"ok"`) if and only if current status is `Paid`; it transitions status to `Shipped`, keeping `inv_delta = -1` and `net_charged = 100`.
- **R3 (`cancel` from `Created`):** `cancel` is accepted from `Created`, transitioning status to `Cancelled` with `inv_delta = 0` and `net_charged = 0`.
- **R4 (`cancel` from `Paid`):** `cancel` is accepted from `Paid`, transitioning status to `Cancelled` and restoring stock (`inv_delta = 0`).
- **R5 (`cancel` forbidden once shipped or terminal):** `cancel` MUST be `"rejected"` when current status is `Shipped`, `Cancelled`, or `Refunded`.
- **R6 (`refund` transition):** `refund` is accepted from `Paid` or `Shipped`, transitioning status to `Refunded` and setting `net_charged = 0`. From `Created` or `Refunded`, `refund` MUST be `"rejected"`.
- **R7 (Shipped stock is not restocked on refund):** When `refund` is accepted from `Shipped`, the item has already left the warehouse, so `inv_delta` remains `-1`.

## Named Consumer / Observer (`O`)

- **Consumer:** End-of-day warehouse and finance reconciliation job.
- **Observation `O(x, b)`:** `b.state2 = (status_2, inv_delta_2, net_charged_2)` — the final order status, net warehouse inventory delta, and net customer charge after both commands complete.
