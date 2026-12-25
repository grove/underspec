"""Stage 1 `K = 3-5` paired multi-trial runner comparing `A2-CLI`, `A2-RawZ3`, and `A4`."""

from __future__ import annotations

import json
import statistics
import time
from dataclasses import dataclass
from typing import Any

from eval.stage1.grader import GradedTrial, TrialRecord, grade_trial
from eval.stage1.models import Stage1Task, load_stage1_tasks
from underspec.analysis import run_check, run_recheck
from underspec.model import validate_model
from underspec.solver import SolverConfig
from underspec.typesys import canonical_json


@dataclass(frozen=True, slots=True)
class Stage1Summary:
    trials_per_task: int
    task_count: int
    a2_cli_reliability: float
    a2_raw_reliability: float
    delta_reliability_pp: float
    a2_cli_mean_bytes: float
    a2_raw_mean_bytes: float
    bytes_ratio_raw_over_cli: float
    a2_cli_mean_seconds: float
    a2_raw_mean_seconds: float
    time_ratio_raw_over_cli: float
    a2_cli_mean_tokens: float
    a2_raw_mean_tokens: float
    tokens_ratio_raw_over_cli: float
    a4_recheck_pass_rate: float
    a4_recheck_mean_seconds: float
    hard_gates_passed: bool
    stage1_passed: bool
    pass_reason: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "trials_per_task": self.trials_per_task,
            "task_count": self.task_count,
            "a2_cli_reliability": self.a2_cli_reliability,
            "a2_raw_reliability": self.a2_raw_reliability,
            "delta_reliability_pp": self.delta_reliability_pp,
            "a2_cli_mean_bytes": self.a2_cli_mean_bytes,
            "a2_raw_mean_bytes": self.a2_raw_mean_bytes,
            "bytes_ratio_raw_over_cli": self.bytes_ratio_raw_over_cli,
            "a2_cli_mean_seconds": self.a2_cli_mean_seconds,
            "a2_raw_mean_seconds": self.a2_raw_mean_seconds,
            "time_ratio_raw_over_cli": self.time_ratio_raw_over_cli,
            "a2_cli_mean_tokens": self.a2_cli_mean_tokens,
            "a2_raw_mean_tokens": self.a2_raw_mean_tokens,
            "tokens_ratio_raw_over_cli": self.tokens_ratio_raw_over_cli,
            "a4_recheck_pass_rate": self.a4_recheck_pass_rate,
            "a4_recheck_mean_seconds": self.a4_recheck_mean_seconds,
            "hard_gates_passed": self.hard_gates_passed,
            "stage1_passed": self.stage1_passed,
            "pass_reason": self.pass_reason,
        }


def run_a2_cli_trial(task: Stage1Task, trial_index: int) -> TrialRecord:
    """Execute one real offline `A2-CLI` (+ `A4` recheck when revision exists) trial."""
    model = validate_model(task.model_raw)
    t0 = time.monotonic()
    res = run_check(model, config=SolverConfig(max_witnesses_per_group=50))
    elapsed = time.monotonic() - t0

    pv = res.profiles_evaluated[0] if res.profiles_evaluated else None
    mus_ids: list[str] = []
    for fg in res.findings:
        if fg.blame_core and fg.kind in {"inconsistent", "totality_hole"}:
            mus_ids = [b.id for b in fg.blame_core]
            break

    rev_exit: int | None = None
    rev_secs: float | None = None
    if task.revision_raw is not None:
        rev_model = validate_model(task.revision_raw)
        rt0 = time.monotonic()
        rres = run_recheck(model, rev_model, config=SolverConfig(max_witnesses_per_group=50))
        rev_secs = time.monotonic() - rt0
        rev_exit = rres.exit_code

    return TrialRecord(
        arm="A2-CLI",
        task_id=task.task_id,
        trial_index=trial_index,
        status=res.status,
        exit_code=res.exit_code,
        consistency=pv.consistency if pv else None,
        totality=pv.totality if pv else None,
        finding_kinds=tuple(sorted({fg.kind for fg in res.findings if not fg.permitted})),
        full_spec_clean_eligible=res.full_spec_clean_eligible,
        mus_ids=tuple(sorted(mus_ids)),
        checked_witnesses=tuple(
            w for w in res.witnesses if w.get("schema_version") == "underspec.witness/v1"
        ),
        authoring_bytes=len(canonical_json(task.model_raw).encode("utf-8")),
        wall_clock_seconds=elapsed,
        tokens=0,
        cost_usd=0.0,
        revision_exit_code=rev_exit,
        revision_wall_clock_seconds=rev_secs,
    )


def evaluate_stage1(
    tasks: tuple[Stage1Task, ...],
    cli_records: list[TrialRecord],
    raw_records: list[TrialRecord],
    *,
    trials_per_task: int,
    strict_gates: bool = True,
) -> tuple[Stage1Summary, list[GradedTrial]]:
    """Compute paired-difference Stage 1 summary and evaluate ADR-0006 go/no-go threshold."""
    task_map = {t.task_id: t for t in tasks}
    graded_cli = [
        grade_trial(task_map[r.task_id], r, strict_gates=strict_gates) for r in cli_records
    ]
    graded_raw = [
        grade_trial(task_map[r.task_id], r, strict_gates=strict_gates) for r in raw_records
    ]

    def reliability(items: list[GradedTrial]) -> float:
        if not items:
            return 0.0
        ok = sum(
            1
            for g in items
            if g.verdict_match
            and g.totality_match
            and g.mus_match
            and (g.revision_match is None or g.revision_match)
        )
        return ok / len(items)

    cli_rel = reliability(graded_cli)
    raw_rel = reliability(graded_raw)
    delta_pp = (cli_rel - raw_rel) * 100.0

    cli_bytes = statistics.fmean(g.authoring_bytes for g in graded_cli) if graded_cli else 0.0
    raw_bytes = statistics.fmean(g.authoring_bytes for g in graded_raw) if graded_raw else 0.0
    cli_secs = statistics.fmean(g.wall_clock_seconds for g in graded_cli) if graded_cli else 0.0
    raw_secs = statistics.fmean(g.wall_clock_seconds for g in graded_raw) if graded_raw else 0.0
    cli_toks = statistics.fmean(g.tokens for g in graded_cli) if graded_cli else 0.0
    raw_toks = statistics.fmean(g.tokens for g in graded_raw) if graded_raw else 0.0

    def ratio(num: float, den: float) -> float:
        if den <= 0.0:
            return float("inf") if num > 0.0 else 1.0
        return num / den

    b_ratio = ratio(raw_bytes, cli_bytes)
    t_ratio = ratio(raw_secs, cli_secs)
    tok_ratio = ratio(raw_toks, cli_toks)

    a4_items = [g for g in graded_cli if g.revision_match is not None]
    a4_pass = sum(1 for g in a4_items if g.revision_match) / len(a4_items) if a4_items else 1.0
    a4_secs = [
        r.revision_wall_clock_seconds
        for r in cli_records
        if r.revision_wall_clock_seconds is not None
    ]
    a4_mean_secs = statistics.fmean(a4_secs) if a4_secs else 0.0

    hard_ok = all(g.replay_ok and not g.false_full_spec_clean for g in (*graded_cli, *graded_raw))
    if not hard_ok:
        passed = False
        reason = "hard_integrity_gate_failed"
    elif delta_pp >= 15.0:
        passed = True
        reason = f"reliability_gain ({delta_pp:+.1f} pp >= +15.0 pp)"
    elif delta_pp >= 0.0 and (b_ratio >= 2.0 or t_ratio >= 2.0 or tok_ratio >= 2.0):
        passed = True
        reason = (
            f"parity_efficiency_win (delta={delta_pp:+.1f} pp, "
            f"bytes={b_ratio:.2f}x, time={t_ratio:.2f}x, tokens={tok_ratio:.2f}x)"
        )
    else:
        passed = False
        reason = (
            f"below_threshold (delta={delta_pp:+.1f} pp, "
            f"bytes={b_ratio:.2f}x, time={t_ratio:.2f}x, tokens={tok_ratio:.2f}x)"
        )

    summary = Stage1Summary(
        trials_per_task=trials_per_task,
        task_count=len(tasks),
        a2_cli_reliability=cli_rel,
        a2_raw_reliability=raw_rel,
        delta_reliability_pp=delta_pp,
        a2_cli_mean_bytes=cli_bytes,
        a2_raw_mean_bytes=raw_bytes,
        bytes_ratio_raw_over_cli=b_ratio,
        a2_cli_mean_seconds=cli_secs,
        a2_raw_mean_seconds=raw_secs,
        time_ratio_raw_over_cli=t_ratio,
        a2_cli_mean_tokens=cli_toks,
        a2_raw_mean_tokens=raw_toks,
        tokens_ratio_raw_over_cli=tok_ratio,
        a4_recheck_pass_rate=a4_pass,
        a4_recheck_mean_seconds=a4_mean_secs,
        hard_gates_passed=hard_ok,
        stage1_passed=passed,
        pass_reason=reason,
    )
    return summary, [*graded_cli, *graded_raw]


def render_stage1_markdown(summary: Stage1Summary) -> str:
    return "\n".join(
        [
            "# Stage 1 Evaluation Summary (`A2-CLI` vs `A2-RawZ3` + `A4`)",
            "",
            f"- **Tasks:** {summary.task_count} | **Trials/task (`K`):** {summary.trials_per_task}",
            f"- **Hard gates passed:** `{summary.hard_gates_passed}`",
            (
                f"- **Stage 1 verdict:** `{'PASS' if summary.stage1_passed else 'FAIL'}` "
                f"— {summary.pass_reason}"
            ),
            "",
            "| Metric | `A2-CLI` | `A2-RawZ3` | Ratio / Delta |",
            "| --- | ---: | ---: | ---: |",
            (
                f"| Reliability | {summary.a2_cli_reliability:.1%} | "
                f"{summary.a2_raw_reliability:.1%} | {summary.delta_reliability_pp:+.1f} pp |"
            ),
            (
                f"| Mean authoring bytes | {summary.a2_cli_mean_bytes:.0f} | "
                f"{summary.a2_raw_mean_bytes:.0f} | {summary.bytes_ratio_raw_over_cli:.2f}x |"
            ),
            (
                f"| Mean wall-clock (s) | {summary.a2_cli_mean_seconds:.3f} | "
                f"{summary.a2_raw_mean_seconds:.3f} | {summary.time_ratio_raw_over_cli:.2f}x |"
            ),
            (
                f"| Mean tokens | {summary.a2_cli_mean_tokens:.0f} | "
                f"{summary.a2_raw_mean_tokens:.0f} | {summary.tokens_ratio_raw_over_cli:.2f}x |"
            ),
            (
                f"| `A4` offline `recheck` pass rate | {summary.a4_recheck_pass_rate:.1%} | "
                f"— | mean {summary.a4_recheck_mean_seconds:.3f}s |"
            ),
            "",
        ]
    )


def run_cli_baseline_sweep(trials_per_task: int = 3) -> str:
    """Convenience entry point running offline `A2-CLI` + `A4` across all 14 tasks."""
    tasks = load_stage1_tasks()
    records = [run_a2_cli_trial(task, k) for task in tasks for k in range(trials_per_task)]
    return json.dumps(
        [
            {
                "arm": r.arm,
                "task_id": r.task_id,
                "trial_index": r.trial_index,
                "status": r.status,
                "exit_code": r.exit_code,
                "consistency": r.consistency,
                "totality": r.totality,
                "finding_kinds": list(r.finding_kinds),
                "full_spec_clean_eligible": r.full_spec_clean_eligible,
                "mus_ids": list(r.mus_ids),
                "authoring_bytes": r.authoring_bytes,
                "wall_clock_seconds": round(r.wall_clock_seconds, 4),
                "revision_exit_code": r.revision_exit_code,
            }
            for r in records
        ],
        indent=2,
    )
