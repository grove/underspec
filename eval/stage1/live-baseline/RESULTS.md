# Stage 1 Live Empirical Baseline (`A2-CLI` vs. `A2-RawZ3` + `A4`)

Executed for [grove/underspec#37](https://github.com/grove/underspec/issues/37) on map [grove/underspec#36](https://github.com/grove/underspec/issues/36) following [ADR-0006](../../../docs/adr/0006-preregistered-falsification-protocol.md) and [`eval/stage1/`](../README.md).

## 1. Execution Provenance & Isolation

- **Date:** 2026-12-25
- **Underspec CLI & commit pin:** `underspec 0.1.0` (`model=underspec.model/v1`, `result=underspec.result/v1`) at commit `913aa8b377c5cf0b8f9559bd9d18f3240e32660d`
- **Solver version (both arms):** `z3-solver==5.5.0` (CPython 3.13.14)
- **Primary frontier coding agent (`A2-RawZ3`):** GitHub Copilot CLI `1.0.122` (`copilot-agent 1.0.115`), model `claude-opus-5.6` (`reasoningEffort=medium`, production defaults)
- **Design:** 14 frozen `underspec.model/v1` tasks (`load_stage1_tasks()`), `K = 3` independent trials per arm (**42 `A2-CLI` trials**, **42 live `A2-RawZ3` trials**, plus **9 `A4` offline `recheck` trials** across the 3 `v1 -> v2` weak-fix revision pairs: `s1-01-idempotency`, `s1-02-resume-boundary`, `s1-14-policy-6d`).
- **Isolation & fairness:** Each `A2-RawZ3` trial ran in a clean isolated temp directory outside the repository with `--disable-builtin-mcps --disable-mcp-server openwiki --no-custom-instructions --no-ask-user`, using an isolated venv containing **only** `z3-solver==5.5.0` (`import underspec` → `ModuleNotFoundError`). The prompt supplied exact `underspec.model/v1` semantics and `underspec.witness/v1` output fields (including `model_ast_digest` and `"default_identity"`) so `A2-RawZ3` was never penalized on undocumented schema trivia.
- **Transcript compliance (ADR-0006 §4):** **42/42 (100%)** — every `A2-RawZ3` agent authored `solve.py`, executed it with the isolated Z3 interpreter inside its session, and emitted `result.json` with `0` permission denials and `0` timeouts.

## 2. Stage 1 Official Summary (`evaluate_stage1`)

- **Tasks:** 14 | **Trials/task (`K`):** 3
- **Hard integrity gates passed:** `True` (`42/42` standalone `underspec replay` pass on both arms; `0/42` false `full_spec_clean_eligible: true` on both arms)
- **Stage 1 verdict:** **`PASS`** — `parity_efficiency_win` (`delta = +0.0 pp`, `bytes = 11.12x`, `time = 596.07x`, `tokens = infx`)

| Metric | `A2-CLI` | `A2-RawZ3` | Ratio / Delta |
| --- | ---: | ---: | ---: |
| Verdict + Totality + MUS + Revision Reliability | 100.0% (42/42) | 100.0% (42/42) | +0.0 pp |
| Hard Integrity Gate 1 (`underspec replay`) | 100.0% (42/42) | 100.0% (42/42) | 0 failures |
| Hard Integrity Gate 2 (no false `full_spec_clean_eligible`) | 100.0% (42/42) | 100.0% (42/42) | 0 false cleans |
| Mean authoring bytes | 731 B | 8,125 B | **11.12×** (341,257 B total) |
| Mean wall-clock time (s) | 0.062 s | 36.929 s | **596.07×** |
| Pure script execution time (post-authoring `solve.py`) | 0.062 s | 0.085 s | **1.37×** |
| Mean tokens (total / non-cached / output) | 0 | 46,051 / 16,848 / 4,394 | **∞** (1,934,154 total across 42 trials; mean 3.0 API calls) |
| `A4` offline `recheck` pass rate (`v1 -> v2` weak fixes) | 100.0% (9/9) | 100.0% (9/9, re-authored) | `A4` mean **0.084 s**, **0 LLM tokens** |

## 3. Per-Task Breakdown (14 Frozen Formal Models, `K = 3`)

| Task ID | Family | `A2-CLI` Rel / Gates | `A2-RawZ3` Rel / Gates | Model Bytes | RawZ3 Mean Bytes (Ratio) | CLI Mean Wall | RawZ3 Mean Wall | RawZ3 Mean Tokens |
| --- | --- | :---: | :---: | ---: | ---: | ---: | ---: | ---: |
| `s1-01-idempotency` (+v2) | corpus | 3/3 · 3/3 | 3/3 · 3/3 | 1,754 | 10,761 (6.1×) | 0.144 s | 46.0 s | 51,096 |
| `s1-02-resume-boundary` (+v2) | corpus | 3/3 · 3/3 | 3/3 · 3/3 | 1,068 | 14,713 (13.8×) | 0.022 s | 63.4 s | 61,514 |
| `s1-03-promo-pricing` | corpus | 3/3 · 3/3 | 3/3 · 3/3 | 896 | 11,192 (12.5×) | 0.060 s | 48.4 s | 48,499 |
| `s1-04-quota-hole` | corpus | 3/3 · 3/3 | 3/3 · 3/3 | 900 | 8,808 (9.8×) | 0.018 s | 37.9 s | 45,653 |
| `s1-05-rbac` | corpus | 3/3 · 3/3 | 3/3 · 3/3 | 1,423 | 8,624 (6.1×) | 0.092 s | 37.8 s | 46,151 |
| `s1-06-lifecycle-unmodeled` | corpus | 3/3 · 3/3 | 3/3 · 3/3 | 488 | 5,600 (11.5×) | 0.006 s | 28.7 s | 46,711 |
| `s1-07-tiebreak-control` | corpus | 3/3 · 3/3 | 3/3 · 3/3 | 574 | 6,459 (11.3×) | 0.010 s | 30.9 s | 42,803 |
| `s1-08-retention-conflict` | corpus | 3/3 · 3/3 | 3/3 · 3/3 | 582 | 5,583 (9.6×) | 0.003 s | 30.3 s | 42,399 |
| `s1-09-tier2-hole` | synthetic | 3/3 · 3/3 | 3/3 · 3/3 | 342 | 6,421 (18.8×) | 0.199 s | 30.5 s | 42,728 |
| `s1-10-tier3-total` | synthetic | 3/3 · 3/3 | 3/3 · 3/3 | 330 | 6,329 (19.2×) | 0.167 s | 29.9 s | 42,124 |
| `s1-11-empty-domain` | synthetic | 3/3 · 3/3 | 3/3 · 3/3 | 499 | 4,486 (9.0×) | 0.003 s | 25.9 s | 41,163 |
| `s1-12-euclidean-div` | synthetic | 3/3 · 3/3 | 3/3 · 3/3 | 379 | 6,791 (17.9×) | 0.034 s | 32.5 s | 43,237 |
| `s1-13-consumer-assumption` | synthetic | 3/3 · 3/3 | 3/3 · 3/3 | 433 | 8,880 (20.5×) | 0.012 s | 37.3 s | 44,686 |
| `s1-14-policy-6d` (+v2) | synthetic | 3/3 · 3/3 | 3/3 · 3/3 | 564 | 9,106 (16.1×) | 0.152 s | 37.5 s | 45,954 |

## 4. Forensic Analysis: Concrete Failure Modes, Fragility & Leverage

### What `A2-RawZ3` (`claude-opus-5.6`) did surprisingly well
- **Zero verdict deficit on small frozen models:** When given a structured verification checklist and clean frozen `model.json`, `claude-opus-5.6` achieved **42/42** exact matches on consistency, totality, deletion-based MUS, competing-reading splits, consumer-assumption violations, permitted variations, Euclidean `div`, and `v1 -> v2` weak-fix detection, with only `2/42` trials needing a second script edit/run (`s1-02-resume-boundary t2`, `s1-06-lifecycle-unmodeled t2`).
- **Implication for v2 positioning:** Do **not** position Underspec v2 as "frontier LLMs cannot write Z3 for small specs." On small bounded contracts, a frontier agent *can* get the right answer with raw Z3 — at a steep recurring tax in authoring size, latency, tokens, and script fragility.

### Concrete weaknesses & structural failure modes exposed in `A2-RawZ3`
1. **Massive recurring boilerplate tax (341.3 KB across 42 runs):** Every trial hand-rolled a fresh tokenizer/parser or `ast.parse` subset (`41/42` scripts), solver setup, deletion-based MUS loop, witness extractor, and verifier (`4.5–15.7 KB` per run).
2. **Finite-enumeration crutch for Totality (`37/42` scripts; only `3/42` used `z3.ForAll`):** Avoiding Z3 quantifiers, `A2-RawZ3` expanded `∀b: ¬S(x, b)` via `itertools.product` over `all_b` (or Python input enumeration). This succeeded *only* because Stage 1 domains are tiny (`|D| ≤ 100`, `|B| ≤ 50`); it does not scale to realistic larger behavior spaces where Underspec's 3-tier totality engine (`ADR-0002`) escalates cleanly.
3. **Throwaway single-fragment scripts (`39/42` raise `NotImplementedError` on unused schema constructs):** Nearly every `solve.py` implemented only the exact schema subset observed in that one `model.json`. Any `v2` revision introducing a new observer, permitted variation, sequence, or competing reading breaks the `v1` script and forces another ~37 s / ~46K-token rewrite.
4. **Silent latent bugs masked by task outcomes (`10/42` scripts):** In 10 trials (`s1-03`, `s1-04`, `s1-07`, `s1-09`, `s1-12`, `s1-14`), `solve.py` checked `m["clauses"]` instead of top-level `m["coverage"]` for `unmodeled_unsupported`/`abstracted` — a latent Hard Gate 2 defect masked only because those models lacked `coverage` overrides.
5. **Heaviest friction on sequences & competing readings:** `s1-02-resume-boundary` (`seq` + `forall`/`sum` + `v2`) spiked to **14.7 KB / 63.4 s / 61.5K tokens**; `s1-03-promo-pricing` (`competing_readings` + `let`/`div`) spiked to **11.2 KB / 48.4 s / 48.5K tokens**.
6. **Thin evidence & zero persistence:** `A2-RawZ3` emitted a mean of **0.79 witnesses/trial** (stopping at first SAT model, max 2) with no root-cause grouping/ranking, no zero-solver-syntax `trust_gate.md`, no content-addressed digests, and no offline drift/regression replay (`A4`).

### Honest caveats & `A2-CLI` observations
- **Translation cost is held constant in Stage 1 (`A2`):** `A2-CLI`'s `0` LLM tokens and `0.062 s` measure **pure post-model verification & `recheck`**, NOT the LLM cost or translation error rate of authoring `model.json` from messy prose (which Stage 2 `A3` vs. `A1` and Stage 3 isolate).
- **Stage 1 domain ceiling:** None of the 14 frozen Stage 1 tasks stress large-domain totality (`|D| > 10^4`, `|B| > 10^3`), multi-observer ranking, or multi-group competing-reading profiles — the exact high-footgun regimes where `A2-RawZ3`'s finite-expansion crutch would break down.
- **`A2-CLI` timing profile:** All 14 tasks ran deterministically in `0.003–0.199 s` (slowest: `s1-09-tier2-hole` at `0.199 s`, `s1-10-tier3-total` at `0.167 s`, `s1-14-policy-6d` at `0.152 s`).

## 5. Artifacts in This Directory

- `driver.py` — isolated Copilot CLI trial runner (`A2-RawZ3`)
- `analyze.py` — deterministic Stage 1 grader & forensic script (`eval.stage1.grader`, `eval.stage1.runner`, `underspec.evaluate.replay_witness`)
- `forensics.json` — complete per-trial graded records, replay diagnostics, and token telemetry for all 84 trials
- `scripts/<task_id>/trial_<k>/{solve.py,result.json}` — all 42 authored raw-Z3 scripts and outputs
