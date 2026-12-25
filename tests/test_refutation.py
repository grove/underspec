"""Tests for named-assertion refutation in Exploratory Probes."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from underspec.cli import main
from underspec.errors import UnderspecError
from underspec.evaluate import replay_witness
from underspec.probe import validate_probe
from underspec.refutation import build_refute_summary, refute_probe_assertion
from underspec.solver import SolverConfig


def _probe(*, assertions: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    return {
        "schema_version": "underspec.probe/v1",
        "id": "refund-idempotence",
        "title": "Refund idempotence hypothesis",
        "inputs": {"attempt": {"type": "int", "min": 0, "max": 2}},
        "behavior": {"remaining": {"type": "int", "min": 0, "max": 2}},
        "assertions": assertions
        or [
            {
                "id": "always_advance",
                "scope": "bounded single refund transition",
                "expr": "b.remaining > x.attempt",
                "origins": [
                    {
                        "kind": "agent_hypothesis",
                        "id": "refund_advances",
                        "text": "Every retry advances the refund state.",
                    }
                ],
            }
        ],
    }


def _assertion(assertion_id: str, expr: str) -> dict[str, Any]:
    return {
        "id": assertion_id,
        "scope": "bounded refund state transition",
        "expr": expr,
        "origins": [
            {
                "kind": "agent_hypothesis",
                "id": f"{assertion_id}_origin",
                "text": f"{assertion_id} is an agent hypothesis.",
            }
        ],
    }


def test_refute_named_assertion_produces_replayable_counterexample() -> None:
    probe = validate_probe(_probe())
    result = refute_probe_assertion(probe, "always_advance", SolverConfig(max_seconds=10.0))
    summary = build_refute_summary(result)

    assert result.exit_code == 10
    assert result.witness is not None
    assert result.witness["kind"] == "assertion_counterexample"
    assert result.witness["assertion_id"] == "always_advance"
    outcome = replay_witness(probe.to_semantic_model(), result.witness)
    assert outcome.ok
    assert outcome.digest_match
    assert summary["operation"]["claim"] == "named_assertion_refuted_in_declared_probe_scope"
    assert summary["subjects"][0]["authority"] == "agent_authored"


def test_refute_scoped_non_finding_is_not_assertion_proof() -> None:
    assertions = [
        _assertion("exact_transition", "b.remaining == x.attempt"),
        _assertion("non_decreasing", "b.remaining >= x.attempt"),
    ]
    probe = validate_probe(_probe(assertions=assertions))
    result = refute_probe_assertion(probe, "non_decreasing", SolverConfig(max_seconds=10.0))
    summary = build_refute_summary(result)

    assert result.exit_code == 0
    assert result.witness is None
    assert summary["status"] == "no_finding"
    assert (
        summary["operation"]["claim"]
        == "no_counterexample_to_named_assertion_in_declared_probe_scope"
    )
    assert "true" not in summary["operation"]["claim"]
    assert summary["clean_scope"] is None


def test_refute_background_conflict_and_unknown_remain_incomplete() -> None:
    assertions = [
        _assertion("stay", "b.remaining == x.attempt"),
        _assertion("advance", "b.remaining > x.attempt"),
        _assertion("candidate", "b.remaining <= x.attempt"),
    ]
    probe = validate_probe(_probe(assertions=assertions))
    inconsistent = refute_probe_assertion(probe, "candidate", SolverConfig(max_seconds=10.0))
    timeout = refute_probe_assertion(
        validate_probe(_probe()), "always_advance", SolverConfig(max_seconds=0.0)
    )

    assert inconsistent.exit_code == 20
    assert inconsistent.incomplete_reasons == ("probe_background_inconsistent",)
    assert inconsistent.witness is None
    assert timeout.exit_code == 20
    assert timeout.incomplete_reasons == ("timeout",)


def test_refute_unknown_assertion_is_input_error() -> None:
    with pytest.raises(UnderspecError) as exc_info:
        refute_probe_assertion(
            validate_probe(_probe()),
            "missing",
            SolverConfig(max_seconds=10.0),
        )
    assert any(item.code == "unknown_assertion" for item in exc_info.value.diagnostics)


def test_refute_cli_writes_replayable_evidence(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    probe_path = tmp_path / "probe.json"
    probe_path.write_text(json.dumps(_probe()), encoding="utf-8")
    out_dir = tmp_path / "out"

    exit_code = main(
        [
            "refute",
            str(probe_path),
            "--assertion",
            "always_advance",
            "--out",
            str(out_dir),
        ]
    )
    result = json.loads(capsys.readouterr().out)
    assert exit_code == 10
    assert result["operation"]["assertion_id"] == "always_advance"
    witness_paths = list((out_dir / "witnesses").glob("*.json"))
    assert len(witness_paths) == 1

    replay_code = main(["replay", str(probe_path), str(witness_paths[0])])
    replay_result = json.loads(capsys.readouterr().out)
    assert replay_code == 0
    assert replay_result["replayed_witnesses"][0]["ok"] is True
