"""Tests for `underspec recheck`, `underspec.decisions/v1` drift/invalidation, and CI lifecycle."""

from __future__ import annotations

import copy
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

from underspec.decisions import evaluate_decisions_freshness, validate_decisions
from underspec.drift import check_prose_drift, normalized_prose_sha256
from underspec.model import validate_model


def _write_json(path: Path, data: dict[str, Any]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    return path


def _run_cli(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "underspec.cli", *args],
        capture_output=True,
        text=True,
        check=False,
    )


def _resume_raw(
    model_id: str,
    *,
    extra_obligations: list[dict[str, Any]] | None = None,
    domain_expr: str | None = None,
    source_file: str | None = None,
    clause_lines: dict[str, tuple[str, int, int]] | None = None,
) -> dict[str, Any]:
    clauses_data = clause_lines or {
        "R2": ("Send every higher ID and no lower ID.", 2, 2),
        "R3": ("Response IDs must be strictly increasing.", 3, 3),
        "O1": ("Additive subscriber sums every delivery.", 4, 4),
    }
    clauses: list[dict[str, Any]] = []
    for cid, (text, ls, le) in clauses_data.items():
        c: dict[str, Any] = {"id": cid, "text": text}
        if source_file is not None:
            c["file"] = source_file
            c["line_start"] = ls
            c["line_end"] = le
            c["sha256"] = normalized_prose_sha256(text)
        clauses.append(c)

    obligations: list[dict[str, Any]] = [
        {
            "id": "R2_higher",
            "source_clauses": ["R2"],
            "expr": "forall e in [7, 8]: e > x.checkpoint implies contains(b.resp, e)",
        },
        {
            "id": "R2_no_lower",
            "source_clauses": ["R2"],
            "expr": "forall e in b.resp: e >= x.checkpoint",
        },
        {
            "id": "R3_increasing",
            "source_clauses": ["R3"],
            "expr": (
                "distinct(b.resp) and (len(b.resp) < 2 or get(b.resp, 0, 0) < get(b.resp, 1, 0))"
            ),
        },
    ]
    if extra_obligations:
        obligations.extend(extra_obligations)

    raw: dict[str, Any] = {
        "schema_version": "underspec.model/v1",
        "id": model_id,
        "title": "Resume stream checkpoint",
        "clauses": clauses,
        "types": {"EventId": {"type": "int", "values": [7, 8]}},
        "inputs": {"checkpoint": {"type": "int", "values": [6, 7, 8]}},
        "behavior": {
            "resp": {"type": "seq", "of": {"type": "ref", "name": "EventId"}, "max_len": 2}
        },
        "obligations": obligations,
        "observers": [
            {
                "id": "sum_all",
                "consumer": "Additive subscriber",
                "source_clauses": ["O1"],
                "expr": (
                    "(if x.checkpoint >= 7 then 5 else 0) + "
                    "(if x.checkpoint >= 8 then 2 else 0) + "
                    "(sum e in b.resp: if e == 7 then 5 else 2)"
                ),
            }
        ],
    }
    if source_file is not None:
        raw["source_file"] = source_file
    if domain_expr is not None:
        raw["domain_constraints"] = [{"id": "D_cp", "source_clauses": ["R2"], "expr": domain_expr}]
    return raw


def test_recheck_clean_weak_fix_totality_domain_and_introduced_behavior(tmp_path: Path) -> None:
    base_path = _write_json(tmp_path / "base.json", _resume_raw("resume-v1"))

    # 1. Clean strict narrowing edit passes exit 0.
    clean_path = _write_json(
        tmp_path / "clean.json",
        _resume_raw(
            "resume-v2",
            extra_obligations=[
                {
                    "id": "R2_strict",
                    "source_clauses": ["R2"],
                    "expr": "not contains(b.resp, x.checkpoint)",
                }
            ],
        ),
    )
    proc_clean = _run_cli("recheck", str(base_path), str(clean_path))
    assert proc_clean.returncode == 0
    assert json.loads(proc_clean.stdout)["status"] == "clean"

    # 2. Weak fix (protects only checkpoint 7) fails exit 10 with checkpoint 8 divergence.
    weak_path = _write_json(
        tmp_path / "weak.json",
        _resume_raw(
            "resume-weak",
            extra_obligations=[
                {
                    "id": "R2_only_7",
                    "source_clauses": ["R2"],
                    "expr": "x.checkpoint != 7 or not contains(b.resp, 7)",
                }
            ],
        ),
    )
    proc_weak = _run_cli("recheck", str(base_path), str(weak_path))
    assert proc_weak.returncode == 10
    weak_data = json.loads(proc_weak.stdout)
    div = next(f for f in weak_data["findings"] if f["kind"] == "divergence")
    assert div["sample_witnesses"][0]["input"]["checkpoint"] == 8

    # 3. Totality regression (no valid behavior at checkpoint 8) fails exit 10.
    hole_path = _write_json(
        tmp_path / "hole.json",
        _resume_raw(
            "resume-hole",
            extra_obligations=[
                {
                    "id": "R2_bad_no_8",
                    "source_clauses": ["R2"],
                    "expr": "x.checkpoint != 8",
                }
            ],
        ),
    )
    proc_hole = _run_cli("recheck", str(base_path), str(hole_path))
    assert proc_hole.returncode == 10
    assert any(f["kind"] == "totality_hole" for f in json.loads(proc_hole.stdout)["findings"])

    # 4. Domain-shrinking edit fails exit 10 with regression.
    shrunk_path = _write_json(
        tmp_path / "shrunk.json",
        _resume_raw(
            "resume-shrunk",
            domain_expr="x.checkpoint != 7",
            extra_obligations=[
                {
                    "id": "R2_strict",
                    "source_clauses": ["R2"],
                    "expr": "not contains(b.resp, x.checkpoint)",
                }
            ],
        ),
    )
    proc_shrunk = _run_cli("recheck", str(base_path), str(shrunk_path))
    assert proc_shrunk.returncode == 10
    assert any(
        f["group_id"] == "recheck_domain_shrunk" for f in json.loads(proc_shrunk.stdout)["findings"]
    )

    # 5. Introduced behavior (relaxing R2_no_lower) fails exit 10 with regression.
    expanded_raw = _resume_raw("resume-expanded")
    expanded_raw["obligations"] = [
        o for o in expanded_raw["obligations"] if o["id"] != "R2_no_lower"
    ]
    expanded_path = _write_json(tmp_path / "expanded.json", expanded_raw)
    proc_exp = _run_cli("recheck", str(base_path), str(expanded_path))
    assert proc_exp.returncode == 10
    assert any(
        f["group_id"] == "recheck_introduced_behavior"
        for f in json.loads(proc_exp.stdout)["findings"]
    )


def test_recheck_open_vs_resolved_requires_explicit_baseline_reading(tmp_path: Path) -> None:
    base_raw = _resume_raw("resume-open")
    base_raw["clauses"].append({"id": "R4", "text": "Boundary policy."})
    base_raw["competing_readings"] = [
        {
            "id": "CR_boundary",
            "source_clauses": ["R4"],
            "readings": [
                {"id": "strict", "expr": "not contains(b.resp, x.checkpoint)"},
                {"id": "inclusive", "expr": "len(b.resp) >= 0"},
            ],
        }
    ]
    base_path = _write_json(tmp_path / "base_open.json", base_raw)

    rev_raw = _resume_raw(
        "resume-resolved",
        extra_obligations=[
            {
                "id": "R2_strict",
                "source_clauses": ["R2"],
                "expr": "not contains(b.resp, x.checkpoint)",
            }
        ],
    )
    rev_path = _write_json(tmp_path / "rev_resolved.json", rev_raw)

    # Unpinned open-vs-resolved -> exit 2.
    proc_unpinned = _run_cli("recheck", str(base_path), str(rev_path))
    assert proc_unpinned.returncode == 2
    assert json.loads(proc_unpinned.stdout)["status"] == "input_error"

    # Explicit --baseline-reading matching the resolved rule -> exit 0!
    proc_pinned = _run_cli(
        "recheck",
        str(base_path),
        str(rev_path),
        "--baseline-reading",
        "CR_boundary=strict",
    )
    assert proc_pinned.returncode == 0
    assert json.loads(proc_pinned.stdout)["status"] == "clean"


def test_decisions_freshness_and_invalidation_rules(tmp_path: Path) -> None:
    spec_text = (
        "# Spec\n"
        "Send every higher ID and no lower ID.\n"
        "Response IDs must be strictly increasing.\n"
        "Additive subscriber sums every delivery.\n"
    )
    spec_path = tmp_path / "spec.md"
    spec_path.write_text(spec_text, encoding="utf-8")
    initial_file_sha = normalized_prose_sha256(spec_text)

    raw = _resume_raw("resume-gov", source_file="spec.md")
    model = validate_model(raw)
    r2_sha = normalized_prose_sha256(raw["clauses"][0]["text"])
    r3_sha = normalized_prose_sha256(raw["clauses"][1]["text"])

    ledger = validate_decisions(
        {
            "schema_version": "underspec.decisions/v1",
            "model_id": model.id,
            "trust_gate": {
                "status": "approved",
                "approved_by": "@owner",
                "approved_at": "2026-12-25T12:00:00Z",
                "model_ast_digest": model.model_ast_digest,
                "source_clauses_digest": model.source_clauses_digest,
                "source_file_sha256": initial_file_sha,
                "reviewed_clauses": [
                    {"clause_id": "R2", "sha256": r2_sha},
                    {"clause_id": "R3", "sha256": r3_sha},
                ],
            },
            "pinned_readings": {},
            "dispositions": [
                {
                    "id": "d_r2",
                    "target_kind": "finding",
                    "target_id": "div_sum_all",
                    "action": "clarify_prose",
                    "source_clauses": ["R2"],
                    "clause_digests": {"R2": r2_sha},
                    "owner": "@owner",
                    "decided_at": "2026-12-25T12:00:00Z",
                    "rationale": "Exclude checkpoint replay.",
                    "witness_refs": [],
                },
                {
                    "id": "d_r3",
                    "target_kind": "assumption",
                    "target_id": "R3_increasing",
                    "action": "accept_assumption",
                    "source_clauses": ["R3"],
                    "clause_digests": {"R3": r3_sha},
                    "owner": "@owner",
                    "decided_at": "2026-12-25T12:00:00Z",
                    "rationale": "Strict ordering confirmed.",
                    "witness_refs": [],
                },
            ],
            "regression_witnesses": [],
        },
        model=model,
    )

    # 1. Pure line shift keeps trust_gate approved and both dispositions intact!
    spec_path.write_text("# Spec\n\n\n" + spec_text.split("\n", 1)[1], encoding="utf-8")
    drift_shift = check_prose_drift(model, base_dir=tmp_path)
    assert not drift_shift.substantive
    f_shift = evaluate_decisions_freshness(model, ledger, drift_shift)
    assert f_shift.effective_trust_gate_status == "approved"
    assert f_shift.invalidated_disposition_ids == ()

    # 2. Substantive edit to R2 invalidates trust_gate and d_r2 ONLY (d_r3 stays intact!).
    spec_path.write_text(
        spec_text.replace("higher ID", "strictly newer ID"),
        encoding="utf-8",
    )
    drift_edit = check_prose_drift(model, base_dir=tmp_path)
    assert drift_edit.substantive
    f_edit = evaluate_decisions_freshness(model, ledger, drift_edit)
    assert f_edit.effective_trust_gate_status == "stale"
    assert f_edit.invalidated_disposition_ids == ("d_r2",)
    assert f_edit.intact_disposition_ids == ("d_r3",)

    # 3. Model AST digest change marks trust_gate stale while leaving untouched dispositions intact!
    raw_mod = copy.deepcopy(raw)
    raw_mod["obligations"].append(
        {"id": "R2_extra", "source_clauses": ["R2"], "expr": "not contains(b.resp, x.checkpoint)"}
    )
    model_mod = validate_model(raw_mod)
    spec_path.write_text(spec_text, encoding="utf-8")
    drift_clean = check_prose_drift(model_mod, base_dir=tmp_path)
    f_ast = evaluate_decisions_freshness(model_mod, ledger, drift_clean)
    assert f_ast.effective_trust_gate_status == "stale"
    assert "model_ast_digest_changed" in f_ast.trust_gate_stale_reasons
    assert f_ast.intact_disposition_ids == ("d_r2", "d_r3")


def test_four_command_zero_llm_ci_sequence(tmp_path: Path) -> None:
    model_dir = tmp_path / ".underspec" / "resume"
    witness_dir = model_dir / "witnesses"
    out_dir = tmp_path / ".underspec" / "out" / "resume"
    witness_dir.mkdir(parents=True)

    spec_text = (
        "# Spec\n"
        "Send every higher ID and no lower ID.\n"
        "Response IDs must be strictly increasing.\n"
        "Additive subscriber sums every delivery.\n"
    )
    (tmp_path / "spec.md").write_text(spec_text, encoding="utf-8")
    spec_sha = normalized_prose_sha256(spec_text)

    base_raw = _resume_raw("resume", source_file="../../spec.md")
    rev_raw = _resume_raw(
        "resume",
        source_file="../../spec.md",
        extra_obligations=[
            {
                "id": "R2_strict",
                "source_clauses": ["R2"],
                "expr": "not contains(b.resp, x.checkpoint)",
            }
        ],
    )
    rev_model = validate_model(rev_raw)

    baseline_path = _write_json(model_dir / "baseline.json", base_raw)
    model_path = _write_json(model_dir / "model.json", rev_raw)

    w_path = _write_json(
        witness_dir / "w_cp7_forb.json",
        {
            "schema_version": "underspec.witness/v1",
            "witness_id": "w_cp7_forb",
            "model_ast_digest": rev_model.model_ast_digest,
            "reading_pin": {},
            "kind": "sanity_forbidden",
            "input": {"checkpoint": 7},
            "behavior": {"resp": [7, 8]},
            "expected_verdict": "forbidden",
        },
    )
    dec_path = _write_json(
        model_dir / "decisions.json",
        {
            "schema_version": "underspec.decisions/v1",
            "model_id": "resume",
            "trust_gate": {
                "status": "approved",
                "approved_by": "@owner",
                "approved_at": "2026-12-25T13:00:00Z",
                "model_ast_digest": rev_model.model_ast_digest,
                "source_clauses_digest": rev_model.source_clauses_digest,
                "source_file_sha256": spec_sha,
                "reviewed_clauses": [
                    {"clause_id": c["id"], "sha256": c["sha256"]} for c in rev_raw["clauses"]
                ],
            },
            "pinned_readings": {},
            "dispositions": [],
            "regression_witnesses": [
                {
                    "witness_id": "w_cp7_forb",
                    "file": "witnesses/w_cp7_forb.json",
                    "origin": "resolved_finding",
                    "expected_verdict": "forbidden",
                }
            ],
        },
    )

    # Exact 4-command zero-LLM CI sequence from ADR-0007.
    assert _run_cli("validate", str(model_path)).returncode == 0
    assert _run_cli("replay", str(model_path), str(w_path)).returncode == 0
    check_proc = _run_cli(
        "check", str(model_path), "--decisions", str(dec_path), "--out", str(out_dir)
    )
    assert check_proc.returncode == 0
    check_data = json.loads(check_proc.stdout)
    assert check_data["full_spec_clean_eligible"] is True
    assert check_data["decisions_freshness"]["effective_trust_gate_status"] == "approved"

    recheck_proc = _run_cli(
        "recheck", str(baseline_path), str(model_path), "--decisions", str(dec_path)
    )
    assert recheck_proc.returncode == 0
    assert json.loads(recheck_proc.stdout)["status"] == "clean"
