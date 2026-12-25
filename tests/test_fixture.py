"""Focused tests for deterministic, replay-verified Witness Fixtures."""

from __future__ import annotations

import json
import subprocess
import sys
from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest

from underspec.adapter import (
    ADAPTER_RESULT_SCHEMA_VERSION,
    load_adapter_result_file,
    validate_adapter_result,
)
from underspec.cli import main
from underspec.compare import compare_contracts, compare_subjects
from underspec.errors import UnderspecError
from underspec.fixture import (
    FIXTURE_SCHEMA_VERSION,
    canonical_fixture_json,
    export_fixture,
    export_fixture_file,
    load_fixture_file,
    validate_fixture,
)
from underspec.model import FormalModel, validate_model
from underspec.probe import inspect_probe_totality, validate_probe
from underspec.refutation import refute_probe_assertion
from underspec.solver import SolverConfig
from underspec.typesys import sha256_json


def _model_raw() -> dict[str, Any]:
    return {
        "schema_version": "underspec.model/v1",
        "id": "fixture-model",
        "title": "Fixture model",
        "clauses": [
            {"id": "R1", "text": "Output is at least the input."},
            {"id": "R2", "text": "The exact-one reading is allowed."},
            {"id": "A1", "text": "The consumer expects output to equal input."},
        ],
        "types": {"Count": {"type": "int", "values": [0, 1, 2, 3]}},
        "inputs": {"n": {"type": "int", "values": [0, 1, 2, 3, 4]}},
        "behavior": {"out": {"type": "ref", "name": "Count"}},
        "obligations": [
            {
                "id": "minimum",
                "source_clauses": ["R1"],
                "expr": "b.out >= x.n",
            }
        ],
        "competing_readings": [
            {
                "id": "CR_output",
                "source_clauses": ["R2"],
                "readings": [
                    {"id": "exact_one", "expr": "b.out == 1"},
                    {"id": "at_least_one", "expr": "b.out >= 1"},
                ],
            }
        ],
        "observers": [
            {
                "id": "output_value",
                "consumer": "Application caller",
                "source_clauses": ["R1"],
                "expr": "b.out",
            }
        ],
        "consumer_assumptions": [
            {
                "id": "CA_equal_input",
                "consumer": "Application caller",
                "source_clauses": ["A1"],
                "expr": "b.out == x.n",
            }
        ],
        "coverage": [
            {
                "clause_id": "A1",
                "status": "non_normative",
                "reason": "Consumer observation assumption.",
            }
        ],
    }


def _model() -> FormalModel:
    return validate_model(_model_raw())


def _lineage() -> dict[str, Any]:
    return {
        "source_locator": ".underspec/fixture-model/witnesses/w_001.json",
        "model_locator": ".underspec/fixture-model/model.json",
        "operation": {"id": "check", "assertion_id": None},
        "mode": "contract",
        "authority": "derived",
        "tool_version": "0.1.0",
        "solver": {
            "z3_version": "4.13.3",
            "cvc5_version": None,
            "bounds": {
                "timeout_ms": 10_000,
                "max_profiles": 16,
                "max_witnesses_per_group": 50,
            },
        },
    }


def _witness(model: FormalModel, kind: str, **overrides: Any) -> dict[str, Any]:
    common: dict[str, Any] = {
        "schema_version": "underspec.witness/v1",
        "witness_id": f"w_{kind}",
        "model_ast_digest": model.model_ast_digest,
        "reading_pin": {"CR_output": "at_least_one"},
        "kind": kind,
        "input": {"n": 1},
    }
    verdicts = {
        "divergence": "divergence",
        "totality_hole": "totality_hole",
        "reading_split": "reading_split",
        "consumer_assumption_violation": "assumption_violated",
        "sanity_admitted": "admitted",
        "sanity_forbidden": "forbidden",
        "regression": "regression",
    }
    common["expected_verdict"] = verdicts[kind]
    if kind == "divergence":
        common.update(
            {
                "behavior": {"out": 1},
                "behavior_alt": {"out": 2},
                "observer_id": "output_value",
                "observer_values": [1, 2],
                "permitted_by": [],
            }
        )
    elif kind == "totality_hole":
        common.update({"input": {"n": 4}})
    elif kind == "reading_split":
        common.update(
            {
                "reading_pin": {},
                "behavior": {"out": 2},
                "competing_group_id": "CR_output",
                "reading_a": "exact_one",
                "reading_b": "at_least_one",
                "accepted_by": "at_least_one",
                "rejected_by": "exact_one",
            }
        )
    elif kind == "consumer_assumption_violation":
        common.update(
            {
                "behavior": {"out": 2},
                "assumption_id": "CA_equal_input",
            }
        )
    elif kind == "sanity_forbidden":
        common.update({"behavior": {"out": 0}})
    else:
        common.update({"behavior": {"out": 1}})
    common.update(overrides)
    return common


@pytest.mark.parametrize(
    "kind",
    [
        "divergence",
        "totality_hole",
        "reading_split",
        "consumer_assumption_violation",
        "sanity_admitted",
        "sanity_forbidden",
        "regression",
    ],
)
def test_export_and_validate_every_mvp_witness_kind(kind: str) -> None:
    model = _model()
    witness = _witness(model, kind)
    fixture = export_fixture(model, witness, lineage=_lineage())

    assert fixture["schema_version"] == FIXTURE_SCHEMA_VERSION
    assert fixture["kind"] == kind
    assert fixture["source_witness"] == witness
    assert fixture["origin"]["source_witness_sha256"] == sha256_json(witness)
    assert validate_fixture(fixture, model=model) == fixture


def test_export_is_canonical_and_deterministic() -> None:
    model = _model()
    witness = _witness(model, "divergence")
    lineage = _lineage()

    first = export_fixture(model, witness, lineage=lineage)
    reordered = dict(reversed(list(witness.items())))
    reordered_lineage = dict(reversed(list(lineage.items())))
    second = export_fixture(model, reordered, lineage=reordered_lineage)

    assert first == second
    assert canonical_fixture_json(first) == canonical_fixture_json(second)
    assert first["fixture_id"].startswith("sha256:")

    changed_lineage = deepcopy(lineage)
    changed_lineage["solver"]["bounds"]["timeout_ms"] = 9_999
    changed = export_fixture(model, witness, lineage=changed_lineage)
    assert changed["fixture_id"] != first["fixture_id"]


def test_fixture_preserves_exact_lineage_and_multi_subject_evidence() -> None:
    model = _model()
    fixture = export_fixture(model, _witness(model, "divergence"), lineage=_lineage())

    assert fixture["origin"] == {
        "source_locator": ".underspec/fixture-model/witnesses/w_001.json",
        "source_witness_sha256": fixture["origin"]["source_witness_sha256"],
        "subjects": [
            {
                "kind": "model",
                "schema_version": "underspec.model/v1",
                "id": "fixture-model",
                "locator": ".underspec/fixture-model/model.json",
                "model_ast_digest": model.model_ast_digest,
                "source_clauses_digest": model.source_clauses_digest,
            }
        ],
        "reading_pin": {"CR_output": "at_least_one"},
        "observer_pin": "output_value",
        "operation": {"id": "check", "assertion_id": None},
        "mode": "contract",
        "authority": "derived",
        "source_class": "cache",
        "tool": {
            "name": "underspec",
            "version": "0.1.0",
            "policy": {
                "network": False,
                "solver": False,
                "framework": False,
                "adapter": False,
                "source_mutation": False,
            },
        },
        "solver": _lineage()["solver"],
    }
    assert [item["id"] for item in fixture["scenario"]["subjects"]] == [
        "behavior",
        "behavior_alt",
    ]
    observations = {item["subject"]: item["value"] for item in fixture["scenario"]["observations"]}
    assert observations == {"behavior": 1, "behavior_alt": 2}
    assert {
        claim["subject"] for claim in fixture["claims"] if claim["relation"] == "observer_value"
    } == {
        "behavior",
        "behavior_alt",
    }
    assert "selected_behavior" not in fixture["scenario"]


def test_fixture_file_export_and_local_validation(tmp_path: Path) -> None:
    raw_model = _model_raw()
    model_path = tmp_path / "model.json"
    model_path.write_text(json.dumps(raw_model), encoding="utf-8")
    model = validate_model(raw_model)
    lineage = deepcopy(_lineage())
    lineage["model_locator"] = "model.json"
    output = tmp_path / "fixture.json"

    exported = export_fixture_file(
        model, _witness(model, "regression"), lineage=lineage, out=output
    )

    assert output.read_text(encoding="utf-8") == canonical_fixture_json(exported) + "\n"
    assert load_fixture_file(output, base_dir=tmp_path) == exported


@pytest.mark.parametrize(
    ("mutation", "code"),
    [
        (lambda f: f["scenario"].update({"subjects": []}), "fixture_mismatch"),
        (lambda f: f["origin"].update({"authority": "ratified"}), "stale_dependency"),
        (lambda f: f.update({"fixture_id": "sha256:bad"}), "fixture_id_mismatch"),
    ],
)
def test_fixture_validation_reports_tampering(mutation: Any, code: str) -> None:
    model = _model()
    lineage = _lineage()
    fixture = export_fixture(model, _witness(model, "sanity_admitted"), lineage=lineage)
    mutation(fixture)

    with pytest.raises(UnderspecError) as exc_info:
        validate_fixture(fixture, model=model, expected_lineage=lineage)
    assert code in {item.code for item in exc_info.value.diagnostics}


def test_stale_model_and_lineage_dependencies_are_rejected() -> None:
    model = _model()
    witness = _witness(model, "sanity_admitted")
    lineage = _lineage()
    fixture = export_fixture(model, witness, lineage=lineage)

    stale_raw = _model_raw()
    stale_raw["obligations"][0]["expr"] = "b.out > x.n"
    stale_model = validate_model(stale_raw)
    with pytest.raises(UnderspecError, match="digest") as exc_info:
        validate_fixture(fixture, model=stale_model)
    assert exc_info.value.diagnostics[0].path == "$.source_witness.model_ast_digest"

    stale_lineage = deepcopy(lineage)
    stale_lineage["solver"]["bounds"]["timeout_ms"] += 1
    with pytest.raises(UnderspecError) as stale_info:
        validate_fixture(fixture, model=model, expected_lineage=stale_lineage)
    assert stale_info.value.diagnostics[0].code == "stale_dependency"


@pytest.mark.parametrize(
    "witness",
    [
        {"schema_version": "underspec.result/v1", "kind": "inspect_mus"},
        {
            "schema_version": "underspec.witness/v1",
            "kind": "inspected_mus",
            "witness_id": "w_mus",
            "model_ast_digest": "sha256:missing",
        },
    ],
)
def test_witnessless_and_mus_evidence_is_rejected(witness: dict[str, Any]) -> None:
    with pytest.raises(UnderspecError):
        export_fixture(_model(), witness, lineage=_lineage())


def test_unreplayed_and_display_redacted_witnesses_are_rejected() -> None:
    model = _model()
    forged = _witness(model, "divergence", observer_values=[1, 99])
    with pytest.raises(UnderspecError, match="did not replay"):
        export_fixture(model, forged, lineage=_lineage())

    redacted = _witness(model, "sanity_admitted")
    redacted["behavior"] = {"out": "<redacted>"}
    with pytest.raises(UnderspecError):
        export_fixture(model, redacted, lineage=_lineage())

    display_only = deepcopy(_lineage())
    display_only["redacted"] = True
    with pytest.raises(UnderspecError, match="unexpected field 'redacted'"):
        export_fixture(model, _witness(model, "sanity_admitted"), lineage=display_only)


def test_invalid_export_does_not_write_output(tmp_path: Path) -> None:
    output = tmp_path / "fixture.json"
    with pytest.raises(UnderspecError):
        export_fixture_file(
            _model(),
            {"schema_version": "underspec.result/v1"},
            lineage=_lineage(),
            out=output,
        )
    assert not output.exists()


def test_missing_lineage_metadata_is_a_fail_closed_blocker() -> None:
    model = _model()
    lineage = _lineage()
    del lineage["solver"]
    with pytest.raises(UnderspecError, match="missing required field 'solver'"):
        export_fixture(model, _witness(model, "sanity_admitted"), lineage=lineage)


def test_fixture_import_does_not_import_solver() -> None:
    code = (
        "import sys; import underspec.fixture; "
        "assert 'z3' not in sys.modules, 'fixture import must not load a solver'"
    )
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr


def test_fixture_cli_exports_from_bundle_lineage_and_validates(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    model = _model()
    model_path = tmp_path / "model.json"
    model_path.write_text(json.dumps(_model_raw()), encoding="utf-8")
    out_dir = tmp_path / "out"
    witnesses_dir = out_dir / "witnesses"
    witnesses_dir.mkdir(parents=True)
    witness_path = witnesses_dir / "w_001.json"
    witness = _witness(model, "sanity_admitted")
    witness_path.write_text(json.dumps(witness), encoding="utf-8")
    (out_dir / "bundle.json").write_text(
        json.dumps(
            {
                "schema_version": "underspec.bundle/v1",
                "tool_version": "0.1.0",
                "z3_version": "4.13.3",
                "cvc5_version": None,
                "solver_params": {
                    "timeout_ms": 10_000,
                    "max_witnesses_per_group": 50,
                },
                "model_id": model.id,
                "model_ast_digest": model.model_ast_digest,
                "status": "findings",
                "exit_code": 10,
                "witness_files": {"w_sanity_admitted": "witnesses/w_001.json"},
            }
        ),
        encoding="utf-8",
    )
    fixture_path = tmp_path / "scenario.fixture.json"

    export_code = main(["fixture", "export", str(witness_path), "--out", str(fixture_path)])
    export_result = json.loads(capsys.readouterr().out)
    assert export_code == 0
    assert export_result["fixture_count"] == 1
    assert fixture_path.is_file()
    exported = json.loads(fixture_path.read_text(encoding="utf-8"))
    assert not Path(exported["origin"]["source_locator"]).is_absolute()
    assert not Path(exported["origin"]["subjects"][0]["locator"]).is_absolute()

    validate_code = main(["fixture", "validate", str(fixture_path)])
    validate_result = json.loads(capsys.readouterr().out)
    assert validate_code == 0
    assert validate_result["status"] == "valid"
    assert validate_result["fixture_id"].startswith("sha256:")

    exported = json.loads(fixture_path.read_text(encoding="utf-8"))
    (out_dir / "witnesses" / "w_001.json").unlink()
    exported_path = tmp_path / "portable.fixture.json"
    exported_path.write_text(json.dumps(exported), encoding="utf-8")
    validate_without_source = main(["fixture", "validate", str(exported_path)])
    portable_result = json.loads(capsys.readouterr().out)
    assert validate_without_source == 0
    assert portable_result["fixture_id"] == exported["fixture_id"]


def test_fixture_cli_validates_external_adapter_result(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    model = _model()
    model_path = tmp_path / "model.json"
    model_path.write_text(json.dumps(_model_raw()), encoding="utf-8")
    lineage = _lineage()
    lineage["model_locator"] = "model.json"
    fixture = export_fixture(model, _witness(model, "sanity_admitted"), lineage=lineage)
    fixture_path = tmp_path / "fixture.json"
    fixture_path.write_text(canonical_fixture_json(fixture) + "\n", encoding="utf-8")
    result_path = tmp_path / "adapter-result.json"
    result_path.write_text(
        json.dumps(_adapter_result(fixture)) + "\n",
        encoding="utf-8",
    )

    exit_code = main(
        [
            "fixture",
            "validate-adapter",
            str(fixture_path),
            str(result_path),
        ]
    )
    result = json.loads(capsys.readouterr().out)
    assert exit_code == 0, result["errors"]
    assert result["status"] == "valid"
    assert result["fixture_id"] == fixture["fixture_id"]
    assert result["claim_result_count"] == len(fixture["claims"])


def _comparison_model(model_id: str, expr: str) -> FormalModel:
    raw = _model_raw()
    raw["id"] = model_id
    raw["title"] = model_id
    raw["clauses"] = [{"id": "R1", "text": "Output follows the selected rule."}]
    raw["types"] = {}
    raw["inputs"] = {"n": {"type": "int", "min": 0, "max": 0}}
    raw["behavior"] = {"out": {"type": "int", "min": 0, "max": 1}}
    raw["obligations"] = [{"id": "rule", "source_clauses": ["R1"], "expr": expr}]
    raw["competing_readings"] = []
    raw["observers"] = []
    raw["consumer_assumptions"] = []
    raw["coverage"] = []
    return validate_model(raw)


def _comparison_lineage(*, mixed: bool = False) -> dict[str, Any]:
    lineage = deepcopy(_lineage())
    del lineage["model_locator"]
    lineage["operation"] = {"id": "compare", "assertion_id": None}
    lineage["mode"] = "mixed" if mixed else "contract"
    lineage["authority"] = "mixed" if mixed else "ratified"
    lineage["subjects"] = [
        {"role": "left", "locator": "left.json"},
        {"role": "right", "locator": "right.json"},
    ]
    return lineage


@pytest.mark.parametrize(
    ("left_expr", "right_expr", "kind"),
    [
        ("b.out <= 1", "b.out == 0", "comparison_left_only"),
        ("b.out == 0", "b.out <= 1", "comparison_right_only"),
        ("b.out <= 1", "b.out >= 1", "comparison_overlap"),
    ],
)
def test_export_every_comparison_witness_with_exact_both_subject_lineage(
    left_expr: str, right_expr: str, kind: str
) -> None:
    left = _comparison_model("left", left_expr)
    right = _comparison_model("right", right_expr)
    result = compare_contracts(
        left,
        right,
        SolverConfig(max_seconds=10.0),
        left_reading_pin={},
        right_reading_pin={},
    )
    witness = next(item for item in result.witnesses if item["kind"] == kind)

    fixture = export_fixture(left, witness, right=right, lineage=_comparison_lineage())

    assert fixture["kind"] == kind
    assert [item["role"] for item in fixture["origin"]["subjects"]] == ["left", "right"]
    assert [item["model_ast_digest"] for item in fixture["origin"]["subjects"]] == [
        left.model_ast_digest,
        right.model_ast_digest,
    ]
    assert fixture["origin"]["reading_pin"] == witness["reading_pins"]
    assert fixture["origin"]["observer_pin"] == witness["observer_pins"]
    assert validate_fixture(fixture, model=(left, right)) == fixture
    assert all("selected" not in key for key in fixture["scenario"])


def _probe_raw(expr: str, *, assertion_id: str = "candidate") -> dict[str, Any]:
    return {
        "schema_version": "underspec.probe/v1",
        "id": "implementation-probe",
        "title": "Implementation Probe",
        "inputs": {"n": {"type": "int", "min": 0, "max": 2}},
        "behavior": {"out": {"type": "int", "min": 0, "max": 2}},
        "assertions": [
            {
                "id": assertion_id,
                "scope": "bounded output policy",
                "expr": expr,
                "origins": [
                    {
                        "kind": "agent_hypothesis",
                        "id": "candidate-origin",
                        "text": "The candidate uses this bounded output policy.",
                    }
                ],
            }
        ],
    }


def _probe_lineage(*, operation: str, assertion_id: str | None = None) -> dict[str, Any]:
    lineage = deepcopy(_lineage())
    lineage["model_locator"] = "probe.json"
    lineage["operation"] = {"id": operation, "assertion_id": assertion_id}
    lineage["mode"] = "probe"
    lineage["authority"] = "agent_authored"
    return lineage


def test_export_probe_assertion_counterexample_and_inspect_totality_hole() -> None:
    config = SolverConfig(max_seconds=10.0)
    counterexample_probe = validate_probe(_probe_raw("b.out > x.n", assertion_id="advance"))
    refuted = refute_probe_assertion(counterexample_probe, "advance", config)
    assert refuted.witness is not None
    counterexample_fixture = export_fixture(
        counterexample_probe,
        refuted.witness,
        lineage=_probe_lineage(operation="refute", assertion_id="advance"),
    )
    assert counterexample_fixture["kind"] == "assertion_counterexample"
    assert counterexample_fixture["origin"]["subjects"][0]["kind"] == "probe"
    assert any(
        claim["subject"] == "assertion:advance" and claim["relation"] == "holds_for_behavior"
        for claim in counterexample_fixture["claims"]
    )

    hole_probe = validate_probe(_probe_raw("b.out > x.n"))
    inspected = inspect_probe_totality(hole_probe, config)
    assert inspected.witnesses
    hole_fixture = export_fixture(
        hole_probe,
        inspected.witnesses[0],
        lineage=_probe_lineage(operation="inspect"),
    )
    assert hole_fixture["kind"] == "totality_hole"
    assert validate_fixture(hole_fixture, model=hole_probe) == hole_fixture


def test_mixed_comparison_fixture_preserves_probe_and_contract_authority() -> None:
    probe_raw = _probe_raw("b.out == 0")
    probe_raw["inputs"]["n"] = {"type": "int", "min": 0, "max": 0}
    probe_raw["behavior"]["out"] = {"type": "int", "min": 0, "max": 1}
    probe = validate_probe(probe_raw)
    contract = _comparison_model("contract", "b.out <= 1")
    result = compare_subjects(
        probe,
        contract,
        SolverConfig(max_seconds=10.0),
        left_reading_pin={},
        right_reading_pin={},
    )
    witness = next(
        item for item in result.comparison.witnesses if item["kind"] == "comparison_overlap"
    )

    fixture = export_fixture(
        probe, witness, right=contract, lineage=_comparison_lineage(mixed=True)
    )

    assert [
        (subject["kind"], subject["mode"], subject["authority"])
        for subject in fixture["origin"]["subjects"]
    ] == [
        ("probe", "probe", "agent_authored"),
        ("model", "contract", "ratified"),
    ]
    assert fixture["origin"]["mode"] == "mixed"
    assert fixture["origin"]["authority"] == "mixed"
    assert {item["subject"] for item in fixture["claims"]} == {"left", "right"}
    assert validate_fixture(fixture, model=[probe, contract]) == fixture
    adapter_result = {
        "schema_version": ADAPTER_RESULT_SCHEMA_VERSION,
        "fixture_id": fixture["fixture_id"],
        "adapter": {"name": "test-double", "version": "1"},
        "observations": [
            {"subject": "left", "observer_id": None, "value": {"out": 0}},
            {"subject": "right", "observer_id": None, "value": {"out": 0}},
        ],
        "claim_results": [
            {
                "claim_id": claim["claim_id"],
                "status": "pass" if claim["subject"] == "left" else "not_evaluable",
            }
            for claim in fixture["claims"]
        ],
        "diagnostics": [],
    }
    assert validate_adapter_result(adapter_result, fixture=fixture) == adapter_result
    assert "selected_behavior" not in fixture["scenario"]


def _adapter_result(fixture: dict[str, Any]) -> dict[str, Any]:
    return {
        "schema_version": ADAPTER_RESULT_SCHEMA_VERSION,
        "fixture_id": fixture["fixture_id"],
        "adapter": {"name": "does.not.exist.Adapter", "version": "1.0"},
        "observations": [
            {
                "subject": fixture["scenario"]["subjects"][0]["id"],
                "observer_id": fixture["scenario"]["observations"][0]["observer_id"]
                if fixture["scenario"]["observations"]
                else None,
                "value": fixture["scenario"]["subjects"][0]["value"],
            }
        ],
        "claim_results": [
            {"claim_id": claim["claim_id"], "status": "not_evaluable"}
            for claim in fixture["claims"]
        ],
        "diagnostics": [],
    }


def test_adapter_result_is_strict_data_only_and_neutral(tmp_path: Path) -> None:
    model = _model()
    fixture = export_fixture(model, _witness(model, "sanity_admitted"), lineage=_lineage())
    raw = _adapter_result(fixture)
    path = tmp_path / "adapter-result.json"
    path.write_text(json.dumps(raw), encoding="utf-8")

    assert validate_adapter_result(raw, fixture=fixture) == raw
    assert load_adapter_result_file(path, fixture=fixture) == raw
    assert fixture == validate_fixture(fixture, model=model)
    assert all(item["status"] == "not_evaluable" for item in raw["claim_results"])


@pytest.mark.parametrize(
    "mutate",
    [
        lambda raw: raw.update({"fixture_id": "sha256:" + "0" * 64}),
        lambda raw: raw["claim_results"][0].update({"status": "maybe"}),
        lambda raw: raw["claim_results"].pop(),
        lambda raw: raw["adapter"].update({"module": "unexpected"}),
        lambda raw: raw["observations"][0].update({"value": "<redacted>"}),
    ],
)
def test_adapter_result_rejects_stale_malformed_and_redacted_output(mutate: Any) -> None:
    model = _model()
    fixture = export_fixture(model, _witness(model, "sanity_admitted"), lineage=_lineage())
    raw = _adapter_result(fixture)
    mutate(raw)

    with pytest.raises(UnderspecError):
        validate_adapter_result(raw, fixture=fixture)
