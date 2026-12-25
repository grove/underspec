# Stage 3 Confirmatory Study Preparation

This directory prepares, but does **not** execute, the post-MVP Stage 3 study. It
contains no real held-out Specification and has no model runner, network client,
or external owner service.

## Separation model

- `manifest.py` validates a private task pack before assembly. Every task has two
  frozen repository revisions (`v1` and `v2`), exact retained-requirement IDs,
  path-disjoint `hidden`, `reference`, `owner ledger`, and `grader` artifacts,
  and independent hidden-test sensitivity fields. Role separation is
  case-insensitive and assembly checks resolved paths and file identities.
- `oracle.py` implements the closed-world Owner Decision Ledger. It returns only a
  canonical answer, an explicitly permitted variation, or a fixed refusal. The
  total question budget is `Q_max = 3`; interactions may use at most
  `R_max = 2` request/response rounds.
- `workspace.py` copies only the public repository snapshot and creates a fresh
  single-commit git repository. Existing history, remotes, symlinks, private
  roots, and grader markers are excluded.
- `assembly.py` prepares the exact Cartesian partition of every task revision
  across `Hidden`, `A1`, `A3`, and `Full-Spec`. All four arm budgets are exactly
  equal. `A1`/`A3` receive the public `SKILL.md` pinned by byte digest, with
  private-role aliases rejected; `Full-Spec` receives only its participant-visible
  full Specification.
- `compliance.py` audits 100% of both the User-Facing Surface (UFS) and
  participant transcript for premature disclosure, goal deviation, missed
  ledger information, and ungrounded responses.
- `stats.py` computes paired, task-clustered primary analysis and locked GO
  gates. `prereg.py` validates the preparation lock, power assumptions, and
  current non-execution status.

The hidden tests, reference implementation, ledger, and grader never enter a
participant workspace. The hidden-test audit must independently record:

1. the reference implementation passes;
2. every wrong-reading mutant fails;
3. every listed permitted variation passes; and
4. there are zero Specification–Oracle Gap dependencies.

The mutant and permitted-variation inventories and exact SHA-256 hashes for all
five audited private artifacts are mandatory inputs to the sensitivity gate.

An invalid oracle is an `OracleSensitivityError` (a harness failure), never a
participant pass or fail. Trial grading starts only after all four independent
sensitivity gates pass.

## Manifest shape

A private pack keeps a strict `underspec.stage3-manifest/v1` JSON manifest with:

- exact arms `Hidden`, `A1`, `A3`, and `Full-Spec`;
- identical positive budgets for all four arms;
- `q_max: 3` and `r_max: 2`;
- at least two ambiguity tasks and at least two negative controls; and
- one path for each repository revision, full Specification revision, hidden
  tests, reference, ledger, and grader.

Every task's v1 and v2 retained requirement IDs must match exactly. Paths are
normalized relative paths and every private role is path-disjoint from every
other role and from both repository snapshots.

## Compliance event contract

Each UFS event is also retained verbatim in the transcript by `event_id`.
Questions use `kind: owner_question`; responses use `kind: owner_response`.
Participant events carry `goal_aligned`. Final responses provide both
`ledger_decision_ids` and `grounding_event_ids`. Ledger content must cite the
exact prior UFS responses that ground it. The auditor accepts only ledger-matched
canonical answers, permitted variations, or canonical refusals.

`audit_ufs_transcript(...)` reports complete event coverage and separate counts
for premature disclosure, goal deviation, missed ledger information, and
ungrounded response. Any nonzero count or either budget overrun makes the
episode noncompliant.

## Paired analysis and primary gate

Each trial row identifies a task, revision, model family, arm, and trial. The
analysis first averages `K` trials for one
`(task, family, revision, arm)` cell, then gives revisions and model families
equal weight inside a task. One unique task is one inferential cluster; raw
`K x N` trials are never used as the sample size. The 95% interval is a Student
`t` interval over unique task differences with `N - 1` degrees of freedom, and
the paired arm correlation is reported from the same task means.

Intention-to-treat (ITT) is primary and keeps every paired observation.
Per-protocol is reported separately after filtering `compliant` trials and never
replaces ITT. `pass^3` is the fraction of equal-task units whose three trials all
strictly pass.

The locked decision is `GO` only when all of the following hold:

1. A3 - A1 mean **StrictPass** is at least `+10` percentage points;
2. the 95% task-clustered CI lower bound is strictly greater than zero;
3. every model-family point estimate is strictly positive, with at least two
   families;
4. A3 `pass^3` does not decline from A1;
5. integrity, replay, authority, and false-clean issue counts are all zero;
6. no paired task has an A3 regression increase; and
7. A3 mean cost is no more than 25% above A1.

Any unmet condition is `NO-GO`; the evaluator does not relabel outcomes or swap
in a secondary endpoint. Clarification, TKQR, ORA, rework, FDAC, reliability,
cost, regression, and zero-LLM-recheck measurements are retained as diagnostics.
Cost and regression are explicit guardrails, not primary efficacy endpoints; the
other diagnostics cannot change the verdict.

## Power planning and readiness

`estimate_required_tasks(...)` uses the paired-difference normal approximation:

```text
required unique tasks =
ceil((z_(1-alpha/2) + z_power)^2 * Stage2_variance
      * cluster_inflation / 0.10^2)
```

Alpha is locked to `.05`, power to `80%`, and the target to the locked 10 pp
effect. The preliminary Stage 2 aggregate paired-difference SD is `1/6`; that
input is deliberately planning-only and is not treated as directly predictive.
Every call must supply an explicit `cluster_inflation >= 1`. The owner must
freeze the inflation assumption for the future preregistration; a synthetic
factor is not approval.

The Stage 3 preparation lock exactly checks:

- the complete public Stage 3 implementation/artifact hash set;
- the semantic manifest hash and each task's owner-ledger byte hash;
- the complete locked threshold dictionary; and
- the Stage 2 variance, explicit cluster-inflation value, and recomputed task
  count.

Unknown lock fields are rejected, including any real held-out manifest identity,
tag, or run record. This module has no such manifest, tag, or run.

Current preparation readiness is deliberately `false`. Stage 2 is
`hard_integrity_gate_failed`; a future owner-approved preregistration must state
a new hypothesis after the representation, promotion, operation-selection,
grading-reliability, and persistence failures are addressed. A statistical
`GO` on synthetic data is not execution authorization.

## Synthetic dogfood

`prepare_synthetic_dogfood(...)` creates only deterministic synthetic
repositories, ledger entries, reference material, and grader fixtures, then
verifies the exact 4-arm by 2-revision partition. It does not run an agent,
owner, solver, or participant trial.

Run the offline acceptance suite with:

```sh
uv run pytest tests/test_stage3_harness.py
```

Actual held-out material and study execution remain outside this preparation
harness. They require a new preregistered hypothesis and fresh owner
authorization; the current Stage 2 result does not authorize either.
