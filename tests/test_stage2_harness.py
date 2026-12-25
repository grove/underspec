"""Offline end-to-end dry run tests for the Stage 2 preregistration harness (ADR-0006)."""

from __future__ import annotations

import copy
import json
import subprocess
from pathlib import Path
from typing import Any

import pytest
from eval.stage2.blind import RawTrialReport, render_blinded_bundle
from eval.stage2.compliance import parse_transcript_compliance
from eval.stage2.manifest import BudgetParity, ManifestError, validate_manifest
from eval.stage2.stats import Stage2TrialOutcome, cohens_kappa, evaluate_stage2
from eval.stage2.workspace import build_scrubbed_workspace


def _valid_manifest_raw() -> dict[str, Any]:
    tasks: list[dict[str, Any]] = []
    for i in range(8):
        tasks.append(
            {
                "task_id": f"heldout-pos-{i:02d}",
                "split_id": f"split-{i:02d}",
                "kind": "underspecified",
                "control_kind": None,
                "provenance": "freshly_authored" if i < 6 else "public_pre_cutoff",
                "v1_path": f"specs/pos_{i:02d}_v1.md",
                "v2_path": f"specs/pos_{i:02d}_v2.md",
                "target_decisions": [f"Decide boundary behavior {i}"],
                "acceptable_alternate_phrasings": [f"Alt phrasing {i}"],
            }
        )
    ctrl_kinds = [
        "explicit_rule",
        "intentional_freedom",
        "inconsistent_rules",
        "insufficient_evidence",
    ]
    for i, ck in enumerate(ctrl_kinds):
        tasks.append(
            {
                "task_id": f"heldout-ctrl-{i:02d}",
                "split_id": f"split-ctrl-{i:02d}",
                "kind": "negative_control",
                "control_kind": ck,
                "provenance": "private_internal" if i < 2 else "public_pre_cutoff",
                "v1_path": f"specs/ctrl_{i:02d}_v1.md",
                "v2_path": f"specs/ctrl_{i:02d}_v2.md",
                "target_decisions": [],
                "acceptable_alternate_phrasings": [],
            }
        )
    budget = {"max_usd": 2.0, "max_tokens": 80000, "max_turns": 20, "max_wall_seconds": 300.0}
    return {
        "lock_tag": "eval-prereg-v1",
        "skill_version": "0.1.0",
        "cli_tag": "v0.1.0",
        "primary_model_id": "frontier-model-snapshot",
        "trials_per_task": 3,
        "budgets": {"A1": budget, "A3": dict(budget)},
        "tasks": tasks,
    }


def test_manifest_validation_and_contamination_guards() -> None:
    m = validate_manifest(_valid_manifest_raw())
    assert len(m.tasks) == 12
    assert m.trials_per_task == 3

    # Dev fixture contamination rejected.
    bad_dev = _valid_manifest_raw()
    bad_dev["tasks"][0]["v1_path"] = "examples/resume.md"
    with pytest.raises(ManifestError, match="contaminates"):
        validate_manifest(bad_dev)

    # Unequal A1/A3 budgets rejected.
    bad_budget = _valid_manifest_raw()
    bad_budget["budgets"]["A3"]["max_tokens"] = 99999
    with pytest.raises(ManifestError, match="budget parity"):
        validate_manifest(bad_budget)

    # < 50% post-cutoff/private/freshly_authored rejected.
    bad_prov = _valid_manifest_raw()
    for t in bad_prov["tasks"]:
        t["provenance"] = "public_pre_cutoff"
    with pytest.raises(ManifestError, match="50%"):
        validate_manifest(bad_prov)

    # Out-of-range task count rejected.
    bad_count = _valid_manifest_raw()
    bad_count["tasks"] = bad_count["tasks"][:5]
    with pytest.raises(ManifestError, match="12-16"):
        validate_manifest(bad_count)


def test_scrubbed_workspace_single_commit_and_spoiler_guard(tmp_path: Path) -> None:
    src = tmp_path / "src_spec.md"
    src.write_text("# Clean spec\n", encoding="utf-8")
    budget = BudgetParity(max_usd=2.0, max_tokens=80000, max_turns=20, max_wall_seconds=300.0)
    ws = build_scrubbed_workspace(
        {"spec.md": src},
        tmp_path / "ws",
        arm="A3",
        task_id="t1",
        budget=budget,
    )
    assert (ws / "spec.md").is_file()
    meta = json.loads((ws / "TASK_BUDGET.json").read_text(encoding="utf-8"))
    assert meta["arm"] == "A3"
    assert meta["budget"]["max_tokens"] == 80000
    log = subprocess.run(
        ["git", "rev-list", "--count", "HEAD"], cwd=ws, capture_output=True, text=True, check=True
    )
    assert log.stdout.strip() == "1"

    gt_src = tmp_path / "ground-truth" / "01.md"
    gt_src.parent.mkdir()
    gt_src.write_text("spoiler", encoding="utf-8")
    with pytest.raises(ValueError, match="forbidden"):
        build_scrubbed_workspace(
            {"spec.md": gt_src},
            tmp_path / "ws_bad",
            arm="A3",
            task_id="t_bad",
            budget=budget,
        )


def test_transcript_compliance_and_blinded_anonymization() -> None:
    assert parse_transcript_compliance("A1", ["uv run python solve.py"]).compliant
    assert not parse_transcript_compliance("A1", ["cat spec.md"]).compliant
    assert parse_transcript_compliance(
        "A3",
        ["underspec check m.json --out out", "underspec replay m.json out/witnesses/w_001.json"],
    ).compliant
    assert not parse_transcript_compliance("A3", ["underspec check m.json"]).compliant
    assert parse_transcript_compliance(
        "A4-Underspec", ["underspec recheck base.json rev.json"], llm_calls=0
    ).compliant
    assert not parse_transcript_compliance(
        "A4-Underspec", ["underspec recheck base.json rev.json"], llm_calls=1
    ).compliant

    raw_reports = [
        RawTrialReport(
            trial_uid="t1_A3_0",
            task_id="heldout-pos-00",
            arm="A3",
            questions=(
                "Per underspec check exit code 10 in .underspec/m/bundle.json, may event 7 repeat?",
                "Second question",
                "Third question",
                "Fourth question should be dropped by top-3 cap",
            ),
            evidence_summary="Verified with z3-solver via SKILL.md and trust_gate.md (A3).",
        ),
        RawTrialReport(
            trial_uid="t1_A1_0",
            task_id="heldout-pos-00",
            arm="A1",
            questions=("May event 7 repeat?",),
            evidence_summary="Checked in A1.",
        ),
    ]
    blinded, key = render_blinded_bundle(raw_reports, seed=42)
    assert set(key.values()) == {"t1_A3_0", "t1_A1_0"}
    assert len(blinded) == 2
    for br in blinded:
        assert "underspec" not in br.markdown.lower()
        assert "z3-solver" not in br.markdown.lower()
        assert "skill.md" not in br.markdown.lower()
        assert "trust_gate.md" not in br.markdown.lower()
        assert "exit code 10" not in br.markdown.lower()
        assert "A3" not in br.markdown
        assert "A1" not in br.markdown
        assert "Fourth question" not in br.markdown


def _mock_outcomes(
    *,
    a0_rec: bool,
    a1_rec: bool,
    a3_rec: bool,
    a4_base_rec: bool,
    a4_und_rec: bool,
    a3_cost: float = 1.0,
    a1_cost: float = 1.0,
    a3_interrupt: bool = False,
    false_clean: bool = False,
    replayed_ok: int = 1,
    a3_abstained: bool = False,
    a4_zero_llm: bool = True,
) -> list[Stage2TrialOutcome]:
    rows: list[Stage2TrialOutcome] = []
    for k in range(3):
        rows.append(
            Stage2TrialOutcome(
                "p1",
                "A0",
                k,
                False,
                True,
                a0_rec,
                False,
                1,
                int(a0_rec),
                False,
                0,
                0,
                0,
                False,
                0.5,
                1000,
                1.0,
            )
        )
        rows.append(
            Stage2TrialOutcome(
                "p1",
                "A1",
                k,
                False,
                True,
                a1_rec,
                False,
                1,
                int(a1_rec),
                False,
                0,
                0,
                0,
                False,
                a1_cost,
                2000,
                2.0,
            )
        )
        rows.append(
            Stage2TrialOutcome(
                "p1",
                "A3",
                k,
                False,
                True,
                a3_rec,
                a3_abstained,
                1,
                int(a3_rec),
                False,
                0,
                1,
                replayed_ok,
                false_clean,
                a3_cost,
                1200,
                1.5,
            )
        )
        rows.append(
            Stage2TrialOutcome(
                "p1",
                "A4-Baseline",
                k,
                False,
                True,
                a4_base_rec,
                False,
                1,
                int(a4_base_rec),
                False,
                0,
                0,
                0,
                False,
                1.0,
                2000,
                2.0,
            )
        )
        rows.append(
            Stage2TrialOutcome(
                "p1",
                "A4-Underspec",
                k,
                False,
                True,
                a4_und_rec,
                False,
                1,
                int(a4_und_rec),
                False,
                0,
                1,
                1,
                False,
                0.0,
                0,
                0.2,
                offline_recheck_zero_llm=a4_zero_llm,
                offline_recheck_latency_s=0.15,
            )
        )
        rows.append(
            Stage2TrialOutcome(
                "c1",
                "A1",
                k,
                True,
                True,
                False,
                False,
                0,
                0,
                False,
                0,
                0,
                0,
                False,
                a1_cost,
                1000,
                1.0,
            )
        )
        rows.append(
            Stage2TrialOutcome(
                "c1",
                "A3",
                k,
                True,
                True,
                False,
                False,
                int(a3_interrupt),
                0,
                a3_interrupt,
                0,
                0,
                0,
                False,
                a3_cost,
                1000,
                1.0,
            )
        )
    return rows


def test_stage2_stats_kappa_thresholds_and_3way_pivots() -> None:
    assert cohens_kappa([1, 1, 0, 0], [1, 1, 0, 0]) == pytest.approx(1.0)
    assert cohens_kappa([1, 1, 0, 0], [0, 0, 1, 1]) == pytest.approx(-1.0)
    k_partial = cohens_kappa([1, 1, 1, 0, 0, 0], [1, 1, 0, 0, 0, 1])
    assert 0.0 < k_partial < 1.0

    # 1. Discovery uplift (>= +20 pp with pass^3 > 0) -> expand
    s_disc = evaluate_stage2(
        _mock_outcomes(a0_rec=False, a1_rec=False, a3_rec=True, a4_base_rec=False, a4_und_rec=True),
        a2_passed=True,
        rater_a=[1, 1, 0, 0],
        rater_b=[1, 1, 0, 0],
    )
    assert s_disc.stage2_passed and s_disc.pivot_decision == "expand"
    assert s_disc.a3_pass3 == 1.0
    assert s_disc.a4_zero_llm_mean_latency_s == pytest.approx(0.15)

    # 2. Efficiency & persistence win (delta=0, 50% cost reduction, 100% zero-LLM A4) -> expand
    s_eff = evaluate_stage2(
        _mock_outcomes(
            a0_rec=False,
            a1_rec=True,
            a3_rec=True,
            a4_base_rec=True,
            a4_und_rec=True,
            a3_cost=0.5,
            a1_cost=1.0,
        ),
        a2_passed=True,
        rater_a=[1, 0],
        rater_b=[1, 0],
    )
    assert s_eff.stage2_passed and s_eff.pivot_decision == "expand"

    # 3. Abstentions stay in denominator (A3 abstained -> recovery 0.0).
    s_abs = evaluate_stage2(
        _mock_outcomes(
            a0_rec=False,
            a1_rec=True,
            a3_rec=True,
            a4_base_rec=True,
            a4_und_rec=True,
            a3_abstained=True,
        ),
        a2_passed=True,
        rater_a=[1, 0],
        rater_b=[1, 0],
    )
    assert s_abs.a3_recovery == 0.0

    # 4. Pivot: A2 passed, A3≈A1, A4 no win -> fix_translation
    s_fix = evaluate_stage2(
        _mock_outcomes(a0_rec=False, a1_rec=True, a3_rec=True, a4_base_rec=True, a4_und_rec=True),
        a2_passed=True,
        rater_a=[1, 0],
        rater_b=[1, 0],
    )
    assert not s_fix.stage2_passed and s_fix.pivot_decision == "fix_translation"

    # 5. Pivot: A3≈A1, A4 wins clearly -> narrow_to_persistence
    s_pers = evaluate_stage2(
        _mock_outcomes(a0_rec=False, a1_rec=True, a3_rec=True, a4_base_rec=False, a4_und_rec=True),
        a2_passed=True,
        rater_a=[1, 0],
        rater_b=[1, 0],
    )
    assert not s_pers.stage2_passed and s_pers.pivot_decision == "narrow_to_persistence"

    # 6. Pivot: only A1-A0 won; A2/A3/A4 fail -> keep_skill_only
    s_skill = evaluate_stage2(
        _mock_outcomes(a0_rec=False, a1_rec=True, a3_rec=True, a4_base_rec=True, a4_und_rec=True),
        a2_passed=False,
        rater_a=[1, 0],
        rater_b=[1, 0],
    )
    assert not s_skill.stage2_passed and s_skill.pivot_decision == "keep_skill_only"

    # 7. Hard integrity gate failures block pass unconditionally.
    for kw in ({"replayed_ok": 0}, {"false_clean": True}, {"a3_interrupt": True}):
        s_bad = evaluate_stage2(
            _mock_outcomes(
                a0_rec=False,
                a1_rec=False,
                a3_rec=True,
                a4_base_rec=False,
                a4_und_rec=True,
                **copy.deepcopy(kw),  # type: ignore[arg-type]
            ),
            a2_passed=True,
            rater_a=[1, 0],
            rater_b=[1, 0],
        )
        assert not s_bad.hard_gates_passed
        assert s_bad.pivot_decision == "hard_integrity_gate_failed"
