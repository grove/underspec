# Implementation roadmap

[Underspec](../README.md) · Build-ready MVP execution plan (reconciled with [ADR-0001](adr/0001-declarative-envelope-and-expression-layer.md)–[ADR-0008](adr/0008-runtime-stack-packaging-and-solver-distribution.md))

## Goal and initial scope

Build the smallest independently executable tool a coding agent would choose to invoke while preparing a **Specification** for implementation. The MVP demonstrates the full review loop: clause provenance + ambiguity-preserving translation, concrete **Divergence** / **Totality** / **Competing Reading** discovery via Z3, **Model Trust Gate** review, owner-approved **Decision Records**, O(1) concrete **Witness** replay, and `recheck` over the original scope that catches weak fixes and regressions.

The MVP targets bounded, deterministic, single-operation **Specification Classes** (API/event boundaries, combinatorial business rules, ABAC/policy composition). Multi-step stateful lifecycles, temporal model checking (Alloy, Apalache, TLC, TLA+ self-composition), arbitrary binary tolerance predicates, MCP servers, embedded LLM SDKs, hosted services, UIs, and public PyPI publishing are deferred until Stage 1 and Stage 2 of [evaluation.md](evaluation.md) demonstrate incremental value.

This roadmap **supersedes PR #1's enumerator-first U0–U6 sequence**. The exhaustive enumerator is now strictly a small-domain differential test oracle (`tests/oracle/`), and Z3 (`z3-solver`) over lowered SMT-LIB 2 is the production backend from the start ([ADR-0002](adr/0002-computational-primitives-and-solver-stack.md)).

## Build-ready implementation tickets (in dependency order)

All MVP design decisions are settled on [Underspec: Agent-Native Specification Verification MVP](https://github.com/grove/underspec/issues/2). Execute the following `enhancement` issues (native `blocked_by` edges are wired in GitHub):

| Order | Ticket | Depends on | Deliverable / acceptance gate |
| --- | --- | --- | --- |
| 1 | [Scaffold package, underspec.model/v1 validator, expression AST, and validate CLI](https://github.com/grove/underspec/issues/20) | — | `pyproject.toml` (`uv`/`hatchling`/`uv.lock`, Python `>=3.11`, stdlib + `z3-solver>=4.13,<6`), `underspec.model/v1` validator, BNF expression parser/typechecker, canonical typed JSON AST, dual SHA-256 digests, 5-bucket **Coverage Ledger**, offline prose-drift check, `validate` + `--version`, and Ubuntu/macOS `arm64` CI matrix |
| 2 | [Implement O(1) concrete AST evaluator and standalone replay CLI](https://github.com/grove/underspec/issues/21) | `#20` | Solver-free pure-AST concrete evaluator, `underspec.witness/v1` validator, and fail-closed `underspec replay` (`exit 2` on digest mismatch, `--allow-digest-mismatch`, `exit 10` on mismatch, `exit 0` `replay_ok`) |
| 3 | [Implement SMT-LIB 2 lowering, Z3 engine, deterministic MUS, and check CLI](https://github.com/grove/underspec/issues/22) | `#20`, `#21` | Model-scoped SMT-LIB 2 emitter, in-process Z3 runner with `ADR-0008` deterministic defaults, optional subprocess `--cross-check cvc5`, primitives 1–5 (vacuity, consistency + deterministic MUS, 3-tier **Totality**, self-composed **Divergence** with **Permitted Variation** classification, **Competing Readings** + **Splitting Witnesses**, **Consumer Assumptions**), `--out <dir>` bundle + deterministic `trust_gate.md`, and `check` CLI |
| 4 | [Implement recheck CLI, decisions.json governance lifecycle, and CI fixtures](https://github.com/grove/underspec/issues/23) | `#21`, `#22` | Primitive 6 (`recheck <baseline> <revised>` with `--baseline-reading`/`--reading`), `underspec.decisions/v1` validation & drift/invalidation rules, and zero-LLM 4-command CI sequence on `.underspec/<model_id>/` fixtures (including corpus weak-fix traps) |
| 5 | [Build small-domain exhaustive differential test oracle (pytest + hypothesis)](https://github.com/grove/underspec/issues/24) | `#21`, `#22`, `#23` | Test-only enumerator under `tests/oracle/` (never imported by `src/underspec/`) cross-checking Z3 SMT-LIB 2 lowering, all 3 **Totality** tiers, MUS minimality, `permitted_variations`, `competing_readings`, `recheck`, and corpus-shaped fixtures |
| 6 | [Author single-source skills/underspec/SKILL.md, wheel bundling, and sync test](https://github.com/grove/underspec/issues/25) | `#23` | One-page `skills/underspec/SKILL.md` supporting both `A1` (methodology-only) and `A3` (engine-assisted CLI + two-checkpoint owner loop), Hatch `force-include` wheel bundling, and CI sync test against CLI version/commands/flags |
| 7 | [Build Stage 1 automated engine and replay evaluation harness](https://github.com/grove/underspec/issues/26) | `#23`, `#24`, `#25` | 12–16 frozen **Formal Models**, zero-human-grading deterministic checkers, and `K = 3–5` `A2-RawZ3` vs `A2-CLI` + `A4` replay runner matching [ADR-0006](adr/0006-preregistered-falsification-protocol.md) |
| 8 | [Assemble Stage 2 preregistration package and harness (eval-prereg-v1 lock)](https://github.com/grove/underspec/issues/27) | `#25`, `#26` | Task manifest schema, git-scrubbed single-commit workspace builder, `K = 3` `A0`/`A1`/`A3`/`A4` runner, transcript compliance parser, anonymized 2-rater Markdown renderer + Cohen's `κ`, paired `pass^3` stats, and `eval-prereg-v1` tag checklist |

Tickets `#24` and `#25` can run in parallel once `#23` lands.

## Repository layout

```text
pyproject.toml               # uv + hatchling; runtime: stdlib + z3-solver>=4.13,<6
uv.lock                      # committed lockfile
src/underspec/
  model.py                   # underspec.model/v1 validation, dual digests, Coverage Ledger
  expr.py                    # BNF recursive-descent parser, typechecker, canonical typed AST
  evaluate.py                # O(1) concrete AST evaluator and witness replay (no Z3)
  smt.py                     # model-scoped SMT-LIB 2 emitter
  solver.py                  # in-process Z3 runner, deterministic MUS, optional cvc5 subprocess
  analysis.py                # primitives 1-6, 3-tier totality, grouping/ranking
  decisions.py               # underspec.decisions/v1 validation & offline prose-drift detector
  evidence.py                # underspec.result/v1, bundle.json, trust_gate.md template-English
  cli.py                     # argparse 4-command CLI (validate, check, recheck, replay) + --version
skills/underspec/
  SKILL.md                   # single-source Agent Skill bundled into wheel via Hatch force-include
tests/
  oracle/                    # test-only exhaustive enumerator oracle (never imported by src/)
  ...                        # unit, CLI, drift, wheel-sync, and Hypothesis differential tests
benchmarks/corpus/           # 8-case spoiler-separated dev testbed + verify_corpus.py
docs/                        # architecture.md, analysis.md, product.md, evaluation.md, adr/
examples/                    # worked examples (resume.md)
```

Exact internal module names may adjust during implementation; keep the runtime dependency boundary (`stdlib + z3-solver`), single-source `skills/underspec/SKILL.md`, and `tests/oracle/` isolation strict.

## Agent-facing CLI contract

Full schemas, grammar, exit codes, and bundle formats live in [architecture.md](architecture.md):

```sh
underspec validate .underspec/<id>/model.json
underspec replay   .underspec/<id>/model.json .underspec/<id>/witnesses/*.json
underspec check    .underspec/<id>/model.json --decisions .underspec/<id>/decisions.json --out .underspec/out/<id>
underspec recheck  .underspec/<id>/baseline.json .underspec/<id>/model.json
```

Exit codes are strictly non-collapsible: `0` (`valid`/`clean`/`replay_ok`), `10` (`findings`), `20` (`incomplete`), `2` (`input_error`), `1` (`internal_error`).

## Gate before expanding

Follow the preregistered Stage 1 and Stage 2 thresholds and 3-way pivot rules in [evaluation.md](evaluation.md) (`eval-prereg-v1`):

- **Only `A1 - A0` wins (`A2`, `A3`, `A4` fail):** standalone product hypothesis falsified; keep open-source `SKILL.md` and drop standalone engine.
- **`A2` passes, `A3 ≈ A1`:** translation / **Model Trust Gate** bottleneck; fix translation before adding solver features.
- **`A3 ≈ A1` on `v1`, `A4` wins clearly:** narrow product thesis to executable decision persistence / CI regression checking.
- **Stage 1 + Stage 2 pass:** consider public PyPI release, Stage 3 confirmatory study, and post-MVP stateful/temporal extensions.
