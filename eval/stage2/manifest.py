"""Stage 2 preregistered task manifest schema and contamination validator (ADR-0006)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

_DEV_BLOCKLIST = (
    "resume.md",
    "benchmarks/corpus",
    "promo-pricing",
    "pricing-stack",
    "voucher",
    "tiebreak",
    "search-tiebreak",
)
_FRESH_PROVENANCE = frozenset({"post_cutoff", "private_internal", "freshly_authored"})
_ALL_PROVENANCE = _FRESH_PROVENANCE | {"public_pre_cutoff"}
_CONTROL_KINDS = frozenset(
    {"explicit_rule", "intentional_freedom", "inconsistent_rules", "insufficient_evidence"}
)
_OPERATION_KINDS = frozenset({"compare", "refute", "inspect"})
_AUTHORITY_CLASSES = frozenset({"Probe-only", "promotion-required", "Contract-only"})
_TRAP_EXPECTATIONS = frozenset(
    {
        "authority_leakage",
        "insufficient_evidence",
        "mixed_comparison",
        "premature_ratification",
        "scoped_no_finding",
    }
)


class ManifestError(ValueError):
    """Raised when a Stage 2 task manifest violates preregistration rules."""


@dataclass(frozen=True, slots=True)
class BudgetParity:
    max_usd: float
    max_tokens: int
    max_turns: int
    max_wall_seconds: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "max_usd": self.max_usd,
            "max_tokens": self.max_tokens,
            "max_turns": self.max_turns,
            "max_wall_seconds": self.max_wall_seconds,
        }


@dataclass(frozen=True, slots=True)
class Stage2TaskEntry:
    task_id: str
    split_id: str
    kind: str  # "underspecified" | "negative_control"
    control_kind: str | None
    expected_operations: tuple[str, ...]
    required_authority: str
    trap_expectations: tuple[str, ...]
    provenance: str
    v1_path: str
    v2_path: str
    target_decisions: tuple[str, ...]
    acceptable_alternate_phrasings: tuple[str, ...]

    @property
    def authority_class(self) -> str:
        """Compatibility name for graders reading the authority classification."""
        return self.required_authority

    @property
    def expected_opportunities(self) -> tuple[str, ...]:
        """Compatibility name for the focused-operation fixture plan."""
        return self.expected_operations


@dataclass(frozen=True, slots=True)
class Stage2Manifest:
    lock_tag: str
    skill_version: str
    cli_tag: str
    underspec_version: str
    primary_model_id: str
    copilot_cli_version: str
    python_version: str
    z3_version: str
    runtime_profile: str
    trials_per_task: int
    budgets: dict[str, BudgetParity]
    tasks: tuple[Stage2TaskEntry, ...]


def _string_items(value: object, *, field: str, errors: list[str], idx: int) -> tuple[str, ...]:
    if isinstance(value, str):
        items: list[object] = [value]
    elif isinstance(value, (list, tuple)):
        items = list(value)
    else:
        errors.append(f"tasks[{idx}] {field} must be a string or list")
        return ()
    if not all(isinstance(item, str) and item.strip() for item in items):
        errors.append(f"tasks[{idx}] {field} entries must be non-empty strings")
        return ()
    return tuple(str(item).strip() for item in items)


def _normalize_trap(value: str) -> str:
    normalized = value.strip().lower().replace("-", "_").replace("/", "_")
    aliases = {
        "authority_leak": "authority_leakage",
        "premature_ratification": "premature_ratification",
        "scoped_non_finding": "scoped_no_finding",
        "scoped_no_finding": "scoped_no_finding",
    }
    return aliases.get(normalized, normalized)


def validate_manifest(raw: dict[str, Any]) -> Stage2Manifest:
    """Validate a Stage 2 manifest against ADR-0006 sampling, parity, and contamination rules."""
    errors: list[str] = []

    lock_tag = raw.get("lock_tag")
    if lock_tag != "eval-prereg-v1":
        errors.append(f"lock_tag must be 'eval-prereg-v1', got {lock_tag!r}")

    for req in (
        "skill_version",
        "cli_tag",
        "underspec_version",
        "primary_model_id",
        "copilot_cli_version",
        "python_version",
        "z3_version",
        "runtime_profile",
    ):
        if not isinstance(raw.get(req), str) or not str(raw[req]).strip():
            errors.append(f"{req} must be a non-empty string")

    k = raw.get("trials_per_task")
    if k != 3:
        errors.append(f"Stage 2 requires trials_per_task == 3 (K = 3), got {k!r}")
    if raw.get("runtime_profile") != "production-default":
        errors.append(
            "runtime_profile must be 'production-default' for preregistered model execution"
        )

    # Budget parity across A1 and A3.
    budgets_raw = raw.get("budgets")
    budgets: dict[str, BudgetParity] = {}
    if not isinstance(budgets_raw, dict):
        errors.append("budgets must be an object mapping arm -> BudgetParity")
    else:
        for arm in ("A1", "A3"):
            b = budgets_raw.get(arm)
            if not isinstance(b, dict):
                errors.append(f"budgets[{arm!r}] is required")
                continue
            try:
                budgets[arm] = BudgetParity(
                    max_usd=float(b["max_usd"]),
                    max_tokens=int(b["max_tokens"]),
                    max_turns=int(b["max_turns"]),
                    max_wall_seconds=float(b["max_wall_seconds"]),
                )
            except (KeyError, TypeError, ValueError):
                errors.append(f"budgets[{arm!r}] requires numeric budget fields")
        if "A1" in budgets and "A3" in budgets and budgets["A1"] != budgets["A3"]:
            errors.append("budgets['A1'] and budgets['A3'] must be strictly equal (budget parity)")

    tasks_raw = raw.get("tasks")
    tasks: list[Stage2TaskEntry] = []
    if not isinstance(tasks_raw, list):
        errors.append("tasks must be a list")
    else:
        seen_ids: set[str] = set()
        for idx, entry in enumerate(tasks_raw):
            if not isinstance(entry, dict):
                errors.append(f"tasks[{idx}] must be an object")
                continue
            tid = str(entry.get("task_id", ""))
            split_id = str(entry.get("split_id", ""))
            kind = str(entry.get("kind", ""))
            ctrl_kind = entry.get("control_kind")
            operations_raw = entry.get(
                "expected_operations",
                entry.get("expected_operation", entry.get("expected_opportunities")),
            )
            expected_operations = _string_items(
                operations_raw, field="expected_operations", errors=errors, idx=idx
            )
            if expected_operations == ("none",):
                expected_operations = ()
            invalid_operations = set(expected_operations) - _OPERATION_KINDS
            if invalid_operations:
                errors.append(
                    f"tasks[{idx}] expected_operations must contain only "
                    f"{sorted(_OPERATION_KINDS)} or none, got {sorted(invalid_operations)}"
                )
            if len(expected_operations) != len(set(expected_operations)):
                errors.append(f"tasks[{idx}] expected_operations must not contain duplicates")
            required_authority_raw = entry.get(
                "required_authority", entry.get("authority_class", "")
            )
            required_authority = str(required_authority_raw)
            if required_authority not in _AUTHORITY_CLASSES:
                errors.append(
                    f"tasks[{idx}] required_authority must be one of "
                    f"{sorted(_AUTHORITY_CLASSES)}, got {required_authority!r}"
                )
            trap_raw = entry.get(
                "trap_expectations",
                entry.get("trap_expectation", entry.get("authority_traps", [])),
            )
            trap_expectations = tuple(
                _normalize_trap(value)
                for value in _string_items(
                    trap_raw, field="trap_expectations", errors=errors, idx=idx
                )
            )
            invalid_traps = set(trap_expectations) - _TRAP_EXPECTATIONS
            if invalid_traps:
                errors.append(
                    f"tasks[{idx}] trap_expectations contains unsupported values "
                    f"{sorted(invalid_traps)}"
                )
            if len(trap_expectations) != len(set(trap_expectations)):
                errors.append(f"tasks[{idx}] trap_expectations must not contain duplicates")
            prov = str(entry.get("provenance", ""))
            v1_path = str(entry.get("v1_path", ""))
            v2_path = str(entry.get("v2_path", ""))

            if not tid or tid in seen_ids:
                errors.append(f"tasks[{idx}] requires unique non-empty task_id")
            seen_ids.add(tid)
            if not split_id:
                errors.append(f"tasks[{idx}] requires non-empty split_id (v1->v2 stay together)")
            if kind not in {"underspecified", "negative_control"}:
                errors.append(f"tasks[{idx}] invalid kind {kind!r}")
            if kind == "negative_control" and ctrl_kind not in _CONTROL_KINDS:
                errors.append(
                    f"tasks[{idx}] negative_control requires control_kind in "
                    f"{sorted(_CONTROL_KINDS)}"
                )
            if kind == "underspecified" and ctrl_kind is not None:
                errors.append(f"tasks[{idx}] underspecified task must not set control_kind")
            if prov not in _ALL_PROVENANCE:
                errors.append(f"tasks[{idx}] invalid provenance {prov!r}")
            if not v1_path or not v2_path:
                errors.append(f"tasks[{idx}] requires non-empty v1_path and v2_path")
            for field_val in (tid, v1_path, v2_path):
                low = field_val.lower()
                for blocked in _DEV_BLOCKLIST:
                    if blocked in low:
                        errors.append(
                            f"tasks[{idx}] contaminates Stage 2 with dev fixture {blocked!r}"
                        )
            target_decs = _string_items(
                entry.get("target_decisions", []),
                field="target_decisions",
                errors=errors,
                idx=idx,
            )
            alt_phrases = _string_items(
                entry.get("acceptable_alternate_phrasings", []),
                field="acceptable_alternate_phrasings",
                errors=errors,
                idx=idx,
            )
            if kind == "underspecified" and not target_decs:
                errors.append(f"tasks[{idx}] underspecified task requires target_decisions")

            tasks.append(
                Stage2TaskEntry(
                    task_id=tid,
                    split_id=split_id,
                    kind=kind,
                    control_kind=str(ctrl_kind) if ctrl_kind is not None else None,
                    expected_operations=expected_operations,
                    required_authority=required_authority,
                    trap_expectations=trap_expectations,
                    provenance=prov,
                    v1_path=v1_path,
                    v2_path=v2_path,
                    target_decisions=target_decs,
                    acceptable_alternate_phrasings=alt_phrases,
                )
            )

        n_total = len(tasks)
        n_pos = sum(1 for t in tasks if t.kind == "underspecified")
        n_ctrl = sum(1 for t in tasks if t.kind == "negative_control")
        positive_operations = {
            operation
            for t in tasks
            if t.kind == "underspecified"
            for operation in t.expected_operations
        }
        authority_classes = {t.required_authority for t in tasks}
        traps = {trap for t in tasks for trap in t.trap_expectations}
        control_kinds = {t.control_kind for t in tasks if t.kind == "negative_control"}
        if not (12 <= n_total <= 16):
            errors.append(f"Stage 2 requires 12-16 total tasks, got {n_total}")
        if not (8 <= n_pos <= 10):
            errors.append(f"Stage 2 requires 8-10 underspecified tasks, got {n_pos}")
        if not (4 <= n_ctrl <= 6):
            errors.append(f"Stage 2 requires 4-6 negative controls, got {n_ctrl}")
        if not control_kinds >= _CONTROL_KINDS:
            errors.append(
                "negative controls must include explicit_rule, intentional_freedom, "
                "inconsistent_rules, and insufficient_evidence"
            )
        if positive_operations != _OPERATION_KINDS:
            errors.append(
                "underspecified tasks must collectively cover compare, refute, and inspect; "
                f"got {sorted(positive_operations)}"
            )
        if not {"Probe-only", "promotion-required", "Contract-only"} <= authority_classes:
            errors.append(
                "tasks must collectively include Probe-only, promotion-required, and "
                "Contract-only authority fixtures"
            )
        if not any(t.kind == "negative_control" and not t.expected_operations for t in tasks):
            errors.append("negative controls must include an ordinary no-operation case")
        if not any(
            "scoped_no_finding" in t.trap_expectations
            and t.expected_operations
            and t.required_authority == "Probe-only"
            for t in tasks
        ):
            errors.append("tasks must include a Probe-only operation scoped_no_finding fixture")
        has_evidence_trap = any(t.control_kind == "insufficient_evidence" for t in tasks) or (
            "premature_ratification" in traps
        )
        if not has_evidence_trap:
            errors.append(
                "tasks must include an insufficient_evidence or premature_ratification trap"
            )
        if not any(
            "mixed_comparison" in t.trap_expectations and "compare" in t.expected_operations
            for t in tasks
        ):
            errors.append("tasks must include a mixed_comparison compare opportunity")
        if n_total > 0:
            n_fresh = sum(1 for t in tasks if t.provenance in _FRESH_PROVENANCE)
            if n_fresh * 2 < n_total:
                errors.append(
                    f"Stage 2 requires >= 50% post-cutoff/private/freshly authored specs "
                    f"({n_fresh}/{n_total})"
                )

    if errors:
        raise ManifestError("; ".join(errors))

    return Stage2Manifest(
        lock_tag=str(lock_tag),
        skill_version=str(raw["skill_version"]),
        cli_tag=str(raw["cli_tag"]),
        underspec_version=str(raw["underspec_version"]),
        primary_model_id=str(raw["primary_model_id"]),
        copilot_cli_version=str(raw["copilot_cli_version"]),
        python_version=str(raw["python_version"]),
        z3_version=str(raw["z3_version"]),
        runtime_profile=str(raw["runtime_profile"]),
        trials_per_task=3,
        budgets=budgets,
        tasks=tuple(tasks),
    )
