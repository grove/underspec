# Architecture

[Underspec](../README.md) · Proposed implementation

Keep the search and replay small enough to run locally without a model provider. A coding agent can prepare candidate models and explain results. Every claim about what a model permits must come from the checker.

## The boundary between the agent and the engine

The engine is the product's computational core, exposed as a local CLI and eventually a stable library interface. It must be usable by any coding agent, by CI and by a developer without an AI subscription. Agent integrations are clients of that core.

- **Agent:** extracts candidate constraints with source references, proposes assumptions and relevant observations, explains results and suggests clarifications. Its outputs are untrusted proposals.
- **Engine:** validates a declarative model, executes a generic search, independently replays witnesses, checks feasibility and compares revisions. It owns the meaning of result statuses and reports search completeness.
- **Owner:** judges faithfulness to the source, determines intended behavior and approves or corrects the model and decisions.

No per-review, agent-generated executable checker belongs in the path that gives a finding checked status. Models and candidate witnesses are data. The same reviewed, versioned evaluator must handle each supported model, and must recompute verdicts from the data rather than accepting the agent's conclusions. This also prevents a fresh model call from quietly changing the meaning of a saved check.

This requirement is independent of which language, solver or agent provider we choose. A workflow that only prompts an agent to review a spec and generate a report could be a useful skill; it is not the core we intend to build.

## Data flow

```text
Selected spec + optional callers and tests
                 |
          extract and review
                 |
         bounded case model  <------- proposed clarification
                 |                              ^
          search for pairs                      |
                 |                              |
         replay both sides                      |
                 |                              |
       evidence + question -------> owner decision
```

Start with small models written by hand. Add automated extraction once the team can tell when a translation has changed the answer.

## Responsibilities

| Component | Input | Responsibility and output |
| --- | --- | --- |
| Source reader | Selected files at a fixed revision | Preserve exact excerpts, paths, roles and content digests |
| Model builder | Excerpts, assumptions and proposed observations | Produce a finite, reviewable model and list every unmodeled obligation |
| Search | Validated model and resource limits | Find candidate pairs, infeasible cases and coverage details |
| Replay checker | Frozen model, scenario and candidate behaviors | Check admissibility, each rule and both observations directly |
| Reporter | Replayed evidence and coverage | Group examples by decision and render the question in Markdown and JSON |
| Revision checker | Prior review, owner decision and proposed model | Replay decisions and run the [clarification checks](analysis.md#checking-a-clarification) |

Search and replay have different jobs. Replay should accept candidate data from any producer, check it against the frozen rules and recompute the observations. It must ignore cached verdicts. A separate code path can catch a search or serialization error. Both paths can still share a mistaken translation of the prose.

## A small model first

Use finite sets of records, integers, booleans and bounded sequences. Start with membership, comparisons, ordering, bounded iteration and sums. Require explicit domains and deterministic observations. Reject unknown operators, unbound fields, invalid references and unbounded collections. Never run code from an input document.

The [example](../examples/resume.md) needs only these ingredients.

| Part | Declaration |
| --- | --- |
| Inputs | Log with two fixed records and checkpoint in `{6, 7, 8}` |
| Candidate behavior | Sequence of stored IDs of length 0 through 2 |
| Constraints | All higher IDs present, all returned IDs at least the checkpoint, adjacent IDs strictly increasing |
| Consumer state | Sum of stored values through the checkpoint |
| Observation | Starting sum plus the sum of values in the response |
| Comparison | Integer inequality |

Expose the source for each constraint and for the observation separately. The log size and fixed snapshot belong to the assumptions. The rule about higher IDs belongs to R2. The initial sum comes from the example subscriber. A reviewer must be able to change any one of these without rewriting the search.

Begin with exhaustive enumeration for tiny cases as an executable reference for the semantics. Bound the number of inputs, candidates per input, elapsed time and memory. Do not silently reduce declared domains to fit the budget.

Add a constraint-solving backend (Z3 is an initial candidate) for a supported fragment before claiming that the engine provides a scalable search capability. Encode shared inputs and alternative behaviors symbolically so the engine can discover interactions without separate hand-written checks. Compare the solver and reference enumeration on small domains, including inconsistent rules, intentional variation, negative results and interrupted searches. Require witness replay and record the backend, encoding version, scope and result. A solver's unknown or error response must remain inconclusive.

Enumeration and solver backends must share one declarative model contract and observation semantics. Evaluate bounded search capability before adding a larger collection of verification engines. A solver invocation alone adds little value if the translation, bounds and results cannot be reproduced.

## Replayable evidence

A review bundle should contain its format version, source digests and excerpts, model and assumptions, engine version, bounds, coverage, and findings. Preserve the model used for the original run. Rebuilding it with a fresh agent call is a new review.

This illustrative JSON fragment shows the part of one finding replay needs from the search. The model, clauses and observer are referenced by ID within the bundle. The question is display text and plays no role in replay.

```json
{
  "kind": "divergence",
  "model": "resume-v1",
  "clauses": ["R1", "R2", "R3"],
  "scenario": {
    "events": [{"id": 7, "delta": 5}, {"id": 8, "delta": 2}],
    "checkpoint": 7,
    "initialTotal": 5
  },
  "observer": "sum-every-delivery",
  "alternatives": [
    {"response": [8], "observed": 7},
    {"response": [7, 8], "observed": 12}
  ],
  "question": "May the server replay the checkpoint event?"
}
```

Replay must reject a changed total, an unknown ID, a response in the wrong order or a pair with identical observations. Validate any derived state, including the starting total. Replay of a positive witness only needs to evaluate two behaviors. Reproducing a claim that no pair exists requires rerunning the complete bounded check or validating a suitable proof artifact from the recorded backend when available.

## Proposed CLI

These commands sketch the desired interface. None ship yet.

```sh
underspec check resume.model.json --out review.json
underspec replay review.json
underspec recheck review.json --model revised.model.json --decision decision.json
```

- `check` searches a declared model. Print a short human review and save structured evidence.
- `replay` validates saved evidence offline. If the source on disk has changed, distinguish a successful historical replay from evidence for the current revision.
- `recheck` compares the revision with the owner decision. Report changed scope, unresolved cases and newly introduced disagreements separately.

A later `underspec review spec.md` would propose a model from prose and selected repository context. Show extracted rules and omitted clauses before someone relies on the result. An unreviewed translation stays labeled as such, even when replay succeeds.

## Repository integration

Start with a read-only local review. Write only requested outputs. Never modify a specification, post a comment or mark a decision accepted as a side effect of analysis. Render the report from the saved evidence so a human and an agent can inspect the same cases.

Treat repository content as untrusted input. Limit context to selected sources, keep raw source material out of public logs and make any transfer to a hosted model explicit. A review bundle can contain proprietary excerpts and should inherit the source's access restrictions.

In CI, separate run completion from findings and owner decisions. A new question can be advisory while a previously approved acceptance case is enforced. A timeout or stale source must remain visible to either policy.
