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
