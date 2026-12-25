# Seven core primitives on Z3 via SMT-LIB 2 with decoupled witness replay

The working hypothesis paired Z3 with a bespoke exhaustive reference enumerator in the production path. Based on the [formal-representations survey](https://github.com/grove/underspec/issues/3), the [baseline Z3 stress test](https://github.com/grove/underspec/issues/8), and [ADR-0001](./0001-declarative-envelope-and-expression-layer.md), we will standardize on seven MVP computational primitives powered by **Z3** (`z3-solver`) via standard **SMT-LIB 2**, with **cvc5** strictly optional for `UNSAT` cross-checks, an O(1) pure-AST concrete witness evaluator decoupled from any enumerator, tiered totality solving with strict 3-valued verdicts, deterministic deletion-based minimal UNSAT cores, best-effort witness minimization, and honestly bounded divergence counting.

## Considered Options

- **Keep an exhaustive enumerator as a production backend**: Simple on tiny domains, but scales poorly and blurs solver vs. oracle responsibilities. It is retained strictly as a small-domain differential test oracle to verify SMT-LIB 2 lowering.
- **Require cvc5 alongside Z3 in the MVP**: Gives independent proof/UNSAT cross-checking out of the box, but adds packaging and CI footprint before single-solver MVP value is validated. Keeping SMT-LIB 2 as the lowering boundary preserves cvc5 as an opt-in secondary cross-check.
- **Rely on raw Z3 `unsat_core()`**: Zero extra solver calls, but baseline testing showed raw cores are non-minimal and non-deterministic (`02`, `04`, `08`). A deterministic deletion-based minimal UNSAT core (MUS) pass gives trustworthy, reproducible clause blame.
- **Non-SMT backends (Alloy 6, Quint/Apalache, MiniZinc, Dafny, Lean 4)**: Stronger for stateful traces, relational graphs, or deductive proofs, but wrong fit or excessive runtime footprint for bounded single-operation contracts. Deferred post-MVP.

## Consequences

- The MVP exposes exactly seven primitives: (1) vacuity/sanity checks (non-empty `D`, non-constant `O`), (2) consistency with minimal clause-blame core, (3) totality returning a counterexample hole plus blame core, (4) self-composed divergence search, (5) competing-reading comparison, (6) revision/narrowing check (`S_new` vs. `S_old` regressions, preserved totality, closed divergences), and (7) independent concrete witness replay.
- Totality (`∃∀` negated) runs in three tiers—direct per-input check for small `|D|`, grounded `∀b` expansion for small `|B|`, and bounded SMT quantifier solving (e.g., MBQI) under a hard timeout—always reporting strict 3-valued verdicts (`SAT`, `UNSAT`, `UNKNOWN` with reason/bounds). `UNKNOWN` is never treated as `UNSAT` or "clean".
- Every production `SAT` witness is replayed in O(1) outside the solver against the canonical typed JSON AST; witness minimization (Z3 `Optimize` or shrinking) is best-effort with fallback to the raw witness on timeout.
- Divergence counts are exact only when fully enumerated within a cap or small `|D|`; otherwise they are explicitly reported as lower bounds (`>= K`) so single-model or truncated runs never undercount silently.
