# Preregistered three-stage falsification protocol and go/no-go thresholds

PR #1's proposed monolithic U6 pilot (20 historical snapshots + 20 negative controls, single run per condition, "+3 net historical decisions recovered") is both operationally heavy and statistically underpowered: [research on evaluation protocols](https://github.com/grove/underspec/issues/5) showed that `+3` on `N=20` yields exact two-sided McNemar `p = 0.250–0.375` (~15% false-positive rate under 30% null discordance) and `<19%` power for a true `+15 pp` gain. Meanwhile, the [baseline raw-Z3 stress test](https://github.com/grove/underspec/issues/8) proved that a structured-prompt agent with raw Z3 is much stronger than assumed on pre-decomposed specs (8/8 verdict classes and 8/8 Step-2 weak-fix detections), while exposing concrete boilerplate (~93.4 KB across 8 specs) and solver footguns.

To falsify or validate Underspec cheaply and rigorously without conflating methodology, computational search, translation, and persistence, Underspec adopts a **preregistered three-stage gated falsification funnel** with a **five-arm ablation ladder (A0–A4)**.

## Considered Options

- **Keep PR #1's monolithic single-run 40-case U6 pilot**: Front-loads expensive human curation before testing whether the engine beats raw Z3 on frozen models, and lacks statistical power to separate real gains from agent stochasticity.
- **Evaluate only end-to-end (`A3` vs. `A0`)**: Conflates methodology (`SKILL.md`), solver engine, ambiguity-preserving translation, and persistent replay—making it impossible to tell what actually drove any win or loss.
- **Test only on the existing 8-case pre-decomposed corpus**: Repeats [#8](https://github.com/grove/underspec/issues/8)'s caveat by hiding messy prose translation and ambiguity preservation.
- **Three-stage gated funnel with A0–A4 ablation ladder (selected)**: Kills weak mechanisms early with zero human grading (Stage 1), measures end-to-end value on held-out un-decomposed prose (Stage 2), and defers large-scale confirmatory testing until Stage 2 empirically justifies it (Stage 3).

## Consequences

### 1. Three-stage gated funnel

1. **Stage 1 — Automated Engine & Replay Gate (0 human grading):** 12–16 frozen **Formal Models** (synthetic multi-rule scaling families + corpus-shaped cases including negative controls and `v1 -> v2` weak-fix revisions), `K = 3–5` trials per arm (`A2-RawZ3` vs. `A2-CLI`, plus `A4` replay). Scored by 100% deterministic code graders (witness replay, exact verdict class, totality separation, MUS accuracy, tokens/cost).
2. **Stage 2 — Lean End-to-End Falsification Pilot:** 12–16 held-out, git-scrubbed, **un-decomposed** prose **Specifications** (8–10 underspecified + 4–6 negative controls: explicit rule, intentional freedom, inconsistent rules, insufficient evidence), each paired with a `v1 -> v2` revision. `K = 3` independent trials per task across `A0`, `A1`, `A3`, and `A4`. Scored with deterministic checks plus blinded two-reviewer grading (reporting Cohen's `κ`).
3. **Stage 3 — Post-MVP Confirmatory Study (out of scope for MVP):** Powered a priori from Stage 2's empirical variance across `>= 2` frontier model families (typically `N = 30–50` positive + `20–30` controls, cluster-adjusted SEs).

### 2. Five-arm ablation ladder (A0–A4)

| Arm | Setup | Contrast isolated |
| --- | --- | --- |
| **A0** | Bare coding agent + ordinary tools (bash, Python, Z3) | Unassisted baseline (lighter sanity contrast, `K = 3`) |
| **A1** | Agent + fixed `SKILL.md` methodology + raw Z3/Python (no Underspec CLI) | `A1 - A0` = **Methodology (skill) gain** |
| **A2** | Identical frozen reviewed **Formal Model**, `A2-RawZ3` vs. `A2-CLI` | `A2-CLI - A2-RawZ3` = **Pure engine & schema-contract gain** |
| **A3** | Agent + identical `SKILL.md` (+ 1-page CLI command sheet) + Underspec CLI | `A3 - A1` = **End-to-end incremental value** (`A2 - A3` exposes translation gap) |
| **A4** | Revision persistence (`v1 -> v2` after owner disposition): `A4-Baseline` (`A1` + saved `v1` Markdown notes + `v2` prose) vs. `A4-Underspec` (offline `underspec recheck` with **0 LLM calls**; agent invoked only on new findings, `UNKNOWN`, or unmodeled/changed **Coverage Ledger** clauses) | `A4-Underspec - A4-Baseline` = **Persistent replay & CI regression gain** |

### 3. Preregistered go/no-go thresholds & pivot rules

- **Hard integrity gates (both Stage 1 & Stage 2, zero tolerance):**
  - `100%` of claims labeled `checked` pass standalone `underspec replay`.
  - `0` false `full_spec_clean_eligible: true` verdicts on non-total, inconsistent, or unmodeled controls.
  - No increase in unnecessary interruptions (false alarms) on negative controls relative to `A1`.
- **Stage 1 pass:** Strictly higher verdict/regression reliability than `A2-RawZ3` (`>= +15 pp` on totality, infeasibility, multi-reading, or revision traps) **OR** verdict parity with `>= 2×` lower tokens-to-success, authoring size, or wall-clock cost.
- **Stage 2 pass:**
  - **(i) Discovery uplift:** paired mean recovery `>= +20 pp` over `A1` with positive `pass^3` consistency; **OR**
  - **(ii) Efficiency & persistence win:** recovery within `5 pp` of `A1`, `>= 40%` lower total cost/tokens or reviewer effort, **AND** `>= 90%` offline `v1 -> v2` `recheck` coverage with `0` LLM calls.
- **Pre-committed pivot rules:**
  - `A2` passes, `A3 ≈ A1` → translation / **Model Trust Gate** bottleneck; fix translation before adding solver features.
  - `A3 ≈ A1` on `v1`, `A4` wins clearly → narrow product thesis to **executable decision persistence / CI regression checking**.
  - Only `A1 - A0` wins (`A2`, `A3`, `A4` fail) → product hypothesis falsified; keep open-source `SKILL.md` and drop standalone engine.

### 4. Variance, fairness, contamination, and blinding safeguards

- **Multi-trial paired inference:** `K = 3` trials in Stage 2 (`K = 3–5` in Stage 1), production-default temperature, analyzed via paired differences of per-task means plus `pass^3` consistency (never single-run McNemar on `N=20`).
- **Budget parity & Pareto reporting:** Strictly equalized dollar/token/turn/wall-clock caps across `A1` and `A3`; report accuracy vs. cost (tokens, dollars, wall-clock time, reviewer minutes) jointly. Record `A4-Underspec` zero-LLM recheck latency separately from agent-assisted delta reviews.
- **Top-3 question cap & multi-metric rubric:** Retain a **top-3 prioritized question cap** for the primary decision-recovery metric (preventing question spam) with abstentions kept in the denominator; report separately: question precision (`useful / surfaced`), unnecessary interruptions on negative controls, novel valid findings, and **Coverage Ledger** honesty.
- **Sourcing & contamination control:** Single-commit, git-scrubbed workspace per task; no dev examples (`resume.md`, pricing/voucher, tie-break) in evaluation splits; `>= 50%` post-cutoff, private/internal, or freshly authored/entity-renamed **Specifications**; `v1 -> v2` pairs kept in the same split; acceptable alternate phrasings documented before running either arm.
- **Transcript compliance & blinded grading:** Parse every trial transcript to confirm `A1` actually used Z3/Python and `A3` actually invoked `underspec check` + `replay` (report both intention-to-treat and per-protocol rates). Render all reports into a uniform, anonymized Markdown template scored independently by two reviewers (reporting Cohen's `κ`) before maintainer adjudication.
- **Preregistration lock & model scope:** Commit exact `SKILL.md` version, CLI version, model ID/snapshot, task manifest, rubric, and thresholds under an annotated git tag (`eval-prereg-v1`) **before** opening held-out Stage 2 cases. Run Stages 1–2 on **1 primary frontier coding-agent model** (escalating to `>= 2` model families in Stage 3).

`docs/evaluation.md` is left to be reconciled with this ADR during final MVP-specification synthesis.
