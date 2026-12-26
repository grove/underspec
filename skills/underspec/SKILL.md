---
name: underspec
version: 0.1.0
description: Route software claims to scoped Exploratory Probes, owner-approved Ratified Contracts, or explicitly labeled ad-hoc fallback, then preserve replayable evidence.
---

# Underspec — Computational Reasoning Skill

Use Underspec for specification gap-finding and bounded semantic questions. The coding agent may investigate, materialize Formal Models, and draft evidence; only the human Specification owner may approve a Model Trust Gate, finalize Decision Records or reading pins, update a Baseline, or ratify a Contract.

Select the smallest operation from the **claim to be made**, not from the artifact that happens to be present.

## Claim routing

| Intended claim | Route |
| --- | --- |
| Compare compatible candidate semantics for equivalence, refinement, overlap, or disjointness | `compare` on explicitly pinned Probes, Contracts, or mixed subjects |
| Disprove one named, falsifiable hypothesis | `refute` on one `underspec.probe/v1` |
| Ask targeted Totality or deterministic conflict-core questions | `inspect`: Probe `totality`; pinned Probe/Contract `mus` |
| Check Specification faithfulness, an approved revision, durable decision, CI, or regression status | The Ratified Contract workflow: `validate` → `check` / `recheck` → independent `replay` plus owner checkpoints |
| Rediscover prior records | `lookup`; fresh pointers only by default, and absence is not proof |
| Turn a supported replay-verified concrete Witness into a portable scenario | `fixture export`, then `fixture validate` |
| Ask something no supported operation can express | Ad-hoc ordinary tools/direct Python-Z3 only, with explicit provenance and scope |

Use an **Exploratory Probe** for a bounded, reversible question that does not ask for a full-Specification clean claim, owner approval, or durable authority. Probe assertions need classified origins and explicit scope; hypotheses and environment facts remain Modeling Assumptions. Every Probe result remains agent-authored evidence.

Use the **Ratified Contract** workflow for Specification faithfulness, approved revisions, durable decisions, CI, and regression status. `check` and `recheck` remain the stable durable gates and do not change the two-checkpoint owner loop.

If no supported operation expresses the question, say **ad-hoc** and record the source/provenance, declared scope, and tool. Never call that result Underspec checked, Ratified, owner-approved, or automatic Contract/regression authority.

<!-- shipped-status:start -->
`validate`, `replay`, `inspect`, `lookup`, `fixture`, `refute`, `compare`, `check`, and `recheck` are shipped. The broad claim of improved end-to-end engineering outcomes remains unproven pending Stage 3.
<!-- shipped-status:end -->

## Review Method

1. **Clause inventory:** Extract normative prose verbatim with path, line span, and SHA-256 digest.
2. **Hard partition:** Separate authoritative Obligations from Modeling Assumptions. Do not convert a Probe hypothesis or environment fact into an Obligation by implication.
3. **Competing Readings:** Run two extraction passes and keep distinct readings explicit; never silently pick the first or combine them with `AND`/`OR`.
4. **Independent properties:** Check Totality separately from consistency; one does not imply the other.
5. **Intentional freedom:** Preserve owner-approved `permitted_variations` and evaluate impact through named Observers.
6. **Coverage and questions:** Assign every Contract clause to one Coverage Ledger bucket and group at most three owner questions by root decision.

## Fresh Probe-to-Contract materialization

<!-- promotion-rule:start -->
A consequential Probe result is promoted by fresh, one-way materialization—not by changing a flag or editing the Probe in place:

1. Materialize a new/updated `underspec.model/v1` with a complete clause inventory and Coverage Ledger.
2. Separate Obligations from Modeling Assumptions and state all required Competing Readings/pins.
3. Regenerate candidate and sanity Witnesses; do not inherit the Probe verdict or Witnesses.
4. Run `validate`, `check`, and independent `replay` on the fresh materialization.
5. Complete Model Trust Gate review and owner approval in `underspec.decisions/v1`, then let the owner finalize decisions, pins, and any Baseline update.

Retain the Probe only as an audit link. It contributes no inherited verification, result, digest, or approval.
<!-- promotion-rule:end -->

## CLI Command Sheet

Invoke via `uv run underspec` (in-repo) or `uvx --from git+https://github.com/grove/underspec@<tag> underspec`. Zero network calls; JSON stdout (`underspec.result/v1`).

Canonical artifacts are `underspec.model/v1`, `underspec.probe/v1`, `underspec.decisions/v1`, `underspec.witness/v1`, `underspec.fixture/v1`, and `underspec.lookup/v1`.

<!-- cli-spec:start -->
| Command | Signature & flags |
| --- | --- |
| `--version` | `underspec --version` |
| `validate` | `underspec validate <model> [--skip-source-check]` |
| `replay` | `underspec replay <model> <witnesses>... [--allow-digest-mismatch] [--right <right>]` |
| `inspect` | `underspec inspect <target> <query> [--decisions <file>] [--reading <group>=<id> ...] [--out <dir>] [--timeout-ms 10000] [--max-seconds 60] [--max-witnesses 50] [--cross-check cvc5] [--cvc5-bin <path>] [--keep-smt]` |
| `check` | `underspec check <model> [--decisions <file>] [--reading <group>=<id> ...] [--out <dir>] [--timeout-ms 10000] [--max-seconds 60] [--max-profiles 16] [--max-witnesses 50] [--cross-check cvc5] [--cvc5-bin <path>] [--keep-smt] [--skip-source-check]` |
| `recheck` | `underspec recheck <baseline> <revised> [--baseline-reading <group>=<id> ...] [--reading <group>=<id> ...] [--decisions <file>] [--out <dir>] [--timeout-ms 10000] [--max-seconds 60] [--max-profiles 16] [--max-witnesses 50] [--cross-check cvc5] [--cvc5-bin <path>] [--keep-smt] [--skip-source-check]` |
| `lookup` | `underspec lookup [--model-id <id>] [--kind <kind>] [--source-clause <id>] [--subject-digest <digest>] [--source-class audit\|cache] [--mode contract\|probe\|mixed] [--authority <authority>] [--freshness fresh\|stale\|missing\|unverifiable] [--include-stale]` |
| `fixture export` | `underspec fixture export <source> --out <out>` |
| `fixture validate` | `underspec fixture validate <fixture>` |
| `fixture validate-adapter` | `underspec fixture validate-adapter <fixture> <adapter_result>` |
| `refute` | `underspec refute <target> --assertion <id> [--out <dir>] [--timeout-ms 10000] [--max-seconds 60] [--cross-check cvc5] [--cvc5-bin <path>] [--keep-smt]` |
| `compare` | `underspec compare <left> <right> [--left-decisions <file>] [--right-decisions <file>] [--left-reading <group>=<id> ...] [--right-reading <group>=<id> ...] [--left-observer <id>] [--right-observer <id>] [--out <dir>] [--timeout-ms 10000] [--max-seconds 60] [--cross-check cvc5] [--cvc5-bin <path>] [--keep-smt]` |
<!-- cli-spec:end -->

`replay` accepts a Probe or Formal Model as `<model>` and uses `--right` for a comparison Witness. `compare` requires an approved `decisions.json` for each Formal Model side; Probe sides never take one. `inspect totality` uses a Probe; `inspect mus` also accepts a Formal Model with explicit readings and preserves its model-only or Ratified authority.

## Exit Codes (Non-Collapsible)

<!-- exit-spec:start -->
| Code | Meaning |
| --- | --- |
| `0` | Command-complete. A Probe-involved no-finding means only “no counterexample/finding in the declared Probe scope”; `lookup` may validly return zero matches, and `fixture validate` proves only fixture integrity. Never infer `clean`, full-Specification clean, checked, Ratified, or owner approval from Probe/utility exit `0`. |
| `10` | Replayable positive semantic evidence was found. Preserve Probe/Contract/mixed authority; do not turn a Probe finding into durable status. |
| `20` | Incomplete: `UNKNOWN`, timeout, truncated/out-of-bounds work, or prose drift. Never convert it into equivalence, disjointness, non-refutation, a clean claim, or a historical-absence claim. |
| `2` | Input, schema, provenance, pin, interface, digest, or mode/authority error. |
| `1` | Unexpected internal tool failure. |
<!-- exit-spec:end -->

## Authority-safe reporting

<!-- claim-wording:start -->
| Trap | Safe output | Never say |
| --- | --- | --- |
| Probe exit `0` | “No counterexample/no focused finding was found in the declared Probe scope.” | “clean,” “checked,” “Ratified,” “full-spec clean,” or owner-approved |
| Mixed comparison | “The relation holds for these pinned subjects; the Probe side remains agent-authored and scoped, the Contract side keeps its authority.” | “both sides are Ratified” or “the comparison ratified the Probe” |
| Refutation exit `0` | “No counterexample to the named assertion was found in the declared Probe scope.” | “the assertion is true,” “proven,” or “non-refuted contract” |
| Ad-hoc fallback | “Ad-hoc result; scope: …; provenance: …; tool: … .” | “Underspec checked,” “Ratified,” owner-approved, or automatic regression authority |
| Attempted in-place promotion | “Materialize a fresh Formal Model and recompute; the Probe is an audit link only.” | “promoted by changing mode,” “verified by inherited Probe result,” or owner self-approval |
<!-- claim-wording:end -->

A fresh Cache Record covers its recorded dependencies only. Check current applicability separately. `lookup --include-stale` exposes historical leads. Relink moved Probe citations and recompute changed or incomplete work. Keep the summary, bundle and exact Witness files together for Fixture export. Portable validation can succeed after prose drift.

For `UNKNOWN`, report the incomplete reason and declared scope, then stop or narrow explicitly. For `lookup`, report “no fresh match” rather than “no decision exists.” For `fixture`, preserve every subject and exact lineage; do not select a normative implementation. `inspect mus` and witnessless results do not yield concrete test Fixtures.

## Two-Checkpoint Owner Loop

Committed layout: `.underspec/<model_id>/model.json`, CODEOWNERS-protectable `decisions.json`, optional owner-approved `baseline.json`, and curated `witnesses/*.json`. Ephemeral evidence remains under gitignored `.underspec/out/`.

1. **Checkpoint 1 — Model Trust Gate:** Present Coverage & Assumption Card, Clause Provenance Table, Sanity Witness Pack, and conflict-core mapping before treating a Contract verdict as owner-reviewed.
2. **Checkpoint 2 — Clarification & Revision:** Ask at most three owner questions, let the owner approve dispositions/pins/Baseline, then run `recheck`.

Agents may draft pending entries and evidence, but may not overwrite an approved trust gate, Baseline, pinned readings, or finalized dispositions.

## Anti-Patterns

- Do not route from file presence; route from the intended claim.
- Do not silently pin a Competing Reading, rename/coerce comparison interfaces, or let a Probe side inherit Contract authority.
- Do not convert `UNKNOWN`, timeout, out-of-bounds, or interrupted work into a relation, non-refutation, or clean claim.
- Do not call a finding checked until its positive concrete Witness passed standalone O(1) `replay`.
- Do not treat `.underspec/index.json`, `lookup`, or a Fixture as a second authority plane.
- Do not let a Fixture or external adapter choose a behavior, execute an application, or change its source verdict.

## Zero-LLM revision loop

```sh
underspec validate .underspec/resume/model.json
underspec replay   .underspec/resume/model.json .underspec/resume/witnesses/*.json
underspec check    .underspec/resume/model.json --decisions .underspec/resume/decisions.json --out .underspec/out/resume
underspec recheck  .underspec/resume/baseline.json .underspec/resume/model.json --baseline-reading CR_boundary=strict
```
