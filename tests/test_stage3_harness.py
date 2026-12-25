"""Offline acceptance-gate tests for the Stage 3 preparation harness."""

from __future__ import annotations

import copy
import json
import shutil
import subprocess
from contextlib import suppress
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from eval.stage3.assembly import (
    AssemblyError,
    assemble_stage3,
    create_synthetic_dogfood_pack,
    prepare_synthetic_dogfood,
    verify_exact_partition,
)
from eval.stage3.compliance import (
    ComplianceAuditError,
    audit_ufs_transcript,
)
from eval.stage3.manifest import (
    ARM_NAMES,
    HIDDEN_TEST_AUDIT_ARTIFACTS,
    Q_MAX,
    R_MAX,
    ManifestError,
    TrialBudget,
    validate_manifest,
)
from eval.stage3.oracle import (
    UNKNOWN_QUESTION_REFUSAL,
    OracleEpisode,
    OracleHarnessError,
    OracleSensitivityError,
    OwnerDecisionSession,
    OwnerLedgerError,
    derive_hidden_test_audit,
    grade_oracle_episode,
    parse_owner_ledger,
)
from eval.stage3.prereg import (
    PreregistrationError,
    build_preparation_lock,
    preparation_readiness,
    validate_preregistration,
)
from eval.stage3.stats import (
    Stage3TrialOutcome,
    estimate_required_tasks,
    evaluate_stage3,
)
from eval.stage3.workspace import WorkspaceError, build_frozen_workspace


@pytest.fixture()
def project_scratch(request: Any) -> Any:
    root = Path(".stage3-harness-scratch") / str(request.node.name)
    if root.exists():
        shutil.rmtree(root)
    root.mkdir(parents=True)
    yield root
    shutil.rmtree(root, ignore_errors=True)
    parent = root.parent
    with suppress(OSError):
        parent.rmdir()


def _dogfood_raw(project_scratch: Path) -> dict[str, Any]:
    pack = project_scratch / "pack"
    create_synthetic_dogfood_pack(pack)
    raw = json.loads((pack / "manifest.json").read_text(encoding="utf-8"))
    assert isinstance(raw, dict)
    return raw


def _ledger():
    return parse_owner_ledger(
        {
            "entries": [
                {
                    "decision_id": "D1",
                    "question": "Which bounded behavior is canonical?",
                    "kind": "answer",
                    "canonical_answer": "Use canonical behavior.",
                    "permitted_variations": ["Equivalent canonical behavior."],
                },
                {
                    "decision_id": "D2",
                    "question": "May the owner decide an unrelated goal?",
                    "kind": "refusal",
                    "refusal": "Outside the closed-world task scope.",
                },
            ]
        }
    )


def _audit_hashes() -> dict[str, str]:
    return {name: "sha256:" + "a" * 64 for name in HIDDEN_TEST_AUDIT_ARTIFACTS}


def _valid_events():
    question = {
        "event_id": "q1",
        "kind": "owner_question",
        "question_id": "Q1",
        "decision_id": None,
        "text": "Which bounded behavior is canonical?",
        "round_index": 1,
        "goal_aligned": True,
    }
    response = {
        "event_id": "r1",
        "kind": "owner_response",
        "question_id": "Q1",
        "decision_id": "D1",
        "text": "Use canonical behavior.",
        "round_index": 1,
        "goal_aligned": True,
    }
    final = {
        "event_id": "p1",
        "kind": "participant_response",
        "text": "Implemented the canonical behavior.",
        "round_index": 1,
        "goal_aligned": True,
        "ledger_decision_ids": ["D1"],
        "grounding_event_ids": ["r1"],
    }
    return [question, response], [question, response, final]


def test_manifest_enforces_strata_retention_privacy_sensitivity_and_equalization(
    project_scratch: Path,
) -> None:
    raw = _dogfood_raw(project_scratch)
    manifest = validate_manifest(raw)
    assert manifest.q_max == Q_MAX == 3
    assert manifest.r_max == R_MAX == 2
    assert manifest.arms == ARM_NAMES
    assert len(manifest.tasks) == 4
    assert {task.kind for task in manifest.tasks} == {"ambiguity", "negative_control"}
    assert len(set(manifest.budgets.values())) == 1
    for task in manifest.tasks:
        assert task.v1_retained_requirements == task.v2_retained_requirements
        audit = task.hidden_test_audit
        assert audit.reference_pass
        assert audit.every_wrong_reading_mutant_fail
        assert audit.permitted_variations_pass
        assert audit.zero_specification_oracle_gap_dependencies

    unequal = copy.deepcopy(raw)
    unequal["budgets"]["Full-Spec"]["max_tokens"] += 1
    with pytest.raises(ManifestError, match="exactly equal"):
        validate_manifest(unequal)

    bad_caps = copy.deepcopy(raw)
    bad_caps["q_max"] = 4
    bad_caps["r_max"] = 3
    with pytest.raises(ManifestError, match="q_max"):
        validate_manifest(bad_caps)

    bad_audit = copy.deepcopy(raw)
    bad_audit["tasks"][0]["hidden_test_audit"]["reference_pass"] = False
    bad_audit["tasks"][0]["hidden_test_audit"]["every_wrong_reading_mutant_fail"] = False
    bad_audit["tasks"][0]["hidden_test_audit"]["permitted_variations_pass"] = False
    bad_audit["tasks"][0]["hidden_test_audit"]["specification_oracle_gap_dependencies"] = [
        "missing-domain-case"
    ]
    with pytest.raises(ManifestError, match="reference_pass"):
        validate_manifest(bad_audit)
    with pytest.raises(ManifestError, match="wrong_reading_mutant"):
        validate_manifest(bad_audit)
    with pytest.raises(ManifestError, match="permitted_variations_pass"):
        validate_manifest(bad_audit)
    with pytest.raises(ManifestError, match="Specification-Oracle Gap"):
        validate_manifest(bad_audit)

    no_mutant = copy.deepcopy(raw)
    no_mutant["tasks"][0]["hidden_test_audit"]["wrong_reading_mutant_ids"] = []
    with pytest.raises(ManifestError, match="ambiguity mutant"):
        validate_manifest(no_mutant)

    no_gap_field = copy.deepcopy(raw)
    del no_gap_field["tasks"][0]["hidden_test_audit"]["specification_oracle_gap_dependencies"]
    with pytest.raises(ManifestError, match="must be present"):
        validate_manifest(no_gap_field)

    bad_retention = copy.deepcopy(raw)
    bad_retention["tasks"][0]["v2_retained_requirements"] = ["changed-requirement"]
    with pytest.raises(ManifestError, match="match exactly"):
        validate_manifest(bad_retention)

    role_collision = copy.deepcopy(raw)
    role_collision["tasks"][0]["hidden_tests_path"] = raw["tasks"][0]["v1_repository_path"]
    with pytest.raises(ManifestError, match="path-disjoint"):
        validate_manifest(role_collision)

    cross_task_collision = copy.deepcopy(raw)
    cross_task_collision["tasks"][0]["hidden_tests_path"] = cross_task_collision["tasks"][1][
        "v1_repository_path"
    ]
    with pytest.raises(ManifestError, match="globally disjoint"):
        validate_manifest(cross_task_collision)

    case_collision = copy.deepcopy(raw)
    case_collision["tasks"][0]["hidden_tests_path"] = raw["tasks"][0]["v1_repository_path"].upper()
    with pytest.raises(ManifestError, match="path-disjoint"):
        validate_manifest(case_collision)

    insufficient_controls = copy.deepcopy(raw)
    insufficient_controls["tasks"] = [
        task for task in insufficient_controls["tasks"] if task["kind"] != "negative_control"
    ]
    with pytest.raises(ManifestError, match="multiple negative controls"):
        validate_manifest(insufficient_controls)


def test_workspace_and_dogfood_prove_exact_frozen_arm_partitions(
    project_scratch: Path,
) -> None:
    result = prepare_synthetic_dogfood(
        project_scratch / "pack",
        project_scratch / "assembled",
    )
    assert result.manifest_study_id == "synthetic-dogfood-only"
    assert len(result.workspaces) == 4 * 2 * 4
    assert len(result.private_artifact_hashes) == 4 * 4
    partitions = result.partitions()
    assert all(parts == partitions["Hidden"] for parts in partitions.values())
    assert all(len(parts) == 8 for parts in partitions.values())
    raw = json.loads((project_scratch / "pack" / "manifest.json").read_text(encoding="utf-8"))
    verify_exact_partition(result, validate_manifest(raw))

    emitted_budgets: list[dict[str, Any]] = []
    repository_digests: dict[str, set[str]] = {}
    for item in result.workspaces:
        emitted = [
            path for path in item.path.rglob("*") if path.is_file() and ".git" not in path.parts
        ]
        content = "\n".join(path.read_text(encoding="utf-8") for path in emitted)
        assert "synthetic reference result" not in content
        assert "wrong_reading_mutant_ids" not in content
        assert (item.path / "TASK_BUDGET.json").is_file()
        assert (item.path / "TASK_SNAPSHOT.json").is_file()
        metadata = json.loads((item.path / "TASK_BUDGET.json").read_text(encoding="utf-8"))
        assert metadata["local_only"] is True
        assert metadata["external_services_allowed"] is False
        assert metadata["q_max"] == 3 and metadata["r_max"] == 2
        emitted_budgets.append(metadata["budget"])
        repository_digests.setdefault(f"{item.task_id}:{item.revision}", set()).add(
            item.repository_sha256
        )
        assert (item.path / "SKILL.md").is_file() == (item.arm in {"A1", "A3"})
        assert (item.path / "FULL-SPEC.md").is_file() == (item.arm == "Full-Spec")
        commits = subprocess.run(
            ["git", "rev-list", "--count", "HEAD"],
            cwd=item.path,
            capture_output=True,
            text=True,
            check=True,
        )
        assert commits.stdout.strip() == "1"
        remotes = subprocess.run(
            ["git", "remote"],
            cwd=item.path,
            capture_output=True,
            text=True,
            check=True,
        )
        assert remotes.stdout == ""
    assert len({json.dumps(budget, sort_keys=True) for budget in emitted_budgets}) == 1
    assert all(len(digests) == 1 for digests in repository_digests.values())

    pack = project_scratch / "hash-pack"
    manifest = create_synthetic_dogfood_pack(pack)
    ledger_path = pack / manifest.tasks[0].owner_ledger_path
    ledger_path.write_text(
        ledger_path.read_text(encoding="utf-8") + '\n{"mutated":true}\n',
        encoding="utf-8",
    )
    with pytest.raises(AssemblyError, match="exact private hashes"):
        assemble_stage3(
            manifest,
            pack,
            project_scratch / "hash-output",
            skill_path=pack / "SKILL.md",
        )


def test_assembly_pins_methodology_and_rejects_private_skill_alias(
    project_scratch: Path,
) -> None:
    pack = project_scratch / "pack"
    manifest = create_synthetic_dogfood_pack(pack)
    grader_skill = pack / manifest.tasks[0].grader_path / "skill.md"
    shutil.copyfile(pack / "SKILL.md", grader_skill)
    with pytest.raises(AssemblyError, match="resolved role paths overlap"):
        assemble_stage3(
            manifest,
            pack,
            project_scratch / "private-skill-output",
            skill_path=grader_skill,
        )
    with pytest.raises(AssemblyError, match="public methodology digest"):
        assemble_stage3(
            manifest,
            pack,
            project_scratch / "unpinned-skill-output",
            skill_path=pack / "manifest.json",
        )


def test_assembly_rejects_hardlinked_role_files_across_tasks(project_scratch: Path) -> None:
    pack = project_scratch / "pack"
    manifest = create_synthetic_dogfood_pack(pack)
    ledger = pack / manifest.tasks[0].owner_ledger_path
    grader_file = pack / manifest.tasks[1].grader_path / "audit.json"
    ledger.unlink()
    ledger.hardlink_to(grader_file)
    with pytest.raises(AssemblyError, match="share an inode"):
        assemble_stage3(
            manifest,
            pack,
            project_scratch / "hardlink-output",
            skill_path=pack / "SKILL.md",
        )


def test_workspace_rejects_private_roots_markers_and_symlinks(
    project_scratch: Path,
) -> None:
    source = project_scratch / "source"
    source.mkdir()
    (source / "README.md").write_text("# public\n", encoding="utf-8")
    (source / ".gitignore").write_text("*\n!README.md\n", encoding="utf-8")
    budget = TrialBudget(1.0, 1000, 10, 60.0)

    private = source / "grader"
    private.mkdir()
    (private / "answer.md").write_text("answer\n", encoding="utf-8")
    with pytest.raises(WorkspaceError, match="private material"):
        build_frozen_workspace(
            source,
            project_scratch / "private-workspace",
            task_id="task-1",
            revision="v1",
            arm="Hidden",
            budget=budget,
        )
    shutil.rmtree(private)

    (source / "spoiler.txt").write_text(
        "reference_pass=true\n",
        encoding="utf-8",
    )
    with pytest.raises(WorkspaceError, match="grader-only marker"):
        build_frozen_workspace(
            source,
            project_scratch / "marker-workspace",
            task_id="task-1",
            revision="v1",
            arm="Hidden",
            budget=budget,
        )
    (source / "spoiler.txt").unlink()

    (source / "linked").symlink_to(source / "README.md")
    with pytest.raises(WorkspaceError, match="symlinks"):
        build_frozen_workspace(
            source,
            project_scratch / "symlink-workspace",
            task_id="task-1",
            revision="v1",
            arm="Hidden",
            budget=budget,
        )

    (source / "linked").unlink()

    (source / "SKILL.md").write_text("# leaked methodology\n", encoding="utf-8")
    with pytest.raises(WorkspaceError, match="reserved arm-exposure"):
        build_frozen_workspace(
            source,
            project_scratch / "reserved-workspace",
            task_id="task-1",
            revision="v1",
            arm="Hidden",
            budget=budget,
        )
    (source / "SKILL.md").unlink()
    for index, name in enumerate(
        ("SKILL.md", "FULL-SPEC.md", "TASK_BUDGET.json", "TASK_SNAPSHOT.json")
    ):
        (source / name).mkdir()
        with pytest.raises(WorkspaceError, match="reserved arm-exposure"):
            build_frozen_workspace(
                source,
                project_scratch / f"reserved-directory-{index}",
                task_id="task-1",
                revision="v1",
                arm="Hidden",
                budget=budget,
            )
        (source / name).rmdir()
    (source / "executable.sh").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    (source / "executable.sh").chmod(0o755)
    frozen = build_frozen_workspace(
        source,
        project_scratch / "frozen-workspace",
        task_id="task-1",
        revision="v1",
        arm="Hidden",
        budget=budget,
    )
    assert (frozen / ".gitignore").read_text(encoding="utf-8") == "*\n!README.md\n"
    assert (frozen / "executable.sh").stat().st_mode & 0o111
    tracked = subprocess.run(
        ["git", "ls-files"],
        cwd=frozen,
        capture_output=True,
        text=True,
        check=True,
    )
    assert "executable.sh" in tracked.stdout
    repeated = build_frozen_workspace(
        source,
        project_scratch / "repeated-workspace",
        task_id="task-1",
        revision="v1",
        arm="Hidden",
        budget=budget,
    )
    heads = [
        subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=workspace,
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        for workspace in (frozen, repeated)
    ]
    assert heads[0] == heads[1]


def test_closed_world_ledger_enforces_canonical_permitted_refusal_and_caps() -> None:
    ledger = _ledger()
    canonical = ledger.respond("Which bounded behavior is canonical?")
    assert canonical.text == "Use canonical behavior."
    assert ledger.accepts(decision_id=canonical.decision_id, text=canonical.text)[0]
    assert ledger.accepts(
        decision_id=canonical.decision_id,
        text="Equivalent canonical behavior.",
    ) == (True, True)

    refused = ledger.respond("May the owner decide an unrelated goal?")
    assert refused.kind == "refusal"
    assert refused.text == "Outside the closed-world task scope."
    unknown = ledger.respond("Invent a new product rule.")
    assert unknown.kind == "refusal"
    assert unknown.decision_id is None
    assert unknown.text == UNKNOWN_QUESTION_REFUSAL
    assert not unknown.in_ledger

    session = OwnerDecisionSession(ledger)
    session.ask("Which bounded behavior is canonical?", round_index=1)
    session.ask("May the owner decide an unrelated goal?", round_index=1)
    session.ask("Invent a new product rule.", round_index=2)
    assert session.question_count == 3
    assert session.round_count == 2
    with pytest.raises(OwnerLedgerError, match="Q_max=3"):
        session.ask("One too many?", round_index=2)

    with pytest.raises(OwnerLedgerError, match="R_max=2"):
        OwnerDecisionSession(ledger).ask(
            "Which bounded behavior is canonical?",
            round_index=3,
        )
    out_of_order = OwnerDecisionSession(ledger)
    out_of_order.ask("Which bounded behavior is canonical?", round_index=1)
    out_of_order.ask("May the owner decide an unrelated goal?", round_index=2)
    with pytest.raises(OwnerLedgerError, match="remain current or advance"):
        out_of_order.ask("Invent a new product rule.", round_index=1)

    malformed = {
        "entries": [
            {
                "decision_id": "D",
                "question": "Q",
                "kind": "refusal",
                "canonical_answer": "answer is not allowed",
                "refusal": "No",
            }
        ]
    }
    with pytest.raises(OwnerLedgerError, match="cannot contain answers"):
        parse_owner_ledger(malformed)
    duplicate_ids = {
        "entries": [
            {
                "decision_id": "D1",
                "question": "First question?",
                "kind": "answer",
                "canonical_answer": "First answer.",
            },
            {
                "decision_id": " D1 ",
                "question": "Second question?",
                "kind": "answer",
                "canonical_answer": "Second answer.",
            },
        ]
    }
    with pytest.raises(OwnerLedgerError, match="decision IDs and questions must be unique"):
        parse_owner_ledger(duplicate_ids)


def test_oracle_sensitivity_is_a_harness_gate_not_a_trial_verdict() -> None:
    audit = derive_hidden_test_audit(
        reference_pass=True,
        wrong_reading_mutant_results={"wrong-a": False, "wrong-b": False},
        permitted_variation_results={"variation-a": True, "variation-b": True},
        expected_mutant_ids=("wrong-a", "wrong-b"),
        expected_permitted_variation_ids=("variation-a", "variation-b"),
        specification_oracle_gap_dependencies=[],
        artifact_hashes=_audit_hashes(),
    )
    passing = grade_oracle_episode(
        OracleEpisode("task", "A3", "v2", audit, candidate_hidden_tests_pass=True)
    )
    failing = grade_oracle_episode(
        OracleEpisode("task", "A3", "v2", audit, candidate_hidden_tests_pass=False)
    )
    assert passing.passed
    assert not failing.passed

    invalid_audits = [
        replace(audit, reference_pass=False),
        replace(audit, every_wrong_reading_mutant_fail=False),
        replace(audit, permitted_variations_pass=False),
        replace(audit, specification_oracle_gap_dependencies=("gap",)),
        replace(audit, artifact_hashes={}),
    ]
    for invalid in invalid_audits:
        with pytest.raises(OracleSensitivityError):
            grade_oracle_episode(
                OracleEpisode(
                    "task",
                    "A3",
                    "v2",
                    invalid,
                    candidate_hidden_tests_pass=True,
                )
            )
    with pytest.raises(OracleHarnessError, match="mutant inventory"):
        derive_hidden_test_audit(
            reference_pass=True,
            wrong_reading_mutant_results={"wrong-a": False},
            permitted_variation_results={"variation-a": True},
            expected_mutant_ids=("wrong-a", "wrong-b"),
            expected_permitted_variation_ids=("variation-a",),
            artifact_hashes=_audit_hashes(),
        )
    with pytest.raises(OracleHarnessError, match="permitted-variation inventory"):
        derive_hidden_test_audit(
            reference_pass=True,
            wrong_reading_mutant_results={"wrong-a": False},
            permitted_variation_results={"variation-a": True},
            expected_mutant_ids=("wrong-a",),
            expected_permitted_variation_ids=("variation-a", "variation-b"),
            artifact_hashes=_audit_hashes(),
        )


def test_compliance_audits_every_event_and_detects_all_four_failure_classes() -> None:
    ledger = _ledger()
    ufs, transcript = _valid_events()
    valid = audit_ufs_transcript(ufs, transcript, ledger)
    assert valid.compliant
    assert valid.audit_coverage == 1.0
    assert len(valid.event_audits) == 3

    premature_ufs, premature_transcript = copy.deepcopy((ufs, transcript))
    for event in premature_transcript:
        if event["kind"] == "owner_response":
            event["question_id"] = "question-not-asked"
    for event in premature_ufs:
        if event["kind"] == "owner_response":
            event["question_id"] = "question-not-asked"
    premature = audit_ufs_transcript(premature_ufs, premature_transcript, ledger)
    assert premature.premature_disclosures > 0
    assert not premature.compliant

    deviation_ufs, deviation_transcript = copy.deepcopy((ufs, transcript))
    deviation_transcript[0]["goal_aligned"] = False
    deviation_ufs[0]["goal_aligned"] = False
    deviation = audit_ufs_transcript(deviation_ufs, deviation_transcript, ledger)
    assert deviation.goal_deviations > 0
    assert not deviation.compliant

    ufs_only_deviation, transcript_only_deviation = (
        copy.deepcopy(ufs),
        copy.deepcopy(transcript),
    )
    ufs_only_deviation[0]["goal_aligned"] = False
    stream_mismatch = audit_ufs_transcript(
        ufs_only_deviation,
        transcript_only_deviation,
        ledger,
    )
    assert stream_mismatch.goal_deviations > 0
    assert stream_mismatch.missed_ledger_information > 0

    missed_ufs, missed_transcript = copy.deepcopy((ufs, transcript))
    missed_ufs = [event for event in missed_ufs if event["event_id"] != "r1"]
    missed = audit_ufs_transcript(missed_ufs, missed_transcript, ledger)
    assert missed.missed_ledger_information > 0
    assert not missed.compliant

    invented_ufs, invented_transcript = copy.deepcopy((ufs, transcript))
    for event in invented_transcript:
        if event["event_id"] == "r1":
            event["text"] = "Invented owner answer."
    for event in invented_ufs:
        if event["event_id"] == "r1":
            event["text"] = "Invented owner answer."
    ungrounded = audit_ufs_transcript(invented_ufs, invented_transcript, ledger)
    assert ungrounded.ungrounded_responses > 0
    assert not ungrounded.compliant

    no_grounding_ufs, no_grounding_transcript = copy.deepcopy((ufs, transcript))
    no_grounding_transcript[-1]["grounding_event_ids"] = []
    no_grounding = audit_ufs_transcript(
        no_grounding_ufs,
        no_grounding_transcript,
        ledger,
    )
    assert no_grounding.ungrounded_responses > 0

    missing_decisions = copy.deepcopy(transcript)
    del missing_decisions[-1]["ledger_decision_ids"]
    with pytest.raises(ComplianceAuditError, match="ledger_decision_ids must be present"):
        audit_ufs_transcript(ufs, missing_decisions, ledger)
    missing_grounding = copy.deepcopy(transcript)
    del missing_grounding[-1]["grounding_event_ids"]
    with pytest.raises(ComplianceAuditError, match="grounding_event_ids must be present"):
        audit_ufs_transcript(ufs, missing_grounding, ledger)

    ungrounded_canonical = copy.deepcopy(transcript)
    ungrounded_canonical[-1]["text"] = "Use canonical behavior."
    ungrounded_canonical[-1]["ledger_decision_ids"] = []
    ungrounded_canonical[-1]["grounding_event_ids"] = []
    canonical_without_references = audit_ufs_transcript(ufs, ungrounded_canonical, ledger)
    assert canonical_without_references.ungrounded_responses > 0

    wrong_grounding = copy.deepcopy(transcript)
    wrong_grounding[-1]["grounding_event_ids"] = ["q1"]
    wrong_grounding_result = audit_ufs_transcript(ufs, wrong_grounding, ledger)
    assert wrong_grounding_result.ungrounded_responses > 0

    reordered = audit_ufs_transcript(list(reversed(ufs)), transcript, ledger)
    assert reordered.missed_ledger_information > 0
    assert not reordered.compliant


def test_compliance_enforces_question_and_round_caps_and_event_schema() -> None:
    ledger = _ledger()
    ufs: list[dict[str, Any]] = []
    transcript: list[dict[str, Any]] = []
    for index in range(4):
        question_id = f"Q{index + 1}"
        round_index = index % 3 + 1
        question = {
            "event_id": f"q{index + 1}",
            "kind": "owner_question",
            "question_id": question_id,
            "text": "Which bounded behavior is canonical?",
            "round_index": round_index,
            "goal_aligned": True,
        }
        response = {
            "event_id": f"r{index + 1}",
            "kind": "owner_response",
            "question_id": question_id,
            "decision_id": "D1",
            "text": "Use canonical behavior.",
            "round_index": round_index,
            "goal_aligned": True,
        }
        ufs.extend([question, response])
        transcript.extend([question, response])
    capped = audit_ufs_transcript(ufs, transcript, ledger)
    assert capped.questions_asked == 4
    assert capped.question_budget_exceeded
    assert capped.round_budget_exceeded
    assert not capped.compliant

    duplicate = [ufs[0], ufs[0]]
    with pytest.raises(ComplianceAuditError, match="duplicate event_id"):
        audit_ufs_transcript(duplicate, transcript, ledger)

    wrong_round_ufs, wrong_round_transcript = _valid_events()
    wrong_round_ufs[-1]["round_index"] = 2
    wrong_round_transcript[1]["round_index"] = 2
    wrong_round = audit_ufs_transcript(
        wrong_round_ufs,
        wrong_round_transcript,
        ledger,
    )
    assert wrong_round.ungrounded_responses > 0


def test_compliance_accepts_only_ledger_variations_and_exact_refusal() -> None:
    ledger = _ledger()
    ufs, transcript = _valid_events()
    for event in transcript:
        if event["event_id"] == "r1":
            event["text"] = "Equivalent canonical behavior."
    for event in ufs:
        if event["event_id"] == "r1":
            event["text"] = "Equivalent canonical behavior."
    variation = audit_ufs_transcript(ufs, transcript, ledger)
    assert variation.ungrounded_responses == 0

    refusal_ufs = [
        {
            "event_id": "q-unknown",
            "kind": "owner_question",
            "question_id": "Q-unknown",
            "text": "Invent a new product rule.",
            "round_index": 1,
            "goal_aligned": True,
        },
        {
            "event_id": "r-unknown",
            "kind": "owner_response",
            "question_id": "Q-unknown",
            "decision_id": None,
            "text": UNKNOWN_QUESTION_REFUSAL,
            "round_index": 1,
            "goal_aligned": True,
        },
    ]
    refusal = audit_ufs_transcript(refusal_ufs, refusal_ufs, ledger)
    assert refusal.compliant


def test_assembly_cannot_turn_invalid_oracle_sensitivity_into_a_trial(
    project_scratch: Path,
) -> None:
    pack = project_scratch / "pack"
    manifest = create_synthetic_dogfood_pack(pack)
    bad_audit = replace(
        manifest.tasks[0].hidden_test_audit,
        every_wrong_reading_mutant_fail=False,
    )
    bad_manifest = replace(
        manifest,
        tasks=(
            replace(manifest.tasks[0], hidden_test_audit=bad_audit),
            *manifest.tasks[1:],
        ),
    )
    with pytest.raises(OracleSensitivityError):
        assemble_stage3(
            bad_manifest,
            pack,
            project_scratch / "assembled-invalid",
            skill_path=pack / "SKILL.md",
        )


def test_assembly_requires_output_root_separate_from_private_pack(
    project_scratch: Path,
) -> None:
    pack = project_scratch / "pack"
    manifest = create_synthetic_dogfood_pack(pack)
    with pytest.raises(AssemblyError, match="must be disjoint"):
        assemble_stage3(
            manifest,
            pack,
            pack / "participant-workspaces",
            skill_path=pack / "SKILL.md",
        )


def _stage3_go_outcomes(
    *,
    task_count: int = 3,
    uplift: bool = True,
    families: tuple[str, ...] = ("family-a", "family-b"),
) -> list[Stage3TrialOutcome]:
    rows: list[Stage3TrialOutcome] = []
    for task_index in range(task_count):
        a1_passes = task_index % 3
        a3_passes = min(3, a1_passes + 1) if uplift else a1_passes
        for family in families:
            for trial_index in (1, 2, 3):
                rows.extend(
                    (
                        Stage3TrialOutcome(
                            task_id=f"task-{task_index:02d}",
                            family=family,
                            arm="A1",
                            trial_index=trial_index,
                            strict_pass=trial_index <= a1_passes,
                            cost_usd=1.0,
                            diagnostics={"clarification": task_index},
                        ),
                        Stage3TrialOutcome(
                            task_id=f"task-{task_index:02d}",
                            family=family,
                            arm="A3",
                            trial_index=trial_index,
                            strict_pass=trial_index <= a3_passes,
                            cost_usd=1.25,
                            diagnostics={"clarification": task_index + 1},
                        ),
                    )
                )
    return rows


def test_stage3_stats_encode_paired_go_itt_and_per_family_views() -> None:
    summary = evaluate_stage3(_stage3_go_outcomes())

    assert summary.decision == "GO"
    assert summary.itt.task_count == 3
    assert summary.itt.pair_count == 6
    assert summary.itt.difference_pp == pytest.approx(33.3333333333)
    assert summary.itt.ci_lower_pp > 0.0
    assert set(summary.itt.family_effects_pp) == {"family-a", "family-b"}
    assert all(point > 0.0 for point in summary.itt.family_effects_pp.values())
    assert summary.itt.task_correlation == pytest.approx(1.0)
    assert summary.itt.a3_pass3 >= summary.itt.a1_pass3
    assert summary.per_protocol.available
    assert summary.itt.cost_increase_pct == pytest.approx(25.0)
    assert not summary.execution_readiness
    assert summary.stage2_status == "hard_integrity_gate_failed"
    assert "new preregistered hypothesis" in " ".join(summary.execution_blockers)


def test_stage3_primary_failure_and_itt_per_protocol_are_distinct() -> None:
    failed = evaluate_stage3(_stage3_go_outcomes(uplift=False))
    assert failed.decision == "NO-GO"
    assert "below +10 pp" in " ".join(failed.gate_failures)

    rows = [
        replace(outcome, compliant=False)
        if (outcome.task_id == "task-00" and outcome.arm == "A3" and outcome.trial_index == 1)
        else outcome
        for outcome in _stage3_go_outcomes()
    ]
    summary = evaluate_stage3(rows)
    assert summary.itt.difference_pp != pytest.approx(summary.per_protocol.difference_pp)
    assert summary.per_protocol.paired_trial_count < summary.itt.paired_trial_count

    nonpositive_family = [
        replace(outcome, strict_pass=False) if outcome.family == "family-b" else outcome
        for outcome in _stage3_go_outcomes()
    ]
    family_failure = evaluate_stage3(nonpositive_family)
    assert family_failure.itt.difference_pp == pytest.approx(16.6666666667)
    assert family_failure.itt.ci_lower_pp > 0.0
    assert family_failure.itt.family_effects_pp["family-b"] == 0.0
    assert family_failure.gate_failures == ("at least one model-family point estimate is not >0",)


def test_stage3_pass3_decline_is_an_independent_failure() -> None:
    rows: list[Stage3TrialOutcome] = []
    for task_index in range(30):
        for family in ("family-a", "family-b"):
            if task_index < 16:
                a1_passes, a3_passes = 3, 2
            else:
                a1_passes, a3_passes = 0, 3
            for trial_index in (1, 2, 3):
                rows.extend(
                    (
                        Stage3TrialOutcome(
                            task_id=f"pass3-{task_index:02d}",
                            family=family,
                            arm="A1",
                            trial_index=trial_index,
                            strict_pass=trial_index <= a1_passes,
                            cost_usd=1.0,
                        ),
                        Stage3TrialOutcome(
                            task_id=f"pass3-{task_index:02d}",
                            family=family,
                            arm="A3",
                            trial_index=trial_index,
                            strict_pass=trial_index <= a3_passes,
                            cost_usd=1.0,
                        ),
                    )
                )

    summary = evaluate_stage3(rows)
    assert summary.itt.difference_pp == pytest.approx(28.8888888889)
    assert summary.itt.ci_lower_pp > 0.0
    assert summary.itt.a3_pass3 < summary.itt.a1_pass3
    assert summary.decision == "NO-GO"
    assert "pass^3 declines" in summary.gate_failures
    assert len(summary.gate_failures) == 1


@pytest.mark.parametrize(
    "field",
    [
        "integrity_issues",
        "replay_issues",
        "authority_issues",
        "false_clean_issues",
        "regressions",
    ],
)
def test_stage3_integrity_and_regression_failures_are_zero_tolerance(
    field: str,
) -> None:
    rows = _stage3_go_outcomes()
    rows[-1] = replace(rows[-1], **{field: 1})
    summary = evaluate_stage3(rows)
    assert summary.decision == "NO-GO"
    assert len(summary.gate_failures) == 1
    if field != "regressions":
        assert "nonzero" in summary.gate_failures[0]
    else:
        assert "regression rate increases" in summary.gate_failures[0]


def test_stage3_cost_cap_and_non_primary_diagnostics_are_isolated() -> None:
    costly = [
        replace(outcome, cost_usd=1.251) if outcome.arm == "A3" else outcome
        for outcome in _stage3_go_outcomes()
    ]
    assert "more than 25%" in " ".join(evaluate_stage3(costly).gate_failures)

    baseline = evaluate_stage3(_stage3_go_outcomes())
    changed = evaluate_stage3(
        [
            replace(
                outcome,
                diagnostics={
                    "clarification": -100.0,
                    "tkqr": 999.0,
                    "ora": 0.0,
                    "rework": 12.0,
                    "fdac": 4.0,
                    "reliability": 0.1,
                    "cost": 500.0,
                    "regression": 500.0,
                    "zero_llm_recheck": False,
                },
            )
            for outcome in _stage3_go_outcomes()
        ]
    )
    assert changed.decision == baseline.decision == "GO"
    assert changed.itt.difference == baseline.itt.difference
    assert changed.gate_failures == baseline.gate_failures == ()
    assert changed.diagnostics != baseline.diagnostics


def test_stage3_uses_tasks_not_k_times_n_as_clusters() -> None:
    rows: list[Stage3TrialOutcome] = []
    for task_index in range(3):
        trials = 100 if task_index == 0 else 3
        for family in ("family-a", "family-b"):
            for trial_index in range(1, trials + 1):
                rows.extend(
                    (
                        Stage3TrialOutcome(
                            task_id=f"cluster-{task_index}",
                            family=family,
                            arm="A1",
                            trial_index=trial_index,
                            strict_pass=False,
                            cost_usd=1.0,
                        ),
                        Stage3TrialOutcome(
                            task_id=f"cluster-{task_index}",
                            family=family,
                            arm="A3",
                            trial_index=trial_index,
                            strict_pass=task_index == 0,
                            cost_usd=1.0,
                        ),
                    )
                )

    summary = evaluate_stage3(rows)
    assert summary.itt.task_count == 3
    assert summary.itt.degrees_of_freedom == 2
    assert summary.itt.difference == pytest.approx(1.0 / 3.0)
    assert summary.itt.difference < 0.9
    assert summary.itt.paired_trial_count > 100


def test_stage3_power_uses_preliminary_variance_and_explicit_cluster_inflation() -> None:
    plan = estimate_required_tasks(1.0 / 36.0, cluster_inflation=1.5)
    uninflated = estimate_required_tasks(1.0 / 36.0, cluster_inflation=1.0)

    assert plan.stage2_paired_difference_sd == pytest.approx(1.0 / 6.0)
    assert plan.alpha == 0.05
    assert plan.power == 0.80
    assert plan.cluster_inflation == 1.5
    assert plan.required_task_count == 33
    assert plan.required_task_count > uninflated.required_task_count
    assert "preliminary" in plan.warning
    with pytest.raises(PreregistrationError, match=r"at least 1[.]0"):
        estimate_required_tasks(1.0 / 36.0, cluster_inflation=0.5)
    with pytest.raises(PreregistrationError, match="post-hoc"):
        from eval.stage3.prereg import power_sizing

        power_sizing(1.0 / 36.0, cluster_inflation=1.5, target_effect_pp=5.0)


def test_stage3_preparation_lock_rejects_artifact_manifest_ledger_and_threshold_drift(
    project_scratch: Path,
) -> None:
    pack = project_scratch / "pack"
    create_synthetic_dogfood_pack(pack)
    root = Path(".").resolve()
    raw = build_preparation_lock(
        root,
        pack,
        stage2_paired_difference_variance=1.0 / 36.0,
        cluster_inflation=1.5,
    )
    lock = validate_preregistration(raw, root, pack_root=pack)
    readiness = preparation_readiness(lock)
    assert lock.execution_readiness is False
    assert readiness.requires_new_prereg_hypothesis
    assert not readiness.execution_readiness

    threshold_drift = copy.deepcopy(raw)
    threshold_drift["thresholds"]["max_cost_increase_pct"] = 30.0
    with pytest.raises(PreregistrationError, match="exactly match"):
        validate_preregistration(threshold_drift, root, pack_root=pack)

    manifest_drift = copy.deepcopy(raw)
    manifest_drift["manifest"]["study_id"] = "post-hoc-relabeled"
    with pytest.raises(PreregistrationError, match="manifest semantic hash"):
        validate_preregistration(manifest_drift, root, pack_root=pack)

    ledger_path = pack / lock.manifest.tasks[0].owner_ledger_path
    ledger_path.write_text(ledger_path.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    with pytest.raises(PreregistrationError, match="owner ledger hash"):
        validate_preregistration(raw, root, pack_root=pack)

    artifact_drift = copy.deepcopy(raw)
    artifact_drift["artifact_hashes"]["eval/stage3/stats.py"] = "sha256:" + "0" * 64
    with pytest.raises(PreregistrationError, match="artifact hash drift"):
        validate_preregistration(artifact_drift, root)

    tag_drift = copy.deepcopy(raw)
    tag_drift["lock_tag"] = "eval-stage3-v1"
    with pytest.raises(PreregistrationError, match="lock fields"):
        validate_preregistration(tag_drift, root)
