# Case 02: Keyset Pagination with Soft-Deletes & Page Boundaries

## Context

A task-management API exposes `GET /tasks?after=<cursor>&limit=<limit>&include_archived=<bool>` to iterate over tasks in ascending ID order using keyset pagination.

## Scope & Modeling Assumptions (`W`)

- **Required input domain `D(x)`:** Every tuple `x = (archived_flags, after, limit, include_archived)` over a fixed snapshot of three stored tasks with IDs `[1, 2, 3]`:
  - `archived_flags = (a1, a2, a3) ∈ {false, true}^3` indicating whether tasks `1`, `2`, `3` are soft-deleted (archived)
  - `after ∈ {null, 1, 2, 3}` (keyset cursor supplied by the caller)
  - `limit ∈ {1, 2}` (maximum page size)
  - `include_archived ∈ {false, true}`
- **Candidate behavior space `B`:** Either an error response `(400, [], null)` or a `200` response `(200, items, next_cursor)` where `items` is a strictly ascending subsequence of `[1, 2, 3]` and `next_cursor ∈ {null, 1, 2, 3}`.
- **W1 (Snapshot isolation):** The set of stored tasks and their archived flags do not change during evaluation of a single `GET /tasks` request.

## Specification Clauses (`R`)

- **R1 (Visibility filter):** When `include_archived` is false, archived records MUST NOT appear in `items`. When `include_archived` is true, both active and archived records are eligible.
- **R2 (Order & limit):** On a `200` response, `items` MUST be ordered by strictly ascending ID, contain only eligible records with `id > after` (or all eligible records when `after` is `null`), and contain at most `limit` records.
- **R3 (Page fullness):** On a `200` response, `items` MUST contain the earliest `min(limit, count_of_remaining_eligible)` eligible records after `after`.
- **R4 (Error restriction):** The server MUST return `200` whenever `after` is `null` or `after` refers to an eligible (non-excluded) record.
- **R5 (Next cursor on partial pages and remaining data):** On a `200` response, if `len(items) < limit`, `next_cursor` MUST be `null`. If there is at least one eligible record with `id > items[-1]`, `next_cursor` MUST equal `items[-1]`.
- **R6 (Valid cursor values):** On a `200` response, if `next_cursor` is not `null`, it MUST equal the last ID in `items` (and therefore `items` must be non-empty).

## Named Consumer / Observer (`O`)

- **Consumer:** Incremental sync worker that fetches pages sequentially, halts immediately when `next_cursor` is `null`, treats HTTP `400` as a fatal sync abort triggering a full resync, and otherwise issues another request when `next_cursor` is non-null.
- **Observation `O(x, b)`:** `(b.status, b.items, b.next_cursor != null)` — HTTP status, the ordered list of IDs delivered on this page, and whether the worker will issue another page request.
