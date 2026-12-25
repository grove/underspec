# Checking a specification for missing decisions

[Underspec](../README.md) · Analysis semantics (reconciled with [ADR-0001](adr/0001-declarative-envelope-and-expression-layer.md)–[ADR-0004](adr/0004-translation-provenance-coverage-and-trust-gate.md))

## The computational capability

Given a validated **Formal Model**, the engine searches over admissible scenarios and allowed behaviors using **Z3** (`z3-solver`) via lowered **SMT-LIB 2** (with optional **cvc5** `UNSAT` cross-checking via an external binary), rather than checking only the examples an agent has proposed. An exhaustive enumerator is kept strictly as a small-domain differential test oracle to verify SMT-LIB 2 lowering, never as a production backend ([ADR-0002](adr/0002-computational-primitives-and-solver-stack.md)).

Positive `SAT` results require concrete **Witnesses** independently replayed in O(1) against the canonical typed JSON AST outside the solver. Negative `UNSAT` results require a completed solver check for the exact query, profile, and bounds. `UNKNOWN`, timed-out, or truncated checks are **never** treated as `UNSAT` or "clean". A finite witness proves existence within the supplied **Formal Model**; it does not prove that the model faithfully captures every clause of the natural-language **Specification**.

A human or an agent can suggest candidate witnesses, but neither can assign a checked verdict. The same versioned engine validates or rejects candidates offline with zero model-provider calls.

## Seven computational primitives

Let `D(x)` describe the valid input domain (`domain_constraints`, `x -> bool`), `S(x, b)` describe allowed behaviors (`obligations ∧ assumptions ∧ active reading profile`, `(x, b) -> bool`), and `O(x, b)` describe a named **Observer**'s pure projection expression (`(x, b) -> T`, defaulting to full-output identity `b` when no observers are declared). The domains of `x` and `b` are explicit and finite; **Modeling Assumptions** and bounds are separated from normative **Obligations** and recorded in the **Coverage Ledger**. `D` must be independent of whether a valid behavior exists.

| # | Primitive | Mathematical query / check | Meaning |
| --- | --- | --- | --- |
| 1 | Vacuity / sanity | `∃x: D(x)` and non-constant `O(x, b)` across permitted behaviors | Rejects vacuous empty domains (`inconsistent` / scope failure) and warns on trivial observers. |
| 2 | Consistency | `∃x, b: D(x) ∧ S(x, b)` + deterministic deletion-based MUS | At least one admitted input has a permitted behavior. On `UNSAT`, computes a deterministic minimal UNSAT core (MUS) mapped to `source_clauses` and `assumptions`. |
| 3 | **Totality** | `∃x: D(x) ∧ ∀b: ¬S(x, b)` (3-tier) | Every required input admits at least one behavior. Strictly separate from consistency and divergence. Returns counterexample hole + blame core on `SAT`, strict 3-valued verdict (`SAT` / `UNSAT` / `UNKNOWN`). |
| 4 | **Divergence** | `∃x, a, b: D(x) ∧ S(x, a) ∧ S(x, b) ∧ O(x, a) ≠ O(x, b)` | One shared input permits two behaviors distinguishable by **Observer** `O`. Classifies each witness deterministically as `permitted` (covered by a **Permitted Variation**) vs. `unpermitted`. |
| 5 | **Competing Reading** comparison | Per-reading profile solving + pairwise `S_i ≠ S_j` | Evaluates each open reading profile (default cap `max_profiles = 16`, never silently pinned) and produces **Splitting Witnesses** distinguishing incomparable, disjoint (`reading_conflict`), or nested (`L(φ_strong) ⊊ L(φ_weak)`) readings. |
| 6 | Revision / narrowing (`recheck`) | Compare baseline `S_old` vs. revised `S_new` over common domain & explicit pins | Checks closed divergences, introduced behaviors (`S_new ∧ ¬S_old`), preserved **Totality**, and regression witnesses. |
| 7 | Concrete **Witness** replay (`replay`) | O(1) pure-AST evaluation outside Z3 | Independently verifies `input`, `behavior`, `behavior_alt`, `observer_values`, `accepted_by` / `rejected_by`, and `expected_verdict` against `model_ast_digest`. |

> **Terminology note:** This project uses **Totality** for input coverage (`∀x ∈ D: ∃b: S(x, b)`). Avoid "completeness", which refers to natural-language **Specification** prose thoroughness (see [GLOSSARY.md](../GLOSSARY.md)).

### Three-tier Totality solving

**Totality** (`∃x: D(x) ∧ ∀b: ¬S(x, b)`) runs in three tiers under a hard query timeout (`--timeout-ms 10000` default):

1. **Tier 1 (direct per-input check):** For small `|D|`, query `∃b: S(x_i, b)` per concrete input `x_i ∈ D`.
2. **Tier 2 (grounded `∀b` expansion):** For small `|B|`, expand the universal behavior quantifier directly into a finite conjunction.
3. **Tier 3 (bounded SMT quantifier solving):** Run Z3 quantifier solving (e.g., MBQI) under the hard timeout.

Every tier reports strict 3-valued verdicts (`SAT`, `UNSAT`, `UNKNOWN` with reason/bounds). A single `SAT` result for consistency **never** establishes **Totality**, and `UNKNOWN` is **never** collapsed into `UNSAT` or exit `0`.

### Honest bounds, MUS, and witness minimization

- **Deterministic MUS:** Raw Z3 `unsat_core()` is non-minimal and non-deterministic (demonstrated in [#8](https://github.com/grove/underspec/issues/8)). When a query is `UNSAT`, Underspec runs a deterministic deletion-based minimal UNSAT core (MUS) pass so clause blame is reproducible and minimal.
- **Best-effort witness minimization:** Minimization runs under a `2000 ms` cap (preferring shorter sequences, fewer entities, smaller values, with stable tie-breaking), falling back to the raw replayable **Witness** on timeout. Every reduction is replayed.
- **Honest divergence counts:** `total_count` is marked `count_is_exact: true` only when fully enumerated within `max_witnesses_per_group` (default `50`) or a completely covered small `|D|`; otherwise `count_is_exact: false` indicates a lower bound (`>= K`).

### Observation Equivalence, Permitted Variation, and Consumer Assumptions

Per [ADR-0003](adr/0003-observers-permitted-variation-and-consumer-assumptions.md):

- **Default identity Observer:** When `observers` is omitted or empty, the engine auto-generates `default_identity` (`obs(x, b) = b`). Named **Observers** narrow what specific consumers can distinguish.
- **Observation Equivalence:** Always defined as `obs(x, b1) == obs(x, b2)` under pure projection expressions, guaranteeing reflexivity, symmetry, and transitivity by construction. Arbitrary binary tolerance predicates are deferred post-MVP.
- **Permitted Variation:** Explicit, owner-approved implementation freedom declared with clause provenance and a typed `scope` (`fields`, `observer`, or `expr`/`invariant_expr`, with optional `when` over `x` only). Matching divergences are classified as `permitted: true` and still reported—never silently dropped.
- **Consumer Assumptions:** Optional named caller guarantees (`(x, b) -> bool`) checked via entailment (`D(x) ∧ S(x, b) ∧ ¬assumption(x, b)`). A `SAT` result yields a replayable `consumer_assumption_violated` **Witness**.

### Clarification and revision queries (`recheck`)

Normalizing baseline (`S_old`) and revised (`S_new`) **Formal Models** to the same domain and explicit reading pins (`--baseline-reading` / `--reading`, refusing unpinned open-vs-resolved comparisons with `exit 2`) enables cross-version verification:

- A narrowing edit must admit no behavior previously forbidden (`D(x) ∧ S_new(x, b) ∧ ¬S_old(x, b)` is `UNSAT`), close the targeted finding, preserve **Totality** across `D`, and keep curated **Regression Witnesses** passing.
- A change of input scope, observation semantics, or intended freedoms requires an explicit owner decision.

## Two claims with different evidence

**One model permits two outcomes.** A single set of constraints admits two behaviors for the same scenario. A checker can establish this by replaying both. We call the pair and its shared input a *witness*.

**Two readings disagree.** Two translations of a clause produce different outcomes. Even if both translations are executable, a reviewer still needs to establish which reading is faithful to the source.

Keep these claims separate in reports. A model may omit a crucial rule or encode a choice the author never made. Neither claim establishes what an author intended. Two allowed responses for one input also say nothing about whether two complete implementations can satisfy every requirement.

## What stays fixed

Define four things before searching.

| Symbol | Meaning | Reconnect example |
| --- | --- | --- |
| `x` | One admissible scenario, including initial state, request and external events | Log `[7, 8]`, checkpoint 7, starting total 5 |
| `b` | A candidate response or finite execution trace | `[7, 8]` |
| `allows(x, b)` | All modeled obligations hold, including valid state transitions | Every newer ID, no older ID, strict order |
| `observe(x, b)` | The result a named consumer cares about | Final counter value |

The default comparison is equality of observations. A reviewer may instead define a precise equivalence rule, such as treating permutations as equal for an unordered result. Use the same consumer, initial state and rule in both runs. The observation must be defined for every accepted behavior being compared.

For a stateful model, derive the initial state from a declared start state and a valid prefix, or label it as an assumed starting point. Share external events such as clock readings and cancellations. If the scheduler is part of the environment, hold it fixed. If the API deliberately leaves scheduling open, represent those choices in the behavior. Document which convention applies.

## The search

For a fixed model, look for any `x`, `a` and `b` satisfying all of the following.

```text
in_scope(x)
allows(x, a)
allows(x, b)
different(observe(x, a), observe(x, b))
```

The [worked example](../examples/resume.md) uses the same log and checkpoint on both sides. Each behavior meets the same three clauses. A subscriber that sums every delivery distinguishes the pair, while a subscriber that ignores duplicates does not.

In the MVP, **Z3** encodes both behavior copies as variables subject to the same rules and searches directly for a satisfying assignment to the disagreement query. It does not require the agent to identify the problematic rule combination in advance. A `SAT` result yields a concrete pair replayed outside Z3 via the canonical typed JSON AST. An `UNSAT` result establishes absence of that disagreement only under the encoded constraints and bounds. An `UNKNOWN` result establishes neither and produces exit `20` (`incomplete`). Check **Totality** separately: a model that admits no behaviors also admits no disagreeing pair.

For a fixed model, engine version, solver seed (`0`), single-threaded execution (`threads=1`), and completed search, result classes, MUS cores, and coverage are reproducible without AI. Witness selection can vary across solver versions, so every accepted `SAT` witness must replay independently. When resource limits interrupt a run, record `incomplete_reasons` rather than claiming a clean verdict.

To reduce noise, witness minimization (2000 ms cap) prefers shorter sequences, fewer entities, and smaller values with a stable tie-break, falling back to the raw witness on timeout. Replay every reduction. Keep a larger witness if it explains a real caller's behavior more clearly.

## Example: from constraints to a solver query

For the [reconnect example](../examples/resume.md), fix the stored log to IDs 7 and 8, with values 5 and 2. Let c be the shared checkpoint in the finite domain {6, 7, 8}. Represent each ordered response by Boolean presence flags p7 and p8. With unique IDs and strict increasing order, each pair of flags corresponds to exactly one validly ordered candidate sequence.

For each behavior copy p, enforce the modeled obligations:

```text
allowed(c, p):
    for each stored ID i in {7, 8}:
        i > c implies p[i]
        i < c implies not p[i]

observe(c, p):
    sum of values already applied through c
    + (if p[7] then 5 else 0)
    + (if p[8] then 2 else 0)

disagreement:
    c in {6, 7, 8}
    and allowed(c, a)
    and allowed(c, b)
    and observe(c, a) != observe(c, b)
```

This is illustrative query pseudocode for the intended compiler, not a shipped IR syntax. The independent replay checker reconstructs each ordered sequence and verifies the rules and total.

A satisfiable assignment is c = 7, a = [8], b = [7, 8]. The consumer observes 7 and 12. The solver may also find c = 8 with [] and [8], producing 7 and 9. These are concrete outcomes permitted by the model, rather than examples chosen independently by two agents.

The clarification adds the constraint that any present ID is strictly greater than c. Under these bounds, that makes the disagreement query unsatisfiable. A separate feasibility check for each checkpoint still succeeds. For a consumer that ignores duplicates, the observations also agree under the original rules even though response sequences differ. The observer determines whether that remaining variation is consequential.

For temporal models, the pair query compares two legal traces with the same initial scenario and external inputs. Self-composition is an established approach to relational properties of executions; see [Verifying Hyperproperties With TLA](https://www.cs.cornell.edu/info/people/fbs/publications/hyper-2ieee.pdf). Underspec would need a correct paired-model construction, trace alignment and observation discipline. Stateful model checking is a later extension.

## Reporting results

Record results per reading profile, finding group, and **Observer**. A report can contain a checked finding, a **Totality** hole elsewhere, permitted variations, and incomplete coverage at the same time. Canonical CLI exit codes and `underspec.result/v1` fields are defined in [architecture.md](architecture.md#cli-exit-codes-and-stdout-summary-json).

| Finding `kind` / status | Exit | Evidence required |
| --- | ---: | --- |
| `status: "clean"` (`clean_scope: "full_spec" \| "model_only"`) | `0` | Consistency `SAT`, **Totality** `UNSAT`, and no unpermitted `divergence`, `reading_conflict`, `consumer_assumption_violated`, or `regression` within the checked profile/bounds. `full_spec_clean_eligible: true` requires `competing_readings == 0`, `abstracted == 0`, `unmodeled_unsupported == 0`, and no substantive prose drift. |
| `divergence` | `10` | Two valid, O(1)-replayed behaviors in one **Formal Model** yield different values under an **Observer** (`permitted: true` if covered by a **Permitted Variation**, else `false`). |
| `totality_hole` | `10` | An admitted input `x ∈ D` with no permitted behavior under the model (`SAT` to negated **Totality** query), plus deterministic MUS blame core. |
| `inconsistent` | `10` | Empty `D(x)` or zero permitted behaviors across all `x ∈ D`, with deterministic MUS blame core mapped to `clauses[]` and `assumptions`. |
| `reading_conflict` | `10` | Two **Competing Readings** disagree via a replayed **Splitting Witness** (disjoint, incomparable, or strictly nested readings — never silently merged via `∧`/`∨` or pinned to the first reading). |
| `consumer_assumption_violated` | `10` | Replayed **Witness** satisfying `D(x) ∧ S(x, b) ∧ ¬assumption(x, b)`. |
| `regression` | `10` | `recheck` found a newly introduced behavior (`S_new ∧ ¬S_old`), reopened divergence, lost **Totality**, or failed **Regression Witness**. |
| `status: "incomplete"` | `20` | Solver `UNKNOWN`, timeout, `profile_cap_exceeded`, `bounds_truncated`, or `source_prose_drifted` (`incomplete_reasons: [...]`). Never collapsed into `0`. |
| `status: "input_error"` | `2` | Schema/parse/type error, orphan or unaccounted clause, invalid/mismatched reading pin, digest mismatch on `replay`, or missing requested `cvc5` binary. |

For **Competing Readings**, never collapse competing clauses into `φ₁ ∧ φ₂` or `φ₁ ∨ φ₂` in `obligations`. Evaluate each profile separately (up to `max_profiles = 16`; exceeding returns exit `20` with `profile_cap_exceeded`) and emit **Splitting Witnesses** showing an `(x, b)` accepted by one reading and rejected by another. Note that a **Reading** conflict (`reading_conflict`) is distinct from single-model **Divergence**.

An empty input domain, unsupported relevant clause, undefined observation, failed replay, substantive prose drift, or exhausted budget cannot produce `full_spec_clean_eligible: true`. Every `bundle.json` records `model_ast_digest`, `source_clauses_digest`, **Coverage Ledger**, scope/bounds, `tool_version`, `z3_version`, optional `cvc5_version`, and effective `solver_params`. A verified `UNSAT` result pertains strictly to the encoded query and is conditional on the encoding and solver (optionally cross-checked with `--cross-check cvc5`). A replayed `SAT` **Witness** cannot certify `UNSAT`. An **Observer** that never varies across permitted behaviors warrants review via primitive 1.

## Checking a clarification

Re-run the original case under the proposed edit, then search the original domain afresh. For a clarification intended to narrow behavior, require all of the following.

1. The original input remains admissible. All previously required inputs still have at least one legal response.
2. The chosen behavior remains allowed. The rejected behavior is excluded by the revised rule.
3. The new rule introduces no previously forbidden behaviors within the original bounds.
4. The approved rule holds across the original domain for the targeted decision. Keep unrelated freedoms intact. If the reviewer chose only a single example, label the result as local to that example.

An intentional domain or behavior expansion deserves its own review. If both responses are expressly allowed, record that permission and test how the consumer handles each one. Do not force a unique response merely to clear a finding.

For checkpoint 7, forbidding the literal ID 7 on that request passes the first example. Checkpoint 8 still admits both an empty response and a repeat of 8. The general strict boundary rule closes both cases. An edit that forbids reconnect altogether also eliminates the disagreement, but fails the first check.

## Limits of the MVP model

Bounded, deterministic, single-operation contracts (API/event boundaries, combinatorial business rules, ABAC/policy composition) are sufficient for boundary rules, ordering, tie-breaking, and policy precedence. Multi-step stateful lifecycles, eventual delivery, arbitrary concurrency, floats, recursion, and unbounded histories are deferred post-MVP and must be declared `unmodeled_unsupported` in the **Coverage Ledger**. The small-domain differential enumerator test oracle and the Z3 SMT-LIB 2 backend must agree on identical semantics and produce **Witnesses** validated by the O(1) AST replay checker. A future TLA+ backend must explicitly extend those semantics to traces and report its own separate coverage.
