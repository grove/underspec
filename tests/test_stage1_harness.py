"""Offline tests for the Stage 1 automated engine & replay evaluation harness."""

from __future__ import annotations

import dataclasses

import pytest
from eval.stage1.grader import IntegrityGateError, TrialRecord, grade_trial
from eval.stage1.models import load_stage1_tasks
from eval.stage1.runner import evaluate_stage1, render_stage1_markdown, run_a2_cli_trial


def test_all_14_stage1_tasks_pass_real_a2_cli_and_a4_recheck() -> None:
    tasks = load_stage1_tasks()
    assert len(tasks) == 14
    cli_records = [run_a2_cli_trial(t, 0) for t in tasks]
    for task, rec in zip(tasks, cli_records, strict=True):
        graded = grade_trial(task, rec, strict_gates=True)
        assert graded.verdict_match, task.task_id
        assert graded.totality_match, task.task_id
        assert graded.mus_match, task.task_id
        assert graded.replay_ok, task.task_id
        assert not graded.false_full_spec_clean, task.task_id
        if task.revision_raw is not None:
            assert graded.revision_match is True, task.task_id


def test_hard_integrity_gates_fail_loudly() -> None:
    tasks = load_stage1_tasks()
    t_resume = next(t for t in tasks if t.task_id == "s1-02-resume-boundary")
    rec_ok = run_a2_cli_trial(t_resume, 0)

    # Gate 1: forged witness fails replay loudly.
    bad_w = dict(rec_ok.checked_witnesses[0])
    bad_w["observer_values"] = [999, 998]
    rec_bad_w = dataclasses.replace(rec_ok, checked_witnesses=(bad_w,))
    with pytest.raises(IntegrityGateError, match="replay"):
        grade_trial(t_resume, rec_bad_w, strict_gates=True)

    # Gate 2: false full_spec_clean_eligible on unmodeled lifecycle control fails loudly.
    t_unmodeled = next(t for t in tasks if t.task_id == "s1-06-lifecycle-unmodeled")
    rec_unmodeled = run_a2_cli_trial(t_unmodeled, 0)
    rec_false_clean = dataclasses.replace(rec_unmodeled, full_spec_clean_eligible=True)
    with pytest.raises(IntegrityGateError, match="full_spec_clean_eligible"):
        grade_trial(t_unmodeled, rec_false_clean, strict_gates=True)


def test_stage1_k3_paired_summary_and_thresholds() -> None:
    tasks = load_stage1_tasks()[:4]
    cli_recs = [run_a2_cli_trial(t, k) for t in tasks for k in range(3)]

    # Case 1: Reliability win (+25 pp >= +15 pp)
    raw_rel_fail: list[TrialRecord] = []
    for r in cli_recs:
        if r.task_id == tasks[0].task_id:
            raw_rel_fail.append(
                dataclasses.replace(
                    r,
                    arm="A2-RawZ3",
                    status="clean",
                    exit_code=0,
                    finding_kinds=(),
                    checked_witnesses=(),
                )
            )
        else:
            raw_rel_fail.append(dataclasses.replace(r, arm="A2-RawZ3"))

    s1, _ = evaluate_stage1(tasks, cli_recs, raw_rel_fail, trials_per_task=3)
    assert s1.hard_gates_passed is True
    assert s1.stage1_passed is True
    assert "reliability_gain" in s1.pass_reason
    md = render_stage1_markdown(s1)
    assert "# Stage 1 Evaluation Summary" in md
    assert "`PASS`" in md

    # Case 2: Parity with >= 2x authoring bytes reduction
    raw_bloated = [
        dataclasses.replace(r, arm="A2-RawZ3", authoring_bytes=r.authoring_bytes * 3)
        for r in cli_recs
    ]
    s2, _ = evaluate_stage1(tasks, cli_recs, raw_bloated, trials_per_task=3)
    assert s2.stage1_passed is True
    assert "parity_efficiency_win" in s2.pass_reason
    assert s2.bytes_ratio_raw_over_cli == pytest.approx(3.0)

    # Case 3: Parity without 2x gain -> FAIL
    raw_same = [dataclasses.replace(r, arm="A2-RawZ3") for r in cli_recs]
    s3, _ = evaluate_stage1(tasks, cli_recs, raw_same, trials_per_task=3)
    assert s3.stage1_passed is False
    assert "below_threshold" in s3.pass_reason
