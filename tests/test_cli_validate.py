"""CLI tests for `underspec validate` and `underspec --version`."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

from underspec import MODEL_SCHEMA_VERSION, RESULT_SCHEMA_VERSION, __version__
from underspec.drift import normalized_prose_sha256


def _run_cli(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "underspec.cli", *args],
        capture_output=True,
        text=True,
        check=False,
    )


def _write_model(tmp_path: Path, payload: dict[str, Any]) -> Path:
    path = tmp_path / "model.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _sample_model_with_spec(tmp_path: Path) -> tuple[Path, Path]:
    clause_text = "Output must equal input."
    spec_path = tmp_path / "spec.md"
    spec_path.write_text(f"# Spec\n{clause_text}\n", encoding="utf-8")
    model_path = _write_model(
        tmp_path,
        {
            "schema_version": "underspec.model/v1",
            "id": "cli-sample",
            "title": "CLI sample",
            "source_file": "spec.md",
            "clauses": [
                {
                    "id": "R1",
                    "text": clause_text,
                    "file": "spec.md",
                    "line_start": 2,
                    "line_end": 2,
                    "sha256": normalized_prose_sha256(clause_text),
                }
            ],
            "inputs": {"a": {"type": "int", "min": 0, "max": 3}},
            "behavior": {"r": {"type": "int", "min": 0, "max": 3}},
            "obligations": [{"id": "R1_eq", "source_clauses": ["R1"], "expr": "b.r == x.a"}],
        },
    )
    return model_path, spec_path


def test_version_flag_reports_cli_schema_and_z3() -> None:
    proc = _run_cli("--version")
    assert proc.returncode == 0
    assert f"underspec {__version__}" in proc.stdout
    assert f"model={MODEL_SCHEMA_VERSION}" in proc.stdout
    assert f"result={RESULT_SCHEMA_VERSION}" in proc.stdout
    assert "z3=" in proc.stdout


def test_validate_clean_and_result_envelope(tmp_path: Path) -> None:
    model_path, _ = _sample_model_with_spec(tmp_path)
    proc = _run_cli("validate", str(model_path))
    assert proc.returncode == 0
    data = json.loads(proc.stdout)
    assert data["schema_version"] == RESULT_SCHEMA_VERSION
    assert data["tool_version"] == __version__
    assert data["command"] == "validate"
    assert data["status"] == "valid"
    assert data["exit_code"] == 0
    assert data["model_id"] == "cli-sample"
    assert data["model_ast_digest"].startswith("sha256:")
    assert data["source_clauses_digest"].startswith("sha256:")
    assert data["full_spec_clean_eligible"] is True
    assert data["clean_scope"] == "full_spec"
    assert data["incomplete_reasons"] == []
    assert data["errors"] == []


def test_validate_line_shifted_stays_exit_0_with_warning(tmp_path: Path) -> None:
    model_path, spec_path = _sample_model_with_spec(tmp_path)
    spec_path.write_text(
        "# Spec\n\nAdded header note.\nOutput must equal input.\n", encoding="utf-8"
    )
    proc = _run_cli("validate", str(model_path))
    assert proc.returncode == 0
    data = json.loads(proc.stdout)
    assert data["status"] == "valid"
    assert data["warnings"][0]["code"] == "line_shifted"


def test_validate_substantive_drift_exits_20_and_skip_source_check_exits_0_model_only(
    tmp_path: Path,
) -> None:
    model_path, spec_path = _sample_model_with_spec(tmp_path)
    spec_path.write_text("# Spec\nOutput must be strictly greater than input.\n", encoding="utf-8")

    proc_drift = _run_cli("validate", str(model_path))
    assert proc_drift.returncode == 20
    data_drift = json.loads(proc_drift.stdout)
    assert data_drift["status"] == "incomplete"
    assert data_drift["exit_code"] == 20
    assert data_drift["incomplete_reasons"] == ["source_prose_drifted"]
    assert data_drift["full_spec_clean_eligible"] is False
    assert data_drift["clean_scope"] is None

    proc_skip = _run_cli("validate", str(model_path), "--skip-source-check")
    assert proc_skip.returncode == 0
    data_skip = json.loads(proc_skip.stdout)
    assert data_skip["status"] == "valid"
    assert data_skip["clean_scope"] == "model_only"
    assert data_skip["full_spec_clean_eligible"] is False


def test_validate_invalid_model_and_missing_file_exit_2(tmp_path: Path) -> None:
    bad_path = _write_model(tmp_path, {"schema_version": "bad/v0"})
    proc_bad = _run_cli("validate", str(bad_path))
    assert proc_bad.returncode == 2
    data_bad = json.loads(proc_bad.stdout)
    assert data_bad["status"] == "input_error"
    assert data_bad["exit_code"] == 2
    assert data_bad["errors"]

    proc_missing = _run_cli("validate", str(tmp_path / "does-not-exist.json"))
    assert proc_missing.returncode == 2
    assert json.loads(proc_missing.stdout)["status"] == "input_error"
