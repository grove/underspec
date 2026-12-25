# Stdlib-first Python package, subprocess cvc5, deterministic Z3 defaults, and single-source SKILL.md

To keep Underspec's MVP fast to invoke, reproducible under `eval-prereg-v1` ([ADR-0006](./0006-preregistered-falsification-protocol.md)), and free of unnecessary dependency surface, Underspec ships as a **Python `>=3.11`** `src/underspec/` package managed with **`uv`** (`hatchling`, committed `uv.lock`) whose **runtime dependencies are strictly the Python standard library plus `z3-solver`**. Optional `cvc5` `UNSAT` cross-checking uses an external `cvc5` binary over SMT-LIB 2 rather than a Python extra, and the canonical `skills/underspec/SKILL.md` is bundled directly into the wheel via Hatch `force-include`.

## Considered Options

- **Add `pydantic` and/or `typer`/`click` to runtime dependencies**: Reduces some parsing boilerplate, but adds transitive dependencies, slows cold `uvx` startup, and still requires custom semantic validation and `underspec.result/v1` error-path/clause-ID formatting.
- **Ship `underspec[cvc5]` Python extra**: Convenient when ABI matches, but PyPI `cvc5` wheels are CPython ABI-specific (`cp39`–`cp315`), whereas `z3-solver` ships universal `py3-none-*` wheels. Subprocess invocation of an external `cvc5` binary over our emitted SMT-LIB 2 avoids ABI coupling and provides process-level solver isolation.
- **Publish to public PyPI before Stage 2**: Adds premature release/naming commitment before the falsification gate ([ADR-0006](./0006-preregistered-falsification-protocol.md)) passes. Pinning `uvx --from git+https://github.com/grove/underspec@<tag> underspec` satisfies both early adoption and `eval-prereg-v1`.
- **Duplicate `SKILL.md` inside `src/underspec/`**: Risks drift between the repo-level skill discovered by coding agents and the copy shipped in wheels. Single-sourcing from `skills/underspec/SKILL.md` with Hatch `force-include` plus a CI sync test prevents drift.

## Consequences

- **Package layout & tooling**:
  - Target `Python >=3.11` with `src/underspec/` layout, `pyproject.toml`, `hatchling` build backend, and committed `uv.lock`.
  - Runtime dependencies: stdlib (`argparse`, `dataclasses`, `json`, recursive-descent parser, hand-written JSON envelope validation) + `z3-solver>=4.13,<6` (exact version locked in `uv.lock`).
  - Dev-only tooling: `pytest`, `hypothesis` (small-domain differential oracle tests), `ruff` (lint + format), and `mypy --strict`.
- **Solver execution & deterministic defaults**:
  - Invoke `z3-solver` in-process over lowered SMT-LIB 2 (`Solver.from_string`; write `.smt2` files only when `--keep-smt` is passed).
  - Determinism defaults (all CLI-overridable): `random_seed=0`, `smt.random_seed=0`, `sat.random_seed=0`, `threads=1`.
  - Resource/enumeration defaults (all CLI-overridable): `--timeout-ms 10000` (per solver query), `--max-seconds 60` (per command wall-clock cap), `2000 ms` best-effort witness-minimization cap (falling back to raw replayable witness on timeout), `max_profiles=16`, and `max_witnesses_per_group=50` (with exact vs. `>= K` lower-bound reporting).
  - Optional `--cross-check cvc5` invokes an external `cvc5` binary (from `PATH` or `--cvc5-bin`) via subprocess over the emitted SMT-LIB 2, failing closed with `exit 2` (`input_error`) when requested and unavailable.
- **Zero-friction invocation & `SKILL.md` packaging**:
  - Primary invocation: `uv run underspec` in-repo and `uvx --from git+https://github.com/grove/underspec@<tag> underspec` for pre-PyPI MVP and `eval-prereg-v1` (alongside standard `pipx`/`pip` installs). Public PyPI publishing is deferred until Stage 2 passes (or an internal wheel is cut earlier if needed).
  - Strict 4-command CLI surface (`validate`, `check`, `recheck`, `replay`) from [ADR-0005](./0005-cli-skill-delivery-surface-and-exit-contract.md) plus `--version` (reporting CLI, schema, and Z3 versions).
  - Canonical `skills/underspec/SKILL.md` bundled into the wheel via Hatch `force-include`, with a CI test asserting its declared version and documented commands/flags stay in sync with the CLI.
- **Offline guarantee, audit metadata, & CI matrix**:
  - Strict zero-network runtime (no telemetry, update checks, or remote schema fetches).
  - Stamp `tool_version`, `z3_version`, optional `cvc5_version`, and effective `solver_params` in `bundle.json`, and `tool_version` in `summary.json` / stdout `underspec.result/v1` (all excluded from `model_ast_digest`).
  - GitHub Actions CI matrix: Ubuntu + macOS `arm64` across Python `3.11` and latest stable (`3.13`/`3.14`), running `ruff`, `mypy`, `pytest` (including differential oracle tests), and `python3 benchmarks/corpus/verify_corpus.py`.
