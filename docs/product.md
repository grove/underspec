# Product design

[Underspec](../README.md) · Product contract (reconciled with [ADR-0001](adr/0001-declarative-envelope-and-expression-layer.md)–[ADR-0008](adr/0008-runtime-stack-packaging-and-solver-distribution.md))

## The review we want

A maintainer opens a pull request changing a contract. A coding agent will implement it once the team agrees on the behavior. Before then, the maintainer wants to know **which decisions two careful implementers could make differently, and who would notice**.

The unit of review is a decision. Ten examples exposing the same missing boundary rule should lead to one question. If the author answers it, the next reviewer should be able to see exactly what changed and why.

The immediate user is a coding agent preparing to implement a Markdown specification. The human user is the specification author or maintainer responsible for the decisions. API contracts, event-stream boundaries and bounded business rules (pricing, eligibility, tie-breaking) are the initial target. A good starting case fits one operation, a short history and an outcome a reviewer can describe in a sentence. Questions about taste, architecture or the quality of prose fall outside this scope.

## Route by the intended claim

<!-- shipped-status:start -->
`validate`, `replay`, `check`, `recheck`, `inspect`, `refute`, `compare`, `lookup`, and `fixture` are shipped. The first four remain the stable Ratified Contract workflow and the others add focused evidence utilities. The broader engineering-outcome claim remains unsettled until Stage 3 passes.
<!-- shipped-status:end -->

Select an operation from the claim to be made, not from the artifact that happens to exist.

| Intended claim | Route | Allowed report |
| --- | --- | --- |
| Equivalence, refinement, overlap, or disjointness of compatible pinned subjects | `compare` | Preserve each subject's mode/authority; any Probe involvement remains scoped Probe evidence |
| Disprove one named candidate hypothesis | `refute` on an `underspec.probe/v1` target | A counterexample refutes the named assertion in scope; exit `0` is only scoped non-refutation |
| Bounded Totality or conflict-core question | `inspect` (`totality` on a Probe, `mus` on an explicitly pinned Probe or Formal Model) | “No hole/core found in the declared scope,” never clean or full-Specification clean |
| Specification faithfulness, approved revisions, CI, or regression status | `validate`, `check`, `recheck`, and independent `replay` under the Ratified Contract workflow | Durable checked status only after fresh evidence, Model Trust Gate review, and owner approval |
| Rediscover prior records | `lookup` | Fresh pointer matches by default; zero matches do not prove absence, and the index is not authority |
| Reuse a supported, replay-verified concrete Witness in a test stack | `fixture export`, then `fixture validate` | Evidence-neutral, exactly lineaged scenario; no implicit normative answer |
| Question unsupported by these operations | Ordinary tools or direct Python/Z3 | **Ad-hoc** result with explicit provenance and scope; never checked, Ratified, owner-approved, or automatic regression authority |

Bounded reversible questions belong to an **Exploratory Probe** unless the claim requests Specification faithfulness, an approved revision, owner approval, durable status, or a full-Specification conclusion. Probe, Contract, and mixed authority must be visible in every result. A Probe can never pin owner authority or ratify a comparison side.

## Fresh Probe-to-Ratified-Contract promotion

Promotion is a one-way materialization, never an in-place mode change:

1. Use the Probe question and source evidence to materialize a new or updated `underspec.model/v1` Formal Model.
2. Complete the clause inventory and five-bucket Coverage Ledger; separate Obligations from Modeling Assumptions.
3. Regenerate candidate and sanity Witnesses; do not copy a Probe result as Contract verification.
4. Run `validate`, `check`, and independent `replay` on the fresh materialization.
5. Complete Model Trust Gate review and owner approval; only then may the owner finalize decisions, pins, and the Baseline.

Retain the Probe only as an audit link. It contributes no inherited verdict, Witness, digest-based verification, or approval. If the owner has not approved the fresh Contract, the original finding remains Probe evidence.

### Default two-checkpoint workflow before implementation

1. **Clause inventory & ambiguity-preserving translation:** The agent invokes the compact `skills/underspec/SKILL.md` on selected source files, builds a pre-formalization clause inventory (`clauses[]` with verbatim excerpts, line spans, and SHA-256 digests), separates normative **Obligations** from **Modeling Assumptions**, declares **Permitted Variations**, **Observers** (defaulting to full-output identity when omitted), and optional **Consumer Assumptions**, and runs a two-pass extraction to capture **Competing Readings** explicitly without silent defaults.
2. **Validate & check:** The agent writes `.underspec/<model_id>/model.json` (`underspec.model/v1`) and runs `underspec validate` and `underspec check --out .underspec/out/<model_id>`. The engine emits a compact `underspec.result/v1` JSON summary to stdout and full evidence + `trust_gate.md` to disk. Agent-only findings remain hypotheses, not checked findings.
3. **Checkpoint 1 — Model Trust Gate:** Before treating any verdict as owner-reviewed, present the four zero-solver-syntax artifacts from `trust_gate.md`: (1) Coverage & Assumption Card (5-bucket non-collapsible **Coverage Ledger**), (2) Clause Provenance Table with deterministic template-English renderings, (3) Sanity **Witness** Pack (admitted, boundary-forbidden, and **Splitting Witnesses**), and (4) minimal unsatisfiable conflict core mapped to verbatim clauses/assumptions when `inconsistent` occurs. Agents draft artifacts but cannot approve this gate.
4. **Checkpoint 2 — Clarification & revision verification:** Group unpermitted findings by root cause into at most three prioritized questions. The owner records explicit dispositions in the separate CODEOWNERS-protectable `.underspec/<model_id>/decisions.json` ledger (`clarify_prose`, `pin_reading`, `declare_permitted_variation`, `accept_assumption`, `reject_assumption`, or `mark_out_of_scope`), promotes curated **Regression Witnesses** to `witnesses/*.json`, and updates `baseline.json` upon approval. The agent updates the **Specification** / **Formal Model** and runs `underspec recheck` over the original domain to catch weak fixes, regressions, or lost **Totality**.
5. **Begin implementation & zero-LLM CI:** On later revisions, CI runs `validate` → `replay` → `check --decisions` → `recheck` offline with zero model calls. Substantive prose drift exits `20` (`incomplete`) with `source_prose_drifted` rather than silently reusing stale interpretations.

When a supported Probe/Contract operation cannot express the question, ordinary tools and direct Python/Z3 remain usable as **ad-hoc fallback**. Label the result with explicit provenance, scope, and tool version; do not call it Underspec checked, Ratified, owner-approved, or regression evidence without fresh Contract promotion. The product ships as a local Python CLI (`uvx` / `uv run`) and single-source `SKILL.md` — no MCP server, embedded LLM SDK, hosted service, IDE extension, or UI.

## Why this warrants a tool

A well-prompted coding agent is the baseline, including an agent that can write and execute custom analyses. Underspec's defensible capability is a general search and replay engine that can be applied to new specifications without the agent implementing a new checker for every case.

Every feature must advance at least one of these goals.

- Find consequential combinations that an agent's reasoning and selected tests overlook, by searching a declared space of allowed behavior.
- Provide checkable evidence for each claim, including the scope of any complete search and explicit unknowns for incomplete checks.
- Check the effect of a clarification over more than the example that motivated it.
- Preserve versioned, executable decisions that can be rerun locally or in CI with no further model calls.

An agent may suggest a question before a model is available. Label it as an unverified hypothesis. A checked Contract finding requires an actual result from the fixed engine plus fresh Contract evidence and owner-governed trust-gate status; a Probe result remains scoped evidence. Agent-generated prose, a second agent agreeing or a passing bespoke test is insufficient on its own. A useful question can still be valuable when no formal model is available, but it must not acquire a verification status.

Human attention is the scarce resource. The product must improve the number of consequential decisions settled per unit of review effort, rather than simply generating more questions. We will test this against a strong agent baseline before investing in broader language support, additional backends or UI polish. If the engine adds no material value beyond a reusable skill, reconsider the standalone product.

## The product layer around mathematical verification

The engine runs on **Z3** (`z3-solver`) via lowered **SMT-LIB 2** (optional external `cvc5` `UNSAT` cross-check), with O(1) pure-AST witness replay; an exhaustive enumerator is retained solely as a small-domain differential test oracle. Existing solvers answer formal queries. Underspec must establish which queries to ask, how to represent an unresolved decision without inventing a rule, and which observable differences matter. See the [architecture](architecture.md#what-underspec-must-build).

A central challenge is ambiguity-preserving compilation. An agent may read a sentence, infer a sensible default and encode it as though the author had specified it. That can eliminate the very ambiguity we are trying to discover.

Require every modeled **Obligation**, **Modeling Assumption**, `domain_constraint`, **Permitted Variation**, and **Competing Reading** to trace to an authoritative clause in `clauses[]` (orphan references are rejected with `exit 2`). Distinguish **Modeling Assumptions** needed to make analysis possible from authoritative **Obligations**. Where interpretations differ, retain explicit **Competing Readings** surfaced with **Splitting Witnesses** — never silently pinned or merged via `∧`/`∨`. Where the tool cannot express a requirement, declare it in the five-bucket non-collapsible **Coverage Ledger** (`modeled`, `competing_readings`, `abstracted`, `unmodeled_unsupported`, `non_normative`). Any clause in `unmodeled_unsupported`, `abstracted`, or `competing_readings` blocks `full_spec_clean_eligible: true`.

The reviewer receives Contract-checked disagreements or explicitly scoped Probe evidence, not just solver assignments. Underspec must explain why they matter to a consumer, prioritize genuine decisions, propose clarifications and preserve accepted decisions as executable checks. No amount of solver performance establishes whether the model reflects the author's intent.

## What counts as evidence

The reviewer selects the spec and any other sources that define the contract. A review can start with a single Markdown file before any implementation exists.

| Source | Role | Example |
| --- | --- | --- |
| Selected requirements and approved decisions | Define the rules in scope | A resume response must include newer events |
| Supplied tests, callers and current code | Show how a choice could affect somebody | A counter increments once per delivery |
| Modeling assumptions | Make a small investigation possible | The log stays fixed during a response |
| Explicitly permitted variation | Describes freedom the owner wants to keep | A delivery may repeat if the consumer handles it |

A test gains authority only when the owner designates it as part of the contract. A change often aims to replace existing behavior. Inferring a rule from the very implementation under review could hide the decision the author needs to make.

Keep exact source excerpts and locations with every rule. If two authoritative sources conflict, show both. If a source is missing, mark that part of the review incomplete. Never silently settle either case by following the current code.

## A review comment

The [reconnect example](../examples/resume.md) could produce this comment on a spec change.

> **May the server send the checkpoint event again?**
>
> With stored IDs 7 and 8, a client resuming from 7 can receive either `[8]` or `[7, 8]` under R1–R3. R2 covers higher and lower IDs. R3 permits both ordered responses.
>
> The example subscriber has already applied event 7. Replaying it changes the final counter from 7 to 12. This assumes a fixed log and a subscriber that adds every delivery.
>
> Should the server exclude the checkpoint, always include it when available, or allow either response? Another policy is possible too.

The reviewer can inspect the model, replay the case or challenge an assumption. The observation matters. If the only relevant subscriber ignores repeated IDs, there is no reason to interrupt the author about the final counter value.

## Deciding what to surface

Prefer an observed consequence in a supplied **Observer** over a hypothetical one, and use the default full-output identity **Observer** when no consumer viewpoint is declared yet. Group and rank unpermitted **Divergences** deterministically by root cause (**Totality** hole, **Competing Reading** disagreement, primary outcome vs. secondary/metadata field, and active **Observer**); summarize lower-priority groups and **Permitted Variations**, never silently drop them.

| Situation | Review action |
| --- | --- |
| Two allowed responses change the caller's outcome | Ask for a decision and show both outcomes (`divergence`, `permitted: false`) |
| A caller assumes a guarantee the contract expressly declines | Surface the replayable counterexample (`consumer_assumption_violated`) |
| The owner explicitly accepts the variation for this caller | Report as `permitted: true` on replay and skip the question |
| Two plausible readings of a term diverge | Quote the term and show the **Splitting Witness** (`reading_conflict`) |
| A required case has no allowed response | Show the counterexample hole and deterministic MUS (`totality_hole` / `inconsistent`) |
| A relevant clause cannot be modeled | Record as `unmodeled_unsupported` or `abstracted` in the **Coverage Ledger** (blocks `full_spec_clean_eligible: true`) |

For the first evaluation, present at most three questions per review. Group by the decision that would resolve them. Keep the other examples and coverage limits available for inspection. An interrupted review must stay visible even when the question budget is full.

## What survives a review

Owner governance lives in `.underspec/<model_id>/decisions.json` (`underspec.decisions/v1`), kept strictly separate from the mathematical **Formal Model** (`model.json`) so agents can draft proposals without overwriting approvals ([ADR-0007](adr/0007-decision-persistence-and-drift-lifecycle.md)).

A reviewer records a **Decision Record** (`clarify_prose`, `pin_reading`, `declare_permitted_variation`, `accept_assumption`, `reject_assumption`, or `mark_out_of_scope`) with rationale and clause digests. Only a human owner may set `trust_gate.status = "approved"`, update `baseline.json`, or finalize `pinned_readings` and `dispositions[]`. A coding agent may prepare models, replay evidence, and draft pending entries but cannot confer any of that authority.

For a chosen rule, propose a small spec edit and promote the original disagreement as a curated **Regression Witness** under `witnesses/*.json`. Run `underspec recheck` against `baseline.json` (with explicit `--baseline-reading` / `--reading` pins when resolving a **Competing Reading**). The reviewer checks that the prose, example, and model agree before committing them together.

For **Permitted Variation**, declare the scope (`fields`, `observer`, or `expr`/`invariant_expr`, optional `when` over `x`) with clause provenance inside `model.json`; matching **Divergences** remain visible as `permitted: true` on replay rather than disappearing silently. Deferral leaves the question open. Changing `model_ast_digest` flips `trust_gate` to `stale` and fails closed (`exit 2`) on old-digest `replay`; substantive prose drift exits `20` (`incomplete`).

## A second kind of decision

A ticket says “Apply a 20% member discount and a $10 voucher. Both apply to this order.” On a $100 order, one reader applies the percentage first and charges $70. Another subtracts the voucher first and charges $72.

The question is which amount the percentage applies to. In `underspec.model/v1`, these two formulas are encoded as a first-class `competing_readings` group and surfaced as a `reading_conflict` with a **Splitting Witness** — distinct from single-model **Divergence**. An existing pricing policy that specifies the base amount settles the question by pinning or resolving the reading and rechecking with `underspec recheck --baseline-reading ...`.

## Related work

- [GitHub Spec Kit’s clarification workflow](https://github.com/github/spec-kit/blob/main/templates/commands/clarify.md) asks focused questions and writes the answers back into the spec.
- [Distinguishing inputs](https://www.microsoft.com/en-us/research/podcast/program-synthesis-and-the-art-of-programming-by-intent-with-dr-sumit-gulwani/) expose disagreements between candidate programs that already match the examples.
- [IronSpec](https://www.usenix.org/conference/osdi24/presentation/goldweber) applies testing techniques to formal specifications themselves.
- [Specular](https://github.com/specular-org/Specular) applies TLA+ model checking to discover violations of correctness guarantees in system code.
- [Verifying Hyperproperties With TLA](https://www.cs.cornell.edu/info/people/fbs/publications/hyper-2ieee.pdf) describes mathematical techniques including self-composition for comparing multiple executions.

Underspec combines these ideas around a question we can [evaluate](evaluation.md). Does showing the consequence for a specific caller, then replaying the decision against future revisions, help maintainers settle more real questions with less review effort?
