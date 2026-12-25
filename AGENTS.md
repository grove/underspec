# AGENTS.md

Entry guide for working in `grove/underspec`. Ordinary work here needs only this repository and its local tools.

## Where truth lives (progressive disclosure)

Read only what applies to the task, in this precedence order:

1. **Settled architecture decisions** — `docs/adr/` supersedes earlier hypotheses in `docs/` planning prose when they conflict:
   - `docs/adr/0001-declarative-envelope-and-expression-layer.md` (thin JSON declarative envelope + pure expressions lowering to typed JSON AST and SMT-LIB 2)
   - `docs/adr/0002-computational-primitives-and-solver-stack.md` (seven Z3/SMT-LIB 2 primitives, O(1) AST replay, deletion-based minimal UNSAT cores, 3-tier totality, enumerator strictly as a differential test oracle)
2. **Project vocabulary** — `GLOSSARY.md` defines canonical terms (`Specification`, `Formal Model`, `Specification Class`, `Totality`, `Competing Reading`, `Observer`, `Witness`, `Divergence`). Use them consistently.
3. **Design & semantics** — `README.md`, `docs/analysis.md`, `docs/architecture.md`, `docs/evaluation.md`, `docs/implementation.md`, and `examples/resume.md`.
4. **Active work & open questions** — GitHub wayfinder map `#2` and open issues (`#11`–`#15`). Treat those as the live record; do not duplicate tracking in new Markdown files.
5. **Benchmark testbed** — `benchmarks/corpus/README.md`.

## Status and local verification

- **Current stage:** Design and decision testbed. There is no installable `underspec` CLI or `src/` package yet.
- **Standard check (offline, zero dependencies, < 1s):**

  ```sh
  python3 benchmarks/corpus/verify_corpus.py
  ```

- Run this check after any change affecting `benchmarks/corpus/` or related modeling rules, and report the exact command and observed result.

## Working boundaries and evidence rules

- **Spoiler safety:** When running a baseline, candidate, or evaluation task on `benchmarks/corpus/specs/`, do **not** read `benchmarks/corpus/ground-truth/` unless the task explicitly asks to inspect or update the oracle.
- **Honest verdicts:** Never treat `UNKNOWN`, timed-out, incomplete, or unexecuted checks as `UNSAT` or "clean". Keep `Formal Model` results distinct from `Specification` prose adequacy, and single-model `Divergence` distinct from `Competing Reading` conflicts.
- **Witness integrity:** Positive `SAT` witnesses must be independently replayable; do not claim verification from prose reasoning alone.
- **Authority:** Preserve existing checks, acceptance criteria, and settled ADRs. Ask the decision owner before changing settled commitments, weakening checks, or modifying unrelated work.
- **Scope:** Keep edits minimal and grounded in the task. Update `GLOSSARY.md` or add an ADR in `docs/adr/` only when a decision or term is actually settled.
- **Review:** Author self-checks are not independent review. Before merging changes to governing semantics, checkers, or corpus ground truth, flag what needs independent review.

## Provenance

This guide incorporates selective practices from [Adaptive Agentic Software Engineering (AASE)](https://github.com/grove/adaptive-agentic-software-engineering) reviewed at commit `26bd54d3d47a44ab126f9d751a178538460f6d5a` (2026-12-16). It is a reference record only; this project does not depend on AASE.
