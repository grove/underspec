# Underspec

Underspec is a local computational reasoning companion that helps coding agents and specification owners surface consequential ambiguity, expose its impact on consumers, and verify clarifying revisions.

## Language

**Specification**:
The authoritative source prose describing intended behavior, constraints, and consumer expectations for a system or operation.
_Avoid_: Spec (when ambiguous with **Formal Model**), model

**Formal Model**:
A scoped, reviewable mathematical encoding derived from a **Specification**, carrying explicit modeling assumptions and clause-level provenance back to the source prose.
_Avoid_: Spec, ground truth

**Exploratory Probe**:
A bounded, provenance-classified agent hypothesis test whose result is valid only within its declared scope and cannot confer owner approval or **Ratified Contract** status.
_Avoid_: verification mode, agent mode, A1, A3

**Ratified Contract**:
The current `underspec.model/v1` plus `underspec.decisions/v1` authority pair, with fresh provenance, a completed **Model Trust Gate**, and owner approval.
_Avoid_: checked model, ratified file, verification mode

**Specification Class**:
A family of contracts that share the same underlying computational shape and modeling assumptions, such as bounded single-operation contracts or multi-step stateful lifecycles.
_Avoid_: Domain, category

**Totality**:
The property that every input in a declared domain has at least one allowed behavior under the **Formal Model**.
_Avoid_: Completeness (which describes prose thoroughness rather than input coverage)

**Competing Reading**:
One of two or more distinct, explicit interpretations of an ambiguous clause in a **Specification**, tracked separately from both declared inputs and allowed implementation freedom.
_Avoid_: Alternative assumption, variant, hack parameter

**Observer**:
A named consumer viewpoint that projects an input and a behavior into the outcome a consumer can actually distinguish under a **Formal Model**.
_Avoid_: Projection, view, assertion

**Witness**:
A concrete input (and corresponding behavior or pair of behaviors) produced as independently checkable evidence of a finding under a **Formal Model**.
_Avoid_: Example (when referring to unverified prose illustrations), model dump

**Divergence**:
A case where the same declared input admits two behaviors under a **Formal Model** that an **Observer** can distinguish.
_Avoid_: Non-determinism (when intentional implementation freedom is unseparated), conflict (which refers to unsatisfiable clauses)

**Observation Equivalence**:
Two behaviors for the same input that map to the same outcome under a given **Observer**'s projection, and are therefore indistinguishable to that consumer.
_Avoid_: Equality (when ignoring consumer-irrelevant fields), tolerance

**Permitted Variation**:
An explicitly declared, owner-approved allowance for a **Formal Model** to admit multiple behaviors within a defined scope without treating them as consequential ambiguity.
_Avoid_: Suppression, ignored bug, **Competing Reading**

**Consumer Assumption**:
A named guarantee that a caller or consumer expects a **Specification** to enforce over inputs and behaviors, checked for entailment under the **Formal Model**.
_Avoid_: Invariant (when unverified caller expectation), assertion

**Obligation**:
A normative constraint in a **Formal Model** derived directly from authoritative **Specification** prose and linked to its source clauses.
_Avoid_: Rule (when mixed with assumptions), default

**Modeling Assumption**:
An explicit scope bound, domain fact, or environment choice introduced when constructing a **Formal Model**, kept strictly separate from authoritative **Obligations**.
_Avoid_: Hidden default, implicit bound, **Obligation**

**Coverage Ledger**:
A non-collapsible accounting that places every source clause of a **Specification** into exactly one status bucket (`modeled`, `competing_readings`, `abstracted`, `unmodeled_unsupported`, or `non_normative`).
_Avoid_: Completion percentage, coverage score

**Splitting Witness**:
A concrete input and behavior pair accepted by one **Competing Reading** and rejected by another, used to distinguish interpretive forks from single-model **Divergence**.
_Avoid_: Counterexample (when comparing two readings rather than violating one model)

**Model Trust Gate**:
The human-owner review checkpoint that verifies a **Formal Model**'s faithfulness to its **Specification** via coverage, clause provenance, deterministic constraint renderings, sanity **Witnesses**, and conflict cores before any verdict is treated as owner-reviewed.
_Avoid_: Approval stamp, sign-off (when bypassing review artifacts)

**Decision Record**:
An owner-approved governance entry linking a finding, **Splitting Witness**, **Modeling Assumption**, or **Model Trust Gate** review to an explicit disposition and rationale, kept separate from the **Formal Model**.
_Avoid_: Suppression comment, inline note

**Baseline**:
The last owner-approved **Formal Model** snapshot against which a revised **Formal Model** is compared to verify closed findings and prevent regressions.
_Avoid_: Previous commit, draft

**Regression Witness**:
A curated, persistent **Witness** paired with an expected verdict and retained to catch behavioral regressions offline across revisions.
_Avoid_: Golden dump, snapshot log
