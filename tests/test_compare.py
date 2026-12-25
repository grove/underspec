"""Focused semantic tests for Ratified Contract comparison."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest

from underspec.cli import main
from underspec.compare import (
    build_compare_summary,
    build_semantic_compare_summary,
    compare_contracts,
    compare_subjects,
    replay_comparison_witness,
    write_compare_evidence_bundle,
)
from underspec.errors import UnderspecError
from underspec.model import FormalModel, validate_model
from underspec.probe import validate_probe
from underspec.solver import QueryResult, SolverConfig, SolverSession


def _model(
    model_id: str,
    expr: str,
    *,
    observer: str | None = None,
    competing: bool = False,
    output_max: int = 2,
) -> FormalModel:
    clauses = [{"id": "C1", "text": "The output follows the declared rule."}]
    raw: dict[str, Any] = {
        "schema_version": "underspec.model/v1",
        "id": model_id,
        "title": model_id,
        "clauses": clauses,
        "inputs": {"request": {"type": "int", "min": 0, "max": 0}},
        "behavior": {"out": {"type": "int", "min": 0, "max": output_max}},
        "obligations": [
            {"id": "O1", "source_clauses": ["C1"], "expr": expr},
        ],
    }
    if competing:
        clauses.append({"id": "C2", "text": "The boundary is ambiguous."})
        raw["competing_readings"] = [
            {
                "id": "boundary",
                "source_clauses": ["C2"],
                "readings": [
                    {"id": "zero", "expr": "b.out == 0"},
                    {"id": "nonzero", "expr": "b.out != 0"},
                ],
            }
        ]
    if observer is not None:
        clauses.append({"id": "C3", "text": "The consumer observes parity."})
        raw["observers"] = [
            {
                "id": "parity",
                "consumer": "parity consumer",
                "source_clauses": ["C3"],
                "expr": observer,
            }
        ]
    return validate_model(raw)


def _compare(
    left: FormalModel,
    right: FormalModel,
    *,
    left_pin: dict[str, str] | None = None,
    right_pin: dict[str, str] | None = None,
    left_observer: str | None = None,
    right_observer: str | None = None,
):
    return compare_contracts(
        left,
        right,
        config=SolverConfig(max_seconds=10.0),
        left_reading_pin=left_pin or {},
        right_reading_pin=right_pin or {},
        left_observer_id=left_observer,
        right_observer_id=right_observer,
    )


@pytest.mark.parametrize(
    ("left_expr", "right_expr", "relation", "exit_code"),
    [
        ("b.out == 0", "b.out == 0", "equivalent", 0),
        ("b.out == 0", "b.out <= 1", "left_refines_right", 10),
        ("b.out <= 1", "b.out == 0", "right_refines_left", 10),
        ("b.out <= 1", "b.out >= 1 and b.out <= 2", "overlapping", 10),
        ("b.out == 0", "b.out == 2", "disjoint", 10),
    ],
)
def test_compare_classifies_relations_and_replays_all_witnesses(
    left_expr: str, right_expr: str, relation: str, exit_code: int
) -> None:
    left = _model("left", left_expr)
    right = _model("right", right_expr)

    result = _compare(left, right)

    assert result.relation == relation
    assert result.exit_code == exit_code
    assert all(replay_comparison_witness(left, right, witness).ok for witness in result.witnesses)
    for witness in result.witnesses:
        assert witness["subject_digests"] == {
            "left": left.model_ast_digest,
            "right": right.model_ast_digest,
        }
        assert witness["reading_pins"] == {"left": {}, "right": {}}
        assert witness["observer_pins"] == {"left": "identity", "right": "identity"}
        assert witness["replay_plan"]["engine"] == "pure-typed-ast"


def test_compare_uses_explicit_observer_projections() -> None:
    left = _model(
        "left-observed",
        "b.out == 0 or b.out == 2",
        observer="mod(b.out, 2)",
    )
    right = _model(
        "right-observed",
        "b.out == 0",
        observer="mod(b.out, 2)",
    )

    identity = _compare(left, right)
    observed = _compare(
        left,
        right,
        left_observer="parity",
        right_observer="parity",
    )

    assert identity.relation == "right_refines_left"
    assert observed.relation == "equivalent"


def test_compare_rebases_compatible_nominal_types_without_renaming_fields() -> None:
    left = validate_model(
        {
            "schema_version": "underspec.model/v1",
            "id": "named-enum",
            "title": "Named enum",
            "clauses": [{"id": "C", "text": "The state is active."}],
            "types": {"State": {"type": "enum", "values": ["active", "idle"]}},
            "inputs": {"request": {"type": "int", "min": 0, "max": 0}},
            "behavior": {"state": {"type": "ref", "name": "State"}},
            "obligations": [
                {
                    "id": "active",
                    "source_clauses": ["C"],
                    "expr": 'b.state == "active"',
                }
            ],
        }
    )
    right = validate_model(
        {
            "schema_version": "underspec.model/v1",
            "id": "inline-enum",
            "title": "Inline enum",
            "clauses": [{"id": "C", "text": "The state is active."}],
            "inputs": {"request": {"type": "int", "min": 0, "max": 0}},
            "behavior": {"state": {"type": "enum", "values": ["active", "idle"]}},
            "obligations": [
                {
                    "id": "active",
                    "source_clauses": ["C"],
                    "expr": 'b.state == "active"',
                }
            ],
        }
    )

    assert _compare(left, right).relation == "equivalent"


def test_compare_unknown_never_collapses_to_a_relation(monkeypatch: pytest.MonkeyPatch) -> None:
    left = _model("left", "b.out == 0")
    right = _model("right", "b.out <= 1")

    def unknown(
        self: SolverSession,
        name: str,
        smt2: str,
        *,
        timeout_ms: int | None = None,
    ) -> QueryResult:
        return QueryResult(
            status="unknown",
            reason="cvc5_cross_check:sat",
            smt2=smt2,
            cross_check_status="sat",
        )

    monkeypatch.setattr(SolverSession, "check_smt", unknown)
    result = _compare(left, right)

    assert result.relation == "unknown"
    assert result.exit_code == 20
    assert result.witnesses == ()
    assert result.incomplete_reasons == ("cvc5_cross_check:sat",)


def test_compare_rejects_directional_replay_space_beyond_safe_cap() -> None:
    left = validate_model(
        {
            "schema_version": "underspec.model/v1",
            "id": "large-left",
            "title": "Large left",
            "clauses": [{"id": "C", "text": "Output is zero."}],
            "inputs": {"request": {"type": "int", "min": 0, "max": 0}},
            "behavior": {"out": {"type": "int", "min": 0, "max": 5000}},
            "obligations": [{"id": "zero", "source_clauses": ["C"], "expr": "b.out == 0"}],
        }
    )
    right = validate_model(
        {
            "schema_version": "underspec.model/v1",
            "id": "large-right",
            "title": "Large right",
            "clauses": [{"id": "C", "text": "Output is bounded."}],
            "inputs": {"request": {"type": "int", "min": 0, "max": 0}},
            "behavior": {"out": {"type": "int", "min": 0, "max": 5000}},
            "obligations": [{"id": "bounded", "source_clauses": ["C"], "expr": "b.out >= 0"}],
        }
    )
    result = _compare(left, right)
    assert result.relation == "unknown"
    assert result.exit_code == 20
    assert result.witnesses == ()
    assert result.incomplete_reasons == ("directional_replay_cap_exceeded",)


def test_compare_rejects_incompatible_interfaces_and_implicit_pins() -> None:
    left = _model("left", "b.out == 0", competing=True)
    right = _model("right", "b.out == 0", competing=True)

    with pytest.raises(UnderspecError) as missing_pin:
        _compare(left, right)
    assert any(
        diagnostic.code == "missing_reading_pin" for diagnostic in missing_pin.value.diagnostics
    )

    with pytest.raises(UnderspecError) as observer:
        _compare(
            left,
            right,
            left_pin={"boundary": "zero"},
            right_pin={"boundary": "zero"},
            left_observer="implicit",
        )
    assert any(
        diagnostic.code == "invalid_observer_pin" for diagnostic in observer.value.diagnostics
    )

    incompatible = _model("wide", "b.out == 0", output_max=3)
    with pytest.raises(UnderspecError) as interface:
        _compare(
            _model("narrow", "b.out == 0"),
            incompatible,
            left_pin={},
            right_pin={},
        )
    assert any(
        diagnostic.code == "incompatible_interfaces" for diagnostic in interface.value.diagnostics
    )


def test_compare_rejects_stale_witness_and_pin_forgery() -> None:
    left = _model("left", "b.out <= 1")
    right = _model("right", "b.out == 0")
    result = _compare(left, right)
    witness = next(item for item in result.witnesses if item["kind"] == "comparison_left_only")

    forged = copy.deepcopy(witness)
    forged["subject_digests"]["right"] = "sha256:" + "0" * 64
    with pytest.raises(UnderspecError) as digest:
        replay_comparison_witness(left, right, forged)
    assert digest.value.diagnostics[0].code == "operation_pin_mismatch"

    updated = copy.deepcopy(witness)
    updated["subject_digests"]["right"] = "sha256:" + "0" * 64
    updated["operation_pin_digest"] = updated["operation_pin_digest"]
    with pytest.raises(UnderspecError):
        replay_comparison_witness(left, right, updated)

    stale = _model("new-left", "b.out <= 1")
    with pytest.raises(UnderspecError) as exact:
        replay_comparison_witness(stale, right, witness)
    assert exact.value.diagnostics[0].code == "digest_mismatch"


def test_compare_concise_and_full_results_stay_separate(tmp_path: Path) -> None:
    left = _model("left", "b.out == 0")
    right = _model("right", "b.out <= 1")
    result = _compare(left, right)

    concise = build_compare_summary(result)
    full = build_compare_summary(result, full=True)
    assert "evidence" not in concise
    assert "smt2" not in concise["findings"][0]
    assert full["evidence"]["queries"]
    assert all("smt2" in query for query in full["evidence"]["queries"])
    assert full["evidence"]["replay_plans"][0]["witness_id"]

    summary = write_compare_evidence_bundle(result, tmp_path / "out")
    assert summary["relation"] == "left_refines_right"
    assert (tmp_path / "out" / "summary.json").is_file()
    assert (tmp_path / "out" / "bundle.json").is_file()
    assert list((tmp_path / "out" / "witnesses").glob("*.json"))


def test_compare_cli_requires_ratified_contracts_and_replays_two_subject_witness(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    def raw_contract(model_id: str, expr: str) -> dict[str, Any]:
        return {
            "schema_version": "underspec.model/v1",
            "id": model_id,
            "title": model_id,
            "clauses": [{"id": "C1", "text": "Output follows the selected policy."}],
            "inputs": {"request": {"type": "int", "min": 0, "max": 0}},
            "behavior": {"out": {"type": "int", "min": 0, "max": 1}},
            "obligations": [
                {"id": "O1", "source_clauses": ["C1"], "expr": expr},
            ],
        }

    left_raw = raw_contract("cli-left", "b.out == 0")
    right_raw = raw_contract("cli-right", "b.out <= 1")
    left = validate_model(left_raw)
    right = validate_model(right_raw)
    paths: dict[str, Path] = {}
    for side, raw, model in (("left", left_raw, left), ("right", right_raw, right)):
        model_path = tmp_path / f"{side}.json"
        decisions_path = tmp_path / f"{side}-decisions.json"
        model_path.write_text(json.dumps(raw), encoding="utf-8")
        decisions_path.write_text(
            json.dumps(
                {
                    "schema_version": "underspec.decisions/v1",
                    "model_id": model.id,
                    "trust_gate": {
                        "status": "approved",
                        "approved_by": "@owner",
                        "approved_at": "2026-12-25T00:00:00Z",
                        "model_ast_digest": model.model_ast_digest,
                        "source_clauses_digest": model.source_clauses_digest,
                        "reviewed_clauses": [],
                    },
                    "pinned_readings": {},
                    "dispositions": [],
                    "regression_witnesses": [],
                }
            ),
            encoding="utf-8",
        )
        paths[side] = model_path
        paths[f"{side}_decisions"] = decisions_path

    out_dir = tmp_path / "out"
    exit_code = main(
        [
            "compare",
            str(paths["left"]),
            str(paths["right"]),
            "--left-decisions",
            str(paths["left_decisions"]),
            "--right-decisions",
            str(paths["right_decisions"]),
            "--out",
            str(out_dir),
        ]
    )
    result = json.loads(capsys.readouterr().out)
    assert exit_code == 10
    assert result["relation"] == "left_refines_right"
    assert all(subject["authority"] == "ratified" for subject in result["subjects"])
    witness_paths = list((out_dir / "witnesses").glob("*.json"))
    assert witness_paths

    replay_code = main(
        [
            "replay",
            str(paths["left"]),
            *[str(path) for path in witness_paths],
            "--right",
            str(paths["right"]),
        ]
    )
    replay_result = json.loads(capsys.readouterr().out)
    assert replay_code == 0
    assert all(item["ok"] for item in replay_result["replayed_witnesses"])
    assert replay_result["subjects"][0]["role"] == "left"
    assert replay_result["subjects"][1]["role"] == "right"
    assert replay_result["subjects"][0]["authority"] == "model_only"
    assert replay_result["subjects"][1]["authority"] == "model_only"

    stale_decisions = json.loads(paths["left_decisions"].read_text(encoding="utf-8"))
    stale_decisions["trust_gate"]["status"] = "pending"
    paths["left_decisions"].write_text(json.dumps(stale_decisions), encoding="utf-8")
    stale_code = main(
        [
            "compare",
            str(paths["left"]),
            str(paths["right"]),
            "--left-decisions",
            str(paths["left_decisions"]),
            "--right-decisions",
            str(paths["right_decisions"]),
        ]
    )
    stale_result = json.loads(capsys.readouterr().out)
    assert stale_code == 2
    assert stale_result["errors"][0]["code"] == "contract_not_ratified"


def test_compare_cli_rejects_owner_reading_override(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    raw = {
        "schema_version": "underspec.model/v1",
        "id": "pinned-subject",
        "title": "Pinned subject",
        "clauses": [
            {"id": "C", "text": "The selected reading is owner-governed."},
            {"id": "B", "text": "Output is non-negative."},
        ],
        "inputs": {"request": {"type": "int", "min": 0, "max": 0}},
        "behavior": {"out": {"type": "int", "min": 0, "max": 1}},
        "obligations": [
            {
                "id": "nonnegative",
                "source_clauses": ["B"],
                "expr": "b.out >= 0",
            }
        ],
        "competing_readings": [
            {
                "id": "CR",
                "source_clauses": ["C"],
                "readings": [
                    {"id": "zero", "expr": "b.out == 0"},
                    {"id": "one", "expr": "b.out == 1"},
                ],
            }
        ],
    }
    model = validate_model(raw)
    model_path = tmp_path / "model.json"
    model_path.write_text(json.dumps(raw), encoding="utf-8")
    decisions_path = tmp_path / "decisions.json"
    decisions_path.write_text(
        json.dumps(
            {
                "schema_version": "underspec.decisions/v1",
                "model_id": model.id,
                "trust_gate": {
                    "status": "approved",
                    "approved_by": "@owner",
                    "approved_at": "2026-12-25T00:00:00Z",
                    "model_ast_digest": model.model_ast_digest,
                    "source_clauses_digest": model.source_clauses_digest,
                    "reviewed_clauses": [],
                },
                "pinned_readings": {"CR": "zero"},
                "dispositions": [],
                "regression_witnesses": [],
            }
        ),
        encoding="utf-8",
    )

    code = main(
        [
            "compare",
            str(model_path),
            str(model_path),
            "--left-decisions",
            str(decisions_path),
            "--right-decisions",
            str(decisions_path),
            "--left-reading",
            "CR=one",
            "--right-reading",
            "CR=zero",
        ]
    )
    result = json.loads(capsys.readouterr().out)
    assert code == 2
    assert result["errors"][0]["code"] == "owner_pin_override"


def _probe(expr: str, probe_id: str = "cli-probe") -> dict[str, Any]:
    return {
        "schema_version": "underspec.probe/v1",
        "id": probe_id,
        "title": "Bounded implementation hypothesis",
        "inputs": {"request": {"type": "int", "min": 0, "max": 0}},
        "behavior": {"out": {"type": "int", "min": 0, "max": 1}},
        "assertions": [
            {
                "id": "candidate",
                "scope": "bounded shipping-cost request",
                "expr": expr,
                "origins": [
                    {
                        "kind": "agent_hypothesis",
                        "id": "candidate_policy",
                        "text": "The implementation candidate uses the selected output rule.",
                    }
                ],
            }
        ],
    }


def test_mixed_compare_preserves_probe_authority_in_both_orders() -> None:
    probe = validate_probe(_probe("b.out == 0"))
    contract = _model("contract-side", "b.out <= 1", output_max=1)

    for left, right, expected in (
        (probe, contract, "left_refines_right"),
        (contract, probe, "right_refines_left"),
    ):
        result = compare_subjects(
            left,
            right,
            SolverConfig(max_seconds=10.0),
            left_reading_pin={},
            right_reading_pin={},
        )
        summary = build_semantic_compare_summary(result)
        assert result.relation == expected
        assert summary["operation"]["mode"] == "mixed"
        assert summary["operation"]["authority"] == "mixed"
        probe_subject = next(item for item in summary["subjects"] if item["mode"] == "probe")
        contract_subject = next(item for item in summary["subjects"] if item["mode"] == "contract")
        assert probe_subject["authority"] == "agent_authored"
        assert contract_subject["authority"] == "ratified"
        assert "declared_probe_scope" in summary["operation"]["claim"]


def test_mixed_compare_cli_and_two_subject_replay(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    probe_raw = _probe("b.out == 0")
    probe_path = tmp_path / "probe.json"
    probe_path.write_text(json.dumps(probe_raw), encoding="utf-8")
    contract = validate_model(
        {
            "schema_version": "underspec.model/v1",
            "id": "mixed-contract",
            "title": "Approved shipping policy",
            "clauses": [{"id": "C1", "text": "Output is at most one."}],
            "inputs": {"request": {"type": "int", "min": 0, "max": 0}},
            "behavior": {"out": {"type": "int", "min": 0, "max": 1}},
            "obligations": [
                {
                    "id": "O1",
                    "source_clauses": ["C1"],
                    "expr": "b.out <= 1",
                }
            ],
        }
    )
    contract_raw = {
        "schema_version": "underspec.model/v1",
        "id": contract.id,
        "title": contract.title,
        "clauses": [{"id": "C1", "text": "Output is at most one."}],
        "inputs": {"request": {"type": "int", "min": 0, "max": 0}},
        "behavior": {"out": {"type": "int", "min": 0, "max": 1}},
        "obligations": [
            {
                "id": "O1",
                "source_clauses": ["C1"],
                "expr": "b.out <= 1",
            }
        ],
    }
    contract_path = tmp_path / "contract.json"
    contract_path.write_text(json.dumps(contract_raw), encoding="utf-8")
    decisions_path = tmp_path / "decisions.json"
    decisions_path.write_text(
        json.dumps(
            {
                "schema_version": "underspec.decisions/v1",
                "model_id": contract.id,
                "trust_gate": {
                    "status": "approved",
                    "approved_by": "@owner",
                    "approved_at": "2026-12-25T00:00:00Z",
                    "model_ast_digest": contract.model_ast_digest,
                    "source_clauses_digest": contract.source_clauses_digest,
                    "reviewed_clauses": [],
                },
                "pinned_readings": {},
                "dispositions": [],
                "regression_witnesses": [],
            }
        ),
        encoding="utf-8",
    )
    out_dir = tmp_path / "out"

    exit_code = main(
        [
            "compare",
            str(probe_path),
            str(contract_path),
            "--right-decisions",
            str(decisions_path),
            "--out",
            str(out_dir),
        ]
    )
    result = json.loads(capsys.readouterr().out)
    assert exit_code == 10
    assert result["operation"]["mode"] == "mixed"
    assert result["subjects"][0]["mode"] == "probe"
    assert result["subjects"][0]["authority"] == "agent_authored"
    assert result["subjects"][1]["authority"] == "ratified"

    witness_paths = list((out_dir / "witnesses").glob("*.json"))
    replay_code = main(
        [
            "replay",
            str(probe_path),
            *[str(path) for path in witness_paths],
            "--right",
            str(contract_path),
        ]
    )
    replay_result = json.loads(capsys.readouterr().out)
    assert replay_code == 0
    assert replay_result["subjects"][0]["mode"] == "probe"
    assert replay_result["subjects"][1]["mode"] == "contract"
    assert all(item["ok"] for item in replay_result["replayed_witnesses"])

    fixture_path = tmp_path / "mixed.fixture.json"
    fixture_code = main(
        [
            "fixture",
            "export",
            str(witness_paths[0]),
            "--out",
            str(fixture_path),
        ]
    )
    fixture_result = json.loads(capsys.readouterr().out)
    assert fixture_code == 0, fixture_result["errors"]
    assert fixture_result["fixture_count"] == 1

    fixture_validate_code = main(["fixture", "validate", str(fixture_path)])
    fixture_validate_result = json.loads(capsys.readouterr().out)
    assert fixture_validate_code == 0
    assert fixture_validate_result["status"] == "valid"
