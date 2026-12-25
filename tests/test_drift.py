"""Tests for offline zero-LLM prose-drift detection."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from underspec.drift import check_prose_drift, normalized_prose_sha256
from underspec.model import validate_model


def _model_with_source(
    tmp_path: Path, spec_text: str, clause_text: str, line_start: int, line_end: int
) -> tuple[Any, Path]:
    spec_path = tmp_path / "spec.md"
    spec_path.write_text(spec_text, encoding="utf-8", newline="")
    raw = {
        "schema_version": "underspec.model/v1",
        "id": "drift-test",
        "title": "Drift test",
        "source_file": "spec.md",
        "clauses": [
            {
                "id": "R1",
                "text": clause_text,
                "file": "spec.md",
                "line_start": line_start,
                "line_end": line_end,
                "sha256": normalized_prose_sha256(clause_text),
            }
        ],
        "inputs": {"a": {"type": "int", "min": 0, "max": 2}},
        "behavior": {"b": {"type": "int", "min": 0, "max": 2}},
        "obligations": [{"id": "R1_eq", "source_clauses": ["R1"], "expr": "b.b == x.a"}],
    }
    return validate_model(raw), spec_path


def test_clean_match_handles_crlf_and_trailing_spaces(tmp_path: Path) -> None:
    model, _ = _model_with_source(
        tmp_path,
        "# Spec\r\nOutput equals input.   \r\n",
        "Output equals input.",
        2,
        2,
    )
    report = check_prose_drift(model, base_dir=tmp_path)
    assert not report.substantive
    assert not report.warnings
    assert report.incomplete_reasons == []


def test_line_shifted_is_non_blocking_warning(tmp_path: Path) -> None:
    model, spec_path = _model_with_source(
        tmp_path,
        "# Spec\nOutput equals input.\n",
        "Output equals input.",
        2,
        2,
    )
    spec_path.write_text("# Spec\n\nIntro paragraph.\n\nOutput equals input.\n", encoding="utf-8")
    report = check_prose_drift(model, base_dir=tmp_path)
    assert not report.substantive
    assert report.incomplete_reasons == []
    assert len(report.warnings) == 1
    assert report.warnings[0].code == "line_shifted"


def test_text_changed_and_clause_missing_are_substantive(tmp_path: Path) -> None:
    model, spec_path = _model_with_source(
        tmp_path,
        "# Spec\nOutput equals input.\n",
        "Output equals input.",
        2,
        2,
    )
    spec_path.write_text("# Spec\nOutput is double input.\n", encoding="utf-8")
    report = check_prose_drift(model, base_dir=tmp_path)
    assert report.substantive
    assert report.stale_clause_ids == frozenset({"R1"})
    assert report.incomplete_reasons == ["source_prose_drifted"]

    spec_path.unlink()
    missing_report = check_prose_drift(model, base_dir=tmp_path)
    assert missing_report.substantive
    assert missing_report.clause_drifts[0].kind == "clause_missing"


def test_unindexed_file_change_detected_when_expected_sha_differs(tmp_path: Path) -> None:
    model, spec_path = _model_with_source(
        tmp_path,
        "# Spec\nOutput equals input.\n",
        "Output equals input.",
        2,
        2,
    )
    initial_sha = normalized_prose_sha256(spec_path.read_text(encoding="utf-8"))
    spec_path.write_text(
        "# Spec\nOutput equals input.\n\nNew unindexed requirement added here.\n",
        encoding="utf-8",
    )
    report = check_prose_drift(model, base_dir=tmp_path, expected_source_file_sha256=initial_sha)
    assert report.substantive
    assert report.unindexed_file_change is True
    assert report.incomplete_reasons == ["source_prose_drifted"]
