# Thin JSON declarative envelope with pure-expression syntax lowering to SMT-LIB 2

No existing formal notation (Alloy 6, Quint, TLA+, MiniZinc, Dafny, Lean 4, or raw SMT-LIB 2) natively separates declared inputs, clause-level provenance, modeling assumptions, first-class competing readings, named observers, and non-executable witness replay. We will represent a **Formal Model** as a canonical JSON declarative envelope containing strictly parsed pure expressions (no `eval`), lowering once to a canonical typed JSON AST (for hashing and concrete witness replay) and to SMT-LIB 2 (for solving), rather than adopting an existing formal language, executing agent-authored Python/Z3Py, or keeping raw JSON AST trees as the authoring format.

## Considered Options

- **Reuse Alloy 6 / Quint / TLA+ / MiniZinc**: Avoids writing a small parser and type checker, but lacks Underspec's contract/provenance envelope, adds JVM or native-binary footprints, or cannot natively express `∃∀` totality (MiniZinc) and business arithmetic without bitwidth wraparound (Alloy).
- **Constrained Python / Z3Py subset**: Highest LLM fluency, but breaks the non-executable data-only trust boundary and risks silent Python-vs-symbolic branching bugs.
- **Raw SMT-LIB 2 with structured metadata comments**: Zero expression parser, but error-prone for agents on business rules and harder for human reviewers to inspect.
- **Raw JSON expression AST (PR #1 hypothesis)**: Zero expression parser, but verbose and harder for agents and humans to author and review reliably.
- **YAML envelope**: More human-readable with comments, but introduces implicit type-coercion pitfalls and an extra parser dependency.

## Consequences

- Authoring retains readable pure-expression strings; evidence bundles hash and concrete replay executes the canonical typed JSON AST so formatting differences never invalidate replay.
- The MVP type fragment is deliberately minimal and finite: booleans, bounded mathematical integers (no wraparound), model-scoped string-named enums (avoiding global `EnumSort` collisions), nullable/optional values, fixed-shape records, and size-bounded sets/sequences—with linear integer arithmetic, boolean connectives, comparisons, membership, conditionals, and explicitly bounded quantifiers/folds. Floats, recursion, unbounded collections, and arbitrary user code are rejected.
- Competing readings are a first-class envelope construct tied to clause provenance, distinct from declared inputs and behavior variables.
