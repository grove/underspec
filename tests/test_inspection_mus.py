"""Tests for focused deterministic minimal-UNSAT-core inspection."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

from underspec.drift import normalized_prose_sha256
from underspec.inspection import build_mus_inspect_summary, inspect_mus
from underspec.model import FormalModel, validate_model
from underspec.probe import validate_probe
from underspec.solver import SolverConfig


def _probe(*, conflicting: bool = True) -> dict[str, Any]:
    relation = "b.next > x.current" if conflicting else "b.next >= x.current"
    return {
        "schema_version": "underspec.probe/v1",
        "id": "conflicting-retry",
        "title": "Retry transition conflict",
        "inputs": {"current": {"type": "int", "min": 0, "max": 1}},
        "behavior": {"next": {"type": "int", "min": 0, "max": 2}},
        "assertions": [
            {
                "id": "retain",
                "scope": "same state must remain admitted",
                "expr": "b.next == x.current",
                "origins": [
                    {
                        "kind": "owner_statement",
                        "id": "owner_retain",
                        "text": "A retry may retain the current state.",
                    }
                ],
            },
            {
                "id": "advance",
                "scope": "the next state must advance",
                "expr": relation,
                "origins": [
                    {
                        "kind": "agent_hypothesis",
                        "id": "advance_hypothesis",
                        "text": "A retry always advances the bounded state.",
                    }
                ],
            },
        ],
    }


def _model() -> FormalModel:
    text = "A retry may retain state and must advance."
    return validate_model(
        {
            "schema_version": "underspec.model/v1",
            "id": "retry-contract",
            "title": "Retry Contract",
            "clauses": [{"id": "R1", "text": text}],
            "inputs": {"current": {"type": "int", "min": 0, "max": 1}},
            "behavior": {"next": {"type": "int", "min": 0, "max": 2}},
            "obligations": [
                {
                    "id": "retain",
                    "source_clauses": ["R1"],
                    "expr": "b.next == x.current",
                },
                {
                    "id": "advance",
                    "source_clauses": ["R1"],
                    "expr": "b.next > x.current",
                },
            ],
        }
    )


def _decisions(model: FormalModel) -> dict[str, Any]:
    return {
        "schema_version": "underspec.decisions/v1",
        "model_id": model.id,
        "trust_gate": {
            "status": "approved",
            "approved_by": "owner",
            "approved_at": "2026-12-25T00:00:00Z",
            "model_ast_digest": model.model_ast_digest,
            "source_clauses_digest": model.source_clauses_digest,
            "reviewed_clauses": [
                {
                    "clause_id": "R1",
                    "sha256": normalized_prose_sha256(model.clauses[0].text),
                }
            ],
        },
        "pinned_readings": {},
        "dispositions": [],
        "regression_witnesses": [],
    }


def test_probe_mus_returns_deterministic_origin_rich_core() -> None:
    result = inspect_mus(validate_probe(_probe()), SolverConfig(max_seconds=10.0))
    summary = build_mus_inspect_summary(result)

    assert result.exit_code == 10
    assert [item["id"] for item in result.blame_core] == ["advance", "retain"]
    assert all(item["origin_classes"] for item in result.blame_core)
    assert summary["operation"]["portable_witness"] is False
    assert summary["subjects"][0]["authority"] == "agent_authored"
    assert summary["subjects"][0]["mode"] == "probe"
    assert summary["findings"][0]["witness_ids"] == []


def test_probe_mus_no_finding_and_timeout_are_distinct() -> None:
    no_finding = inspect_mus(
        validate_probe(_probe(conflicting=False)), SolverConfig(max_seconds=10.0)
    )
    incomplete = inspect_mus(validate_probe(_probe()), SolverConfig(max_seconds=0.0))

    assert no_finding.exit_code == 0
    assert no_finding.status == "no_finding"
    assert incomplete.exit_code == 20
    assert incomplete.incomplete_reasons == ("timeout",)
    assert incomplete.blame_core == ()


def test_contract_mus_preserves_ratified_authority_and_pins() -> None:
    model = _model()
    result = inspect_mus(
        model,
        SolverConfig(max_seconds=10.0),
        authority="ratified",
    )
    summary = build_mus_inspect_summary(result)

    assert result.exit_code == 10
    assert summary["subjects"][0]["mode"] == "contract"
    assert summary["subjects"][0]["authority"] == "ratified"
    assert summary["full_spec_clean_eligible"] is False
    assert [item["id"] for item in result.blame_core] == ["advance", "retain"]


def test_inspect_mus_cli_supports_probe_and_ratified_contract(tmp_path: Path) -> None:
    probe_path = tmp_path / "probe.json"
    probe_path.write_text(json.dumps(_probe()), encoding="utf-8")
    probe_proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "underspec.cli",
            "inspect",
            str(probe_path),
            "mus",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert probe_proc.returncode == 10
    assert json.loads(probe_proc.stdout)["subjects"][0]["authority"] == "agent_authored"

    model = _model()
    model_path = tmp_path / "model.json"
    model_path.write_text(
        json.dumps(
            {
                "schema_version": "underspec.model/v1",
                "id": model.id,
                "title": model.title,
                "clauses": [{"id": clause.id, "text": clause.text} for clause in model.clauses],
                "inputs": {"current": {"type": "int", "min": 0, "max": 1}},
                "behavior": {"next": {"type": "int", "min": 0, "max": 2}},
                "obligations": [
                    {
                        "id": "retain",
                        "source_clauses": ["R1"],
                        "expr": "b.next == x.current",
                    },
                    {
                        "id": "advance",
                        "source_clauses": ["R1"],
                        "expr": "b.next > x.current",
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    decisions_path = tmp_path / "decisions.json"
    decisions_path.write_text(json.dumps(_decisions(model)), encoding="utf-8")
    contract_proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "underspec.cli",
            "inspect",
            str(model_path),
            "mus",
            "--decisions",
            str(decisions_path),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert contract_proc.returncode == 10
    contract_result = json.loads(contract_proc.stdout)
    assert contract_result["subjects"][0]["mode"] == "contract"
    assert contract_result["subjects"][0]["authority"] == "ratified"


def test_inspect_mus_requires_explicit_contract_reading(tmp_path: Path) -> None:
    model_path = tmp_path / "model.json"
    model_path.write_text(
        json.dumps(
            {
                "schema_version": "underspec.model/v1",
                "id": "reading-model",
                "title": "Reading model",
                "clauses": [
                    {"id": "R1", "text": "Interpretation is unresolved."},
                ],
                "inputs": {"current": {"type": "int", "values": [0]}},
                "behavior": {"next": {"type": "int", "values": [0, 1]}},
                "competing_readings": [
                    {
                        "id": "CR",
                        "source_clauses": ["R1"],
                        "readings": [
                            {"id": "stay", "expr": "b.next == x.current"},
                            {"id": "advance", "expr": "b.next > x.current"},
                        ],
                    }
                ],
                "obligations": [
                    {
                        "id": "bounded",
                        "source_clauses": ["R1"],
                        "expr": "b.next >= x.current",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "underspec.cli",
            "inspect",
            str(model_path),
            "mus",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 2
    assert "unpinned_reading" in {error["code"] for error in json.loads(proc.stdout)["errors"]}


def test_inspect_mus_rejects_owner_reading_override(tmp_path: Path) -> None:
    model_raw = {
        "schema_version": "underspec.model/v1",
        "id": "owner-pinned",
        "title": "Owner pinned model",
        "clauses": [{"id": "R1", "text": "The boundary reading is selected by the owner."}],
        "inputs": {"current": {"type": "int", "values": [0]}},
        "behavior": {"next": {"type": "int", "values": [0, 1]}},
        "competing_readings": [
            {
                "id": "CR",
                "source_clauses": ["R1"],
                "readings": [
                    {"id": "stay", "expr": "b.next == 0"},
                    {"id": "advance", "expr": "b.next == 1"},
                ],
            }
        ],
        "obligations": [
            {
                "id": "bounded",
                "source_clauses": ["R1"],
                "expr": "b.next >= x.current",
            }
        ],
    }
    model_path = tmp_path / "model.json"
    model_path.write_text(json.dumps(model_raw), encoding="utf-8")
    model = validate_model(model_raw)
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
                "pinned_readings": {"CR": "stay"},
                "dispositions": [],
                "regression_witnesses": [],
            }
        ),
        encoding="utf-8",
    )
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "underspec.cli",
            "inspect",
            str(model_path),
            "mus",
            "--decisions",
            str(decisions_path),
            "--reading",
            "CR=advance",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 2
    assert "owner_pin_override" in {error["code"] for error in json.loads(proc.stdout)["errors"]}
