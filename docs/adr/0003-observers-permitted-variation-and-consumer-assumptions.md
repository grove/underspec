# Default identity observer, projection equivalence, first-class permitted variation, and consumer assumptions

To distinguish consequential **Divergence** from intentional implementation freedom without burdening greenfield authors or silently hiding bugs, we will: (1) auto-generate a default full-output identity **Observer** when none are declared, (2) restrict MVP **Observers** to pure projection expressions inducing **Observation Equivalence**, (3) model **Permitted Variation** as a first-class envelope declaration with clause provenance and visible reporting, (4) group and deterministically prioritize unpermitted divergences by root cause rather than heuristically suppressing them, and (5) support optional named **Consumer Assumptions** checked via entailment (`model ∧ ¬assumption`) with replayable counterexample **Witnesses**.

## Considered Options

- **Require hand-authored Observers upfront**: Prevents uncontextualized divergence reports, but creates heavy friction for greenfield specifications where no caller code or test suite exists yet.
- **Arbitrary binary equivalence predicates (`equiv(x, b1, b2)`)**: Supports non-transitive tolerances (e.g., `|b1 - b2| <= 1`), but risks accidental non-transitive relations and obscures concrete witness values (`obs(x, b1)` vs. `obs(x, b2)`). Deferred post-MVP.
- **Collapse Permitted Variation into Observer projections or finding-ID suppressions**: Loses clause provenance, breaks when different consumers care about different fields, and silently hides accepted freedom instead of keeping it auditable in the coverage ledger.
- **Heuristic auto-suppression of "low-value" fields**: Reduces noise upfront, but risks silently dropping divergences that future callers come to depend on.

## Consequences

- Greenfield **Formal Models** run divergence checks immediately with zero observer authoring via the default full-output identity **Observer** (`obs(x, b) = b`). Named **Observers** are added lazily to narrow what specific consumers distinguish.
- **Observation Equivalence** is always `obs(x, b1) == obs(x, b2)` under pure projection expressions, guaranteeing reflexivity, symmetry, and transitivity by construction and keeping witness diffs directly readable.
- **Permitted Variation** is declared explicitly with clause provenance and scope (target output field/expression or **Observer**), kept strictly separate from **Competing Readings** (unresolved ambiguity), and reported as *acknowledged/permitted* rather than disappearing silently.
- Unpermitted divergences are grouped by root cause (**Totality** hole, **Competing Reading** disagreement, primary outcome vs. secondary/metadata field, and active **Observer**) and ranked deterministically; lower-priority groups are summarized, never dropped.
- Optional **Consumer Assumptions** let authors and agents check whether the **Formal Model** actually guarantees properties callers rely on, reusing the existing Z3 backend ([ADR-0002](./0002-computational-primitives-and-solver-stack.md)) to produce independently replayable counterexample **Witnesses** when a compliant implementation could violate the assumption.
