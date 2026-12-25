# Hybrid local CLI, compact Agent Skill, and non-collapsible exit contract

Coding agents need low-overhead access to deterministic verification without absorbing raw solver traces, MCP schema bloat, or silently collapsed ambiguity. Based on the [agent-native interfaces survey](https://github.com/grove/underspec/issues/5), the [candidate end-to-end prototype](https://github.com/grove/underspec/issues/13), [ADR-0002](./0002-computational-primitives-and-solver-stack.md), and [ADR-0004](./0004-translation-provenance-coverage-and-trust-gate.md), Underspec's MVP will ship as a **hybrid local CLI** (structured JSON output + typed exit codes) paired with a **compact open-standard Agent Skill (`SKILL.md`)** and backed by a **thin importable Python library**—with no MCP server in the MVP.

## Considered Options

- **Agent Skill only (`SKILL.md` + ad-hoc Z3 scripts)**: Minimal upfront overhead, but leaves per-case solver scripts in the trust path and misses shared guarantees (model-scoped datatypes, deterministic MUS, provenance checks, O(1) witness replay).
- **Bare local CLI discovered via `--help`**: Zero startup cost and CI-friendly, but controlled studies cited in [#5](https://github.com/grove/underspec/issues/5) showed `--help` discovery costs 1.6×–2× more than curated tool guidance. Pairing the CLI with a one-page `SKILL.md` command sheet eliminates that penalty.
- **MVP MCP server**: Adds persistent tool-schema context bloat (55K–134K tokens in multi-server setups), higher failed-run spend (12.9% vs. 2.2% on CLI), and client-specific lifecycle friction while complicating offline CI/git replay. Deferred post-MVP.
- **Library only**: Clean for Python callers and evaluation harnesses, but lacks a standardized, cross-agent invocation and exit-code contract for shell-capable coding agents and CI.

## Consequences

- **Delivery surface**: One local CLI package (backed by a thin importable Python library for batch/eval callers) plus a compact `SKILL.md` containing a one-page command sheet, explicit anti-pattern rules, and 1–2 concise examples.
- **Four focused CLI commands**:
  - `validate`: fast schema, pure-expression, and orphan-`source_clauses` provenance check before invoking Z3.
  - `check`: runs primitives 1–5 from [ADR-0002](./0002-computational-primitives-and-solver-stack.md), emits the **Coverage Ledger**, and builds **Model Trust Gate** artifacts.
  - `recheck`: runs primitive 6 (revision/narrowing check against a baseline **Formal Model**).
  - `replay`: runs primitive 7 (standalone O(1) concrete **Witness** verification outside Z3).
- **No silent pinning of competing readings**: Per [#13](https://github.com/grove/underspec/issues/13), `check` never silently defaults a `competing_readings` block to its first entry—it evaluates all readings as separate labeled profiles unless `--reading <id>` is explicitly passed. `recheck` refuses apples-to-oranges comparisons across mismatched reading pins.
- **Non-collapsible exit-code and JSON `status` taxonomy**:
  - `0` — Clean bounded verdict (no consequential findings in the checked **Formal Model**; JSON strictly separates `full_spec_clean_eligible: true` vs. `model_clean_only` when the **Coverage Ledger** contains `unmodeled_unsupported`, `abstracted`, or `competing_readings`).
  - `10` — Checked findings (verified `divergence`, `totality_hole`, `inconsistent`/`no_behavior`, `reading_conflict`, or `consumer_assumption_violated`, with replayable **Witnesses** or MUS).
  - `20` — Incomplete / inconclusive (solver `UNKNOWN`, timeout, or truncated bounds; never collapsed into `0` / clean).
  - `2` — Input / schema / provenance error (parse/type error, orphan `source_clauses`, invalid reading pin).
  - `1` — Internal / unexpected tool error.
- **File-backed evidence bundles & two-checkpoint human-owner loop**: `check` and `recheck` write full evidence bundles to disk via `--out <path>` and emit only a concise summary JSON to stdout to keep heavy traces out of agent context. The workflow enforces two explicit human-owner checkpoints:
  1. **Model Trust Gate**: present the four zero-solver-syntax artifacts from [ADR-0004](./0004-translation-provenance-coverage-and-trust-gate.md) before treating any verdict as owner-reviewed.
  2. **Clarification & Revision Verification**: the owner records an explicit disposition for each open finding / **Splitting Witness** (clarify prose, pin a **Competing Reading**, declare a **Permitted Variation**, accept/reject an assumption, or mark out-of-scope); the agent updates the **Specification** / **Formal Model** and runs `recheck` to verify regressions, preserved **Totality**, and closed **Divergences**.
