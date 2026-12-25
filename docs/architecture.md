# Architecture & Concrete MVP Specification

[Underspec](../README.md) · Unified MVP specification (synthesizing [ADR-0001](adr/0001-declarative-envelope-and-expression-layer.md)–[ADR-0008](adr/0008-runtime-stack-packaging-and-solver-distribution.md) and [#16](https://github.com/grove/underspec/issues/16))

Keep search and replay small enough to run locally and offline without a model provider. A coding agent proposes candidate models and explains results; every claim about what a **Formal Model** permits must come from the deterministic engine.

## 1. Trust boundary: agent, engine, and owner

- **Agent:** extracts the clause inventory, proposes `model.json` (**Obligations**, **Modeling Assumptions**, **Competing Readings**, **Permitted Variations**, **Observers**, **Consumer Assumptions**), drafts pending governance entries, and explains results. All agent outputs are untrusted proposals.
- **Engine:** validates `model.json`, lowers pure expressions once to a canonical typed JSON AST and SMT-LIB 2, executes the seven verification primitives via Z3 (optional `cvc5` `UNSAT` cross-check), replays **Witnesses** in O(1) outside Z3, detects prose drift offline, and owns exit codes and verdict semantics.
- **Owner:** judges faithfulness to the **Specification** via the **Model Trust Gate**, approves `baseline.json` and `decisions.json`, and settles intent.

No agent-authored executable checker belongs in the trust path. Models and candidate witnesses are pure data (no `eval`, no arbitrary Python/Z3Py execution).

## 2. Delivery surface, runtime stack, and packaging

Per [ADR-0005](adr/0005-cli-skill-delivery-surface-and-exit-contract.md) and [ADR-0008](adr/0008-runtime-stack-packaging-and-solver-distribution.md):

- **Hybrid delivery:** Local CLI + single-source compact Agent Skill (`skills/underspec/SKILL.md`) backed by a thin importable Python library. No MCP server, embedded LLM SDK, hosted service, or UI in the MVP.
- **Python & tooling:** `Python >=3.11`, `src/underspec/` layout, `pyproject.toml` + `hatchling` + `uv` (committed `uv.lock`). Dev-only: `pytest`, `hypothesis`, `ruff` (lint + format), `mypy --strict`.
- **Runtime dependencies:** Python standard library (`argparse`, `dataclasses`, `json`, recursive-descent parser, hand-written JSON envelope validator) + `z3-solver>=4.13,<6` only (exact pin in `uv.lock`). No `pydantic`, `typer`, or `click`.
- **Optional `cvc5` cross-check:** External `cvc5` binary via subprocess (`PATH` or `--cvc5-bin`) over emitted SMT-LIB 2 when `--cross-check cvc5` is passed; no `underspec[cvc5]` PyPI extra. Fails closed with `exit 2` (`input_error`) when requested and unavailable.
- **Distribution & `SKILL.md` bundling:** `uv run underspec` in-repo; `uvx --from git+https://github.com/grove/underspec@<tag> underspec` pre-PyPI (including `eval-prereg-v1`). Public PyPI deferred until Stage 2 passes. `skills/underspec/SKILL.md` is bundled into the wheel via Hatch `force-include` with a CI sync test verifying declared version, commands, and flags match the CLI.
- **Zero-network guarantee:** No telemetry, update checks, or remote schema fetches at runtime.
- **CI matrix:** GitHub Actions on Ubuntu + macOS `arm64` across Python `3.11` and latest stable (`3.13`/`3.14`), running `ruff`, `mypy`, `pytest` (including differential oracle tests), and `python3 benchmarks/corpus/verify_corpus.py`.

## 3. Solver backend & deterministic defaults

Per [ADR-0002](adr/0002-computational-primitives-and-solver-stack.md) and [ADR-0008](adr/0008-runtime-stack-packaging-and-solver-distribution.md):

| Technology | Decision | Role |
| --- | --- | --- |
| [Z3](https://github.com/Z3Prover/z3) (`z3-solver`) | Primary solver (in-process) | SMT-LIB 2 via `Solver.from_string` for primitives 1–6 (`.smt2` emitted only with `--keep-smt`) |
| [cvc5](https://cvc5.github.io/) (external binary) | Optional cross-check | Subprocess `UNSAT` cross-check when `--cross-check cvc5` is requested |
| Exhaustive enumerator | Test-only oracle | Small-domain differential test oracle (`pytest` + `hypothesis`) verifying SMT-LIB 2 lowering; **not** in production path |
| Alloy 6, Apalache, TLC | Deferred post-MVP | Stateful/temporal/relational extensions pending Stage 2 empirical value |

Default solver parameters (all CLI-overridable, stamped in `bundle.json` and excluded from `model_ast_digest`):

- Determinism: `random_seed=0`, `smt.random_seed=0`, `sat.random_seed=0`, `threads=1`
- Per-query timeout: `--timeout-ms 10000`
- Per-command wall-clock cap: `--max-seconds 60`
- Best-effort witness minimization cap: `2000 ms` (falls back to raw replayable witness on timeout)
- Competing-reading profile cap: `max_profiles=16`
- Witness enumeration cap per finding group: `max_witnesses_per_group=50` (with `count_is_exact: true | false`)

## 4. Formal Model JSON envelope (`underspec.model/v1`)

| Field | Required | Type / shape | Notes |
| --- | --- | --- | --- |
| `schema_version` | Yes | `"underspec.model/v1"` | Exact tag; reject unknown major versions (`exit 2`). |
| `id` | Yes | string (`[a-zA-Z0-9_-]+`) | Scopes SMT-LIB 2 datatype names (prevents global `EnumSort` collisions). |
| `title` | Yes | string | Display title (excluded from `model_ast_digest`). |
| `source_file` | No | string | Path to source **Specification**; when set, `file`/`line_start`/`line_end`/`sha256` are required on every `clauses[]` entry. |
| `clauses` | Yes | `Clause[]` | Non-empty pre-formalization clause inventory. |
| `types` | No | `Record<string, TypeDef>` | Optional reusable named nominal types referenced via `{"type": "ref", "name": "<T>"}`. |
| `inputs` | Yes | `Record<string, TypeDef>` | Declared input variables (`x.<name>`). Unbounded bare `{"type": "int"}` is rejected. |
| `behavior` | Yes | `Record<string, TypeDef>` | Declared behavior variables (`b.<name>`). Unbounded bare `{"type": "int"}` is rejected. |
| `domain_constraints` | No | `ProvenancedExpr[]` | Valid input domain `D(x)`. **Scope: `x -> bool` only.** Bare strings forbidden. |
| `assumptions` | No | `ProvenancedExpr[]` | Explicit **Modeling Assumptions**. **Scope: `(x, b) -> bool`.** |
| `obligations` | Yes | `ProvenancedExpr[]` | Authoritative normative **Obligations**. **Scope: `(x, b) -> bool`.** Must not duplicate a `competing_readings` disjunction. |
| `competing_readings` | No | `CompetingGroup[]` | Sole encoding of ambiguous clauses; each group has `>= 2` distinct readings. |
| `permitted_variations` | No | `PermittedVariation[]` | Explicit owner-approved implementation freedom with typed `scope`. |
| `observers` | No | `Observer[]` | Pure projection viewpoints. If omitted/empty, engine auto-generates `default_identity` (`b`). |
| `consumer_assumptions` | No | `ConsumerAssumption[]` | Optional caller guarantees checked via entailment (`model ∧ ¬assumption`). |
| `coverage` | No | `CoverageOverride[]` | Explicit declarations for `abstracted`, `unmodeled_unsupported`, and `non_normative` clauses. |

### Nested record shapes

- **`Clause`:** `{"id": "R1", "text": "...", "file": "spec.md", "line_start": 10, "line_end": 12, "sha256": "..."}`. Location/digest fields are optional for inline models and required when top-level `source_file` is set.
- **`ProvenancedExpr`** (`domain_constraints`, `assumptions`, `obligations`): `{"id": "R1_rule", "source_clauses": ["R1"], "expr": "...", "note": "..."}`. `source_clauses` must be non-empty and reference valid `clauses[].id` entries (orphan rejection → `exit 2`). `note` is excluded from `model_ast_digest`.
- **`CompetingGroup`:**
  ```json
  {
    "id": "CR_R5_shipping_basis",
    "source_clauses": ["R5"],
    "readings": [
      {"id": "pre_discount_total", "expr": "...", "note": "..."},
      {"id": "post_discount_total", "expr": "...", "note": "..."}
    ]
  }
  ```
  Single-source rule: ambiguous clauses live here only, never duplicated as a disjunction in `obligations`. Unpinned `check` evaluates the Cartesian product of all groups as separate labeled profiles up to `max_profiles = 16` (exceeding returns `exit 20` with `incomplete_reasons: ["profile_cap_exceeded"]` and exact total profile count).
- **`PermittedVariation`:**
  `{"id": "PV_tiebreak_order", "source_clauses": ["R4"], "scope": {"kind": "fields", "fields": ["slot0", "slot1", "slot2"], "when": "..."}, "note": "..."}`
  `scope.kind` is strictly one of:
  - `"fields"` — `{"kind": "fields", "fields": ["..."], "when"?: "<x -> bool>"}`
  - `"observer"` — `{"kind": "observer", "observer": "<id>", "when"?: "<x -> bool>"}`
  - `"expr"` — `{"kind": "expr", "expr": "<(x, b) -> T>", "invariant_expr"?: "<(x, b) -> U>", "when"?: "<x -> bool>"}`
  Keeping `when` over `x` and `invariant_expr` over `(x, b)` preserves symmetry and transitivity by construction. Every **Divergence** witness is deterministically classified as `permitted` vs. `unpermitted`.
- **`Observer`:** `{"id": "payment_gateway", "consumer": "Payment gateway", "expr": "b.final_charge", "source_clauses": ["O1"]}`. `source_clauses` is optional (may originate from caller code); if provided, IDs must exist in `clauses`.
- **`ConsumerAssumption`:** `{"id": "CA_monotone", "consumer": "Checkout UI", "expr": "...", "source_clauses": []}`. `source_clauses` is optional. Scope `(x, b) -> bool`; checked via `D(x) ∧ S(x, b) ∧ ¬assumption(x, b)`.
- **`CoverageOverride`:** `{"clause_id": "R9", "status": "unmodeled_unsupported", "reason": "..."}`. `status` ∈ `{"abstracted", "unmodeled_unsupported", "non_normative"}`; `reason` must be non-empty.

### Coverage Ledger derivation (5 non-collapsible buckets)

Every `clause.id` in `clauses` maps to **exactly one** bucket:

1. `competing_readings` — referenced by any `competing_readings[].source_clauses` (takes precedence over `modeled`).
2. `modeled` — referenced by any `obligations`, `assumptions`, `domain_constraints`, `permitted_variations`, or `observers` (and not in `competing_readings` or `coverage`). Note: `consumer_assumptions` do not mark a spec clause as `modeled`.
3. `abstracted`, `unmodeled_unsupported`, `non_normative` — explicitly declared in `coverage`.

`validate` rejects (`exit 2`): unreferenced clauses without a `coverage` entry, and any conflict between `coverage` (`abstracted` / `unmodeled_unsupported` / `non_normative`) and `obligations` / `competing_readings` references. `full_spec_clean_eligible` is `true` iff `competing_readings == 0 && abstracted == 0 && unmodeled_unsupported == 0`, no substantive prose drift occurred, and exit code is `0`.

## 5. Type system, pure-expression grammar, and canonical AST

### Type definitions (`TypeDef`)

```text
{"type": "bool"}
{"type": "int", "min": <int>, "max": <int>}           # inclusive finite integer range (no wraparound)
{"type": "int", "values": [<int>, ...]}                # explicit finite integer set
{"type": "enum", "values": [<str>, ...]}               # model-scoped nominal enum (non-empty, unique)
{"type": "optional", "of": <TypeDef>}                  # total optional/nullable (no 3-valued null)
{"type": "record", "fields": {<name>: <TypeDef>, ...}} # fixed-shape record
{"type": "set", "of": <TypeDef>, "max_len": <int>=0>}  # bounded mathematical set (unique, unordered)
{"type": "seq", "of": <TypeDef>, "max_len": <int>=0>}  # bounded ordered sequence (duplicates allowed)
{"type": "ref", "name": "<type_name>"}                 # reference to top-level types.<type_name>
```

Inline `enum` / `record` declarations are distinct nominal sorts; share a sort across fields via top-level `types` and `{"type": "ref", "name": "..."}`. Floats, general strings, recursion, unbounded collections, and arbitrary code are rejected.

### Pure-expression BNF grammar

```ebnf
expr        := let_expr | if_expr | quant_expr | iff_expr
let_expr    := "let" IDENT "=" expr "in" expr
if_expr     := "if" expr "then" expr "else" expr
quant_expr  := ("forall" | "exists") IDENT "in" domain ":" expr
             | ("sum" | "count") IDENT "in" domain ":" expr
domain      := "range" "(" expr "," expr ")"           (* half-open [start, end), statically bounded *)
             | expr                                    (* set<T> or seq<T> *)

iff_expr    := impl_expr ( "iff" impl_expr )*
impl_expr   := or_expr ( "implies" or_expr )?          (* right-associative *)
or_expr     := and_expr ( "or" and_expr )*
and_expr    := not_expr ( "and" not_expr )*
not_expr    := "not" not_expr | cmp_expr
cmp_expr    := add_expr ( ("==" | "!=" | "<" | "<=" | ">" | ">=") add_expr )?
add_expr    := mul_expr ( ("+" | "-") mul_expr )*
mul_expr    := unary_expr ( "*" unary_expr )*
unary_expr  := "-" unary_expr | postfix
postfix     := primary ( "." IDENT )*
primary     := INT | "true" | "false" | "none" | STRING
             | ("x" | "b") "." IDENT
             | IDENT
             | IDENT "(" (expr ("," expr)*)? ")"
             | "(" expr ("," expr)+ ")"                (* tuple -> anonymous record {_0, _1, ...} *)
             | "(" expr ")"
             | "[" (expr ("," expr)*)? "]"             (* seq literal *)
             | "{" (expr ("," expr)*)? "}"             (* set literal *)
```

### Key typing and semantic rules

- **Enum literals:** Bare `STRING` literals are valid only in an enum-typed context; `==` / `!=` require identical nominal enum sorts.
- **Total `optional<T>`:** `none`, `some(e)`, `is_none(e)`, `is_some(e)`, `coalesce(e, default)`. No SQL 3-valued null propagation.
- **Integer division/modulo:** Euclidean `div(a, k)` / `mod(a, k)` matching SMT-LIB 2 (`a = k * div(a, k) + mod(a, k)`, `0 <= mod(a, k) < k`) with **positive literal divisors `k > 0` only** (`validate` rejects zero/negative/non-literal divisors). Total helpers `div_or(a, b, fallback)` / `mod_or(a, b, fallback)` handle variable divisors (returning `fallback` when `b == 0`).
- **Collections:** `len(s)`, `get(s, i, default)` (total on `seq`), `contains(s, v)`, `distinct(s)` (`seq -> bool`), `to_set(s)` (`seq -> set`), `subset(a, b)`, `union(a, b)`, `inter(a, b)`, `diff(a, b)`. Empty folds/quantifiers: `forall -> true`, `exists -> false`, `sum -> 0`, `count -> 0`. `sum`/`count` count unique elements on `set<T>` and positions on `seq<T>`. `set` equality is order-insensitive; `seq` equality is order-sensitive.
- **Numeric helpers:** `min(a, b)`, `max(a, b)`, `abs(a)`.
- **Ranges & shadowing:** Half-open `range(start, end)` (`start <= i < end`) with static finite upper bound required on quantifier/fold domains. `let` and quantifier binders must not shadow `x`, `b`, or enclosing binders.
- **Per-slot signatures:**
  - `domain_constraints[].expr`, `permitted_variations[].scope.when`: `x -> bool`
  - `obligations[].expr`, `assumptions[].expr`, `competing_readings[].readings[].expr`, `consumer_assumptions[].expr`: `(x, b) -> bool`
  - `observers[].expr`, `permitted_variations[].scope.expr` / `invariant_expr`: `(x, b) -> T`

### Canonical typed JSON AST & dual SHA-256 digests

Every expression lowers to tagged JSON AST nodes (`{"op": "<kind>", "type": <canonical_type>, ...}`: `const`, `var`, `field`, `call`, `if`, `let`, `quant`, `record`, `seq_lit`, `set_lit`; tuples desugar to records `_0`, `_1`, ...). Canonical JSON serialization uses UTF-8, `sort_keys=True`, `separators=(",", ":")`, `ensure_ascii=True`.

- **`model_ast_digest`:** SHA-256 over semantic schema version, `id`, `types`, `inputs`, `behavior`, canonical typed ASTs for `domain_constraints`, `assumptions`, `obligations`, `competing_readings`, `permitted_variations` (typed `scope` only), `observers`, `consumer_assumptions`, referenced `source_clauses` IDs, and `coverage` statuses. **Excludes** `title`, `note`, `consumer`, `clauses[].text`, file paths, line numbers, `sha256`, tool/solver versions, and expression whitespace/parentheses.
- **`source_clauses_digest`:** SHA-256 over `source_file` and sorted `clauses[]` entries (verbatim `text`, `file`, `line_start`, `line_end`, `sha256`). Any prose edit flags **Model Trust Gate** artifacts as stale.

## 6. CLI contract, exit codes, stdout JSON, and evidence bundles

### Four focused commands (+ `--version`)

```sh
underspec validate <model.json> [--skip-source-check]
underspec check    <model.json> [--decisions <decisions.json>] [--reading <group>=<id> ...] \
                   [--out <dir>] [--timeout-ms 10000] [--max-seconds 60] \
                   [--cross-check cvc5] [--cvc5-bin <path>] [--keep-smt] [--skip-source-check]
underspec recheck  <baseline.json> <revised.json> [--baseline-reading <group>=<id> ...] \
                   [--reading <group>=<id> ...] [--decisions <decisions.json>] [--out <dir>] \
                   [--timeout-ms 10000] [--max-seconds 60] [--cross-check cvc5] [--cvc5-bin <path>] \
                   [--keep-smt] [--skip-source-check]
underspec replay   <model.json> <witness.json>... [--allow-digest-mismatch]
underspec --version
```

- **No silent pinning:** `check` never silently defaults a `competing_readings` group to its first entry. Passing `--decisions` applies `pinned_readings` explicitly (still overridable via `--reading`).
- **`recheck` reading-pin rule:** Use `--baseline-reading` and `--reading` to compare `old[group=chosen]` against a resolved `new` model. Unpinned open-vs-resolved comparisons or mismatched active reading pins are refused with `exit 2`.
- **`replay` digest policy:** Fails closed with `exit 2` when `witness.model_ast_digest != model.model_ast_digest`. Passing `--allow-digest-mismatch` runs replay anyway and explicitly emits `"digest_match": false`.

### Exit codes & `status` enum

| Exit | `status` | Applies to | Meaning |
| ---: | --- | --- | --- |
| `0` | `"valid"` / `"clean"` / `"replay_ok"` | `validate` / `check`,`recheck` / `replay` | Clean bounded verdict (`clean_scope: "full_spec" \| "model_only" \| null`, `full_spec_clean_eligible: bool`). Note: `clean_scope: "model_only"` realizes [ADR-0005](adr/0005-cli-skill-delivery-surface-and-exit-contract.md)'s *model-clean-only* semantics. |
| `10` | `"findings"` | `check`, `recheck`, `replay` (mismatch) | Verified findings (`divergence`, `totality_hole`, `inconsistent`, `reading_conflict`, `consumer_assumption_violated`, `regression`, or `replay_failed` on witness mismatch). |
| `20` | `"incomplete"` | `check`, `recheck`, `validate` (drift) | Incomplete / inconclusive (`incomplete_reasons`: subset of `solver_unknown`, `timeout`, `profile_cap_exceeded`, `bounds_truncated`, `source_prose_drifted`). Never collapsed into `0`. |
| `2` | `"input_error"` | All | Schema/parse/type error, orphan or unaccounted clause, invalid/mismatched reading pin, digest mismatch on `replay`, or missing requested `cvc5` binary. |
| `1` | `"internal_error"` | All | Unexpected tool crash. |

### Stdout summary JSON envelope (`underspec.result/v1`)

```json
{
  "schema_version": "underspec.result/v1",
  "tool_version": "0.1.0",
  "command": "validate | check | recheck | replay",
  "status": "valid | clean | replay_ok | findings | incomplete | input_error | internal_error",
  "exit_code": 0,
  "model_id": "...",
  "model_ast_digest": "sha256:...",
  "source_clauses_digest": "sha256:...",
  "full_spec_clean_eligible": false,
  "clean_scope": "full_spec | model_only | null",
  "reading_profile": {"CR_R5_shipping_basis": "pre_discount_total"},
  "coverage_summary": {
    "modeled": 0,
    "competing_readings": 0,
    "abstracted": 0,
    "unmodeled_unsupported": 0,
    "non_normative": 0
  },
  "incomplete_reasons": [],
  "findings": [
    {
      "group_id": "...",
      "kind": "divergence | totality_hole | inconsistent | reading_conflict | consumer_assumption_violated | regression",
      "observer_id": null,
      "permitted": false,
      "permitted_by": [],
      "total_count": 10,
      "count_is_exact": true,
      "blame_core": [
        {"id": "R3_pii_purge_30d", "kind": "obligation | assumption | domain_constraint", "source_clauses": ["R3"]}
      ],
      "sample_witnesses": []
    }
  ],
  "errors": [
    {"code": "...", "path": "$.obligations[0].source_clauses", "message": "...", "clause_ids": []}
  ],
  "bundle_path": "./evidence"
}
```

`sample_witnesses` in stdout is capped at **3 per finding group**; full witness sets live in `--out <dir>/bundle.json` and `witnesses/<witness_id>.json`. For `replay`, include `"digest_match": true | false` (explicitly `false` when `--allow-digest-mismatch` is used).

### `--out <dir>` evidence bundle layout

```text
<out>/
├── summary.json          # exact copy of stdout summary JSON (includes tool_version)
├── bundle.json           # full evidence: AST digests, tool_version, z3_version, optional cvc5_version, effective solver_params, per-profile verdicts, full Coverage Ledger, MUS cores, all findings & witness refs, Model Trust Gate data
├── trust_gate.md         # zero-solver-syntax human review doc (Coverage & Assumption Card, Clause Provenance Table w/ deterministic template-English, Sanity Witness Pack, conflict core mapping)
├── witnesses/
│   └── <witness_id>.json # standalone O(1) replayable Witness records
└── smt/                  # emitted only when --keep-smt is passed
    └── *.smt2
```

### Standalone Witness replay record (`underspec.witness/v1`)

```json
{
  "schema_version": "underspec.witness/v1",
  "witness_id": "w_001",
  "model_ast_digest": "sha256:...",
  "reading_pin": {"CR_R5_shipping_basis": "pre_discount_total"},
  "kind": "divergence | totality_hole | reading_split | consumer_assumption_violation | sanity_admitted | sanity_forbidden | regression",
  "input": {},
  "behavior": {},
  "behavior_alt": null,
  "observer_id": null,
  "observer_values": null,
  "competing_group_id": null,
  "reading_a": null,
  "reading_b": null,
  "accepted_by": null,
  "rejected_by": null,
  "assumption_id": null,
  "permitted_by": [],
  "blame_core": [],
  "expected_verdict": "divergence | totality_hole | reading_split | assumption_violated | admitted | forbidden | regression"
}
```

## 7. Decision persistence, prose-drift detection, and zero-LLM CI

Per [ADR-0007](adr/0007-decision-persistence-and-drift-lifecycle.md):

- **Committed layout (`.underspec/<model_id>/`):**
  - `model.json` — current **Formal Model** (`underspec.model/v1`; sole mathematical source of truth).
  - `decisions.json` — owner governance ledger (`underspec.decisions/v1`; CODEOWNERS-protectable, excluded from `model_ast_digest`).
  - `baseline.json` — optional committed **Baseline** snapshot of the last owner-approved `model.json` (self-contained even in shallow CI clones).
  - `witnesses/*.json` — curated **Regression Witnesses** (`underspec.witness/v1`).
- **Gitignored:** `.underspec/out/` for ephemeral `--out` bundles. All CLI commands also accept explicit paths outside `.underspec/`.
- **`decisions.json` (`underspec.decisions/v1`) fields:**
  - `schema_version`: `"underspec.decisions/v1"`, `model_id`
  - `trust_gate`: `{status: "approved" | "pending" | "stale", approved_by, approved_at, model_ast_digest, source_clauses_digest, source_file_sha256?, reviewed_clauses: [{clause_id, sha256}]}`
  - `pinned_readings`: `Record<group_id, reading_id>`
  - `dispositions[]`: `{id, target_kind: "finding" | "splitting_witness" | "assumption" | "coverage_clause", target_id, action: "clarify_prose" | "pin_reading" | "declare_permitted_variation" | "accept_assumption" | "reject_assumption" | "mark_out_of_scope", source_clauses, clause_digests, owner, decided_at, rationale, witness_refs, model_ref?}`
  - `regression_witnesses[]`: `{witness_id, file, origin: "trust_gate_sanity" | "resolved_finding" | "splitting_witness" | "permitted_variation" | "negative_control", linked_disposition_id?, expected_verdict}`
  - Agents may edit `model.json`, promote candidate witness files, and draft *pending* entries; only human owners approve `trust_gate`, update `baseline.json`, or finalize `pinned_readings` and `dispositions[]`.
- **Offline prose-drift detection** (CRLF normalized to `\n`, trailing per-line spaces trimmed; same normalization for `clauses[].sha256` and `source_file_sha256`):
  - `line_shifted`: exact `clause.text` still matches contiguously in `clause.file` → non-blocking warning; does not invalidate `trust_gate` or dispositions.
  - `text_changed` / `clause_missing`: marks clause stale, flips `trust_gate` to `stale`, invalidates only referencing dispositions.
  - `unindexed_file_change`: `source_file_sha256` changed while all indexed clauses match and non-empty normalized content exists outside matched spans → blocks `full_spec_clean_eligible: true` until triaged.
  - Any `model_ast_digest` change flips `trust_gate` to `stale` and triggers fail-closed `exit 2` on old-digest `replay`.
  - Substantive drift exits **`20` (`incomplete`)** with `incomplete_reasons: ["source_prose_drifted"]`; `--skip-source-check` permits model-only runs (`clean_scope: "model_only"`, `full_spec_clean_eligible: false`).
- **Zero-LLM 4-command CI sequence:**
  1. `underspec validate .underspec/<id>/model.json`
  2. `underspec replay .underspec/<id>/model.json .underspec/<id>/witnesses/*.json`
  3. `underspec check .underspec/<id>/model.json --decisions .underspec/<id>/decisions.json --out .underspec/out/<id>`
  4. `underspec recheck .underspec/<id>/baseline.json .underspec/<id>/model.json` (when `baseline.json` exists and its `model_ast_digest` differs from `model.json`)

## 8. What Underspec builds

| Component | Responsibility |
| --- | --- |
| Envelope & provenance validator | Validate `underspec.model/v1` and `underspec.decisions/v1`, orphan-`source_clauses` rejection, 5-bucket **Coverage Ledger**, and offline prose-drift checks |
| Expression parser, typechecker & AST | Parse pure-expression BNF (no `eval`), static typecheck, emit canonical typed JSON AST and dual SHA-256 digests |
| SMT-LIB 2 emitter & Z3 backend | Model-scoped datatype lowering, primitives 1–6, 3-tier **Totality**, deterministic deletion-based MUS, best-effort minimization, optional subprocess `cvc5` `UNSAT` cross-check |
| Concrete O(1) AST evaluator | Standalone witness replay (`replay`) and test-only small-domain differential enumerator oracle |
| Evidence & Trust Gate renderer | Emit `summary.json`, `bundle.json`, `trust_gate.md` (deterministic template-English renderings), standalone `witnesses/*.json`, and optional `smt/*.smt2` |
| Compact Agent Skill | Single-source `skills/underspec/SKILL.md` (two-pass translation, 4-command CLI sheet, two-checkpoint owner loop, baseline raw-Z3 methodology compatibility) |

## 9. Security and repository boundaries

- Read-only with respect to **Specifications**: never edit prose, post PR comments, or auto-approve `decisions.json` as a side effect of analysis.
- Treat repository specs and model JSON as untrusted data; no executable code loading, no shell interpolation, zero network calls.
- Evidence bundles may contain proprietary excerpts and inherit source access restrictions. Keep ephemeral `--out` bundles in gitignored `.underspec/out/`.

## 10. Post-MVP directions

Multi-step stateful lifecycles (TLA+ self-composition via Apalache/TLC), relational structural models (Alloy 6), arbitrary binary tolerance predicates for **Observation Equivalence**, cross-model (`k = 3` LLM) translation ensembles, MCP server packaging, and public PyPI publication are deferred until Stage 1 and Stage 2 of [ADR-0006](adr/0006-preregistered-falsification-protocol.md) demonstrate incremental value.
