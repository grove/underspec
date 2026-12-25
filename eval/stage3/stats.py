"""Paired, task-clustered analysis for preparation-only Stage 3 studies."""

from __future__ import annotations

import math
import statistics
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from eval.stage3.prereg import (
    CURRENT_STAGE2_STATUS,
    PowerSizing,
    locked_thresholds,
    power_sizing,
    preparation_readiness,
)

PRIMARY_ARMS = ("A1", "A3")
NON_PRIMARY_DIAGNOSTICS = (
    "clarification",
    "tkqr",
    "ora",
    "rework",
    "fdac",
    "reliability",
    "cost",
    "regression",
    "zero_llm_recheck",
)

_T_CRITICAL_95 = (
    12.706,
    4.303,
    3.182,
    2.776,
    2.571,
    2.447,
    2.365,
    2.306,
    2.262,
    2.228,
    2.201,
    2.179,
    2.160,
    2.145,
    2.131,
    2.120,
    2.110,
    2.101,
    2.093,
    2.086,
    2.080,
    2.074,
    2.069,
    2.064,
    2.060,
    2.056,
    2.052,
    2.048,
    2.045,
    2.042,
)


class Stage3StatsError(ValueError):
    """Raised when Stage 3 observations cannot support the locked paired analysis."""


@dataclass(frozen=True, slots=True)
class Stage3TrialOutcome:
    task_id: str
    arm: str
    trial_index: int
    strict_pass: bool
    family: str = "primary"
    revision: str = "v1"
    compliant: bool = True
    cost_usd: float = 0.0
    integrity_issues: int = 0
    replay_issues: int = 0
    authority_issues: int = 0
    false_clean_issues: int = 0
    regressions: int = 0
    diagnostics: Mapping[str, int | float | bool] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Stage3TaskEstimate:
    task_id: str
    a1_mean: float
    a3_mean: float
    difference: float
    a1_pass3: float
    a3_pass3: float
    a1_cost_usd: float
    a3_cost_usd: float
    a1_regressions: float
    a3_regressions: float

    @property
    def difference_pp(self) -> float:
        return self.difference * 100.0


@dataclass(frozen=True, slots=True)
class Stage3View:
    label: str
    available: bool
    task_count: int
    pair_count: int
    incomplete_pair_count: int
    trial_count_mismatches: int
    paired_trial_count: int
    a1_mean: float
    a3_mean: float
    difference: float
    standard_error: float
    degrees_of_freedom: int
    ci_lower: float
    ci_upper: float
    task_correlation: float | None
    a1_pass3: float
    a3_pass3: float
    a1_cost_usd: float
    a3_cost_usd: float
    cost_increase_pct: float
    a1_regressions: float
    a3_regressions: float
    regression_increase: float
    family_points: dict[str, float]
    task_estimates: tuple[Stage3TaskEstimate, ...]
    diagnostic_means: dict[str, dict[str, float]]

    @property
    def difference_pp(self) -> float:
        return self.difference * 100.0

    @property
    def primary_effect_pp(self) -> float:
        return self.difference_pp

    @property
    def ci_lower_pp(self) -> float:
        return self.ci_lower * 100.0

    @property
    def ci_upper_pp(self) -> float:
        return self.ci_upper * 100.0

    @property
    def family_effects_pp(self) -> dict[str, float]:
        return {family: value * 100.0 for family, value in self.family_points.items()}


@dataclass(frozen=True, slots=True)
class Stage3Summary:
    itt: Stage3View
    per_protocol: Stage3View
    gate_failures: tuple[str, ...]
    integrity_issues: int
    replay_issues: int
    authority_issues: int
    false_clean_issues: int
    execution_readiness: bool = False
    stage2_status: str = CURRENT_STAGE2_STATUS
    execution_blockers: tuple[str, ...] = ()
    threshold_snapshot: Mapping[str, str | int | float] = field(default_factory=dict)
    diagnostics: Mapping[str, dict[str, dict[str, float]]] = field(default_factory=dict)

    @property
    def decision(self) -> str:
        return "GO" if not self.gate_failures else "NO-GO"

    @property
    def verdict(self) -> str:
        return self.decision

    @property
    def go(self) -> bool:
        return not self.gate_failures

    @property
    def delta_a3_minus_a1_pp(self) -> float:
        return self.itt.difference_pp

    @property
    def family_point_estimates_pp(self) -> dict[str, float]:
        return self.itt.family_effects_pp

    def to_dict(self) -> dict[str, Any]:
        return {
            "decision": self.decision,
            "gate_failures": list(self.gate_failures),
            "delta_a3_minus_a1_pp": self.itt.difference_pp,
            "ci_95_pp": [self.itt.ci_lower_pp, self.itt.ci_upper_pp],
            "family_point_estimates_pp": self.itt.family_effects_pp,
            "pass3": {"A1": self.itt.a1_pass3, "A3": self.itt.a3_pass3},
            "task_correlation": self.itt.task_correlation,
            "cost_increase_pct": self.itt.cost_increase_pct,
            "regression_increase": self.itt.regression_increase,
            "integrity_issues": self.integrity_issues,
            "replay_issues": self.replay_issues,
            "authority_issues": self.authority_issues,
            "false_clean_issues": self.false_clean_issues,
            "execution_readiness": self.execution_readiness,
            "stage2_status": self.stage2_status,
            "execution_blockers": list(self.execution_blockers),
        }


@dataclass(frozen=True, slots=True)
class _Cell:
    task_id: str
    family: str
    revision: str
    a1_mean: float
    a3_mean: float
    a1_pass3: float
    a3_pass3: float
    a1_cost_usd: float
    a3_cost_usd: float
    a1_regressions: float
    a3_regressions: float
    diagnostics: Mapping[str, dict[str, float]]

    @property
    def difference(self) -> float:
        return self.a3_mean - self.a1_mean


def _as_nonnegative_integer(value: object, *, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise Stage3StatsError(f"{field} must be a non-negative integer")
    return value


def _as_nonnegative_float(value: object, *, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise Stage3StatsError(f"{field} must be numeric")
    result = float(value)
    if not math.isfinite(result) or result < 0.0:
        raise Stage3StatsError(f"{field} must be finite and non-negative")
    return result


def _as_finite_float(value: object, *, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise Stage3StatsError(f"{field} must be numeric")
    result = float(value)
    if not math.isfinite(result):
        raise Stage3StatsError(f"{field} must be finite")
    return result


def _coerce_outcome(raw: Stage3TrialOutcome | Mapping[str, Any]) -> Stage3TrialOutcome:
    if isinstance(raw, Stage3TrialOutcome):
        return raw
    if not isinstance(raw, Mapping):
        raise Stage3StatsError("outcomes must be Stage3TrialOutcome objects or mappings")
    diagnostics_raw = raw.get("diagnostics", {})
    if not isinstance(diagnostics_raw, Mapping):
        raise Stage3StatsError("diagnostics must be an object")
    diagnostics = dict(diagnostics_raw)
    for name in NON_PRIMARY_DIAGNOSTICS:
        if name in raw and name not in diagnostics:
            diagnostics[name] = raw[name]
    false_clean = raw.get(
        "false_clean_issues",
        raw.get("authority_false_clean_issues", raw.get("false_full_spec_clean", 0)),
    )
    for name, default in (
        ("integrity_issues", 0),
        ("replay_issues", raw.get("replay_mismatches", 0)),
        ("authority_issues", raw.get("authority_leakages", 0)),
    ):
        value = raw.get(name, default)
        raw = dict(raw)
        raw[name] = int(value) if isinstance(value, bool) else value
    false_clean = int(false_clean) if isinstance(false_clean, bool) else false_clean
    regressions = raw.get("regressions", raw.get("regression_count", 0))
    regressions = int(regressions) if isinstance(regressions, bool) else regressions
    return Stage3TrialOutcome(
        task_id=raw.get("task_id", ""),
        arm=raw.get("arm", ""),
        trial_index=raw.get("trial_index", 0),
        strict_pass=raw.get("strict_pass", raw.get("strictpass", raw.get("passed"))),
        family=raw.get("family", raw.get("model_family", "primary")),
        revision=raw.get("revision", "v1"),
        compliant=raw.get("compliant", raw.get("protocol_compliant", True)),
        cost_usd=raw.get("cost_usd", 0.0),
        integrity_issues=raw.get("integrity_issues", 0),
        replay_issues=raw.get("replay_issues", raw.get("replay_mismatches", 0)),
        authority_issues=raw.get("authority_issues", raw.get("authority_leakages", 0)),
        false_clean_issues=false_clean,
        regressions=regressions,
        diagnostics=diagnostics,
    )


def _validate_outcomes(
    outcomes: Sequence[Stage3TrialOutcome | Mapping[str, Any]],
) -> tuple[Stage3TrialOutcome, ...]:
    result: list[Stage3TrialOutcome] = []
    seen: set[tuple[str, str, str, str, int]] = set()
    for position, raw in enumerate(outcomes):
        item = _coerce_outcome(raw)
        for field_name in ("task_id", "family", "revision", "arm"):
            value = getattr(item, field_name)
            if not isinstance(value, str) or not value.strip():
                raise Stage3StatsError(f"outcomes[{position}].{field_name} must be non-empty")
        if not isinstance(item.strict_pass, bool):
            raise Stage3StatsError(f"outcomes[{position}].strict_pass must be boolean")
        if not isinstance(item.compliant, bool):
            raise Stage3StatsError(f"outcomes[{position}].compliant must be boolean")
        if (
            isinstance(item.trial_index, bool)
            or not isinstance(item.trial_index, int)
            or item.trial_index < 1
        ):
            raise Stage3StatsError("trial_index must be a positive integer")
        cost = _as_nonnegative_float(item.cost_usd, field="cost_usd")
        issue_fields = (
            "integrity_issues",
            "replay_issues",
            "authority_issues",
            "false_clean_issues",
            "regressions",
        )
        counts = {
            name: _as_nonnegative_integer(
                int(getattr(item, name))
                if isinstance(getattr(item, name), bool)
                else getattr(item, name),
                field=name,
            )
            for name in issue_fields
        }
        diagnostics: dict[str, int | float | bool] = {}
        if not isinstance(item.diagnostics, Mapping):
            raise Stage3StatsError("diagnostics must be an object")
        for name, value in item.diagnostics.items():
            if not isinstance(name, str) or not name:
                raise Stage3StatsError("diagnostic names must be non-empty strings")
            if isinstance(value, bool):
                diagnostics[name] = value
            else:
                diagnostics[name] = _as_finite_float(value, field=f"diagnostics.{name}")
        key = (
            item.task_id,
            item.family,
            item.revision,
            item.arm,
            item.trial_index,
        )
        if key in seen:
            raise Stage3StatsError(f"duplicate outcome key: {key!r}")
        seen.add(key)
        result.append(
            Stage3TrialOutcome(
                task_id=item.task_id.strip(),
                family=item.family.strip(),
                revision=item.revision.strip(),
                arm=item.arm.strip(),
                trial_index=item.trial_index,
                strict_pass=item.strict_pass,
                compliant=item.compliant,
                cost_usd=cost,
                **counts,
                diagnostics=diagnostics,
            )
        )
    return tuple(result)


def _diagnostic_means(
    items: Sequence[Stage3TrialOutcome],
) -> dict[str, float]:
    names = sorted({name for item in items for name in item.diagnostics})
    return {
        name: statistics.fmean(
            float(item.diagnostics[name]) for item in items if name in item.diagnostics
        )
        for name in names
        if any(name in item.diagnostics for item in items)
    }


def _task_metric(
    task_cells: Sequence[_Cell],
    getter: Any,
) -> float:
    return statistics.fmean(getter(cell) for cell in task_cells)


def _collapse_diagnostics(
    task_cells: Sequence[_Cell],
    arm: str,
) -> dict[str, float]:
    names = sorted({metric for cell in task_cells for metric in cell.diagnostics.get(arm, {})})
    return {
        metric: statistics.fmean(
            cell.diagnostics[arm][metric]
            for cell in task_cells
            if metric in cell.diagnostics.get(arm, {})
        )
        for metric in names
    }


def _cell_for(
    key: tuple[str, str, str],
    by_pair: Mapping[tuple[str, str, str, str], list[Stage3TrialOutcome]],
) -> _Cell:
    task_id, family, revision = key
    a1 = by_pair[(task_id, family, revision, "A1")]
    a3 = by_pair[(task_id, family, revision, "A3")]
    return _Cell(
        task_id=task_id,
        family=family,
        revision=revision,
        a1_mean=statistics.fmean(float(item.strict_pass) for item in a1),
        a3_mean=statistics.fmean(float(item.strict_pass) for item in a3),
        a1_pass3=float(
            len(a1) == int(locked_thresholds()["trials_per_task"])
            and all(item.strict_pass for item in a1)
        ),
        a3_pass3=float(
            len(a3) == int(locked_thresholds()["trials_per_task"])
            and all(item.strict_pass for item in a3)
        ),
        a1_cost_usd=statistics.fmean(item.cost_usd for item in a1),
        a3_cost_usd=statistics.fmean(item.cost_usd for item in a3),
        a1_regressions=statistics.fmean(item.regressions for item in a1),
        a3_regressions=statistics.fmean(item.regressions for item in a3),
        diagnostics={
            "A1": _diagnostic_means(a1),
            "A3": _diagnostic_means(a3),
        },
    )


def _collapse_family(
    cells: Sequence[_Cell],
) -> tuple[list[Stage3TaskEstimate], dict[str, float], dict[str, dict[str, float]]]:
    by_family_task: dict[tuple[str, str], list[_Cell]] = defaultdict(list)
    for cell in cells:
        by_family_task[(cell.task_id, cell.family)].append(cell)

    family_task: dict[tuple[str, str], dict[str, Any]] = {}
    for key, grouped in by_family_task.items():
        family_task[key] = {
            "a1_mean": _task_metric(grouped, lambda cell: cell.a1_mean),
            "a3_mean": _task_metric(grouped, lambda cell: cell.a3_mean),
            "a1_pass3": _task_metric(grouped, lambda cell: cell.a1_pass3),
            "a3_pass3": _task_metric(grouped, lambda cell: cell.a3_pass3),
            "a1_cost_usd": _task_metric(grouped, lambda cell: cell.a1_cost_usd),
            "a3_cost_usd": _task_metric(grouped, lambda cell: cell.a3_cost_usd),
            "a1_regressions": _task_metric(grouped, lambda cell: cell.a1_regressions),
            "a3_regressions": _task_metric(grouped, lambda cell: cell.a3_regressions),
            "diagnostics": {arm: _collapse_diagnostics(grouped, arm) for arm in PRIMARY_ARMS},
        }

    family_points = {
        family: statistics.fmean(
            values["a3_mean"] - values["a1_mean"]
            for (task_id, task_family), values in family_task.items()
            if task_family == family
        )
        for family in sorted({family for _, family in family_task})
    }

    by_task: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for (task_id, _family), family_values in family_task.items():
        by_task[task_id].append(family_values)
    task_estimates: list[Stage3TaskEstimate] = []
    task_diagnostics: dict[str, dict[str, float]] = {"A1": {}, "A3": {}}
    for task_id in sorted(by_task):
        task_values = by_task[task_id]

        def mean(
            field_name: str,
            grouped: Sequence[dict[str, Any]] = task_values,
        ) -> float:
            return statistics.fmean(float(value[field_name]) for value in grouped)

        task_estimates.append(
            Stage3TaskEstimate(
                task_id=task_id,
                a1_mean=mean("a1_mean"),
                a3_mean=mean("a3_mean"),
                difference=mean("a3_mean") - mean("a1_mean"),
                a1_pass3=mean("a1_pass3"),
                a3_pass3=mean("a3_pass3"),
                a1_cost_usd=mean("a1_cost_usd"),
                a3_cost_usd=mean("a3_cost_usd"),
                a1_regressions=mean("a1_regressions"),
                a3_regressions=mean("a3_regressions"),
            )
        )
    for arm in PRIMARY_ARMS:
        metrics = {
            metric
            for values in by_task.values()
            for family_values in values
            for metric in family_values["diagnostics"][arm]
        }
        task_diagnostics[arm] = {
            metric: statistics.fmean(
                statistics.fmean(
                    family_values["diagnostics"][arm][metric]
                    for family_values in values
                    if metric in family_values["diagnostics"][arm]
                )
                for values in by_task.values()
                if any(metric in item["diagnostics"][arm] for item in values)
            )
            for metric in sorted(metrics)
        }
    return task_estimates, family_points, task_diagnostics


def _correlation(a1: Sequence[float], a3: Sequence[float]) -> float | None:
    if len(a1) < 2:
        return None
    mean_a1 = statistics.fmean(a1)
    mean_a3 = statistics.fmean(a3)
    numerator = sum(
        (left - mean_a1) * (right - mean_a3) for left, right in zip(a1, a3, strict=True)
    )
    denominator = math.sqrt(
        sum((value - mean_a1) ** 2 for value in a1) * sum((value - mean_a3) ** 2 for value in a3)
    )
    return numerator / denominator if denominator else None


def cluster_adjusted_ci(
    task_differences: Sequence[float],
) -> tuple[float, float, float, int]:
    """Return a 95% t interval treating one task as one cluster."""
    values = tuple(float(value) for value in task_differences)
    if len(values) < 2:
        raise Stage3StatsError("cluster-adjusted CI requires at least two tasks")
    standard_error = statistics.stdev(values) / math.sqrt(len(values))
    df = len(values) - 1
    critical = _T_CRITICAL_95[df - 1] if df <= len(_T_CRITICAL_95) else 1.96
    mean = statistics.fmean(values)
    return (
        mean - critical * standard_error,
        mean + critical * standard_error,
        standard_error,
        df,
    )


def task_correlation(task_estimates: Sequence[Stage3TaskEstimate]) -> float | None:
    return _correlation(
        [estimate.a1_mean for estimate in task_estimates],
        [estimate.a3_mean for estimate in task_estimates],
    )


def paired_task_means(
    outcomes: Sequence[Stage3TrialOutcome | Mapping[str, Any]],
) -> tuple[Stage3TaskEstimate, ...]:
    """Return equal-task means; raw K x N trial counts never enter the inferential unit."""
    return _build_view(_validate_outcomes(outcomes), label="paired", allow_missing=False)[
        0
    ].task_estimates


def _percentage_increase(a1: float, a3: float) -> float:
    if a1 == 0.0:
        return 0.0 if a3 == 0.0 else math.inf
    return (a3 - a1) / a1 * 100.0


def _build_view(
    outcomes: Sequence[Stage3TrialOutcome],
    *,
    label: str,
    allow_missing: bool,
) -> tuple[Stage3View, int]:
    primary = [item for item in outcomes if item.arm in PRIMARY_ARMS]
    by_pair: dict[tuple[str, str, str, str], list[Stage3TrialOutcome]] = defaultdict(list)
    for item in primary:
        by_pair[(item.task_id, item.family, item.revision, item.arm)].append(item)
    a1_keys = {key[:3] for key in by_pair if key[3] == "A1"}
    a3_keys = {key[:3] for key in by_pair if key[3] == "A3"}
    paired_keys = a1_keys & a3_keys
    incomplete = (a1_keys | a3_keys) - paired_keys
    if not allow_missing and incomplete:
        raise Stage3StatsError(f"{label} contains unpaired A1/A3 task cells: {sorted(incomplete)}")
    if not paired_keys:
        return (
            Stage3View(
                label=label,
                available=False,
                task_count=0,
                pair_count=0,
                incomplete_pair_count=len(incomplete),
                trial_count_mismatches=0,
                paired_trial_count=0,
                a1_mean=0.0,
                a3_mean=0.0,
                difference=0.0,
                standard_error=0.0,
                degrees_of_freedom=0,
                ci_lower=0.0,
                ci_upper=0.0,
                task_correlation=None,
                a1_pass3=0.0,
                a3_pass3=0.0,
                a1_cost_usd=0.0,
                a3_cost_usd=0.0,
                cost_increase_pct=0.0,
                a1_regressions=0.0,
                a3_regressions=0.0,
                regression_increase=0.0,
                family_points={},
                task_estimates=(),
                diagnostic_means={"A1": {}, "A3": {}},
            ),
            len(incomplete),
        )

    cells = [_cell_for(key, by_pair) for key in sorted(paired_keys)]
    task_estimates, family_points, diagnostics = _collapse_family(cells)
    point = statistics.fmean(estimate.difference for estimate in task_estimates)
    if len(task_estimates) < 2:
        if not allow_missing:
            raise Stage3StatsError("cluster-adjusted CI requires at least two tasks")
        low, high, standard_error, df = point, point, 0.0, 0
    else:
        low, high, standard_error, df = cluster_adjusted_ci(
            [estimate.difference for estimate in task_estimates]
        )
    a1_mean = statistics.fmean(estimate.a1_mean for estimate in task_estimates)
    a3_mean = statistics.fmean(estimate.a3_mean for estimate in task_estimates)
    a1_cost = statistics.fmean(estimate.a1_cost_usd for estimate in task_estimates)
    a3_cost = statistics.fmean(estimate.a3_cost_usd for estimate in task_estimates)
    a1_regressions = statistics.fmean(estimate.a1_regressions for estimate in task_estimates)
    a3_regressions = statistics.fmean(estimate.a3_regressions for estimate in task_estimates)
    paired_trials = sum(
        min(
            len(by_pair[(*key, "A1")]),
            len(by_pair[(*key, "A3")]),
        )
        for key in paired_keys
    )
    locked_trial_count = int(locked_thresholds()["trials_per_task"])
    trial_count_mismatches = sum(
        len(by_pair[(*key, "A1")]) != locked_trial_count
        or len(by_pair[(*key, "A3")]) != locked_trial_count
        for key in paired_keys
    )
    return (
        Stage3View(
            label=label,
            available=len(task_estimates) >= 2,
            task_count=len(task_estimates),
            pair_count=len(paired_keys),
            incomplete_pair_count=len(incomplete),
            trial_count_mismatches=trial_count_mismatches,
            paired_trial_count=paired_trials,
            a1_mean=a1_mean,
            a3_mean=a3_mean,
            difference=a3_mean - a1_mean,
            standard_error=standard_error,
            degrees_of_freedom=df,
            ci_lower=low,
            ci_upper=high,
            task_correlation=task_correlation(task_estimates),
            a1_pass3=statistics.fmean(estimate.a1_pass3 for estimate in task_estimates),
            a3_pass3=statistics.fmean(estimate.a3_pass3 for estimate in task_estimates),
            a1_cost_usd=a1_cost,
            a3_cost_usd=a3_cost,
            cost_increase_pct=_percentage_increase(a1_cost, a3_cost),
            a1_regressions=a1_regressions,
            a3_regressions=a3_regressions,
            regression_increase=a3_regressions - a1_regressions,
            family_points=family_points,
            task_estimates=tuple(task_estimates),
            diagnostic_means=diagnostics,
        ),
        len(incomplete),
    )


def estimate_required_tasks(
    stage2_paired_difference_variance: float,
    *,
    cluster_inflation: float,
) -> PowerSizing:
    """Expose the fixed 10 pp, 80% power, alpha=.05 task sizing plan."""
    return power_sizing(
        stage2_paired_difference_variance,
        cluster_inflation=cluster_inflation,
    )


def pass3_rates(
    outcomes: Sequence[Stage3TrialOutcome | Mapping[str, Any]],
) -> dict[str, float]:
    view, _ = _build_view(
        _validate_outcomes(outcomes),
        label="paired",
        allow_missing=False,
    )
    return {"A1": view.a1_pass3, "A3": view.a3_pass3}


def paired_task_correlation(
    outcomes: Sequence[Stage3TrialOutcome | Mapping[str, Any]],
) -> float | None:
    return task_correlation(paired_task_means(outcomes))


def evaluate_stage3(
    outcomes: Sequence[Stage3TrialOutcome | Mapping[str, Any]],
) -> Stage3Summary:
    """Evaluate ITT primary efficacy plus immutable integrity and efficiency gates."""
    normalized = _validate_outcomes(outcomes)
    itt, _ = _build_view(normalized, label="ITT", allow_missing=False)
    per_protocol, _ = _build_view(
        tuple(item for item in normalized if item.compliant),
        label="per-protocol",
        allow_missing=True,
    )
    if not itt.available:
        raise Stage3StatsError("ITT analysis requires paired A1 and A3 outcomes")

    issue_totals = {
        "integrity": sum(item.integrity_issues for item in normalized),
        "replay": sum(item.replay_issues for item in normalized),
        "authority": sum(item.authority_issues for item in normalized),
        "false_clean": sum(item.false_clean_issues for item in normalized),
    }
    threshold = locked_thresholds()
    failures: list[str] = []
    if itt.difference_pp < float(threshold["minimum_a3_minus_a1_pp"]):
        failures.append("primary A3-A1 StrictPass uplift is below +10 pp")
    if itt.ci_lower_pp <= float(threshold["ci_lower_bound_gt"]):
        failures.append("primary 95% cluster-adjusted CI lower bound is not >0")
    if len(itt.family_points) < int(threshold["minimum_model_families"]):
        failures.append("fewer than two model families")
    if itt.trial_count_mismatches:
        failures.append("paired cells do not all contain exactly three locked trials")
    if any(point <= float(threshold["family_point_gt"]) for point in itt.family_points.values()):
        failures.append("at least one model-family point estimate is not >0")
    if (itt.a3_pass3 - itt.a1_pass3) * 100.0 < -float(threshold["max_pass3_decline_pp"]):
        failures.append("pass^3 declines")
    if issue_totals["integrity"] > int(threshold["max_integrity_issues"]):
        failures.append("integrity issues are nonzero")
    if issue_totals["replay"] > int(threshold["max_replay_issues"]):
        failures.append("replay issues are nonzero")
    if issue_totals["authority"] > int(threshold["max_authority_issues"]):
        failures.append("authority issues are nonzero")
    if issue_totals["false_clean"] > int(threshold["max_false_clean_issues"]):
        failures.append("authority/false-clean issues are nonzero")
    if any(
        estimate.a3_regressions
        > estimate.a1_regressions + float(threshold["max_regression_increase"])
        for estimate in itt.task_estimates
    ):
        failures.append("regression rate increases for at least one task")
    if itt.cost_increase_pct > float(threshold["max_cost_increase_pct"]):
        failures.append("A3 cost increases by more than 25%")

    readiness = preparation_readiness()
    return Stage3Summary(
        itt=itt,
        per_protocol=per_protocol,
        gate_failures=tuple(failures),
        integrity_issues=issue_totals["integrity"],
        replay_issues=issue_totals["replay"],
        authority_issues=issue_totals["authority"],
        false_clean_issues=issue_totals["false_clean"],
        execution_readiness=readiness.execution_readiness,
        stage2_status=readiness.stage2_status,
        execution_blockers=readiness.blocking_reasons,
        threshold_snapshot=threshold,
        diagnostics={
            "ITT": {"A1": dict(itt.diagnostic_means["A1"]), "A3": dict(itt.diagnostic_means["A3"])},
            "per-protocol": {
                "A1": dict(per_protocol.diagnostic_means["A1"]),
                "A3": dict(per_protocol.diagnostic_means["A3"]),
            },
        },
    )


power_size = estimate_required_tasks
plan_power = estimate_required_tasks
required_task_count = estimate_required_tasks
