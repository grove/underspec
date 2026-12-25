# Underspec

Underspec is a specification verification tool that helps coding agents and specification owners surface consequential ambiguity, expose its impact on consumers, and verify clarifying revisions.

## Language

**Specification**:
The authoritative source prose describing intended behavior, constraints, and consumer expectations for a system or operation.
_Avoid_: Spec (when ambiguous with **Formal Model**), model

**Formal Model**:
A scoped, reviewable mathematical encoding derived from a **Specification**, carrying explicit modeling assumptions and clause-level provenance back to the source prose.
_Avoid_: Spec, ground truth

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
