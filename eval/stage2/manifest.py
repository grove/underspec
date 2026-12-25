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
    provenance: str
    v1_path: str
    v2_path: str
    target_decisions: tuple[str, ...]
    acceptable_alternate_phrasings: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Stage2Manifest:
    lock_tag: str
    skill_version: str
    cli_tag: str
    primary_model_id: str
    trials_per_task: int
    budgets: dict[str, BudgetParity]
    tasks: tuple[Stage2TaskEntry, ...]


def validate_manifest(raw: dict[str, Any]) -> Stage2Manifest:
    """Validate a Stage 2 manifest against ADR-0006 sampling, parity, and contamination rules."""
    errors: list[str] = []

    lock_tag = raw.get("lock_tag")
    if lock_tag != "eval-prereg-v1":
        errors.append(f"lock_tag must be 'eval-prereg-v1', got {lock_tag!r}")

    for req in ("skill_version", "cli_tag", "primary_model_id"):
        if not isinstance(raw.get(req), str) or not str(raw[req]).strip():
            errors.append(f"{req} must be a non-empty string")

    k = raw.get("trials_per_task")
    if k != 3:
        errors.append(f"Stage 2 requires trials_per_task == 3 (K = 3), got {k!r}")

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
            budgets[arm] = BudgetParity(
                max_usd=float(b["max_usd"]),
                max_tokens=int(b["max_tokens"]),
                max_turns=int(b["max_turns"]),
                max_wall_seconds=float(b["max_wall_seconds"]),
            )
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
            if prov not in _ALL_PROVENANCE:
                errors.append(f"tasks[{idx}] invalid provenance {prov!r}")
            for field_val in (tid, v1_path, v2_path):
                low = field_val.lower()
                for blocked in _DEV_BLOCKLIST:
                    if blocked in low:
                        errors.append(
                            f"tasks[{idx}] contaminates Stage 2 with dev fixture {blocked!r}"
                        )
            target_decs = tuple(str(x) for x in entry.get("target_decisions", []))
            alt_phrases = tuple(str(x) for x in entry.get("acceptable_alternate_phrasings", []))
            if kind == "underspecified" and not target_decs:
                errors.append(f"tasks[{idx}] underspecified task requires target_decisions")

            tasks.append(
                Stage2TaskEntry(
                    task_id=tid,
                    split_id=split_id,
                    kind=kind,
                    control_kind=str(ctrl_kind) if ctrl_kind is not None else None,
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
        if not (12 <= n_total <= 16):
            errors.append(f"Stage 2 requires 12-16 total tasks, got {n_total}")
        if not (8 <= n_pos <= 10):
            errors.append(f"Stage 2 requires 8-10 underspecified tasks, got {n_pos}")
        if not (4 <= n_ctrl <= 6):
            errors.append(f"Stage 2 requires 4-6 negative controls, got {n_ctrl}")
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
        primary_model_id=str(raw["primary_model_id"]),
        trials_per_task=3,
        budgets=budgets,
        tasks=tuple(tasks),
    )
