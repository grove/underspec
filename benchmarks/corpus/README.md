# Underspec Adversarial Benchmark Corpus (Decision Testbed)

This directory contains **8 small-but-realistic specification cases** assembled for [Assemble an adversarial benchmark corpus of real-world underspecified specs](https://github.com/grove/underspec/issues/6) to serve as our shared decision testbed across the Underspec MVP wayfinding map.

> **Important:** This is a **development & decision testbed** (used to evaluate specification classes, stress-test the raw-Z3 coding-agent baseline, and validate candidate prototypes). It is **not** a held-out confirmatory evaluation set.

## Directory Layout (Spoiler-Safe)

- `specs/` — **Spoiler-free inputs** for baseline and candidate runs. Each file states only the context, finite scope & modeling assumptions (`W`), exact numbered specification clauses (`R`), and named consumer/observer (`O`).
- `ground-truth/` — **Spoilers & oracle records.** Each file records the exact verified verdict, concrete witnesses `(x, a, b)`, adversarial traps, Step-2 weak-fix clarification traps, and the owner clarifying decision.
- `verify_corpus.py` — **Zero-dependency Python exhaustive oracle.** Exhaustively checks every case's domain, witnesses, weak-fix traps, minimal unsat core, negative controls, and post-clarification soundness in under 1 second.

Run the oracle from the repository root:

```bash
python3 benchmarks/corpus/verify_corpus.py
```

## Corpus Matrix

| # | Case ID | Spec Class | `|D|` | Ground-Truth Outcome | Key Adversarial Traps |
| --- | --- | --- | ---: | --- | --- |
| 01 | `idempotency-retry` | API boundary / idempotency | 24 | `divergence` (8 / 24) | Missing `client_error_400` + `now == expires_at` double-charge boundary; weak fix patches only `400` |
| 02 | `cursor-pagination` | API boundary / pagination | 128 | `divergence` (51 / 128) | Exact page boundary (`len == limit`) + archived cursor; Weak Fix 1 misses archived cursor, Weak Fix 2 creates 27 totality holes |
| 03 | `promo-pricing-stack` | Multi-rule business logic (pricing) | 28 | `divergence` + `reading_conflict` (11 / 28) | 3 interacting ambiguities (coupon threshold base, stacking order, free-shipping base); 6 distinct charges on one cart; order-only weak fix closes 0 / 11 carts |
| 04 | `quota-rate-limiter` | Multi-rule business logic (quotas) | 30 | **Partial `no_behavior`** (3 / 30 holes; `consistent`, 0 div) | `consistent = true` and divergence search = `UNSAT`, yet 3 billing-at-hard-cap inputs have zero valid outputs (`{R3, R4, R6}`); naive fix introduces 3 divergences |
| 05 | `rbac-policy-eval` | Access-control / policy composition | 96 | `divergence` (27 / 96) | 6-dimensional policy precedence; suspended `"read"` + silent SOC `audit_alert` gap on suspended break-glass; weak fix leaves 24 alert divergences |
| 06 | `order-lifecycle` | State-transition / mini-lifecycle (2-step) | 16 | `divergence` (3 / 16) | Stateful frame-condition traps: `("pay", "cancel")` payment leak, `("pay", "refund")` inventory leak, `("cancel", "refund")` unguarded transition |
| 07 | `search-tiebreak-control` | **Negative control #1** (intentional freedom) | 81 | **`no_divergence`** under `O_primary` (42 / 81 multi-behavior) | Genuine tie-breaking freedom with zero observable effect for set consumer (`O_primary`); false-alarm trap; optional `O_secondary` banner diverges on 30 / 81 |
| 08 | `retention-audit-conflict` | **Negative control #2** (global contradiction) | 12 | **Global `no_behavior`** (12 / 12 holes; `consistent = false`) | Vacuous divergence `UNSAT` trap + silent-workaround trap; exact 3-clause minimal unsat core `{R3, R4, R5}` under `W2` |

## How Downstream Map Tickets Use This Corpus

- [Choose initial specification classes for the MVP](https://github.com/grove/underspec/issues/7): Compare tractability and agent difficulty across single-operation API contracts (`01`–`02`), combinatorial business rules (`03`–`04`), policy composition (`05`), and bounded stateful lifecycles (`06`).
- [Stress-test the competitive baseline (coding agent + raw Z3) on the benchmark corpus](https://github.com/grove/underspec/issues/8): Give the baseline agent (`coding agent + spec-review skill + Python/Z3`) **only `specs/`** (plus verbatim Step-2 candidate weak-fix prose extracted from `ground-truth/` without commentary), then score findings against `ground-truth/`.
- [Distinguish consequential underspecification from intentional implementation freedom](https://github.com/grove/underspec/issues/11): Use `07` (`O_primary` vs `O_secondary`) and `01`/`05` to test consumer-scoped materiality and explicit permitted variation.
- [Preserve ambiguity and provenance during NL-to-formal translation](https://github.com/grove/underspec/issues/12): Use `03` (single-model `divergence` vs `reading_conflict`), `06` (frame assumptions), and `08` (`W` vs `R` separation & minimal unsat cores).
- [Validate candidate representation and ambiguity-preserving workflow end-to-end](https://github.com/grove/underspec/issues/13): Run the candidate Underspec prototype on the exact same `specs/` and compare directly against the recorded baseline prototype.
