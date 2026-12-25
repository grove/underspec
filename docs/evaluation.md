# Build and evaluation plan

[Underspec](../README.md) · Preregistered falsification protocol (reconciled with [ADR-0006](adr/0006-preregistered-falsification-protocol.md))

The project must demonstrate two things separately: (1) trustworthy, replayable computational evidence within a declared **Formal Model**, and (2) measurable added value over a capable coding agent with a strong specification-review skill and ordinary engineering tools (including direct access to Z3).

This protocol **supersedes PR #1's monolithic single-run 40-case U6 pilot** (`+3` net historical decisions recovered on `N = 20`), which was shown to be statistically underpowered (exact two-sided McNemar `p = 0.250–0.375`, ~15% false-positive rate under 30% null discordance, `< 19%` power for a true `+15 pp` gain; see [#5](https://github.com/grove/underspec/issues/5)). Meanwhile, the [baseline raw-Z3 stress test](https://github.com/grove/underspec/issues/8) demonstrated that a structured-prompt agent with raw Z3 is much stronger than initially assumed on pre-decomposed specs (8/8 verdict classes, 8/8 weak-fix traps), while exposing ~93.4 KB of repeated boilerplate, non-minimal `unsat_core()` footguns, single-model overlap undercounting, global `EnumSort` collisions, and zero native multi-reading/provenance layer.

The experiment is explicitly designed to **falsify** the standalone product hypothesis if evidence warrants it.

## Observed Stage 1 and Stage 2 status

Stage 1 completed with `parity_efficiency_win`: the A2 CLI arm matched deterministic
reliability while materially reducing authoring, wall-clock, and post-model cost.
That result supports the engine-efficiency mechanism, not the broad engineering-outcome
claim.

Stage 2 ran under `eval-prereg-v1` and **did not pass**. A3 matched A1 at 11.11%
paired task-mean recovery (`A3 - A1 = 0.0 pp`) and the hard integrity gates failed:
per-trial replay mismatches, one false full-spec clean claim, five authority leakages,
zero fresh promotion of 314 consequential claims, and 0% A4 zero-LLM recheck coverage.
Raw reviewer kappa was 0.042; all outcome-affecting disagreements were adjudicated,
and disagreement remains a protocol limitation. The locked result requires
`hard_integrity_gate_failed`; no Stage 3 GO or product-success claim follows from it.

Stage 3 work is therefore preparation only. A powered Stage 3 run is blocked until
the representation, promotion, operation-selection, grading-reliability, and
persistence failures are addressed through a new preregistered hypothesis.

## 1. Three-stage gated falsification funnel

| Stage | Scope & sample | Trials & graders | Purpose |
| --- | --- | --- | --- |
| **Stage 1 — Automated Engine & Replay Gate** | 12–16 frozen **Formal Models** (synthetic multi-rule scaling families + corpus-shaped cases including negative controls and `v1 -> v2` weak-fix revisions) | `K = 3–5` trials per arm (`A2-RawZ3` vs. `A2-CLI`, plus `A4` replay); **0 human grading**, 100% deterministic code graders | Isolate pure engine, schema-contract, totality, MUS, multi-reading, and replay value before incurring human review cost. |
| **Stage 2 — Lean End-to-End Falsification Pilot** | 12–16 held-out, git-scrubbed, **un-decomposed** prose **Specifications** (8–10 underspecified + 4–6 negative controls: explicit rule, intentional freedom, inconsistent rules, insufficient evidence), each paired with a `v1 -> v2` revision | `K = 3` independent trials per task across `A0`, `A1`, `A3`, and `A4`; deterministic checks + blinded two-reviewer grading (reporting Cohen's `κ`) | Measure end-to-end value on realistic messy prose, translation faithfulness, **Model Trust Gate**, and offline revision persistence. |
| **Stage 3 — Confirmatory Study (preparation only)** | Powered a priori from Stage 2's empirical variance across `>= 2` frontier model families (typically `N = 30–50` positive + `20–30` controls, cluster-adjusted SEs) | Preregistered separately; execution remains blocked after Stage 2 hard-gate failure | Confirm generalizability only after a future preregistered gate passes. |

The existing 8-case [adversarial benchmark corpus](../benchmarks/corpus/README.md) (`benchmarks/corpus/specs/`) and [worked example](../examples/resume.md) are **development and decision testbeds only** — never held-out Stage 2 evaluation splits.

## 2. Five-arm ablation ladder (`A0`–`A4`)

| Arm | Setup | Contrast isolated |
| --- | --- | --- |
| **A0** | Bare coding agent + ordinary tools (`bash`, Python, Z3) | Unassisted baseline (sanity contrast, `K = 3`) |
| **A1** | Agent + fixed `skills/underspec/SKILL.md` methodology + raw Z3/Python (no Underspec CLI) | `A1 - A0` = **Methodology (skill) gain** |
| **A2** | Identical frozen reviewed **Formal Model**: `A2-RawZ3` vs. `A2-CLI` | `A2-CLI - A2-RawZ3` = **Pure engine & schema-contract gain** |
| **A3** | Agent + identical `SKILL.md` (+ 1-page CLI command sheet) + Underspec CLI | `A3 - A1` = **End-to-end incremental value** (`A2 - A3` exposes translation gap) |
| **A4** | Revision persistence (`v1 -> v2` after owner disposition): `A4-Baseline` (`A1` + saved `v1` Markdown notes + `v2` prose) vs. `A4-Underspec` (offline `underspec recheck` with **0 LLM calls**; agent invoked only on new findings, `UNKNOWN`, or unmodeled/changed **Coverage Ledger** clauses) | `A4-Underspec - A4-Baseline` = **Persistent replay & CI regression gain** |

Gains from `A1 - A0` alone are **not** evidence for the standalone engine.

## 3. Hard integrity gates, pass thresholds, and pivot rules

### Hard integrity gates (Stage 1 & Stage 2, zero tolerance)

- `100%` of claims labeled `checked` pass standalone `underspec replay`.
- `0` false `full_spec_clean_eligible: true` verdicts on non-total, inconsistent, or unmodeled controls.
- No increase in unnecessary interruptions (false alarms) on negative controls relative to `A1`.

### Stage 1 pass threshold

- Strictly higher verdict/regression reliability than `A2-RawZ3` (`>= +15 pp` on **Totality**, infeasibility, multi-reading, or revision traps), **OR**
- Verdict parity with `>= 2×` lower tokens-to-success, authoring size, or wall-clock cost.

### Stage 2 pass threshold

- **(i) Discovery uplift:** paired mean recovery `>= +20 pp` over `A1` with positive `pass^3` consistency; **OR**
- **(ii) Efficiency & persistence win:** recovery within `5 pp` of `A1`, `>= 40%` lower total cost/tokens or reviewer effort, **AND** `>= 90%` offline `v1 -> v2` `recheck` coverage with `0` LLM calls.

### Pre-committed 3-way pivot rules

| Observed outcome | Action |
| --- | --- |
| `A2` passes, `A3 ≈ A1` | Translation / **Model Trust Gate** bottleneck — fix translation before adding solver features. |
| `A3 ≈ A1` on `v1`, `A4` wins clearly | Narrow product thesis to **executable decision persistence / CI regression checking**. |
| Only `A1 - A0` wins (`A2`, `A3`, `A4` fail) | Standalone product hypothesis falsified — keep open-source `SKILL.md` and drop standalone engine. |

## 4. What to measure

| Measure | Definition |
| --- | --- |
| Decision recovery | Snapshots where the target decision appears within the **top-3 prioritized questions** (abstentions kept in denominator) |
| Question precision | Distinct, actionable decisions divided by all surfaced questions |
| Unnecessary interruptions | Negative controls where reviewers are asked to settle an explicit or intentionally permitted choice |
| Evidence integrity | Findings passing standalone `underspec replay` divided by all findings presented as `checked` |
| **Coverage Ledger** honesty | Clauses accurately classified across `modeled`, `competing_readings`, `abstracted`, `unmodeled_unsupported`, `non_normative`; false `full_spec_clean_eligible: true` counted separately |
| Verdict & MUS reliability | Exact verdict class match (**Totality**, `inconsistent`, `divergence`, `reading_conflict`, `regression`) and minimal/deterministic MUS accuracy |
| Persistence | `v1 -> v2` **Regression Witnesses** and **Baselines** rechecked offline with `0` LLM calls |
| Cost & effort | Tokens, dollars, wall-clock time (reporting zero-LLM `A4-Underspec` latency separately), authoring bytes, and reviewer minutes |

## 5. Statistical, fairness, contamination, and blinding safeguards

- **Multi-trial paired inference:** `K = 3–5` trials in Stage 1 and `K = 3` in Stage 2 at production-default temperature; analyze paired differences of per-task means plus `pass^3` consistency (never single-run McNemar on `N = 20`).
- **Budget parity & Pareto reporting:** Strictly equalized dollar/token/turn/wall-clock caps across `A1` and `A3`; report accuracy vs. cost jointly. Do not weaken `A1`'s prompt or withhold Z3/Python.
- **Top-3 question cap:** Primary decision-recovery metric caps surfaced questions at 3 to prevent question spam; novel valid findings are tracked separately.
- **Sourcing & contamination control:** Single-commit, git-scrubbed workspace per task; exclude dev examples (`resume.md`, pricing/voucher, tie-break, `benchmarks/corpus/`) from evaluation splits; `>= 50%` post-cutoff, private/internal, or freshly authored/entity-renamed **Specifications**; `v1 -> v2` pairs kept in the same split; acceptable alternate phrasings documented before running any arm.
- **Transcript compliance:** Parse every trial transcript to confirm `A1` actually invoked Z3/Python and `A3` actually invoked `underspec check` + `replay`. Report both intention-to-treat and per-protocol rates.
- **Blinded two-rater review (Stage 2):** Render all reports into a uniform, anonymized Markdown template scored independently by two reviewers (reporting Cohen's `κ`) before maintainer adjudication.
- **Preregistration lock (`eval-prereg-v1`):** Commit exact `SKILL.md` version, CLI version/tag, primary frontier model ID/snapshot, task manifest, rubric, and thresholds under an annotated git tag `eval-prereg-v1` **before** opening held-out Stage 2 cases. Stages 1–2 run on **1 primary frontier coding-agent model** (escalating to `>= 2` model families in Stage 3).

## 6. Differential correctness gate (before Stage 1)

Before running Stage 1, the engine itself must pass deterministic offline verification via the **test-only** small-domain exhaustive enumerator oracle (`pytest` + `hypothesis`) cross-checking the Z3 SMT-LIB 2 lowering across:

- `01`–`05`, `07`, `08` corpus-shaped single-operation contracts (with `06` multi-step lifecycle explicitly marked `unmodeled_unsupported` in coverage),
- vacuous empty `D`, partial **Totality** holes vs. global `inconsistent`, 3-tier **Totality** agreement,
- `set`/`seq` ordering & padding, `optional<T>` totality, Euclidean `div`/`mod`/`div_or`/`mod_or` boundary values,
- `permitted_variations` classification (`fields`, `observer`, `expr`, `when`), `competing_readings` **Splitting Witnesses** (never silently pinned),
- deterministic deletion-based MUS minimality,
- fail-closed `replay` (digest mismatch, forged totals, nonexistent enum/event),
- `recheck` weak-fix traps (e.g., checkpoint-7-only fix catching checkpoint-8, `02` archived cursor, `03` order-only fix) and `decisions.json` prose-drift invalidation (`line_shifted` vs. `text_changed` vs. `unindexed_file_change`).

The current Stage 2 result does not justify a powered Stage 3 run or a broad product
claim. Work on Stage 3 now is limited to harness/readiness preparation; running a
confirmatory study would require a new preregistered hypothesis and fresh integrity
gates. Post-MVP stateful/temporal backends and hosted delivery remain out of scope.
