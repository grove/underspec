"""Tests for scoped Exploratory Probes and focused totality inspection."""

from __future__ import annotations

import copy
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from underspec.drift import normalized_prose_sha256
from underspec.errors import UnderspecError
from underspec.evaluate import replay_witness
from underspec.probe import (
    build_probe_inspect_summary,
    inspect_probe_totality,
    validate_probe,
)
from underspec.solver import SolverConfig


def _origin(kind: str) -> dict[str, Any]:
    text = "The response advances within the bounded usage domain."
    origin: dict[str, Any] = {
        "kind": kind,
        "id": f"{kind}_ref",
        "text": text,
    }
    if kind == "source_clause":
        origin["sha256"] = normalized_prose_sha256(text)
        origin["file"] = "spec.md"
        origin["line_start"] = 7
        origin["line_end"] = 7
    return origin


def _probe(*, expr: str = "b.next == x.current", kind: str = "agent_hypothesis") -> dict[str, Any]:
    return {
        "schema_version": "underspec.probe/v1",
        "id": "rate-limit-next",
        "title": "Rate limit next-state feasibility",
        "anchor": {
            "id": "rate-limit-v1",
            "model_ast_digest": "sha256:" + "1" * 64,
        },
        "inputs": {"current": {"type": "int", "min": 0, "max": 2}},
        "behavior": {"next": {"type": "int", "min": 0, "max": 2}},
        "assertions": [
            {
                "id": "advance",
                "scope": "bounded single-step rate-limit state transition",
                "expr": expr,
                "origins": [_origin(kind)],
            }
        ],
    }


@pytest.mark.parametrize(
    "kind",
    ["source_clause", "owner_statement", "agent_hypothesis", "environment_fact"],
)
def test_probe_accepts_every_classified_origin(kind: str) -> None:
    probe = validate_probe(_probe(kind=kind))
    assert probe.assertions[0].origins[0].kind == kind
    assert probe.probe_digest.startswith("sha256:")


def test_probe_rejects_orphan_assertion_and_unscoped_claim() -> None:
    orphan = _probe()
    orphan["assertions"][0]["origins"] = []
    unscoped = _probe()
    del unscoped["assertions"][0]["scope"]

    with pytest.raises(UnderspecError) as orphan_exc:
        validate_probe(orphan)
    with pytest.raises(UnderspecError) as scope_exc:
        validate_probe(unscoped)

    assert any(d.code == "orphan_assertion" for d in orphan_exc.value.diagnostics)
    assert any(d.code == "invalid_scope" for d in scope_exc.value.diagnostics)


def test_probe_source_clause_digest_and_unknown_defaults_fail_closed() -> None:
    wrong_digest = _probe(kind="source_clause")
    wrong_digest["assertions"][0]["origins"][0]["sha256"] = "sha256:" + "0" * 64
    unknown_field = _probe()
    unknown_field["default_behavior"] = "allow"

    with pytest.raises(UnderspecError) as digest_exc:
        validate_probe(wrong_digest)
    with pytest.raises(UnderspecError) as field_exc:
        validate_probe(unknown_field)

    assert any(d.code == "invalid_source_digest" for d in digest_exc.value.diagnostics)
    assert any(d.code == "unknown_field" for d in field_exc.value.diagnostics)


def test_inspect_totality_finds_replayable_probe_hole() -> None:
    probe = validate_probe(_probe(expr="b.next > x.current"))
    result = inspect_probe_totality(probe, SolverConfig(max_seconds=10.0))

    assert result.exit_code == 10
    assert result.status == "findings"
    assert result.totality_tier == "tier1"
    assert result.incomplete_reasons == ()
    assert len(result.witnesses) == 1
    witness = result.witnesses[0]
    outcome = replay_witness(probe.to_semantic_model(), witness)
    assert outcome.ok
    assert outcome.digest_match

    summary = build_probe_inspect_summary(result)
    assert summary["full_spec_clean_eligible"] is False
    assert summary["clean_scope"] is None
    assert summary["operation"]["name"] == "inspect"
    assert summary["operation"]["query"] == "totality"
    assert summary["subjects"][0]["mode"] == "probe"
    assert summary["subjects"][0]["authority"] == "agent_authored"


def test_inspect_totality_no_finding_is_only_scoped_probe_evidence() -> None:
    result = inspect_probe_totality(validate_probe(_probe()), SolverConfig(max_seconds=10.0))
    summary = build_probe_inspect_summary(result)

    assert result.exit_code == 0
    assert summary["status"] == "no_finding"
    assert summary["operation"]["claim"] == "no_totality_hole_found_in_declared_probe_scope"
    assert "clean" not in summary["operation"]["claim"]
    assert summary["full_spec_clean_eligible"] is False


def test_inspect_totality_timeout_stays_incomplete() -> None:
    result = inspect_probe_totality(
        validate_probe(_probe(expr="b.next > x.current")),
        SolverConfig(max_seconds=0.0),
    )
    summary = build_probe_inspect_summary(result)

    assert result.exit_code == 20
    assert result.status == "incomplete"
    assert summary["incomplete_reasons"] == ["timeout"]
    assert summary["operation"]["claim"] == "probe_result_incomplete"
    assert result.witnesses == ()


def test_probe_digest_changes_with_semantic_or_origin_evidence() -> None:
    raw = _probe()
    first = validate_probe(copy.deepcopy(raw))
    raw["assertions"][0]["expr"] = "b.next >= x.current"
    semantic_change = validate_probe(raw)
    assert first.probe_digest != semantic_change.probe_digest

    renamed = _probe()
    renamed["title"] = "A display-only title change"
    assert first.probe_digest == validate_probe(renamed).probe_digest


def test_inspect_totality_cli_and_probe_witness_replay(tmp_path: Path) -> None:
    probe_path = tmp_path / "probe.json"
    probe_path.write_text(json.dumps(_probe(expr="b.next > x.current")), encoding="utf-8")
    out_dir = tmp_path / "out"
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "underspec.cli",
            "inspect",
            str(probe_path),
            "totality",
            "--out",
            str(out_dir),
            "--max-seconds",
            "10",
        ],
        capture_output=True,
        text=True,
        check=False,
    )

    assert proc.returncode == 10
    result = json.loads(proc.stdout)
    assert result["subjects"][0]["mode"] == "probe"
    assert result["operation"]["claim"] == "probe_totality_finding"
    assert (out_dir / "summary.json").is_file()
    witness_paths = list((out_dir / "witnesses").glob("*.json"))
    assert len(witness_paths) == 1

    replay = subprocess.run(
        [
            sys.executable,
            "-m",
            "underspec.cli",
            "replay",
            str(probe_path),
            *[str(path) for path in witness_paths],
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert replay.returncode == 0
    replay_result = json.loads(replay.stdout)
    assert replay_result["digest_match"] is True
    assert replay_result["replayed_witnesses"][0]["ok"] is True
    assert replay_result["subjects"][0]["authority"] == "agent_authored"


def test_inspect_invalid_probe_exits_2(tmp_path: Path) -> None:
    raw = _probe()
    raw["assertions"][0]["origins"] = []
    probe_path = tmp_path / "bad-probe.json"
    probe_path.write_text(json.dumps(raw), encoding="utf-8")

    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "underspec.cli",
            "inspect",
            str(probe_path),
            "totality",
        ],
        capture_output=True,
        text=True,
        check=False,
    )

    assert proc.returncode == 2
    result = json.loads(proc.stdout)
    assert result["status"] == "input_error"
    assert any(error["code"] == "orphan_assertion" for error in result["errors"])
