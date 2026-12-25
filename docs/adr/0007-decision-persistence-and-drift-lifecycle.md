# Separate decision ledger, repo layout, prose-drift detection, and zero-LLM CI lifecycle

Approved clarifications and verification baselines must survive across sessions and revisions without mixing agent-authored mathematical encodings with owner governance or requiring an LLM in CI. Extending [ADR-0004](./0004-translation-provenance-coverage-and-trust-gate.md), [ADR-0005](./0005-cli-skill-delivery-surface-and-exit-contract.md), [ADR-0006](./0006-preregistered-falsification-protocol.md), and the `underspec.model/v1` contract from [#16](https://github.com/grove/underspec/issues/16), Underspec persists verification state under a repo-level `.underspec/<model_id>/` directory with a separate owner-governed `decisions.json` ledger, an optional approved `baseline.json` snapshot, curated committed `witnesses/*.json` regression records, and offline per-clause prose-drift checks that exit `20` (`incomplete`) on substantive drift.

## Considered Options

- **Co-located sidecar files next to each Specification**: Keeps docs and model files side by side, but scatters verification state across the repository, complicates CI discovery, and blurs multi-file **Specifications**.
- **Inline owner dispositions and Trust Gate sign-offs inside `model.json`**: Fewer files, but mixes agent-edited mathematical encoding with owner governance, churns `model_ast_digest` on metadata edits, weakens CODEOWNERS protection, and makes it easier for an agent to accidentally overwrite an approval.
- **Git-history-only baselines (`git show <ref>:...`)**: Eliminates a snapshot file, but breaks in shallow CI checkouts, squash merges, and multi-commit PRs where `HEAD~1` is not the last *owner-approved* **Baseline**.
- **Committing full `--out` evidence bundles**: Preserves every trace automatically, but produces noisy diffs, duplicates solver artifacts, and blurs ephemeral exploration with curated regression expectations.
- **Treating prose drift as exit `10` (findings) or exit `2` (input error)**: Conflates stale prose with either a mathematical solver counterexample (`10`) or malformed syntax (`2`); exit `20` (`incomplete`) accurately states that the **Formal Model** is no longer verified against the current **Specification**.

## Consequences

- **Repository layout & git hygiene**:
  - Committed under `.underspec/<model_id>/`:
    - `model.json` — current **Formal Model** (`underspec.model/v1`; sole source of truth for mathematical definitions including `competing_readings`, `permitted_variations`, `assumptions`, and `coverage`).
    - `decisions.json` — owner governance ledger (`underspec.decisions/v1`; suitable for CODEOWNERS protection, excluded from `model_ast_digest`).
    - `baseline.json` — optional committed **Baseline** snapshot of the last owner-approved `model.json` for self-contained `recheck` (updated only upon owner approval; `recheck <baseline> <revised>` still accepts any explicit path, including git-extracted files).
    - `witnesses/*.json` — curated **Regression Witnesses** (`underspec.witness/v1`) promoted explicitly from `--out` bundles (sanity packs, resolved findings/weak-fix traps, rejected **Splitting Witnesses**, and approved **Permitted Variation** examples).
  - Gitignored: `.underspec/out/` for ephemeral `--out` evidence bundles (`summary.json`, `bundle.json`, `trust_gate.md`, uncurated `witnesses/`, optional `smt/`).
  - All CLI commands still accept explicit paths so callers and tests are not forced into `.underspec/`.
- **Minimal `decisions.json` (`underspec.decisions/v1`) schema & authority boundary**:
  - `schema_version`: `"underspec.decisions/v1"` and `model_id`.
  - `trust_gate`: `{status: "approved" | "pending" | "stale", approved_by, approved_at, model_ast_digest, source_clauses_digest, source_file_sha256?, reviewed_clauses: [{clause_id, sha256}]}`.
  - `pinned_readings`: map of `<group_id> -> <reading_id>` applied by default when `--decisions` is passed to `check` (still overridable via `--reading`; never silently falls back to the first reading).
  - `dispositions[]`: `{id, target_kind: "finding" | "splitting_witness" | "assumption" | "coverage_clause", target_id, action: "clarify_prose" | "pin_reading" | "declare_permitted_variation" | "accept_assumption" | "reject_assumption" | "mark_out_of_scope", source_clauses, clause_digests, owner, decided_at, rationale, witness_refs, model_ref?}`.
  - `regression_witnesses[]`: `{witness_id, file, origin: "trust_gate_sanity" | "resolved_finding" | "splitting_witness" | "permitted_variation" | "negative_control", linked_disposition_id?, expected_verdict}`.
  - Agents may edit `model.json`, promote candidate witness files, and draft *pending* entries; only human owners set `trust_gate.status = "approved"`, update `baseline.json`, or finalize `pinned_readings` and `dispositions[]`.
- **Offline prose-drift detection & invalidation**:
  - Zero-LLM freshness check compares `clauses[]` against `source_file` on disk (CRLF normalized to `\n`, trailing per-line spaces trimmed), inspecting per-clause `sha256` alongside `source_clauses_digest` so pure line moves are separated from substantive edits:
    - `line_shifted`: exact `clause.text` still matches a contiguous slice in `clause.file`, only `line_start`/`line_end` moved → non-blocking warning; does **not** invalidate `trust_gate` or dispositions.
    - `text_changed` / `clause_missing`: clause text changed or disappeared (or `source_file` missing) → marks that clause stale, flips `trust_gate` to `stale`, and invalidates only dispositions referencing that clause.
    - `unindexed_file_change`: `source_file_sha256` changed while all indexed `clauses[]` still match and non-empty normalized content exists outside the matched clause spans → blocks `full_spec_clean_eligible: true` until triaged.
  - Any change to `model_ast_digest` flips `trust_gate` to `stale` and triggers fail-closed `exit 2` on `replay` for witnesses bound to the old digest (unless `--allow-digest-mismatch`), while leaving untouched-clause prose dispositions intact for review.
  - Substantive drift (`text_changed`, `clause_missing`, `unindexed_file_change`) exits **`20` (`incomplete`)** with `incomplete_reasons: ["source_prose_drifted"]`. Passing `--skip-source-check` permits a model-only run while forcing `clean_scope: "model_only"` and `full_spec_clean_eligible: false`.
- **Minimal zero-LLM CI sequence (keeping the 4-command surface from [ADR-0005](./0005-cli-skill-delivery-surface-and-exit-contract.md))**:
  1. `underspec validate .underspec/<id>/model.json` (schema, types, provenance, coverage, and offline prose-drift check)
  2. `underspec replay .underspec/<id>/model.json .underspec/<id>/witnesses/*.json`
  3. `underspec check .underspec/<id>/model.json --decisions .underspec/<id>/decisions.json --out .underspec/out/<id>`
  4. `underspec recheck .underspec/<id>/baseline.json .underspec/<id>/model.json` (when `baseline.json` exists and its `model_ast_digest` differs from `model.json`)
  - No 5th CLI command is added in the MVP; witness promotion and pending disposition drafting are direct JSON edits guided by `SKILL.md`.
