# Architecture

[Underspec](../README.md) · Proposed implementation

Keep the search and replay small enough to run locally without a model provider. A coding agent can prepare candidate models and explain results. Every claim about what a model permits must come from the checker.

## The boundary between the agent and the engine

The engine is the product's computational core, exposed as a local CLI and eventually a stable library interface. It must be usable by any coding agent, by CI and by a developer without an AI subscription. Agent integrations are clients of that core.

- **Agent:** extracts candidate constraints with source references, proposes assumptions and relevant observations, explains results and suggests clarifications. Its outputs are untrusted proposals.
- **Engine:** validates a declarative model, executes a generic search, independently replays witnesses, checks feasibility and compares revisions. It owns the meaning of result statuses and reports search completeness.
- **Owner:** judges faithfulness to the source, determines intended behavior and approves or corrects the model and decisions.

No per-review, agent-generated executable checker belongs in the path that gives a finding checked status. Models and candidate witnesses are data. The same reviewed, versioned evaluator must handle each supported model, and must recompute verdicts from the data rather than accepting the agent's conclusions. This also prevents a fresh model call from quietly changing the meaning of a saved check.

This requirement is independent of which language, solver or agent provider we choose. A workflow that only prompts an agent to review a spec and generate a report could be a useful skill; the core we intend to build independently checks formalized requirements.

## Agent-native delivery

Use Python for the initial standalone package and local CLI, with the `z3-solver` Python binding for Z3. Keep the dependency set narrow: a typed JSON schema (Pydantic is a candidate, not a requirement), pytest for fixtures and Hypothesis for generated finite-model differential tests. Use the standard library for deterministic JSON serialization, hashing, CLI plumbing and the reference evaluator wherever practical. Pin and record engine, schema and solver versions. Do not introduce a language-model SDK, vector database, MCP server, custom solver, additional backends or a new specification programming language for the MVP.

Ship the review methodology as a repository-hosted agent skill alongside the package. The skill is a client, not a dependency of the checker. Use the same workflow in a baseline mode where the agent is free to write its own analysis and call Z3 directly; in the engine-assisted mode, prefer the local CLI and consume its structured output. Make Markdown presentation a rendering of the checked artifact, not a second source of verdicts. The skill cannot grant a checked result, reinterpret an approved decision or authorize a specification edit.

The runnable milestone sequence and candidate package layout are in the [implementation roadmap](implementation.md). Define the first version of the IR with the reference evaluator and examples, not a speculative general-purpose DSL.

## Engine selection

**Z3 is the selected symbolic solver backend for the first release.** It supports satisfiability queries over logical formulas and theories such as integers and booleans. We will use its ability to find assignments satisfying constraints to search for missing decisions. Underspec owns the meaning of the queries, the scope of the model and the interpretation of results.

| Technology | Decision | Role |
| --- | --- | --- |
| [Z3](https://github.com/Z3Prover/z3) | Primary solver | Symbolic queries for consistency, feasibility, divergent behaviors and contract revisions |
| Exhaustive enumeration | Reference backend, built in Underspec | Exact results on small finite models; cross-check the Z3 encoding |
| [Alloy](https://alloytools.org/) | Evaluate later | Rich structural and relational models |
| [Apalache](https://apalache-mc.org/) | Evaluate later | Symbolic model checking for bounded stateful executions in TLA+ |
| [TLC](https://github.com/tlaplus/tlaplus) | Evaluate later | Explicit-state model checking for TLA+ |

The first implementation targets a bounded, single-operation model. The reference enumerator is a test oracle and fallback for small models, not the intended scalable engine. Avoid adding multiple solver integrations until the Z3 backend is validated and the product hypothesis is supported.

## What Underspec must build

Existing engines solve submitted mathematical problems. They do not determine which natural-language requirement is authoritative, which choices should remain unconstrained, or which observable difference is worth a decision. Those are the product's core problems.

| Component | Underspec responsibility |
| --- | --- |
| Specification compiler | AI-assisted extraction of source-linked obligations, disputed readings, explicit assumptions and unsupported clauses; preserve unresolved choices rather than silently completing them |
| Declarative intermediate representation (IR) | Small, typed and versioned model of inputs, allowed behaviors, constraints and observations, with defined evaluation semantics |
| Verification engine | Generate the standard analysis queries from that IR, lower them to Z3, extract witnesses and distinguish complete results from unknowns |
| Observation and consequence model | Describe what each consumer can observe and which differences matter, with source evidence and owner-approved equivalence rules |
| Independent evaluator | Evaluate the IR concretely for witness replay and small-domain enumeration; compare results with the symbolic encoding |
| Clarification workflow | Derive targeted questions from checked evidence, preserve approved decisions, compare model revisions and propose acceptance checks |
| Evidence system | Store models, queries, scope, provenance, witnesses, decisions, backend versions and coverage for offline replay and CI |

The intermediate representation is the boundary between AI and verification. Agents can propose or revise an IR document; they cannot supply arbitrary executable analysis code or decide the result of a check. Keep the first IR narrow enough to implement and validate thoroughly. Do not design a new general-purpose formal specification language before these capabilities prove useful.

## Data flow

```text
Selected spec + optional callers and tests
                 |
          extract and review
                 |
         validated, versioned IR <--- proposed clarification
                 |                              ^
         generate analysis queries              |
                 |                              |
         solve with Z3 (or enumerate)           |
                 |                              |
         independent witness replay             |
                 |                              |
       evidence + question -------> owner decision
```

Start with small models written by hand. Add automated extraction once the team can tell when a translation has changed the answer.

## Responsibilities

| Component | Input | Responsibility and output |
| --- | --- | --- |
| Source reader | Selected files at a fixed revision | Preserve exact excerpts, paths, roles and content digests |
| Specification compiler | Excerpts, assumptions and proposed observations | Produce reviewable IR, list every unmodeled obligation and expose open decisions |
| IR validator | Candidate IR | Check types, finite domains, references and supported operators |
| Query generator and Z3 backend | Validated IR and resource limits | Execute the standard mathematical analyses, extract candidate witnesses and report coverage |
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

Implement a compiler from the IR to Z3 for a deliberately limited, decidable fragment of finite-domain models. Start with booleans, bounded mathematical integers, enums, fixed-shape records and size-bounded collections. Support linear integer arithmetic, conditionals, Boolean connectives, comparisons and explicitly bounded iteration over declared domains. Lower bounded sequences to a length and a finite collection of slots, with explicit constraints for valid indices and canonical padding. Expand finite quantification or compile it symbolically only when the transformation preserves the declared semantics. Initially reject unsupported arithmetic, unbounded recursion and arbitrary user code.

The IR should distinguish shared input variables from behavior variables, modeled obligations from modeling assumptions, and observation expressions from constraints. Every symbol has a type and declared finite domain; every obligation has provenance. Required inputs must be defined independently of the behavior rules. Otherwise a missing behavior could disappear by being excluded from the input domain. Observation expressions must be defined over every permitted behavior.

For disagreement queries, instantiate the behavior variables twice while sharing the input variables. Constrain each instance with the same obligations and assert observable inequality. For a clarification, instantiate the original and revised rules in a common domain. For feasibility, check admitted inputs independently of whether the pair query is satisfiable; use finite input enumeration first, and add more efficient sound techniques as needed. See [analysis semantics](analysis.md#four-standard-queries).

The solver backend returns a typed result with SAT, UNSAT or UNKNOWN, plus details of any interruption, assumptions and bounds. Decode SAT assignments into concrete IR values and replay them using the independent evaluator. Compare the Z3 encoding and reference enumeration on small domains, including inconsistent rules, intentional variation, negative results and interrupted searches. Require agreement before trusting the symbolic backend for the supported fragment. Record the exact query or its reproducible representation, model digest, solver version, encoding version, scope, result and limits. A solver's unknown or error response must remain inconclusive.

Enumeration and solver backends must share one declarative model contract and observation semantics. Evaluate bounded search capability before adding a larger collection of verification engines. A solver invocation alone adds little value if the translation, bounds and results cannot be reproduced.

## Future temporal verification

For stateful contracts, extend the model to declared initial states, external inputs, legal transitions and observations at explicitly aligned milestones. Use self-composition: two copies of the transition system share the same initial scenario and external events, while permitted choices may differ. The analysis searches for different consumer-visible observations at equivalent points in the histories.

A future backend could compile a supported temporal IR into a paired TLA+ model and run Apalache or TLC against an invariant requiring observational agreement. This uses established model-checking technology, as in Specular, but asks a different question about the specification's permitted behaviors. See Lamport and Schneider's [Verifying Hyperproperties With TLA](https://www.cs.cornell.edu/info/people/fbs/publications/hyper-2ieee.pdf).

Do not compare different external events or unrelated intermediate states and call the result ambiguity. State explicitly whether scheduling is a shared environmental input or a permitted implementation choice. Bound traces, define completion and distinguish a missing bounded completion from an impossible behavior. Liveness and fairness require separate analysis; the first release makes no liveness or unbounded-history claims.

## Replayable evidence

A review bundle should contain its format version, source digests and excerpts, the frozen IR and assumptions, named observations, engine and encoder versions, backend identity and solver version, resource limits, exact analysis queries or reproducible query representations, coverage, results, witnesses and findings. Preserve the model used for the original run. Rebuilding it with a fresh agent call is a new review.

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

For the initial agent workflow, the skill reads the Markdown specification and proposes the JSON model; the CLI never needs an LLM. An integrated `underspec review spec.md` command is unnecessary until the client workflow has proven its value. Show extracted rules and omitted clauses before someone relies on the result. An unreviewed translation stays labeled as such, even when replay succeeds.

## Repository integration

Start with a read-only local review. Write only requested outputs. Never modify a specification, post a comment or mark a decision accepted as a side effect of analysis. Render the report from the saved evidence so a human and an agent can inspect the same cases.

Treat repository content as untrusted input. Limit context to selected sources, keep raw source material out of public logs and make any transfer to a hosted model explicit. A review bundle can contain proprietary excerpts and should inherit the source's access restrictions.

In CI, separate run completion from findings and owner decisions. A new question can be advisory while a previously approved acceptance case is enforced. A timeout or stale source must remain visible to either policy.
