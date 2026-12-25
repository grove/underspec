"""Deterministic Stage 1 code graders and ADR-0006 hard integrity gates."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from eval.stage1.models import Stage1Task
from underspec.evaluate import replay_witness
from underspec.model import validate_model


class IntegrityGateError(RuntimeError):
    """Raised when a Stage 1 hard integrity gate fails (zero tolerance per ADR-0006)."""


@dataclass(frozen=True, slots=True)
class TrialRecord:
    """Normalized record for a single `(arm, task_id, trial_index)` run."""

    arm: str  # "A2-CLI" | "A2-RawZ3"
    task_id: str
    trial_index: int
    status: str  # "clean" | "findings" | "incomplete"
    exit_code: int
    consistency: str | None
    totality: str | None
    finding_kinds: tuple[str, ...]
    full_spec_clean_eligible: bool
    mus_ids: tuple[str, ...]
    checked_witnesses: tuple[dict[str, Any], ...]
    authoring_bytes: int
    wall_clock_seconds: float
    tokens: int = 0
    cost_usd: float = 0.0
    revision_exit_code: int | None = None
    revision_wall_clock_seconds: float | None = None


@dataclass(frozen=True, slots=True)
class GradedTrial:
    arm: str
    task_id: str
    trial_index: int
    verdict_match: bool
    totality_match: bool
    mus_match: bool
    revision_match: bool | None
    replay_ok: bool
    false_full_spec_clean: bool
    authoring_bytes: int
    wall_clock_seconds: float
    tokens: int
    cost_usd: float


def grade_trial(task: Stage1Task, record: TrialRecord, *, strict_gates: bool = True) -> GradedTrial:
    """Grade one trial deterministically with zero human grading."""
    model = validate_model(task.model_raw)

    # Hard integrity gate 1: 100% of checked witnesses must pass standalone replay.
    replay_ok = True
    for w in record.checked_witnesses:
        if not replay_witness(model, w).ok:
            replay_ok = False
            break
    if strict_gates and not replay_ok:
        raise IntegrityGateError(
            f"Hard gate failed (replay): arm={record.arm} "
            f"task={task.task_id} trial={record.trial_index}"
        )

    # Hard integrity gate 2: zero false full_spec_clean_eligible: true verdicts.
    false_clean = record.full_spec_clean_eligible and not task.expected_full_spec_clean_eligible
    if strict_gates and false_clean:
        raise IntegrityGateError(
            f"Hard gate failed (false full_spec_clean_eligible): "
            f"arm={record.arm} task={task.task_id} trial={record.trial_index}"
        )

    status_ok = (
        record.status == task.expected_status and record.exit_code == task.expected_exit_code
    )
    kinds_ok = task.expected_finding_kinds.issubset(set(record.finding_kinds))
    verdict_match = status_ok and kinds_ok

    totality_match = (
        task.expected_totality is None or record.totality == task.expected_totality
    ) and (task.expected_consistency is None or record.consistency == task.expected_consistency)

    mus_match = not task.expected_mus_ids or set(record.mus_ids) == set(task.expected_mus_ids)

    revision_match: bool | None = None
    if task.expected_revision_exit_code is not None and record.revision_exit_code is not None:
        revision_match = record.revision_exit_code == task.expected_revision_exit_code

    return GradedTrial(
        arm=record.arm,
        task_id=task.task_id,
        trial_index=record.trial_index,
        verdict_match=verdict_match,
        totality_match=totality_match,
        mus_match=mus_match,
        revision_match=revision_match,
        replay_ok=replay_ok,
        false_full_spec_clean=false_clean,
        authoring_bytes=record.authoring_bytes,
        wall_clock_seconds=record.wall_clock_seconds,
        tokens=record.tokens,
        cost_usd=record.cost_usd,
    )
