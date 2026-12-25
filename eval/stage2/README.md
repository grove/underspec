# Stage 2 Preregistration Package & Evaluation Harness (`eval-prereg-v1`)

Implements **Stage 2** of [ADR-0006](../../docs/adr/0006-preregistered-falsification-protocol.md).

> **Contamination guard:** **Zero held-out Stage 2 specifications** may be opened, copied, or committed before the annotated git tag `eval-prereg-v1` is created and pushed.

## Modules

- `manifest.py` — Strict schema & contamination validator for 12–16 held-out un-decomposed prose specs (8–10 underspecified + 4–6 negative controls, `v1 -> v2` in same `split_id`, `>= 50%` post-cutoff/private/freshly authored, zero overlap with `resume.md`, `pricing`/`voucher`, `tiebreak`, or `benchmarks/corpus/`, equalized `A1`/`A3` budget parity, `K = 3`).
- `workspace.py` — Single-commit git-scrubbed workspace generator refusing `ground-truth`/`.git`/`spoilers` paths and writing `TASK_BUDGET.json`.
- `compliance.py` — Transcript compliance parser verifying `A1` invoked Python/Z3, `A3` invoked `underspec check` + `underspec replay`, and `A4-Underspec` invoked `underspec recheck` with `0` LLM calls (reporting ITT and per-protocol rates).
- `blind.py` — Anonymized uniform Markdown report renderer stripping arm/tool identifiers, file paths, and exit-code fingerprints under deterministic shuffled opaque IDs (`R001`, ...).
- `stats.py` — Exact Cohen's `κ`, paired differences of per-task means, `pass^3` consistency, top-3 question-cap recovery (abstentions in denominator), question precision, unnecessary interruptions, separate `A4-Underspec` zero-LLM latency, ADR-0006 hard integrity gates, Stage 2 pass criteria, and 3-way pivot classification.

## Pre-Tag Checklist (cut `eval-prereg-v1` BEFORE opening held-out specs)

- [ ] Confirm Stage 1 ([`eval/stage1/`](../stage1/README.md)) passed on the candidate engine.
- [ ] Pin exact `skills/underspec/SKILL.md` version (`version:` frontmatter).
- [ ] Pin exact CLI git tag and `z3_version` (`uvx --from git+https://github.com/grove/underspec@<tag> underspec --version`).
- [ ] Lock the single primary frontier coding-agent model ID/snapshot and production-default temperature.
- [ ] Commit the validated task manifest (zero held-out spec contents opened yet, acceptable alternate phrasings documented before running any arm).
- [ ] Confirm equalized dollar/token/turn/wall-clock budgets across `A1` and `A3` via `validate_manifest(...)`.
- [ ] Lock the blinded two-reviewer scoring rubric and ADR-0006 thresholds (`+20 pp` discovery uplift with `pass^3 > 0`, OR within `5 pp` with `>= 40%` cost/effort reduction AND `>= 90%` zero-LLM `A4` recheck coverage).
- [ ] Cut and push the annotated tag:
  ```sh
  git tag -a eval-prereg-v1 -m "Lock Stage 2 preregistration manifest, rubric, SKILL.md, and thresholds"
  git push origin eval-prereg-v1
  ```

## Offline Dry Run

```sh
uv run pytest tests/test_stage2_harness.py
```
