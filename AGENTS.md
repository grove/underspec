# AGENTS.md

Entry guide for working in `grove/underspec`. Ordinary work here needs only this repository and its local tools.

## Where truth lives (progressive disclosure)

Read only what applies to the task, in this precedence order:

1. **Settled architecture decisions** — `docs/adr/` supersedes earlier hypotheses in planning prose when they conflict:
   - `docs/adr/0001-declarative-envelope-and-expression-layer.md` (thin JSON declarative envelope + pure expressions lowering to typed JSON AST and SMT-LIB 2)
   - `docs/adr/0002-computational-primitives-and-solver-stack.md` (seven Z3/SMT-LIB 2 primitives, O(1) AST replay, deletion-based minimal UNSAT cores, 3-tier totality, enumerator strictly as a differential test oracle)
   - `docs/adr/0003-observers-permitted-variation-and-consumer-assumptions.md` (default identity observer, projection equivalence, first-class permitted variation, root-cause grouping/ranking, consumer assumptions)
   - `docs/adr/0004-translation-provenance-coverage-and-trust-gate.md` (clause inventory, `obligations` vs. `assumptions`, two-pass competing readings, 5-bucket Coverage Ledger, 4-part Model Trust Gate)
   - `docs/adr/0005-cli-skill-delivery-surface-and-exit-contract.md` (hybrid local CLI + compact `SKILL.md`, 4 commands, non-collapsible exit codes `0`/`10`/`20`/`2`/`1`, two-checkpoint owner loop)
   - `docs/adr/0006-preregistered-falsification-protocol.md` (3-stage gated falsification funnel, A0–A4 ablation ladder, `eval-prereg-v1` lock)
   - `docs/adr/0007-decision-persistence-and-drift-lifecycle.md` (`.underspec/<model_id>/` layout, separate `decisions.json`, optional `baseline.json`, offline prose-drift exiting `20`, zero-LLM 4-command CI sequence)
   - `docs/adr/0008-runtime-stack-packaging-and-solver-distribution.md` (Python `>=3.11`, `uv`/`hatchling`, stdlib + `z3-solver>=4.13,<6`, deterministic Z3 defaults, subprocess `cvc5`, single-source `skills/underspec/SKILL.md`, Ubuntu/macOS `arm64` CI)
2. **Project vocabulary** — `GLOSSARY.md` defines canonical terms (`Specification`, `Formal Model`, `Specification Class`, `Totality`, `Competing Reading`, `Observer`, `Witness`, `Divergence`, `Observation Equivalence`, `Permitted Variation`, `Consumer Assumption`, `Obligation`, `Modeling Assumption`, `Coverage Ledger`, `Splitting Witness`, `Model Trust Gate`, `Decision Record`, `Baseline`, `Regression Witness`). Use them consistently.
3. **Unified MVP specification & docs** — `README.md`, `docs/architecture.md` (canonical `underspec.model/v1` schema, BNF expression grammar, digests, CLI/bundle/witness contracts), `docs/analysis.md`, `docs/product.md`, `docs/evaluation.md`, `docs/implementation.md`, and `examples/resume.md`.
4. **Evaluation harnesses & Agent Skill** — `skills/underspec/SKILL.md` (single-source skill bundled into the wheel), `eval/stage1/README.md` (Stage 1 automated engine/replay gate), and `eval/stage2/README.md` (Stage 2 preregistration package & `eval-prereg-v1` checklist). Do not open or commit held-out Stage 2 specs before tagging `eval-prereg-v1`.
5. **Benchmark testbed** — `benchmarks/corpus/README.md`.

## Status and local verification

- **Current stage:** MVP implementation complete on `main` (all tickets `#20`–`#27` merged). Includes the `src/underspec/` package and 4-command CLI (`validate`, `replay`, `check`, `recheck` + `--version`), single-source `skills/underspec/SKILL.md`, test-only differential oracle (`tests/oracle/`), and Stage 1 / Stage 2 evaluation harnesses (`eval/stage1/`, `eval/stage2/`). Pre-PyPI install: `uvx --from git+https://github.com/grove/underspec@<tag> underspec`.
- **Standard CI checks (offline, zero network calls):**

  ```sh
  uv run ruff check src tests eval
  uv run ruff format --check src tests eval
  uv run mypy src
  uv run pytest
  python3 benchmarks/corpus/verify_corpus.py
  ```

- Run the relevant checks after changes (always include `python3 benchmarks/corpus/verify_corpus.py` after changes affecting `benchmarks/corpus/` or modeling rules), and report the exact commands and observed results.

## Working boundaries and evidence rules

- **Spoiler safety:** When running a baseline, candidate, or evaluation task on `benchmarks/corpus/specs/`, do **not** read `benchmarks/corpus/ground-truth/` unless the task explicitly asks to inspect or update the oracle.
- **Honest verdicts:** Never treat `UNKNOWN`, timed-out, incomplete, or unexecuted checks as `UNSAT` or "clean". Keep `Formal Model` results distinct from `Specification` prose adequacy, and single-model `Divergence` distinct from `Competing Reading` conflicts.
- **Witness integrity:** Positive `SAT` witnesses must be independently replayable; do not claim verification from prose reasoning alone.
- **Authority:** Preserve existing checks, acceptance criteria, and settled ADRs. Ask the decision owner before changing settled commitments, weakening checks, or modifying unrelated work.
- **Scope:** Keep edits minimal and grounded in the task. Update `GLOSSARY.md` or add an ADR in `docs/adr/` only when a decision or term is actually settled.
- **Review:** Author self-checks are not independent review. Before merging changes to governing semantics, checkers, or corpus ground truth, flag what needs independent review.

## Provenance

This guide incorporates selective practices from [Adaptive Agentic Software Engineering (AASE)](https://github.com/grove/adaptive-agentic-software-engineering) reviewed at commit `26bd54d3d47a44ab126f9d751a178538460f6d5a` (2026-12-16). It is a reference record only; this project does not depend on AASE.

## Agent skills

### Issue tracker

Issues and specs are tracked in GitHub Issues for `grove/underspec`. See `docs/agents/issue-tracker.md`.

### Domain docs

Single-context domain docs: root `GLOSSARY.md` plus `docs/adr/`. See `docs/agents/domain.md`.
