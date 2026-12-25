# Candidate End-to-End Prototype Results (Issue #13)

> **Status:** Throwaway prototype artifact for [Validate candidate representation and ambiguity-preserving workflow end-to-end](https://github.com/grove/underspec/issues/13). Lives on branch `prototype/candidate-e2e-workflow` (not merged to `main`).

## What This Prototype Exercises

- **ADR-0001:** Thin canonical JSON declarative envelope + strict recursive-descent pure-expression parser (zero `eval`), lowering once to a canonical typed JSON AST (`sha256` digest) and model-scoped **SMT-LIB 2** (`declare-datatype`, no global Z3 `EnumSort` collisions).
- **ADR-0002:** Seven core primitives on Z3 via SMT-LIB 2, tiered totality (3-valued `SAT`/`UNSAT`/`UNKNOWN`), deterministic deletion-based MUS, O(1) pure-AST concrete witness replay outside Z3, and revision/narrowing checks.
- **ADR-0003:** Auto-generated `default_identity` observer, pure projection `Observation Equivalence`, first-class `permitted_variations` with `source_clauses` provenance, and optional `consumer_assumptions` entailment checks.
- **ADR-0004:** Pre-formalization `clauses` inventory, mandatory `source_clauses` provenance (rejects orphans), hard `obligations` vs `assumptions` partition, solver-deduplicated `competing_readings` with `Splitting Witnesses`, five-bucket non-collapsible Coverage Ledger (`full_spec_clean_eligible`), and deterministic template-English renderings for the Model Trust Gate.

## Side-by-Side Comparison vs. Baseline (`prototype/baseline-z3-stress-test`)

| Case | Raw Z3 Script | Candidate JSON Model | Baseline Step 1 | Candidate Step 1 | Weak Fix (Step 2) | Replay / Provenance |
| --- | ---: | ---: | --- | --- | --- | --- |
| `03-promo-pricing-stack` | 21.0 KB | **3.7 KB** (-82%) | `div=16`, holes=0 (71s) | `div=4` (pinned R5) / `10` (open R5), holes=0, **3 Splitting Witnesses**, `clean_eligible=False` | Same R5 scope: `holes 0->0, div 10->10` | `replay=OK`, `CA` entailed |
| `04-quota-rate-limiter` | 8.4 KB | **3.4 KB** (-60%) | holes=3, `div=0`, `{R3,R4,R6}` (39s) | holes=3/30, `div=0`, MUS=`{R3,R4,R6}` (obligations) | `holes 3->0, div 0->3, new_divergence_introduced=True` | `replay=OK`, `CA` entailed |
| `07-search-tiebreak-control` | 9.6 KB | **2.9 KB** (-70%) | `O_id=42`, `div=0` (42s) | `default_identity=42`, `batch_notifier=0`, `PV_tiebreak_order` preserved | N/A | `replay=OK` |
| `08-retention-audit-conflict` | 9.0 KB | **3.0 KB** (-67%) | `consistent=F`, `{D_inv,R2,R3,R4,R5,W2}` (52s) | `consistent=UNSAT`, holes=12/12, MUS=`{R3,R4,R5 (obligation), W2 (assumption)}` | N/A (ran 2x in-process, zero `EnumSort` crash) | N/A (UNSAT) |
| **Total (4 base specs)** | **48.0 KB** | **12.9 KB (-73%)** | ~204s agent authoring | **1.36s total execution** (all 6 models + 2 revisions) | All tested regressions caught | **100% O(1) AST replay OK** |

## Additional Checks Verified

- **Orphan provenance rejection:** Adding an obligation with `source_clauses: []` raises `ValueError: Orphan obligations entry 'SILENT_DEFAULT': empty source_clauses`.
- **Formatting-invariant AST digest:** Whitespace-only edits to expressions preserve the exact same `model_ast_digest` (`True`).
- **Deterministic template-English rendering:** `R1`–`R2` render with zero solver syntax for the Model Trust Gate.

## Key Design Lessons Surfaced (for #14 & #15)

1. **Never silently pin a `competing_readings` block during single-model checks or revision comparisons.** Our first run defaulted `CR_R5_shipping_basis` to its first reading (`pre_discount_total`), reporting `div=4` on `03` while `03.rev1` (no `competing_readings` block) reported `div=10`. Production CLI/engine must either run all readings as separate labeled profiles or require an explicit `--reading` flag, and refuse apples-to-oranges revision comparisons.
2. **Real incremental leverage is concrete and measurable:** The candidate design cuts per-spec authoring artifact size by **73%** (48.0 KB → 12.9 KB across 4 specs), eliminates all raw-Z3 footguns observed in baseline (`EnumSort` global collisions, non-minimal cores, missing assumption-vs-obligation blame labels, ad-hoc replay), and adds native `competing_readings` / Splitting Witnesses / `Coverage Ledger` / `Model Trust Gate` guarantees that raw Z3 scripts never provide by default.
3. **Minimal expression language gaps to spec in MVP schema:** Case `07` needed bounded slot variables (`slot0..slot2`) + boolean inclusion flags (`inc1..inc3`) because the throwaway parser omitted bounded sequences/sets/quantifiers. The production MVP expression grammar (ADR-0001) should include bounded sets/seqs (`set(b.ranked_ids)`, `distinct(...)`, `len(...)`) so agents don't manually flatten lists into slots.
4. **Honest `03` note:** The hand-encoded `03` JSON model admitted `10` divergent carts vs ground-truth `11` because one borderline combination was omitted when manually compressing the discount branches into pure expressions — confirming why the **Model Trust Gate** (template-English + sanity witness pack) and differential testing against the corpus oracle are essential even when the solver runs perfectly.

## Reproducing

```bash
python3 prototypes/candidate-e2e/engine.py
```
