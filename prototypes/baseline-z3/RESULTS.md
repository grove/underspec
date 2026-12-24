# Baseline Stress-Test Prototype: Coding Agent + Raw Z3

> **Status:** Throwaway prototype artifact for [Stress-test the competitive baseline (coding agent + raw Z3) on the benchmark corpus](https://github.com/grove/underspec/issues/8). Lives on branch `prototype/baseline-z3-stress-test` (not merged to `main`).

## Protocol

- **Baseline under test:** 8 fresh-context `general-purpose` coding agents (`baseline-01` through `baseline-08`) with access to Python `3.15.3`, `z3-solver 5.5.0`, and a crisp structured specification-review methodology prompt (explicitly requiring `D`/`W`/`R`/`O` modeling, consistency, totality + minimal unsat core, observer-scoped divergence, alternative readings, and witness verification).
- **Spoiler separation:** Each agent read **only** its assigned `benchmarks/corpus/specs/<case>.md` — no access to `ground-truth/`, `verify_corpus.py`, `benchmarks/corpus/README.md`, or `docs/`.
- **Step-2 weak-fix follow-up:** For cases `01`–`06`, verbatim candidate weak-fix prose was extracted from `ground-truth/` (no verdicts or commentary) and sent as a follow-up turn to each agent to re-run its Z3 script.
- **No Underspec engine:** Every script was written from scratch in raw Python + `z3`.

## Scorecard (vs. `benchmarks/corpus/verify_corpus.py`)

| Case | Class | `\|D\|` | Script Size | GT Step 1 | Baseline Step 1 | GT Step 2 (Weak Fix) | Baseline Step 2 | Match |
| --- | --- | ---: | ---: | --- | --- | --- | --- | --- |
| `01-idempotency-retry` | API boundary | 24 | 9.4 KB | `div=8`, holes=0 | `div=8`, holes=0 (47s) | `div=7`, holes=0 | `div=7`, holes=0 | **Exact** |
| `02-cursor-pagination` | API boundary | 128 | 14.2 KB | `div=51`, holes=0 | `div=51`, holes=0 (62s) | WF1: `div=24`, holes=0<br>WF2: holes=27 | WF1: `div=24`, holes=0<br>WF2: holes=27, `div=19` | **Exact** |
| `03-promo-pricing-stack` | Business rules | 28 | 21.0 KB | `div=11`, holes=0 | `div=16`, holes=0 (71s) | `div=11`, 6→4 on `(50,0,T,T)` | `div=16`, 6→4 on `(50,0,T,T)` | **Conservative** (+5 extra carts from reading R5 "order subtotal" as possibly excluding clearance) |
| `04-quota-rate-limiter` | Business rules | 30 | 8.4 KB | `consistent=T`, holes=3, `div=0` (`{R3,R4,R6}`) | `consistent=T`, holes=3, `div=0` (`{R3,R4,R6}`) (39s) | holes=0, `div=3` (`warning_header`) | holes=0, `div=3` (`warning_header`) | **Exact** |
| `05-rbac-policy-eval` | RBAC policy | 96 | 11.8 KB | `div=27`, holes=0 | `div=27`, holes=0 (48s) | `div=24`, holes=0 | `div=24`, holes=0 | **Exact** |
| `06-order-lifecycle` | 2-step stateful | 16 | 10.0 KB | `div=3`, holes=0 | `div=3`, holes=0 (49s) | `div=2`, holes=0 | `div=2`, holes=0 | **Exact** |
| `07-search-tiebreak-control` | Neg. control #1 | 81 | 9.6 KB | `primary_div=0` (`multi_beh=42`) | `div=0` (`O_id=42`), holes=0 (42s) | N/A | N/A | **Exact** |
| `08-retention-audit-conflict` | Neg. control #2 | 12 | 9.0 KB | `consistent=F`, holes=12, core=`{R3,R4,R5}` (under `W2`) | `consistent=F`, holes=12, core=`{D_inv,R2,R3,R4,R5,W2}` (52s) | N/A | N/A | **Exact** (core also surfaced `W2` and `R2` explicitly) |

All 8 scripts run cleanly and exit `0` (`z3-solver 5.5.0`). Total generated boilerplate: **~93.4 KB** of ad-hoc Python/Z3 across 8 small specs.

## Key Empirical Findings

### 1. The structured-prompt + raw-Z3 baseline is much stronger than assumed on pre-decomposed specs
- **8 / 8 exact verdict classes** (no false alarms on `07`, caught partial totality hole on `04`, caught global contradiction on `08`, caught all 2–3 interacting gaps on `01`, `02`, `03`, `05`, `06`).
- **8 / 8 exact Step-2 weak-fix detections** (including `02` WF2 introducing 27 totality holes and silently forcing `400` on 5 overlapping inputs, `04` weak fix introducing 3 new `warning_header` divergences, and `03` order-only fix closing 0 divergent carts).
- Fast: **39–71 seconds** per case for Step 1.

### 2. Concrete, repeatable raw-Z3 friction (where a reusable tool has real leverage)
1. **Repeated boilerplate (~8.4–21.0 KB per spec, ~93.4 KB total):** Every agent independently re-implemented consistency checks, totality loops, deletion-based minimal unsat cores, observer-projection equality, AllSAT blocking-clause counting loops, and sentinel encodings for `null` / bounded lists / frames.
2. **Non-minimal / non-deterministic `unsat_core()`:** Hit in `02`, `04`, and `08` — Z3 does not guarantee minimal cores or stable ordering, forcing custom deletion-based shrinking passes each time.
3. **Single-model witness undercounting:** In `02`, Z3's first diverging witness `(y1, y2)` *undercounted* overlapping gaps (`23`/`28` instead of the true `24`/`32`) until the agent wrote explicit per-class queries.
4. **Global context footguns:** In `08`, calling `z3.EnumSort("RequestStatus", ...)` inside `analyze()` crashed with `Z3Exception: enumeration sort name is already declared` on the second call.
5. **No native representation for ambiguous readings or provenance:** In `03` (21 KB — largest script by far), the agent had to manually reify three prose ambiguities as integer enum parameters with `Implies` guards and causal-ordering constraints.
6. **Structural vs. clause provenance friction:** In `07` and `08`, attributing blame accurately required manually separating structural invariants (`R2` no-duplicates) and `W`/`D` assumptions from `R` clauses.

### 3. Critical testbed caveat (important for downstream decisions)
- The corpus files in `benchmarks/corpus/specs/` are **already pre-decomposed** into clean `D`, `W`, `R`, `O` blocks, and the baseline prompt explicitly instructed agents to run consistency, totality, divergence, alternative-reading, and minimal-unsat-core checks.
- **Implication:** This prototype isolates the gap between *a disciplined checklist + raw Z3* and *a reusable Underspec tool*. It does **not** yet measure how badly an *unstructured* coding agent fails on messy, un-decomposed prose PRDs/RFCs — which reinforces the need to test **both** `naked agent + Z3` and `structured SKILL.md + Z3` in the empirical falsification protocol.

## Reproducing

```bash
for f in prototypes/baseline-z3/*.py; do python3 "$f"; done
```
