# Case 07: Threshold Alert Triage & Tie-Breaking Ranking

## Context

An incident-triage service filters three candidate alerts (`id ∈ {1, 2, 3}`) against a minimum severity threshold and returns the qualifying alert IDs ordered by descending severity score.

## Scope & Modeling Assumptions (`W`)

- **Required input domain `D(x)`:** Every pair `x = (scores, threshold)` with:
  - `scores = (s1, s2, s3) ∈ {1, 2, 3}^3` (severity scores for alerts `1`, `2`, and `3`, where `3` is highest)
  - `threshold ∈ {1, 2, 3}` (minimum severity required for inclusion)
- **Candidate behavior space `B`:** Every ordered tuple `b = ranked_ids` of distinct IDs drawn from `{1, 2, 3}` (lengths `0` through `3`).
- **W1 (Static alert snapshot):** Alert scores do not change while the triage query runs.

## Specification Clauses (`R`)

- **R1 (Threshold inclusion):** `ranked_ids` MUST contain every alert ID `i ∈ {1, 2, 3}` with `scores[i] >= threshold`, and MUST NOT contain any alert ID with `scores[i] < threshold`.
- **R2 (No duplicates):** Each included alert ID MUST appear in `ranked_ids` exactly once.
- **R3 (Primary sort order):** `ranked_ids` MUST be sorted in non-increasing order of severity score: for every adjacent pair `(a, c)` in `ranked_ids`, `scores[a] >= scores[c]`.
- **R4 (Intentional tie-breaking freedom):** When two qualifying alerts have equal `score`, their relative order in `ranked_ids` is intentionally unspecified and may be chosen freely by the implementation.

## Named Consumer / Observer (`O`)

- **Consumer:** Asynchronous batch pager/email notifier that fans out one independent notification per returned alert ID.
- **Observation `O(x, b)`:** `set(b)` — the unordered set of alert IDs that receive a notification.
