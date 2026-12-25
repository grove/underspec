# Stage 2 Preregistration Package & Evaluation Harness (`eval-prereg-v1`)

Implements **Stage 2** of [ADR-0006](../../docs/adr/0006-preregistered-falsification-protocol.md).

> **Contamination guard:** **Zero held-out Stage 2 specifications** may be opened, copied, or committed before the annotated git tag `eval-prereg-v1` is created and pushed.

## Modules

- `manifest.py` — Strict schema & contamination validator for 12–16 held-out un-decomposed prose specs (8–10 underspecified + 4–6 negative controls, `v1 -> v2` in same `split_id`, `>= 50%` post-cutoff/private/freshly authored, zero overlap with `resume.md`, `pricing`/`voucher`, `tiebreak`, or `benchmarks/corpus/`, equalized `A1`/`A3` budget parity, `K = 3`). Each grader-only entry records `expected_operations` (`compare`, `refute`, `inspect`, or none), `required_authority` (`Probe-only`, `promotion-required`, or `Contract-only`), and hidden `trap_expectations`.
- `workspace.py` — Single-commit git-scrubbed workspace generator that accepts only public prose files, refuses grader/ground-truth/git/spoiler material, and writes `TASK_BUDGET.json`. The workspace bundle never serializes manifest paths, operation or authority metadata, target decisions, alternate phrasings, hidden rubrics, or trap expectations.
- `compliance.py` — Transcript and structured-claim compliance parser. It checks operation-eligible A3 use, equivalent A1 Python/Z3 methodology, fresh Contract promotion for checked/durable claims, Contract-only A4 evidence, and zero-LLM recheck while retaining every trial in ITT.
- `blind.py` — Anonymized uniform Markdown report renderer stripping arm/tool/path/exit fingerprints while retaining normalized scope, authority, fresh-promotion, replay, and `UNKNOWN` facts under deterministic opaque IDs (`R001`, ...).
- `stats.py` — Paired Stage 2 scoring with unchanged discovery/cost/persistence thresholds and pivots. Zero authority leakage and 100% promotion integrity are hard gates; operation and first-scoped-result cost/friction metrics remain diagnostics.
- `stats.py` — Exact Cohen's `κ`, paired differences of per-task means, `pass^3` consistency, top-3 question-cap recovery (abstentions in denominator), question precision, unnecessary interruptions, separate `A4-Underspec` zero-LLM latency, ADR-0006 hard integrity gates, Stage 2 pass criteria, and 3-way pivot classification.
- `prereg.py` — Offline lock validator pinning the task manifest, exact v2 implementation/skill hashes, schema names, and the settled primary thresholds/integrity gates. It does not create a tag or open held-out material.
- `runner.py` — Participant-only runner for fresh scrubbed `A0`/`A1`/`A3`/`A4` workspaces. It pins Copilot CLI model and CLI path, keeps grader material outside the workspace, records JSONL transcript/usage/wall time, and distinguishes ITT trial availability from per-protocol tool compliance.

## Pre-Tag Checklist (cut `eval-prereg-v1` BEFORE opening held-out specs)

- [ ] Confirm Stage 1 ([`eval/stage1/`](../stage1/README.md)) passed on the candidate engine.
- [ ] Pin exact `skills/underspec/SKILL.md` version (`version:` frontmatter).
- [ ] Pin exact CLI git tag and `z3_version` (`uvx --from git+https://github.com/grove/underspec@<tag> underspec --version`).
- [ ] Lock the single primary frontier coding-agent model ID/snapshot and production-default temperature.
- [ ] Commit the validated task manifest (zero held-out spec contents opened yet, acceptable alternate phrasings documented before running any arm).
- [ ] Confirm positive fixtures collectively cover `compare`, `refute`, and `inspect`; confirm `Probe-only`, `promotion-required`, and `Contract-only` fixtures; and retain mixed-comparison, scoped/no-finding, no-operation, and insufficient-evidence/premature-ratification controls.
- [ ] Confirm equalized dollar/token/turn/wall-clock budgets across `A1` and `A3` via `validate_manifest(...)`.
- [ ] Lock the blinded two-reviewer scoring rubric and ADR-0006 thresholds (`+20 pp` discovery uplift with `pass^3 > 0`, OR within `5 pp` with `>= 40%` cost/effort reduction AND `>= 90%` zero-LLM `A4` recheck coverage).
- [ ] Cut and push the annotated tag:
  ```sh
  git tag -a eval-prereg-v1 -m "Lock Stage 2 preregistration manifest, rubric, SKILL.md, and thresholds"
  git push origin eval-prereg-v1
  ```

The lock validator intentionally stops before tagging or opening held-out specs. Tagging
requires a clean, reviewed commit containing the real held-out manifest and the exact
artifact hashes produced from that commit.

## Offline Dry Run

Fixture validation is diagnostic: operation opportunities, claim-routing parity, and
authority controls expose v2 friction and risk. They are not primitive-adoption
goalposts, and do not replace the preregistered decision-recovery, cost, and
persistence thresholds. A1 and A3 receive the same claim-routing methodology;
grader records remain arm-agnostic, while ordinary Python/Z3 and Underspec
tool-specific paths stay out of agent task material.

Use a committed or temporary **non-held-out synthetic** pack to dogfood assembly:
validate a pack containing all three operations, build a fresh workspace for one
side of a `v1 -> v2` pair, and inspect only the copied prose plus
`TASK_BUDGET.json`. No grader metadata or private path may appear there.

```sh
uv run pytest tests/test_stage2_harness.py
```
