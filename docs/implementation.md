# Implementation roadmap

[Underspec](../README.md) · Proposed execution plan

## Goal and initial scope

Build the smallest independently executable tool a coding agent would choose to invoke while preparing a specification for implementation. The demonstration is a full review loop: a concrete disagreement, an owner-approved clarification, a successful replay, and a recheck over the original scope that catches a too-narrow fix.

The product hypothesis is not that an agent cannot do formal analysis. It is that a fixed, reusable engine with a reviewed model contract delivers materially better coverage, reliability or efficiency than a capable agent using the same methodology and ordinary tools, including Z3 directly.

Initially analyze bounded, deterministic, single-operation contracts: finite input domains, permitted responses, observations and explicitly modeled assumptions. Defer unbounded histories, general concurrency, liveness, natural-language proof claims, code synthesis, additional solvers and hosted integrations. Treat missing source authority, unmodeled clauses and exhausted budgets as explicit uncertainty.

## Work packages (in dependency order)

Each package should be small enough to review independently and accompanied by executable acceptance fixtures. The existing [analysis semantics](analysis.md) and [evaluation plan](evaluation.md) govern what can be called checked.

| ID | Task | Deliverable / acceptance gate |
| --- | --- | --- |
| U0 | Establish agent-only baseline | Repository-hosted review skill and recorded dry runs for the existing examples. Agent can use its own scripts, solvers and tests. No engine dependency. |
| U1 | Freeze minimal IR v0 and conforming fixtures | Versioned JSON document, schema/type validation, documented finite semantics; hand-authored reconnect and pricing models, explicit observer and clause provenance. Reject unknown operators, undeclared symbols, empty domains and unsupported clauses visibly. |
| U2 | First end-to-end reference slice | Generic exhaustive checker, witness evaluator, JSON evidence and CLI `check` / `replay`. Find the reconnect disagreement (7 vs 12), independently reject a forged total, and suppress disagreement for the deduplicating observer. No agent calls or per-case checker code. |
| U3 | Clarification verification | `recheck` validates narrowed rules over the original domain. Full strict boundary fix passes; checkpoint-7-only fix still finds the checkpoint-8 disagreement; removing a required input or making a rule contradictory cannot pass. Record chosen behavior, scope and explicit permissions. |
| U4 | Symbolic backend | Compile the same IR into Z3, with shared inputs and two independent behavior copies, separate totality queries, bounded resources and independent replay. Differential tests against U2/U3 plus a family where Z3 extends feasible coverage. |
| U5 | Agent adoption loop | Skill proposes the IR and maps findings to exact clauses, distinguishes unreviewed models and checked results, asks at most three material questions, proposes edits and reruns decisions once approved. No embedded LLM. Demonstrate with reconnect, pricing and intentional freedom without case-specific engine changes. |
| U6 | Strong comparative pilot | Run the preregistered paired evaluation in [evaluation.md](evaluation.md#5-compare-with-a-coding-agent-alone). Separate methodology, translation, search and persistent-artifact contributions. Decide to expand, narrow, or retain only a skill/library. |

U0 and U1 can inform one another. Do not wait for a complete natural-language compiler before making U2 executable. Do not add agents, backends or product surfaces to compensate for a failed computational or translation gate.

## First coding session

1. Scaffold a small Python package and test runner using `pyproject.toml`; keep the engine independent of agent/model-provider SDKs. Define the narrow schema and concrete semantics needed by the reconnect fixture.
2. Store the original and clarified models as data (no executable code in the input). Model checkpoints 6, 7 and 8, the two stored event records, bounded ordered responses, obligations and two named observers. Start with the minimum expression operators needed and use the same documented semantics for all examples.
3. Implement a generic finite enumerator and an independent concrete replay function. Have a CLI produce a witness for the additive subscriber, no divergent pair for the deduplicating subscriber, and correct per-input feasibility.
4. Add fixtures for contradictory rules, missing required behavior, invalid model data, a fabricated witness and incomplete search. Commit the fixtures and runnable documentation before moving to revision verification or Z3.

The first vertical slice is complete when a clean checkout can run the test suite and reproduce positive and negative findings offline. No need to implement witness optimization, competing-reading set proofs or general record/sequence support in the first commit; each addition must preserve declared semantics and have a negative control.

## Candidate repository layout

```text
pyproject.toml
src/underspec/
  ir.py              # typed model, validation, versioning
  evaluate.py        # concrete expression/observation semantics and replay
  enumerate.py       # small-domain reference backend
  z3_backend.py      # symbolic compiler and solver (U4)
  analysis.py        # standard queries, coverage and revision checks
  evidence.py        # versioned bundles and report rendering
  cli.py             # local commands and stable structured output
skills/underspec/
  SKILL.md           # portable agent workflow, baseline and engine-assisted modes
examples/models/     # versioned fixtures derived from existing worked examples
tests/               # unit, end-to-end, malformed-input and differential fixtures
docs/
```

Names and file boundaries are starting proposals, not requirements. Add a dependency only when it earns its place. The initial stack is Python, the standard library, `z3-solver` (U4), pytest and Hypothesis for differential tests. Pydantic may help with parsing/schema validation; the IR still needs its own semantic validation. Pin runtime/test dependencies and run CI offline with respect to model providers.

## Agent-facing contract

The initial integration is a skill and CLI; the skill prepares inputs, interprets output and requests human decisions. Example commands (proposed):

```sh
underspec check examples/models/resume.model.json --out review.json
underspec replay review.json
underspec recheck review.json --model revised.model.json --decision decision.json
```

Machine-readable output distinguishes a run error, an incomplete check, a checked finding and a completed negative result; a finding is not itself a tool execution failure. Document exit codes and test the mapping. Include model identity, precise bounds, provenance, unsupported clauses, separate result classes, named observers and backend/encoding versions. SAT witnesses must replay; UNSAT is recorded for its exact query and requires a completed equivalent rerun or suitable proof artifact, not merely replay of a witness. A clean modeled-scope result requires totality plus the relevant completed no-divergence result and no unresolved coverage failures. It never asserts that the prose is complete.

Agent output must identify unreviewed translations separately from checked model-level claims. A decision remains proposed until an authorized owner approves it. A revised source digest requires a fresh translation review; frozen evidence remains historically replayable offline.

## Gate before expanding

Follow the preregistered criteria in the [evaluation plan](evaluation.md#when-to-keep-building). If a strong skill alone suffices, prefer maintaining the skill and small reusable library rather than expanding a standalone product. If modeling errors dominate, focus on provenance and ambiguity-preserving translation. If the engine's distinctive advantage is reproducible evidence and rechecking, prioritize those over feature breadth.
