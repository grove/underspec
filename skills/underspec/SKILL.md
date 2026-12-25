---
name: underspec
version: 0.1.0
description: Verify software specifications for consequential ambiguity, totality holes, contradictions, and weak fixes using ambiguity-preserving translation, concrete witnesses, and deterministic Z3 checks.
---

# Underspec — Specification Verification Skill

Use this skill before implementing a specification to surface consequential ambiguities, expose concrete consumer impact, collect owner decisions, and verify revisions. It supports two modes:

- **Methodology mode (`A1`, no Underspec CLI required):** Apply the Review Method below using ordinary tools (including direct Python/Z3).
- **Engine-assisted mode (`A3`, with `underspec` CLI):** Apply the exact same Review Method, then encode the model in `underspec.model/v1` and run the deterministic CLI below.

## Review Method (`A1` & `A3`)

1. **Clause inventory first:** Extract every normative sentence with verbatim text, file path, line span, and SHA-256 digest before formalizing anything. Never edit the source prose.
2. **Hard partition (`obligations` vs. `assumptions`):** Keep authoritative requirements separate from modeling bounds, defaults, and environment facts. Never invent defaults inside normative obligations.
3. **Two-pass competing-reading extraction:** Run a default reading pass, then ask *"what other defensible reading could this clause have?"* Keep distinct readings explicit (disjoint, incomparable, or nested). Never collapse competing readings via `AND` or `OR`.
4. **Separate Totality from consistency:** Always check `∀x ∈ D: ∃b: S(x, b)` separately from `∃x, b: D(x) ∧ S(x, b)`. A consistent model with no divergence can still have totality holes.
5. **Respect intentional freedom:** Model owner-approved flexibility as explicit `permitted_variations` (with clause provenance) and evaluate impact through named `observers`. Do not ask owners to settle intentional freedom or silently drop permitted groups.
6. **Non-collapsible coverage & top-3 questions:** Place every clause in exactly one bucket (`modeled`, `competing_readings`, `abstracted`, `unmodeled_unsupported`, `non_normative`). Present at most **3 prioritized questions** per review, grouped by root decision; state every unmodeled or incomplete gap honestly.

## CLI Command Sheet (`A3` only)

Invoke via `uv run underspec` (in-repo) or `uvx --from git+https://github.com/grove/underspec@<tag> underspec`. Zero network calls; JSON stdout (`underspec.result/v1`).

<!-- cli-spec:start -->
| Command | Signature & flags |
| --- | --- |
| `--version` | `underspec --version` |
| `validate` | `underspec validate <model.json> [--skip-source-check]` |
| `replay` | `underspec replay <model.json> <witness.json>... [--allow-digest-mismatch]` |
| `check` | `underspec check <model.json> [--decisions <file>] [--reading <group>=<id> ...] [--out <dir>] [--timeout-ms 10000] [--max-seconds 60] [--max-profiles 16] [--max-witnesses 50] [--cross-check cvc5] [--cvc5-bin <path>] [--keep-smt] [--skip-source-check]` |
| `recheck` | `underspec recheck <baseline.json> <revised.json> [--baseline-reading <group>=<id> ...] [--reading <group>=<id> ...] [--decisions <file>] [--out <dir>] [--timeout-ms 10000] [--max-seconds 60] [--max-profiles 16] [--max-witnesses 50] [--cross-check cvc5] [--cvc5-bin <path>] [--keep-smt] [--skip-source-check]` |
<!-- cli-spec:end -->

### Exit Codes (Non-Collapsible)

- `0` (`valid` / `clean` / `replay_ok`): Bounded clean result; check `clean_scope` (`"full_spec"` vs. `"model_only"`) and `full_spec_clean_eligible`.
- `10` (`findings`): Verified findings (`divergence`, `totality_hole`, `inconsistent`, `reading_conflict`, `consumer_assumption_violated`, `regression`, or `replay_failed`).
- `20` (`incomplete`): `solver_unknown`, `timeout`, `profile_cap_exceeded`, `bounds_truncated`, or `source_prose_drifted`. **Never report exit `20` as clean.**
- `2` (`input_error`): Schema/expression/provenance error, invalid/mismatched/unpinned reading comparison, digest mismatch on `replay`, or missing requested `cvc5`.
- `1` (`internal_error`): Unexpected tool crash.

## Two-Checkpoint Owner Loop & Persistence

Committed layout under `.underspec/<model_id>/`: `model.json` (sole mathematical source of truth), `decisions.json` (CODEOWNERS-protectable owner ledger), optional `baseline.json`, and curated `witnesses/*.json`. Ephemeral `--out` bundles go in gitignored `.underspec/out/<model_id>/`.

1. **Checkpoint 1 — Model Trust Gate:** Share `<out>/trust_gate.md` (Coverage & Assumption Card, Clause Provenance Table with deterministic template-English, Sanity Witness Pack, conflict core mapping) before treating any verdict as owner-reviewed.
2. **Checkpoint 2 — Clarification & Revision:** Ask at most 3 concrete questions using replayed witnesses. After the owner approves `decisions.json` / prose edits / `baseline.json`, re-run `recheck` against `baseline.json` (passing `--baseline-reading` when resolving an open competing reading).

## Anti-Patterns (Never Do These)

- Never silently pin a `competing_readings` group to its first entry.
- Never treat exit `20` (`incomplete`), timeouts, or `model_only` clean results as `full_spec` clean.
- Never overwrite owner-approved `trust_gate`, `baseline.json`, `pinned_readings`, or finalized `dispositions[]` in `decisions.json` (draft pending entries only).
- Never invent silent defaults inside `obligations[]` or treat unmodeled clauses as absent.
- Never claim a finding is `checked` unless it passed standalone O(1) `underspec replay`.

## Examples

**Zero-LLM CI / revision loop:**

```sh
underspec validate .underspec/resume/model.json
underspec replay   .underspec/resume/model.json .underspec/resume/witnesses/*.json
underspec check    .underspec/resume/model.json --decisions .underspec/resume/decisions.json --out .underspec/out/resume
underspec recheck  .underspec/resume/baseline.json .underspec/resume/model.json --baseline-reading CR_boundary=strict
```

**Minimal `underspec.model/v1` clause & competing-reading snippet:**

```json
{
  "schema_version": "underspec.model/v1",
  "id": "discount-v1",
  "title": "Order discount",
  "clauses": [{"id": "R1", "text": "Apply 20% discount and $10 voucher."}],
  "inputs": {"total": {"type": "int", "values": [100]}},
  "behavior": {"charge": {"type": "int", "min": 0, "max": 100}},
  "obligations": [{"id": "R1_nonneg", "source_clauses": ["R1"], "expr": "b.charge >= 0"}],
  "competing_readings": [{
    "id": "CR_order", "source_clauses": ["R1"],
    "readings": [
      {"id": "pct_first", "expr": "b.charge == div(x.total * 4, 5) - 10"},
      {"id": "voucher_first", "expr": "b.charge == div((x.total - 10) * 4, 5)"}
    ]
  }]
}
```
