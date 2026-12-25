# Underspec

**Find the gaps in your specification before they become bugs in your software.**

Underspec aims to make software specifications precise, consistent and sufficiently complete for their intended purpose, before humans or AI agents implement them.

In specification-driven development, the specification is the source of truth. As coding agents take on more implementation work, an ambiguous or incomplete specification can lead to software that passes every test yet behaves differently from what its authors intended.

Underspec asks a fundamental question:

> If two competent engineers or AI agents independently implemented this specification, where could they produce materially different behavior while both satisfying the requirements?

## What Underspec aims to do

- **Discover** missing requirements, ambiguities and contradictions.
- **Demonstrate** their consequences with concrete, reproducible examples.
- **Resolve** consequential uncertainty by asking targeted questions of the specification's authors.
- **Verify** that clarifications preserve intended behavior and rule out unwanted alternatives.
- **Preserve** resolved decisions as executable checks that can be rerun as the specification evolves.

Underspec combines AI-assisted interpretation of specifications with deterministic analysis engines. Agents propose models and identify relevant consequences. The engines search for disagreements and check the evidence against those models. Authors decide what the software should do.

The aim is to make specification verification a routine part of agentic software development, alongside testing and static analysis. A good specification settles the decisions that matter while leaving room for legitimate implementation choices.

The first product is a **local CLI + compact Agent Skill (`SKILL.md`)** backed by a thin Python library (no MCP server in the MVP), used before implementation begins. The skill teaches the review methodology and can work without Underspec; the engine adds systematic Z3-based verification, O(1) concrete witness replay, provenance/coverage tracking, and zero-LLM revision checks. Neither the skill nor the engine gets to settle the author's intent.

## Why not just use a coding agent?

A coding agent can review a specification, suggest edge cases, ask clarification questions and even write its own verification program. Those abilities alone do not justify Underspec.

**Underspec must provide a reusable, deterministic verification engine that coding agents can invoke but do not have to reinvent.** A language model proposes the rules to investigate. A general-purpose checker searches the space of behaviors permitted by those rules and produces evidence that can be checked without that model.

| A coding agent reviewing a spec | What Underspec must add |
| --- | --- |
| Reasons about likely ambiguities and selects examples | Systematically searches a declared space of inputs and behaviors, using constraint solving or exhaustive enumeration |
| Suggests that two outcomes are possible | Checks a pair of outcomes against the same frozen model and shared input |
| Reports that it found no further problems | Establishes whether a disagreement is impossible within the modeled scope, or explicitly reports incomplete analysis |
| Proposes a clarification | Checks that the revised rules exclude the unwanted behavior, preserve the intended behavior and leave required inputs feasible |
| Can repeat an investigation or generate custom tests | Saves versioned models, witnesses and decisions that a fixed checker can replay in CI without AI |

For example, when many business rules interact, the checker can search for **one input with two permitted, materially different outcomes** without relying on an agent to guess which combination exposes the issue. If a complete search rules out such a pair and all required inputs remain feasible, that is a bounded verification result. An interrupted search cannot justify the same conclusion.

The agent can use existing solvers itself, too. The distinction is a general, versioned analysis and replay capability with explicit semantics and coverage, integrated into the specification lifecycle. The checker must run independently of the agent; it must not simply accept an AI-generated verdict or a bespoke test that hard-codes the expected answer.

This is a product requirement and a falsifiable hypothesis. If Underspec cannot materially outperform a capable coding agent with a strong specification-review skill and ordinary engineering tools, including its own generated checks, it does not warrant a standalone product. See the [evaluation criteria](docs/evaluation.md).

All verification claims remain conditional on the model, assumptions and scope. Deterministic search cannot establish whether the model faithfully captures every relevant requirement in natural language.

## How mathematical verification works

Underspec searches for two behaviors that both satisfy the same formalized specification but produce different observable results for an identical scenario. This is a relational verification problem, closely related to *self-composition* when comparing executions of a stateful system.

```text
exists input, behaviorA, behaviorB:
    admissible(input)
    and permitted(input, behaviorA)
    and permitted(input, behaviorB)
    and observe(input, behaviorA) != observe(input, behaviorB)
```

A solver can discover the input and both behaviors automatically. A checked witness demonstrates that the formalized rules allow a consequential difference. A completed negative result excludes that difference within the stated model and scope. Feasibility must be checked separately.

The initial engine uses **[Z3](https://github.com/Z3Prover/z3)** (`z3-solver`) over lowered **SMT-LIB 2** (with optional **cvc5** `UNSAT` cross-checking via an external binary) and an **O(1) pure-AST concrete witness evaluator** decoupled from any enumerator. An exhaustive enumerator is kept strictly as a small-domain differential test oracle. Underspec compiles a thin JSON declarative envelope (`underspec.model/v1`) with strictly parsed pure expressions into a canonical typed JSON AST (for hashing and replay) and SMT-LIB 2 (for solving) across seven primitives:

- **Vacuity / sanity checks:** non-empty declared domain `D` and non-constant observer `O`.
- **Consistency:** do the modeled rules permit any behavior? Includes deterministic deletion-based minimal UNSAT cores (MUS) mapped to source clauses and assumptions.
- **Totality:** does every input in `D` admit at least one behavior? Runs in 3 tiers with strict 3-valued verdicts (`SAT`, `UNSAT`, `UNKNOWN`).
- **Divergence:** can the same input produce two behaviors that a named **Observer** distinguishes (separating **Permitted Variation** from unpermitted **Divergence**)?
- **Competing-reading comparison:** surface interpretive forks explicitly via **Splitting Witnesses** without silently pinning a reading.
- **Revision / narrowing (`recheck`):** verify revised rules close targeted divergences, preserve **Totality**, and introduce no regressions over the baseline.
- **Concrete witness replay (`replay`):** independently verify standalone **Witness** records in O(1) outside Z3 against the canonical typed JSON AST.

Underspec itself builds the ambiguity-preserving translation workflow, declarative envelope and expression layer, query generator, observation and **Permitted Variation** model, independent witness replay, **Model Trust Gate**, and `.underspec/<model_id>/` decision-persistence lifecycle.

This is related to [Specular](https://github.com/specular-org/Specular), which applies model checking to discover violations of invariants in system code. Underspec applies mathematical analysis to the specification itself. Stateful/temporal analysis (Apalache, TLC, TLA+ self-composition) and multi-solver orchestration are deferred post-MVP, subject to demonstrated single-operation value.

See the [MVP architecture & concrete specification](docs/architecture.md), [formal analysis semantics](docs/analysis.md), [glossary](GLOSSARY.md), and [architecture decision records](docs/adr/).

**Status** · MVP implemented on `main` (`validate`, `replay`, `check`, `recheck` + single-source [`skills/underspec/SKILL.md`](skills/underspec/SKILL.md) + Stage 1 / Stage 2 harnesses under [`eval/`](eval/)). Run in-repo with `uv run underspec` (or pre-PyPI via `uvx --from git+https://github.com/grove/underspec@<tag> underspec`). You can also [run the worked example](examples/resume.md) with Python's standard library or run the [adversarial corpus oracle](benchmarks/corpus/README.md) with `python3 benchmarks/corpus/verify_corpus.py`.

## Would you send event 7 again?

Consider this streaming API contract.

> On reconnect, the client supplies a checkpoint. The server must send every event with a higher ID and no event with a lower ID. Response IDs must be strictly increasing.

A subscriber adds every value it receives to a counter. It applies event 7 (+5), saves checkpoint 7 and disconnects. Event 8 (+2) arrives while it’s offline. Both events are still available when it reconnects with the counter at **5**.

| Response | Follows the stated rules? | Counter after reconnect |
| --- | --- | ---: |
| Send event 8 | Yes | 7 |
| Send events 7 and 8 | Yes | 12 |

The spec covers higher and lower IDs. It says nothing about equality. A test that only checks for the presence of event 8 passes in both cases.

The reviewer has one decision to make. **May the server replay the checkpoint event?**

If the answer is no, the reviewer can approve a one-line change and a test.

> Send exactly the events whose IDs are strictly greater than the checkpoint, in increasing ID order.

```text
Given stored event IDs [7, 8]
When the client resumes from 7
Then the complete response is [8]
```

If replay is intentional, the subscriber may need to ignore duplicates. A client that already does so would end at 7 in both cases. Knowing who consumes the result changes which questions are worth asking.

## How a review would work

1. **Read the contract.** Start with a Markdown spec. Use selected tests and callers to understand consequences. Keep their assumptions visible.
2. **Find a disagreement.** Hold the inputs fixed and search for two allowed outcomes. Show the exact clauses, the smallest useful example found and what changes for the caller.
3. **Record the decision.** Approve a rule, explicitly allow both outcomes or leave the question open.
4. **Check the edit.** Replay the example and nearby cases. Verify that the new rule still permits the intended behavior and excludes the unwanted one.

The checker must independently validate any proposed disagreement and recheck approved decisions against the revised model. People still decide whether the model captures their intent. Finding no disagreement within a search limit gives no guarantee beyond that limit.

## Project documents

| Start here | What it covers |
| --- | --- |
| [Worked example](examples/resume.md) | Run the check, try a weak fix and see why it fails |
| [Product design](docs/product.md) | Who gets asked, which decisions matter and what gets committed |
| [Analysis](docs/analysis.md) | How to check a disagreement and verify a clarification |
| [Architecture & MVP spec](docs/architecture.md) | Canonical `underspec.model/v1` schema, expression grammar, CLI/bundle contract, persistence lifecycle, and runtime stack |
| [Implementation roadmap](docs/implementation.md) | Build-ready MVP implementation tickets and dependency order |
| [Build and evaluation plan](docs/evaluation.md) | Preregistered 3-stage falsification protocol (`eval-prereg-v1`) and A0–A4 ablation ladder |
| [Glossary](GLOSSARY.md) | Canonical project vocabulary |
| [ADRs](docs/adr/) | Settled architecture decisions (`ADR-0001`–`ADR-0008`) |
| [Adversarial benchmark corpus](benchmarks/corpus/README.md) | 8-case spoiler-separated decision testbed and offline Python oracle |

## Contributing

The most useful contribution today is a small, shareable spec that once led two people to build different things. Include the original wording, one input, both outcomes and the decision that settled it. Cases where either outcome was fine are just as valuable.

[Apache License 2.0](LICENSE)
