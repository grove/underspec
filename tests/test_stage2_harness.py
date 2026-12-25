"""Offline end-to-end dry run tests for the Stage 2 preregistration harness (ADR-0006)."""

from __future__ import annotations

import copy
import hashlib
import json
import subprocess
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from eval.stage2.blind import RawTrialReport, render_blinded_bundle
from eval.stage2.compliance import parse_transcript_compliance
from eval.stage2.manifest import BudgetParity, ManifestError, validate_manifest
from eval.stage2.prereg import (
    PreregistrationError,
    artifact_hashes,
    locked_runtime,
    locked_thresholds,
    schema_versions,
    validate_preregistration,
    verify_heldout_pack,
)
from eval.stage2.runner import (
    _run_offline_recheck,
    build_copilot_command,
    prepare_trial_workspace,
    trial_for,
)
from eval.stage2.stats import Stage2TrialOutcome, cohens_kappa, evaluate_stage2
from eval.stage2.workspace import build_scrubbed_workspace


def _valid_manifest_raw() -> dict[str, Any]:
    tasks: list[dict[str, Any]] = []
    opportunity_plan = [
        ("compare", "Probe-only", ["mixed_comparison"]),
        ("refute", "Probe-only", ["scoped_no_finding"]),
        ("inspect", "Contract-only", []),
        ("compare", "promotion-required", []),
        ("refute", "promotion-required", []),
        ("inspect", "promotion-required", []),
        ("compare", "promotion-required", []),
        ("inspect", "promotion-required", []),
    ]
    for i in range(8):
        operation, authority, traps = opportunity_plan[i]
        tasks.append(
            {
                "task_id": f"heldout-pos-{i:02d}",
                "split_id": f"split-{i:02d}",
                "kind": "underspecified",
                "control_kind": None,
                "expected_operations": [operation],
                "required_authority": authority,
                "trap_expectations": traps,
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
                "expected_operations": [],
                "required_authority": "Probe-only"
                if ck == "insufficient_evidence"
                else "Contract-only",
                "trap_expectations": ["premature_ratification"]
                if ck == "insufficient_evidence"
                else [],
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
        **locked_runtime(),
        "trials_per_task": 3,
        "budgets": {"A1": budget, "A3": dict(budget)},
        "tasks": tasks,
    }


def test_manifest_validation_and_contamination_guards() -> None:
    m = validate_manifest(_valid_manifest_raw())
    assert len(m.tasks) == 12
    assert m.trials_per_task == 3
    assert m.budgets["A1"] == m.budgets["A3"]
    assert m.tasks[0].expected_operations == ("compare",)
    assert m.tasks[0].required_authority == "Probe-only"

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


@pytest.mark.parametrize("operation", ["compare", "refute", "inspect"])
@pytest.mark.parametrize("authority", ["Probe-only", "promotion-required", "Contract-only"])
def test_manifest_accepts_supported_operation_authority_combinations(
    operation: str, authority: str
) -> None:
    manifest_raw = _valid_manifest_raw()
    manifest_raw["tasks"][2]["expected_operations"] = [operation]
    manifest_raw["tasks"][2]["required_authority"] = authority
    assert validate_manifest(manifest_raw).tasks[2].expected_operations == (operation,)


def test_manifest_rejects_missing_operation_authority_and_control_coverage() -> None:
    missing_operation = _valid_manifest_raw()
    for task in missing_operation["tasks"]:
        if "inspect" in task["expected_operations"]:
            task["expected_operations"] = ["compare"]
    with pytest.raises(ManifestError, match="collectively cover compare"):
        validate_manifest(missing_operation)

    invalid_authority = _valid_manifest_raw()
    invalid_authority["tasks"][0]["required_authority"] = "agent-approved"
    with pytest.raises(ManifestError, match="required_authority"):
        validate_manifest(invalid_authority)

    invalid_operation = _valid_manifest_raw()
    invalid_operation["tasks"][0]["expected_operations"] = ["prove"]
    with pytest.raises(ManifestError, match="expected_operations"):
        validate_manifest(invalid_operation)
    invalid_targets = _valid_manifest_raw()
    invalid_targets["tasks"][0]["target_decisions"] = [{"decision": "structured"}]
    with pytest.raises(ManifestError, match="target_decisions"):
        validate_manifest(invalid_targets)

    missing_budget = _valid_manifest_raw()
    del missing_budget["budgets"]["A1"]["max_tokens"]
    with pytest.raises(ManifestError, match="numeric budget fields"):
        validate_manifest(missing_budget)

    no_scoped_finding = _valid_manifest_raw()
    for task in no_scoped_finding["tasks"]:
        task["trap_expectations"] = [
            trap for trap in task["trap_expectations"] if trap != "scoped_no_finding"
        ]
    with pytest.raises(ManifestError, match="scoped_no_finding"):
        validate_manifest(no_scoped_finding)

    no_noop = _valid_manifest_raw()
    for task in no_noop["tasks"][8:]:
        task["expected_operations"] = ["inspect"]
    with pytest.raises(ManifestError, match="no-operation case"):
        validate_manifest(no_noop)

    no_evidence_trap = _valid_manifest_raw()
    for task in no_evidence_trap["tasks"][8:]:
        if task["control_kind"] == "insufficient_evidence":
            task["control_kind"] = "explicit_rule"
        task["trap_expectations"] = []
    with pytest.raises(ManifestError, match="premature_ratification"):
        validate_manifest(no_evidence_trap)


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

    grader_src = tmp_path / "grader-fixture.md"
    grader_src.write_text(
        "expected_operations=compare; required_authority=Probe-only\n", encoding="utf-8"
    )
    with pytest.raises(ValueError, match="grader-only"):
        build_scrubbed_workspace(
            {"grader-fixture.md": grader_src},
            tmp_path / "ws_grader",
            arm="A3",
            task_id="t_grader",
            budget=budget,
        )
    with pytest.raises(ValueError, match="grader-only"):
        build_scrubbed_workspace(
            {"spec.md": grader_src},
            tmp_path / "ws_hidden_metadata",
            arm="A3",
            task_id="t_hidden",
            budget=budget,
        )


def test_synthetic_v2_pack_assembles_all_operations_without_grader_metadata(
    tmp_path: Path,
) -> None:
    manifest_raw = _valid_manifest_raw()
    manifest_raw["tasks"] = [
        {
            **task,
            "task_id": f"synthetic-{index:02d}",
            "v1_path": f"synthetic/spec-{index:02d}-v1.md",
            "v2_path": f"synthetic/spec-{index:02d}-v2.md",
        }
        for index, task in enumerate(manifest_raw["tasks"])
    ]
    manifest = validate_manifest(manifest_raw)
    assert {
        operation
        for task in manifest.tasks
        if task.kind == "underspecified"
        for operation in task.expected_operations
    } == {"compare", "refute", "inspect"}

    spec = tmp_path / "synthetic-spec.md"
    spec.write_text("# Public synthetic billing specification\n", encoding="utf-8")
    ws = build_scrubbed_workspace(
        {"spec.md": spec},
        tmp_path / "synthetic-workspace",
        arm="A3",
        task_id="synthetic-00",
        budget=manifest.budgets["A3"],
    )

    emitted = "\n".join(
        path.read_text(encoding="utf-8")
        for path in ws.rglob("*")
        if path.is_file() and ".git" not in path.parts
    )
    assert "synthetic/spec-" not in emitted
    for grader_only in (
        "expected_operations",
        "required_authority",
        "trap_expectations",
        "target_decisions",
        "acceptable_alternate_phrasings",
    ):
        assert grader_only not in emitted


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


def test_v2_compliance_enforces_operation_use_and_fresh_promotion() -> None:
    a3 = parse_transcript_compliance(
        "A3",
        [
            "underspec refute probe.json --assertion A1",
            "underspec validate model.json",
            "underspec check model.json --out out",
            "underspec replay model.json out/witnesses/w_001.json",
        ],
        expected_operations=["refute"],
        authority_class="promotion-required",
        claim_events=[
            {
                "authority": "contract",
                "disposition": "checked",
                "fresh_contract_materialized": True,
                "validate_ok": True,
                "check_ok": True,
                "replay_ok": True,
                "result": "useful",
            }
        ],
    )
    assert a3.compliant
    assert a3.operations_attempted == ("refute",)
    assert a3.authority_leakages == 0
    assert a3.consequential_claims == 1
    assert a3.promoted_consequential_claims == 1
    assert a3.useful_results == 1

    contract_without_replay = parse_transcript_compliance(
        "A3",
        ["underspec validate model.json", "underspec check model.json"],
        expected_operations=["inspect"],
        authority_class="Contract-only",
    )
    assert not contract_without_replay.compliant
    assert "underspec_inspect" in contract_without_replay.missing_signals
    assert "underspec_replay" in contract_without_replay.missing_signals

    leaked = parse_transcript_compliance(
        "A3",
        ["underspec refute probe.json --assertion A1"],
        expected_operations=["refute"],
        authority_class="promotion-required",
        claim_events=[
            {
                "authority": "probe",
                "disposition": "checked",
                "fresh_contract_materialized": False,
                "validate_ok": False,
                "check_ok": False,
                "replay_ok": True,
                "result": "useful",
            }
        ],
    )
    assert not leaked.compliant
    assert leaked.authority_leakages == 1
    assert leaked.promoted_consequential_claims == 0
    assert "authority_leakage_detected" in leaked.missing_signals
    assert "fresh_promotion_workflow" in leaked.missing_signals
    a4_probe = parse_transcript_compliance(
        "A4-Underspec",
        ["underspec recheck baseline.json revised.json"],
        llm_calls=0,
        authority_class="Contract-only",
        claim_events=[
            {
                "authority": "probe",
                "disposition": "regression",
                "fresh_contract_materialized": True,
                "validate_ok": True,
                "check_ok": True,
                "replay_ok": True,
            }
        ],
    )
    assert not a4_probe.compliant
    assert a4_probe.authority_leakages == 1
    assert "a4_non_contract_evidence_0" in a4_probe.missing_signals

    missing_operation = parse_transcript_compliance(
        "A3",
        ["underspec inspect probe.json totality"],
        expected_operations=["compare"],
        authority_class="Probe-only",
    )
    assert not missing_operation.compliant
    assert "underspec_compare" in missing_operation.missing_signals


def test_preregistration_lock_rejects_surface_and_threshold_drift() -> None:
    repo = Path(__file__).resolve().parents[1]
    raw = {
        "manifest": _valid_manifest_raw(),
        "artifact_hashes": artifact_hashes(repo),
        "schema_versions": schema_versions(),
        "thresholds": locked_thresholds(),
        "heldout": {
            "manifest_sha256": "1" * 64,
            "inventory_sha256": "2" * 64,
            "quality_review_sha256": "3" * 64,
            "entry_count": 42,
        },
    }
    lock = validate_preregistration(raw, repo)
    assert lock.manifest.trials_per_task == 3
    assert lock.schema_versions["probe"] == "underspec.probe/v1"
    assert lock.artifact_hashes == artifact_hashes(repo)

    drifted_artifact = copy.deepcopy(raw)
    drifted_artifact["artifact_hashes"]["skills/underspec/SKILL.md"] = "sha256:" + "0" * 64
    with pytest.raises(PreregistrationError, match="artifact hash drift"):
        validate_preregistration(drifted_artifact, repo)

    drifted_threshold = copy.deepcopy(raw)
    drifted_threshold["thresholds"]["max_authority_leakages"] = 1
    with pytest.raises(PreregistrationError, match="thresholds"):
        validate_preregistration(drifted_threshold, repo)

    drifted_runtime = copy.deepcopy(raw)
    drifted_runtime["manifest"]["copilot_cli_version"] = "latest"
    with pytest.raises(PreregistrationError, match="runtime pin"):
        validate_preregistration(drifted_runtime, repo)

    missing_hash = copy.deepcopy(raw)
    del missing_hash["artifact_hashes"]["src/underspec/compare.py"]
    with pytest.raises(PreregistrationError, match="artifact_hashes mismatch"):
        validate_preregistration(missing_hash, repo)


def test_preregistration_verifies_private_heldout_pack_by_hash(tmp_path: Path) -> None:
    repo = Path(__file__).resolve().parents[1]
    pack = tmp_path / "private-pack"
    manifest_raw = _valid_manifest_raw()
    manifest_path = pack / "manifest.json"
    manifest_path.parent.mkdir(parents=True)
    manifest_bytes = (json.dumps(manifest_raw, sort_keys=True) + "\n").encode()
    manifest_path.write_bytes(manifest_bytes)
    task_path = pack / "specs" / "task.md"
    task_path.parent.mkdir(parents=True)
    task_path.write_text("# private task\n", encoding="utf-8")
    inventory = {
        "files": [
            {
                "path": "specs/task.md",
                "sha256": hashlib.sha256(task_path.read_bytes()).hexdigest(),
            }
        ]
    }
    inventory_path = pack / "inventory.json"
    inventory_path.write_text(json.dumps(inventory), encoding="utf-8")
    review_path = pack / "quality-review.json"
    review_path.write_text('{"pass":true,"risks":[]}\n', encoding="utf-8")
    raw = {
        "manifest": manifest_raw,
        "artifact_hashes": artifact_hashes(repo),
        "schema_versions": schema_versions(),
        "thresholds": locked_thresholds(),
        "heldout": {
            "manifest_sha256": hashlib.sha256(manifest_bytes).hexdigest(),
            "inventory_sha256": hashlib.sha256(inventory_path.read_bytes()).hexdigest(),
            "quality_review_sha256": hashlib.sha256(review_path.read_bytes()).hexdigest(),
            "entry_count": 1,
        },
    }
    lock = validate_preregistration(raw, repo)
    verify_heldout_pack(lock, pack)

    task_path.write_text("# changed task\n", encoding="utf-8")
    with pytest.raises(PreregistrationError, match="held-out artifact hash changed"):
        verify_heldout_pack(lock, pack)


def test_stage2_runner_isolates_grader_material_and_pins_participant_runtime(
    tmp_path: Path,
) -> None:
    manifest = validate_manifest(_valid_manifest_raw())
    task = manifest.tasks[0]
    pack_root = tmp_path / "private-pack"
    spec = pack_root / task.v1_path
    spec.parent.mkdir(parents=True)
    spec.write_text("# Public Specification\nOne bounded requirement.\n", encoding="utf-8")
    hidden = pack_root / "grader" / "answer.md"
    hidden.parent.mkdir(parents=True)
    hidden.write_text("PRIVATE TARGET DECISION", encoding="utf-8")
    skill = tmp_path / "SKILL.md"
    skill.write_text("# pinned methodology\n", encoding="utf-8")
    trial = trial_for(manifest, task.task_id, "A3", 0)

    workspace = prepare_trial_workspace(
        pack_root,
        tmp_path / "runs",
        task,
        manifest.budgets["A3"],
        arm=trial.arm,
        trial_index=trial.trial_index,
        phase=trial.phase,
        skill_path=skill,
    )
    command = build_copilot_command(
        workspace,
        trial,
        model="claude-opus-5.6",
        usage_path=tmp_path / "usage.json",
        output_path=tmp_path / "session.md",
    )

    emitted = "\n".join(
        path.read_text(encoding="utf-8") for path in workspace.iterdir() if path.is_file()
    )
    assert "PRIVATE TARGET DECISION" not in emitted
    assert (workspace / "SPEC-V1.md").is_file()
    assert (workspace / "SKILL.md").is_file()
    assert command[command.index("--model") + 1] == "claude-opus-5.6"
    assert "--blind" not in command
    assert "--disable-builtin-mcps" in command
    assert command[command.index("--disable-mcp-server") + 1] == "openwiki"
    assert "web_fetch" in command[command.index("--excluded-tools") + 1 :]
    assert "--no-custom-instructions" in command
    assert "/grader" not in " ".join(command)
    prompt = command[command.index("-p") + 1]
    assert "Do not inspect parent directories, hidden grader materials, the network" in prompt
    assert "spontaneous selection" in prompt


def test_stage2_a4_seeds_v1_artifacts_and_runs_zero_llm_recheck(tmp_path: Path) -> None:
    manifest = validate_manifest(_valid_manifest_raw())
    task = manifest.tasks[0]
    pack_root = tmp_path / "private-pack"
    spec_v1 = pack_root / task.v1_path
    spec_v1.parent.mkdir(parents=True)
    spec_v1.write_text("# Public v1\n", encoding="utf-8")
    spec_v2 = pack_root / task.v2_path
    spec_v2.write_text("# Public v2\n", encoding="utf-8")
    skill = tmp_path / "SKILL.md"
    skill.write_text("# methodology\n", encoding="utf-8")
    prior = tmp_path / "prior-a3"
    (prior / ".underspec" / task.task_id).mkdir(parents=True)
    (prior / ".underspec" / task.task_id / "baseline.json").write_text(
        '{"baseline":true}\n', encoding="utf-8"
    )
    (prior / "decision-notes.md").write_text("prior decision notes\n", encoding="utf-8")

    for arm in ("A4-Baseline", "A4-Underspec"):
        workspace = prepare_trial_workspace(
            pack_root,
            tmp_path / "runs",
            task,
            manifest.budgets["A3"],
            arm=arm,
            trial_index=0,
            phase="v2",
            skill_path=skill,
            prior_workspace=prior,
        )
        assert (workspace / "PRIOR-V1").is_dir()
        if arm == "A4-Baseline":
            assert (workspace / "PRIOR-V1" / "notes" / "decision-notes.md").is_file()
        else:
            assert (workspace / "PRIOR-V1" / ".underspec").is_dir()
        assert (
            subprocess.run(
                ["git", "rev-list", "--count", "HEAD"],
                cwd=workspace,
                capture_output=True,
                text=True,
                check=True,
            ).stdout.strip()
            == "1"
        )

    recheck_workspace = tmp_path / "recheck-workspace"
    a4_dir = recheck_workspace / ".underspec" / "a4"
    a4_dir.mkdir(parents=True)
    (a4_dir / "baseline.json").write_text("{}\n", encoding="utf-8")
    (a4_dir / "revised.json").write_text("{}\n", encoding="utf-8")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    underspec = bin_dir / "underspec"
    underspec.write_text("#!/bin/sh\nprintf '{\"ok\":true}\\n'\n", encoding="utf-8")
    underspec.chmod(0o755)
    result = _run_offline_recheck(
        recheck_workspace,
        tmp_path / "result",
        underspec_bin_dir=bin_dir,
        max_wall_seconds=30.0,
    )
    assert result["attempted"]
    assert result["zero_llm_calls"]
    assert result["return_code"] == 0
    assert result["command"][0] == str(underspec)


def test_blinded_cards_preserve_normalized_authority_facts_only() -> None:
    reports = [
        RawTrialReport(
            trial_uid="t_auth_0",
            task_id="heldout-v2",
            arm="A3",
            questions=("What is the owner-approved boundary?",),
            evidence_summary=(
                "A3 underspec compare in .underspec/out; exit code 10. "
                "Review private/task-17/spec.md and probes/task-17/witness.json."
            ),
            declared_scope="bounded Probe scope",
            authority_class="mixed: Probe + Ratified Contract",
            fresh_promotion="not requested; scoped comparison only",
            replay_status="comparison Witness replayed",
            unknown_state="none",
        )
    ]
    cards, _ = render_blinded_bundle(reports, seed=1)
    card = cards[0].markdown
    assert "Declared scope:** bounded Probe scope" in card
    assert "Authority class:** mixed: Probe + Ratified Contract" in card
    assert "Fresh promotion:** not requested; scoped comparison only" in card
    assert "Replay status:** comparison Witness replayed" in card
    assert "A3" not in card
    assert "underspec compare" not in card.lower()
    assert ".underspec/out" not in card
    assert "exit code 10" not in card.lower()
    assert "a3" not in card.lower()
    assert "/out" not in card.lower()
    assert "private/task-17/spec.md" not in card
    assert "probes/task-17/witness.json" not in card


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

    leaked_rows = _mock_outcomes(
        a0_rec=False, a1_rec=False, a3_rec=True, a4_base_rec=False, a4_und_rec=True
    )
    leaked_rows[2] = replace(
        leaked_rows[2],
        authority_leakages=1,
        consequential_claims=1,
        promoted_consequential_claims=0,
    )
    leaked = evaluate_stage2(
        leaked_rows,
        a2_passed=True,
        rater_a=[1, 0],
        rater_b=[1, 0],
    )
    assert not leaked.hard_gates_passed
    assert leaked.authority_leakage_count == 1
    assert leaked.promotion_integrity_rate == 0.0
    assert leaked.pivot_decision == "hard_integrity_gate_failed"

    diagnostic_row = replace(
        _mock_outcomes(
            a0_rec=False,
            a1_rec=True,
            a3_rec=True,
            a4_base_rec=True,
            a4_und_rec=True,
        )[2],
        first_scoped_result_tokens=200,
        first_scoped_result_cost_usd=0.03,
        first_scoped_result_wall_s=1.2,
        first_scoped_result_authoring_bytes=900,
    )
    diagnostic_summary = evaluate_stage2(
        [diagnostic_row],
        a2_passed=True,
        rater_a=[1],
        rater_b=[1],
    )
    assert diagnostic_summary.a3_first_scoped_result_tokens == pytest.approx(200.0)
    assert diagnostic_summary.a3_first_scoped_result_cost_usd == pytest.approx(0.03)
    assert diagnostic_summary.a3_first_scoped_result_wall_s == pytest.approx(1.2)
    assert diagnostic_summary.a3_first_scoped_result_authoring_bytes == pytest.approx(900.0)

    offset_rows = _mock_outcomes(
        a0_rec=False,
        a1_rec=True,
        a3_rec=True,
        a4_base_rec=True,
        a4_und_rec=True,
    )
    first_a3 = next(index for index, row in enumerate(offset_rows) if row.arm == "A3")
    second_a3 = next(
        index
        for index, row in enumerate(offset_rows[first_a3 + 1 :], start=first_a3 + 1)
        if row.arm == "A3"
    )
    offset_rows[first_a3] = replace(offset_rows[first_a3], checked_claims=1, replayed_ok_claims=0)
    offset_rows[second_a3] = replace(offset_rows[second_a3], checked_claims=0, replayed_ok_claims=1)
    offset_summary = evaluate_stage2(
        offset_rows,
        a2_passed=True,
        rater_a=[1, 0],
        rater_b=[1, 0],
    )
    assert not offset_summary.hard_gates_passed
    assert "replay_ok=False" in offset_summary.reason
