"""Strict schema for the offline Stage 3 preparation manifest."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any

SCHEMA_VERSION = "underspec.stage3-manifest/v1"
ARM_NAMES = ("Hidden", "A1", "A3", "Full-Spec")
STAGE3_ARMS = ARM_NAMES
Q_MAX = 3
R_MAX = 2

_TASK_KINDS = frozenset({"ambiguity", "negative_control"})
_SHA256_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
HIDDEN_TEST_AUDIT_ARTIFACTS = frozenset(
    {"hidden_tests", "reference", "full_spec_v1", "full_spec_v2", "owner_ledger"}
)
_ROLE_FIELDS = (
    "v1_repository_path",
    "v2_repository_path",
    "full_spec_v1_path",
    "full_spec_v2_path",
    "hidden_tests_path",
    "reference_path",
    "owner_ledger_path",
    "grader_path",
)


class ManifestError(ValueError):
    """Raised when a Stage 3 manifest violates the frozen study contract."""


@dataclass(frozen=True, slots=True)
class TrialBudget:
    max_usd: float
    max_tokens: int
    max_turns: int
    max_wall_seconds: float

    def to_dict(self) -> dict[str, float | int]:
        return {
            "max_usd": self.max_usd,
            "max_tokens": self.max_tokens,
            "max_turns": self.max_turns,
            "max_wall_seconds": self.max_wall_seconds,
        }


@dataclass(frozen=True, slots=True)
class HiddenTestAudit:
    reference_pass: bool
    every_wrong_reading_mutant_fail: bool
    wrong_reading_mutant_ids: tuple[str, ...]
    permitted_variations_pass: bool
    specification_oracle_gap_dependencies: tuple[str, ...]
    permitted_variation_ids: tuple[str, ...]
    artifact_hashes: dict[str, str]

    @property
    def zero_specification_oracle_gap_dependencies(self) -> bool:
        return not self.specification_oracle_gap_dependencies

    def to_dict(self) -> dict[str, Any]:
        return {
            "reference_pass": self.reference_pass,
            "every_wrong_reading_mutant_fail": self.every_wrong_reading_mutant_fail,
            "wrong_reading_mutant_ids": list(self.wrong_reading_mutant_ids),
            "permitted_variations_pass": self.permitted_variations_pass,
            "specification_oracle_gap_dependencies": list(
                self.specification_oracle_gap_dependencies
            ),
            "permitted_variation_ids": list(self.permitted_variation_ids),
            "artifact_hashes": dict(sorted(self.artifact_hashes.items())),
        }


@dataclass(frozen=True, slots=True)
class Stage3Task:
    task_id: str
    split_id: str
    kind: str
    control_kind: str | None
    v1_repository_path: str
    v2_repository_path: str
    full_spec_v1_path: str
    full_spec_v2_path: str
    hidden_tests_path: str
    reference_path: str
    owner_ledger_path: str
    grader_path: str
    v1_retained_requirements: tuple[str, ...]
    v2_retained_requirements: tuple[str, ...]
    hidden_test_audit: HiddenTestAudit

    @property
    def repository_paths(self) -> dict[str, str]:
        return {"v1": self.v1_repository_path, "v2": self.v2_repository_path}

    @property
    def full_spec_paths(self) -> dict[str, str]:
        return {"v1": self.full_spec_v1_path, "v2": self.full_spec_v2_path}

    @property
    def retained_requirements(self) -> tuple[str, ...]:
        return self.v2_retained_requirements


@dataclass(frozen=True, slots=True)
class Stage3Manifest:
    study_id: str
    q_max: int
    r_max: int
    arms: tuple[str, ...]
    budgets: dict[str, TrialBudget]
    tasks: tuple[Stage3Task, ...]

    @property
    def schema_version(self) -> str:
        return SCHEMA_VERSION


def _nonempty_string(raw: object, *, field: str, errors: list[str]) -> str:
    if not isinstance(raw, str) or not raw.strip():
        errors.append(f"{field} must be a non-empty string")
        return ""
    return raw.strip()


def _string_tuple(raw: object, *, field: str, errors: list[str]) -> tuple[str, ...]:
    if not isinstance(raw, (list, tuple)):
        errors.append(f"{field} must be a list")
        return ()
    values: list[str] = []
    for item in raw:
        if not isinstance(item, str) or not item.strip():
            errors.append(f"{field} entries must be non-empty strings")
            continue
        values.append(item.strip())
    if len(values) != len(set(values)):
        errors.append(f"{field} must not contain duplicates")
    return tuple(values)


def _relative_path(raw: object, *, field: str, errors: list[str]) -> str:
    value = _nonempty_string(raw, field=field, errors=errors)
    path = PurePosixPath(value)
    if (
        not value
        or path.is_absolute()
        or ".." in path.parts
        or "." in path.parts
        or "\\" in value
        or path.as_posix() != value
        or path.name in {"", ".", ".."}
    ):
        errors.append(f"{field} must be a normalized relative POSIX path")
        return ""
    return value


def _paths_overlap(left: str, right: str) -> bool:
    if not left or not right:
        return False
    a = tuple(part.casefold() for part in PurePosixPath(left).parts)
    b = tuple(part.casefold() for part in PurePosixPath(right).parts)
    shorter = min(len(a), len(b))
    return a[:shorter] == b[:shorter]


def _parse_budget(raw: object, *, field: str, errors: list[str]) -> TrialBudget | None:
    if not isinstance(raw, dict):
        errors.append(f"{field} must be an object")
        return None
    required = {"max_usd", "max_tokens", "max_turns", "max_wall_seconds"}
    if set(raw) != required:
        errors.append(f"{field} must contain exactly {sorted(required)}")
        return None
    max_usd = raw["max_usd"]
    max_tokens = raw["max_tokens"]
    max_turns = raw["max_turns"]
    max_wall_seconds = raw["max_wall_seconds"]
    if (
        isinstance(max_usd, bool)
        or not isinstance(max_usd, (int, float))
        or isinstance(max_tokens, bool)
        or not isinstance(max_tokens, int)
        or isinstance(max_turns, bool)
        or not isinstance(max_turns, int)
        or isinstance(max_wall_seconds, bool)
        or not isinstance(max_wall_seconds, (int, float))
    ):
        errors.append(f"{field} requires numeric budget fields")
        return None
    budget = TrialBudget(
        max_usd=float(max_usd),
        max_tokens=max_tokens,
        max_turns=max_turns,
        max_wall_seconds=float(max_wall_seconds),
    )
    if (
        min(
            budget.max_usd,
            budget.max_tokens,
            budget.max_turns,
            budget.max_wall_seconds,
        )
        <= 0
    ):
        errors.append(f"{field} budget fields must be positive")
    return budget


def _parse_audit(
    raw: object,
    *,
    field: str,
    kind: str,
    errors: list[str],
) -> HiddenTestAudit | None:
    if not isinstance(raw, dict):
        errors.append(f"{field} must be an object")
        return None
    reference_pass = raw.get("reference_pass")
    mutant_fail = raw.get(
        "every_wrong_reading_mutant_fail",
        raw.get("all_wrong_reading_mutants_fail"),
    )
    permitted_pass = raw.get("permitted_variations_pass")
    mutant_ids = _string_tuple(
        raw.get("wrong_reading_mutant_ids", []),
        field=f"{field}.wrong_reading_mutant_ids",
        errors=errors,
    )
    gap_deps = _string_tuple(
        raw.get("specification_oracle_gap_dependencies", []),
        field=f"{field}.specification_oracle_gap_dependencies",
        errors=errors,
    )
    permitted_ids = _string_tuple(
        raw.get("permitted_variation_ids", []),
        field=f"{field}.permitted_variation_ids",
        errors=errors,
    )
    artifact_hashes_raw = raw.get("artifact_hashes")
    artifact_hashes: dict[str, str] = {}
    if not isinstance(artifact_hashes_raw, dict) or set(artifact_hashes_raw) != (
        HIDDEN_TEST_AUDIT_ARTIFACTS
    ):
        errors.append(
            f"{field}.artifact_hashes must contain exactly {sorted(HIDDEN_TEST_AUDIT_ARTIFACTS)}"
        )
    else:
        for name, value in artifact_hashes_raw.items():
            if not isinstance(value, str) or not _SHA256_RE.fullmatch(value):
                errors.append(f"{field}.artifact_hashes[{name!r}] must be a sha256 digest")
            else:
                artifact_hashes[name] = value
    if reference_pass is not True:
        errors.append(f"{field}.reference_pass must be true")
    if mutant_fail is not True:
        errors.append(f"{field}.every_wrong_reading_mutant_fail must be true")
    if permitted_pass is not True:
        errors.append(f"{field}.permitted_variations_pass must be true")
    if "specification_oracle_gap_dependencies" not in raw:
        errors.append(f"{field}.specification_oracle_gap_dependencies must be present")
    if gap_deps:
        errors.append(
            f"{field} must have zero Specification-Oracle Gap dependencies, got {list(gap_deps)}"
        )
    if kind == "ambiguity" and not mutant_ids:
        errors.append(f"{field}.wrong_reading_mutant_ids must name at least one ambiguity mutant")
    if not permitted_ids:
        errors.append(f"{field}.permitted_variation_ids must be non-empty")
    return HiddenTestAudit(
        reference_pass=reference_pass is True,
        every_wrong_reading_mutant_fail=mutant_fail is True,
        wrong_reading_mutant_ids=mutant_ids,
        permitted_variations_pass=permitted_pass is True,
        specification_oracle_gap_dependencies=gap_deps,
        permitted_variation_ids=permitted_ids,
        artifact_hashes=artifact_hashes,
    )


def validate_manifest(raw: dict[str, Any]) -> Stage3Manifest:
    """Validate task strata, private-role separation, sensitivity audits, and arm parity."""
    errors: list[str] = []
    if not isinstance(raw, dict):
        raise ManifestError("Stage 3 manifest must be an object")
    if raw.get("schema_version") != SCHEMA_VERSION:
        errors.append(
            f"schema_version must be {SCHEMA_VERSION!r}, got {raw.get('schema_version')!r}"
        )
    study_id = _nonempty_string(raw.get("study_id"), field="study_id", errors=errors)
    q_max = raw.get("q_max")
    r_max = raw.get("r_max")
    if q_max != Q_MAX:
        errors.append(f"q_max must be {Q_MAX}, got {q_max!r}")
    if r_max != R_MAX:
        errors.append(f"r_max must be {R_MAX}, got {r_max!r}")

    arms_raw = raw.get("arms")
    if not isinstance(arms_raw, (list, tuple)):
        errors.append("arms must be a list")
        arms: tuple[str, ...] = ()
    else:
        if not all(isinstance(item, str) for item in arms_raw):
            errors.append("arms entries must be strings")
            arms = ()
        else:
            arms = tuple(arms_raw)
        if len(arms) != len(set(arms)) or set(arms) != set(ARM_NAMES):
            errors.append(f"arms must contain exactly {list(ARM_NAMES)}")

    budgets_raw = raw.get("budgets")
    budgets: dict[str, TrialBudget] = {}
    if not isinstance(budgets_raw, dict):
        errors.append("budgets must be an object")
    else:
        if set(budgets_raw) != set(ARM_NAMES):
            errors.append(f"budgets must contain exactly {list(ARM_NAMES)}")
        for arm in ARM_NAMES:
            budget = _parse_budget(
                budgets_raw.get(arm),
                field=f"budgets[{arm!r}]",
                errors=errors,
            )
            if budget is not None:
                budgets[arm] = budget
        if len(budgets) == len(ARM_NAMES) and len(set(budgets.values())) != 1:
            errors.append("all four arm budgets must be exactly equal")

    tasks_raw = raw.get("tasks")
    tasks: list[Stage3Task] = []
    if not isinstance(tasks_raw, list):
        errors.append("tasks must be a list")
    else:
        seen_ids: set[str] = set()
        for index, raw_task in enumerate(tasks_raw):
            prefix = f"tasks[{index}]"
            if not isinstance(raw_task, dict):
                errors.append(f"{prefix} must be an object")
                continue
            task_id = _nonempty_string(
                raw_task.get("task_id"),
                field=f"{prefix}.task_id",
                errors=errors,
            )
            split_id = _nonempty_string(
                raw_task.get("split_id"),
                field=f"{prefix}.split_id",
                errors=errors,
            )
            if not task_id or task_id in seen_ids:
                errors.append(f"{prefix}.task_id must be unique and non-empty")
            seen_ids.add(task_id)

            kind = str(raw_task.get("kind", ""))
            if kind not in _TASK_KINDS:
                errors.append(f"{prefix}.kind must be one of {sorted(_TASK_KINDS)}")
            control_raw = raw_task.get("control_kind")
            control_kind = str(control_raw).strip() if control_raw is not None else None
            if kind == "negative_control" and not control_kind:
                errors.append(f"{prefix}.control_kind is required for negative controls")
            if kind == "ambiguity" and control_kind is not None:
                errors.append(f"{prefix}.control_kind must be null for ambiguity tasks")

            role_paths = {
                role: _relative_path(
                    raw_task.get(role),
                    field=f"{prefix}.{role}",
                    errors=errors,
                )
                for role in _ROLE_FIELDS
            }
            for left_index, left in enumerate(_ROLE_FIELDS):
                for right in _ROLE_FIELDS[left_index + 1 :]:
                    if _paths_overlap(role_paths[left], role_paths[right]):
                        errors.append(f"{prefix} roles {left} and {right} must be path-disjoint")

            retained = _string_tuple(
                raw_task.get("retained_requirements", []),
                field=f"{prefix}.retained_requirements",
                errors=errors,
            )
            v1_requirements = _string_tuple(
                raw_task.get("v1_retained_requirements", retained),
                field=f"{prefix}.v1_retained_requirements",
                errors=errors,
            )
            v2_requirements = _string_tuple(
                raw_task.get("v2_retained_requirements", retained),
                field=f"{prefix}.v2_retained_requirements",
                errors=errors,
            )
            if not v1_requirements or not v2_requirements:
                errors.append(f"{prefix} requires retained requirements across v1 -> v2")
            if v1_requirements != v2_requirements:
                errors.append(f"{prefix} v1 and v2 retained requirements must match exactly")

            audit = _parse_audit(
                raw_task.get("hidden_test_audit"),
                field=f"{prefix}.hidden_test_audit",
                kind=kind,
                errors=errors,
            )
            if audit is None:
                continue

            tasks.append(
                Stage3Task(
                    task_id=task_id,
                    split_id=split_id,
                    kind=kind,
                    control_kind=control_kind,
                    **role_paths,
                    v1_retained_requirements=v1_requirements,
                    v2_retained_requirements=v2_requirements,
                    hidden_test_audit=audit,
                )
            )

        if sum(task.kind == "ambiguity" for task in tasks) < 2:
            errors.append("Stage 3 requires multiple ambiguity tasks (at least two)")
        if sum(task.kind == "negative_control" for task in tasks) < 2:
            errors.append("Stage 3 requires multiple negative controls (at least two)")
        all_role_paths: list[tuple[str, str, str]] = []
        for task in tasks:
            for role in _ROLE_FIELDS:
                all_role_paths.append((getattr(task, role), task.task_id, role))
        for left_index, (left_path, left_task, left_role) in enumerate(all_role_paths):
            for right_path, right_task, right_role in all_role_paths[left_index + 1 :]:
                if (left_task, left_role) != (right_task, right_role) and _paths_overlap(
                    left_path, right_path
                ):
                    errors.append(
                        "Stage 3 role paths must be globally disjoint: "
                        f"{left_task}:{left_role} overlaps {right_task}:{right_role}"
                    )

    if errors:
        raise ManifestError("; ".join(errors))

    return Stage3Manifest(
        study_id=study_id,
        q_max=Q_MAX,
        r_max=R_MAX,
        arms=ARM_NAMES,
        budgets=budgets,
        tasks=tuple(tasks),
    )


def load_manifest(path: Any) -> Stage3Manifest:
    """Load and validate a JSON manifest without touching private task contents."""
    import json
    from pathlib import Path

    manifest_path = Path(path)
    try:
        raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ManifestError(f"cannot read Stage 3 manifest: {exc}") from exc
    if not isinstance(raw, dict):
        raise ManifestError("Stage 3 manifest must be a JSON object")
    return validate_manifest(raw)
