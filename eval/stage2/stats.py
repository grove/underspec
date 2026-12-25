"""Stage 2 paired stats, Cohen's kappa, hard gates, thresholds, and 3-way pivot rules."""

from __future__ import annotations

import statistics
from collections import defaultdict
from dataclasses import dataclass
from typing import Any


def cohens_kappa(rater_a: list[int], rater_b: list[int]) -> float:
    """Compute exact Cohen's kappa for binary/categorical ratings."""
    if len(rater_a) != len(rater_b) or not rater_a:
        raise ValueError("raters must provide equal-length non-empty rating lists")
    n = len(rater_a)
    po = sum(1 for a, b in zip(rater_a, rater_b, strict=True) if a == b) / n
    labels = sorted(set(rater_a) | set(rater_b))
    pe = sum((rater_a.count(lbl) / n) * (rater_b.count(lbl) / n) for lbl in labels)
    if pe == 1.0:
        return 1.0 if po == 1.0 else 0.0
    return (po - pe) / (1.0 - pe)


@dataclass(frozen=True, slots=True)
class Stage2TrialOutcome:
    task_id: str
    arm: str  # "A0" | "A1" | "A3" | "A4-Baseline" | "A4-Underspec"
    trial_index: int
    is_negative_control: bool
    compliant: bool
    recovered_in_top3: bool
    abstained: bool
    questions_surfaced: int
    useful_questions: int
    unnecessary_interruption: bool
    novel_valid_findings: int
    checked_claims: int
    replayed_ok_claims: int
    false_full_spec_clean: bool
    cost_usd: float
    tokens: int
    reviewer_minutes: float
    offline_recheck_zero_llm: bool = False
    offline_recheck_latency_s: float | None = None
    authority_leakages: int = 0
    consequential_claims: int = 0
    promoted_consequential_claims: int = 0
    operations_attempted: int = 0
    operation_successes: int = 0
    operation_unknowns: int = 0
    operation_invalids: int = 0
    useful_results: int = 0
    first_scoped_result_tokens: int | None = None
    first_scoped_result_cost_usd: float | None = None
    first_scoped_result_wall_s: float | None = None
    first_scoped_result_authoring_bytes: int | None = None


@dataclass(frozen=True, slots=True)
class Stage2Summary:
    a0_recovery: float
    a1_recovery: float
    a3_recovery: float
    delta_a3_minus_a1_pp: float
    delta_a1_minus_a0_pp: float
    a3_pass3: float
    a1_pass3: float
    a3_pp_recovery: float
    a1_pp_recovery: float
    a3_question_precision: float
    a1_question_precision: float
    a3_unnecessary_interruptions: int
    a1_unnecessary_interruptions: int
    cost_reduction_pct: float
    a4_zero_llm_recheck_coverage: float
    a4_zero_llm_mean_latency_s: float
    a4_win_pp: float
    kappa: float
    authority_leakage_count: int
    promotion_integrity_rate: float
    operation_attempt_count: int
    operation_success_count: int
    operation_unknown_count: int
    operation_invalid_count: int
    useful_result_count: int
    a3_first_scoped_result_tokens: float
    a3_first_scoped_result_cost_usd: float
    a3_first_scoped_result_wall_s: float
    a3_first_scoped_result_authoring_bytes: float
    hard_gates_passed: bool
    stage2_passed: bool
    pivot_decision: str
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "a0_recovery": self.a0_recovery,
            "a1_recovery": self.a1_recovery,
            "a3_recovery": self.a3_recovery,
            "delta_a3_minus_a1_pp": self.delta_a3_minus_a1_pp,
            "delta_a1_minus_a0_pp": self.delta_a1_minus_a0_pp,
            "a3_pass3": self.a3_pass3,
            "a1_pass3": self.a1_pass3,
            "a3_pp_recovery": self.a3_pp_recovery,
            "a1_pp_recovery": self.a1_pp_recovery,
            "a3_question_precision": self.a3_question_precision,
            "a1_question_precision": self.a1_question_precision,
            "a3_unnecessary_interruptions": self.a3_unnecessary_interruptions,
            "a1_unnecessary_interruptions": self.a1_unnecessary_interruptions,
            "cost_reduction_pct": self.cost_reduction_pct,
            "a4_zero_llm_recheck_coverage": self.a4_zero_llm_recheck_coverage,
            "a4_zero_llm_mean_latency_s": self.a4_zero_llm_mean_latency_s,
            "a4_win_pp": self.a4_win_pp,
            "kappa": self.kappa,
            "authority_leakage_count": self.authority_leakage_count,
            "promotion_integrity_rate": self.promotion_integrity_rate,
            "operation_attempt_count": self.operation_attempt_count,
            "operation_success_count": self.operation_success_count,
            "operation_unknown_count": self.operation_unknown_count,
            "operation_invalid_count": self.operation_invalid_count,
            "useful_result_count": self.useful_result_count,
            "a3_first_scoped_result_tokens": self.a3_first_scoped_result_tokens,
            "a3_first_scoped_result_cost_usd": self.a3_first_scoped_result_cost_usd,
            "a3_first_scoped_result_wall_s": self.a3_first_scoped_result_wall_s,
            "a3_first_scoped_result_authoring_bytes": (self.a3_first_scoped_result_authoring_bytes),
            "hard_gates_passed": self.hard_gates_passed,
            "stage2_passed": self.stage2_passed,
            "pivot_decision": self.pivot_decision,
            "reason": self.reason,
        }


def _task_mean_recovery(items: list[Stage2TrialOutcome]) -> float:
    """Paired per-task mean recovery keeping abstentions in the denominator."""
    by_task: dict[str, list[Stage2TrialOutcome]] = defaultdict(list)
    for it in items:
        if not it.is_negative_control:
            by_task[it.task_id].append(it)
    if not by_task:
        return 0.0
    per_task = [
        sum(1.0 for x in grp if (x.recovered_in_top3 and not x.abstained)) / len(grp)
        for grp in by_task.values()
    ]
    return statistics.fmean(per_task)


def _pass3_rate(items: list[Stage2TrialOutcome]) -> float:
    by_task: dict[str, list[Stage2TrialOutcome]] = defaultdict(list)
    for it in items:
        if not it.is_negative_control:
            by_task[it.task_id].append(it)
    if not by_task:
        return 0.0
    all_pass = sum(
        1
        for grp in by_task.values()
        if len(grp) >= 3 and all(x.recovered_in_top3 and not x.abstained for x in grp)
    )
    return all_pass / len(by_task)


def _precision(items: list[Stage2TrialOutcome]) -> float:
    surfaced = sum(x.questions_surfaced for x in items)
    if surfaced == 0:
        return 1.0
    return sum(x.useful_questions for x in items) / surfaced


def evaluate_stage2(
    outcomes: list[Stage2TrialOutcome],
    *,
    a2_passed: bool,
    rater_a: list[int],
    rater_b: list[int],
) -> Stage2Summary:
    """Compute Stage 2 paired stats, hard integrity gates, pass verdict, and 3-way pivot."""
    kappa = cohens_kappa(rater_a, rater_b)

    by_arm: dict[str, list[Stage2TrialOutcome]] = defaultdict(list)
    for o in outcomes:
        by_arm[o.arm].append(o)

    a0 = by_arm["A0"]
    a1 = by_arm["A1"]
    a3 = by_arm["A3"]
    a4_base = by_arm["A4-Baseline"]
    a4_und = by_arm["A4-Underspec"]

    # Intention-to-treat recovery
    r_a0 = _task_mean_recovery(a0)
    r_a1 = _task_mean_recovery(a1)
    r_a3 = _task_mean_recovery(a3)
    delta_31 = (r_a3 - r_a1) * 100.0
    delta_10 = (r_a1 - r_a0) * 100.0

    # Per-protocol recovery
    r_a1_pp = _task_mean_recovery([x for x in a1 if x.compliant])
    r_a3_pp = _task_mean_recovery([x for x in a3 if x.compliant])

    pass3_a1 = _pass3_rate(a1)
    pass3_a3 = _pass3_rate(a3)

    # Hard integrity gates (ADR-0006, zero tolerance)
    checked_outcomes = a3 + a4_und
    replay_gate_ok = all(x.replayed_ok_claims == x.checked_claims for x in checked_outcomes)
    false_clean_ok = not any(x.false_full_spec_clean for x in outcomes)
    int_a1 = sum(1 for x in a1 if x.is_negative_control and x.unnecessary_interruption)
    int_a3 = sum(1 for x in a3 if x.is_negative_control and x.unnecessary_interruption)
    interruptions_ok = int_a3 <= int_a1
    authority_leakages = sum(x.authority_leakages for x in outcomes)
    consequential_claims = sum(x.consequential_claims for x in outcomes)
    promoted_claims = sum(x.promoted_consequential_claims for x in outcomes)
    promotion_ok = promoted_claims == consequential_claims
    hard_ok = (
        replay_gate_ok
        and false_clean_ok
        and interruptions_ok
        and authority_leakages == 0
        and promotion_ok
    )

    cost_a1 = statistics.fmean(x.cost_usd for x in a1) if a1 else 0.0
    cost_a3 = statistics.fmean(x.cost_usd for x in a3) if a3 else 0.0
    cost_red_pct = ((cost_a1 - cost_a3) / cost_a1 * 100.0) if cost_a1 > 0 else 0.0

    a4_cov = sum(1 for x in a4_und if x.offline_recheck_zero_llm) / len(a4_und) if a4_und else 0.0
    a4_lats = [
        x.offline_recheck_latency_s for x in a4_und if x.offline_recheck_latency_s is not None
    ]
    a4_mean_lat = statistics.fmean(a4_lats) if a4_lats else 0.0
    a4_win_pp = (_task_mean_recovery(a4_und) - _task_mean_recovery(a4_base)) * 100.0

    # Stage 2 pass & 3-way pivot classification (ADR-0006)
    discovery_win = delta_31 >= 20.0 and pass3_a3 > 0.0
    efficiency_win = delta_31 >= -5.0 and cost_red_pct >= 40.0 and a4_cov >= 0.90

    if not hard_ok:
        passed = False
        pivot = "hard_integrity_gate_failed"
        reason = (
            f"replay_ok={replay_gate_ok}, false_clean_ok={false_clean_ok}, "
            f"interruptions_ok={interruptions_ok}, "
            f"authority_leakages={authority_leakages}, promotion_ok={promotion_ok}"
        )
    elif discovery_win:
        passed = True
        pivot = "expand"
        reason = f"discovery_uplift ({delta_31:+.1f} pp >= +20 pp, pass^3={pass3_a3:.2f})"
    elif efficiency_win:
        passed = True
        pivot = "expand"
        reason = (
            f"efficiency_persistence_win (delta={delta_31:+.1f} pp, "
            f"cost_red={cost_red_pct:.1f}%, a4_cov={a4_cov:.1%})"
        )
    elif delta_31 < 10.0 and a4_win_pp >= 15.0:
        passed = False
        pivot = "narrow_to_persistence"
        reason = f"A3≈A1 ({delta_31:+.1f} pp) while A4 wins clearly ({a4_win_pp:+.1f} pp)"
    elif a2_passed and delta_31 < 10.0:
        passed = False
        pivot = "fix_translation"
        reason = f"A2 passed but A3≈A1 ({delta_31:+.1f} pp) — translation/Trust Gate bottleneck"
    elif delta_10 >= 15.0 and not a2_passed and delta_31 < 10.0 and a4_win_pp < 15.0:
        passed = False
        pivot = "keep_skill_only"
        reason = f"Only A1-A0 won ({delta_10:+.1f} pp); A2/A3/A4 failed"
    else:
        passed = False
        pivot = "inconclusive"
        reason = (
            f"mixed result (A3-A1={delta_31:+.1f} pp, A4={a4_win_pp:+.1f} pp, "
            f"A1-A0={delta_10:+.1f} pp, cost_red={cost_red_pct:.1f}%)"
        )

    return Stage2Summary(
        a0_recovery=r_a0,
        a1_recovery=r_a1,
        a3_recovery=r_a3,
        delta_a3_minus_a1_pp=delta_31,
        delta_a1_minus_a0_pp=delta_10,
        a3_pass3=pass3_a3,
        a1_pass3=pass3_a1,
        a3_pp_recovery=r_a3_pp,
        a1_pp_recovery=r_a1_pp,
        a3_question_precision=_precision(a3),
        a1_question_precision=_precision(a1),
        a3_unnecessary_interruptions=int_a3,
        a1_unnecessary_interruptions=int_a1,
        cost_reduction_pct=cost_red_pct,
        a4_zero_llm_recheck_coverage=a4_cov,
        a4_zero_llm_mean_latency_s=a4_mean_lat,
        a4_win_pp=a4_win_pp,
        kappa=kappa,
        authority_leakage_count=authority_leakages,
        promotion_integrity_rate=(
            promoted_claims / consequential_claims if consequential_claims else 1.0
        ),
        operation_attempt_count=sum(x.operations_attempted for x in outcomes),
        operation_success_count=sum(x.operation_successes for x in outcomes),
        operation_unknown_count=sum(x.operation_unknowns for x in outcomes),
        operation_invalid_count=sum(x.operation_invalids for x in outcomes),
        useful_result_count=sum(x.useful_results for x in outcomes),
        a3_first_scoped_result_tokens=_optional_mean(x.first_scoped_result_tokens for x in a3),
        a3_first_scoped_result_cost_usd=_optional_mean(x.first_scoped_result_cost_usd for x in a3),
        a3_first_scoped_result_wall_s=_optional_mean(x.first_scoped_result_wall_s for x in a3),
        a3_first_scoped_result_authoring_bytes=_optional_mean(
            x.first_scoped_result_authoring_bytes for x in a3
        ),
        hard_gates_passed=hard_ok,
        stage2_passed=passed,
        pivot_decision=pivot,
        reason=reason,
    )


def _optional_mean(values: Any) -> float:
    available = [value for value in values if value is not None]
    return statistics.fmean(available) if available else 0.0
