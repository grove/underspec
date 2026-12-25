# Stage 1 Automated Engine & Replay Evaluation Harness

Implements **Stage 1** of [ADR-0006](../../docs/adr/0006-preregistered-falsification-protocol.md) (0 human grading, 100% deterministic code graders) over 14 frozen **Formal Models** (`underspec.model/v1`): 8 corpus-shaped models (derived from `benchmarks/corpus/specs/` only) and 6 synthetic multi-rule / scaling / edge-case families, including `v1 -> v2` weak-fix revision pairs.

## Pinning the CLI Version

Before executing any live Stage 1 comparison, pin the exact released git tag via `uvx`:

```sh
uvx --from git+https://github.com/grove/underspec@<tag> underspec --version
```

Record that exact tag, `z3_version`, and model ID/snapshot alongside the trial outputs.

## Modules

- `models.py` — 14 frozen `Stage1Task` entries with verified ground-truth verdicts, expected minimal MUS cores, `full_spec_clean_eligible` expectations, and paired `v1 -> v2` weak-fix revisions.
- `grader.py` — Deterministic graders enforcing the two zero-tolerance hard integrity gates (`100%` standalone `underspec replay` integrity and `0` false `full_spec_clean_eligible: true` verdicts) plus verdict, totality, MUS, and revision checks.
- `runner.py` — `K = 3–5` multi-trial paired runner comparing `A2-CLI` vs `A2-RawZ3` plus offline `A4` `recheck` timing/pass rate, evaluating the Stage 1 pass threshold (`>= +15 pp` reliability OR verdict parity with `>= 2×` lower authoring bytes, wall-clock time, or tokens) and rendering JSON + Markdown summaries.

## Running Offline

```sh
uv run pytest tests/test_stage1_harness.py
```

Live `A2-RawZ3` runs plug directly into `evaluate_stage1(tasks, cli_records, raw_records, trials_per_task=3)` using normalized `TrialRecord` objects parsed from raw-Z3 agent transcripts.
