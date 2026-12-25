"""Tests for SMT-LIB 2 lowering, Z3 engine, MUS, evidence bundles, and `underspec check` CLI."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

from underspec.analysis import run_check
from underspec.evaluate import replay_witness
from underspec.evidence import render_ast_english
from underspec.expr import parse_and_typecheck
from underspec.model import validate_model
from underspec.solver import SolverConfig
from underspec.typesys import IntType, TypeDef


def _write_json(path: Path, data: dict[str, Any]) -> Path:
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def _run_cli(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "underspec.cli", *args],
        capture_output=True,
        text=True,
        check=False,
    )


def _resume_model(*, clarified: bool = False) -> dict[str, Any]:
    obligations = [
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
    if clarified:
        obligations.append(
            {
                "id": "R2_strict",
                "source_clauses": ["R2"],
                "expr": "not contains(b.resp, x.checkpoint)",
            }
        )
    return {
        "schema_version": "underspec.model/v1",
        "id": "resume-v1" if not clarified else "resume-v2",
        "title": "Resume stream checkpoint",
        "clauses": [
            {"id": "R2", "text": "Send every higher ID and no lower ID."},
            {"id": "R3", "text": "Response IDs must be strictly increasing."},
            {"id": "O1", "text": "Additive subscriber sums every delivery."},
            {"id": "O2", "text": "Deduplicating subscriber ignores repeats."},
        ],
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
            },
            {
                "id": "dedup",
                "consumer": "Deduplicating subscriber",
                "source_clauses": ["O2"],
                "expr": (
                    "(if x.checkpoint >= 7 then 5 else 0) + "
                    "(if x.checkpoint >= 8 then 2 else 0) + "
                    "(sum e in to_set(b.resp): "
                    "if e > x.checkpoint then (if e == 7 then 5 else 2) else 0)"
                ),
            },
        ],
    }


def test_check_resume_bundle_replay_and_keep_smt(tmp_path: Path) -> None:
    model_path = _write_json(tmp_path / "resume.json", _resume_model())
    out_dir = tmp_path / "out"

    proc = _run_cli("check", str(model_path), "--out", str(out_dir))
    assert proc.returncode == 10
    summary = json.loads(proc.stdout)
    assert summary["status"] == "findings"
    assert summary["exit_code"] == 10
    assert summary["full_spec_clean_eligible"] is False
    assert summary["clean_scope"] is None
    assert (out_dir / "summary.json").exists()
    assert (out_dir / "bundle.json").exists()
    assert (out_dir / "trust_gate.md").exists()
    assert not (out_dir / "smt").exists()  # only emitted with --keep-smt

    bundle = json.loads((out_dir / "bundle.json").read_text(encoding="utf-8"))
    assert bundle["tool_version"] == "0.1.0"
    assert bundle["z3_version"]
    assert bundle["solver_params"]["random_seed"] == 0
    assert bundle["solver_params"]["threads"] == 1

    # Exactly 2 divergent checkpoints (7 and 8) under sum_all; 0 under dedup.
    div_findings = [f for f in summary["findings"] if f["kind"] == "divergence"]
    assert len(div_findings) == 1
    assert div_findings[0]["observer_id"] == "sum_all"
    assert div_findings[0]["total_count"] == 2
    assert div_findings[0]["count_is_exact"] is True

    # Every saved witness passes standalone offline replay (exit 0).
    witness_files = sorted(str(p) for p in (out_dir / "witnesses").glob("*.json"))
    assert witness_files
    replay_proc = _run_cli("replay", str(model_path), *witness_files)
    assert replay_proc.returncode == 0
    assert json.loads(replay_proc.stdout)["status"] == "replay_ok"

    trust_md = (out_dir / "trust_gate.md").read_text(encoding="utf-8")
    assert "## 1. Coverage & Assumption Card" in trust_md
    assert "## 2. Clause Provenance Table" in trust_md
    assert "## 3. Sanity Witness Pack" in trust_md
    assert "## 4. Minimal Conflict Cores" in trust_md
    assert "(declare-datatype" not in trust_md

    # With --keep-smt, .smt2 files are written.
    out_smt = tmp_path / "out_smt"
    proc_smt = _run_cli("check", str(model_path), "--out", str(out_smt), "--keep-smt")
    assert proc_smt.returncode == 10
    assert list((out_smt / "smt").glob("*.smt2"))


def test_check_resume_clarified_is_clean_full_spec(tmp_path: Path) -> None:
    model_path = _write_json(tmp_path / "resume_v2.json", _resume_model(clarified=True))
    proc = _run_cli("check", str(model_path))
    assert proc.returncode == 0
    data = json.loads(proc.stdout)
    assert data["status"] == "clean"
    assert data["full_spec_clean_eligible"] is True
    assert data["clean_scope"] == "full_spec"
    assert data["findings"] == []


def test_check_partial_totality_hole_exact_mus_like_case_04() -> None:
    raw = {
        "schema_version": "underspec.model/v1",
        "id": "quota-hole-test",
        "title": "Partial totality hole",
        "clauses": [
            {"id": "R1", "text": "Normal requests allow allow or queue."},
            {"id": "R3", "text": "Billing requests cannot be rejected."},
            {"id": "R4", "text": "Hard-cap requests cannot be allowed."},
            {"id": "R6", "text": "Billing requests cannot be queued."},
            {"id": "R9", "text": "Irrelevant logging clause."},
        ],
        "inputs": {
            "kind": {"type": "enum", "values": ["normal", "billing"]},
            "at_cap": {"type": "bool"},
        },
        "behavior": {"action": {"type": "enum", "values": ["allow", "queue", "reject"]}},
        "obligations": [
            {
                "id": "R1_normal",
                "source_clauses": ["R1"],
                "expr": 'x.kind == "normal" implies (b.action == "allow" or b.action == "queue")',
            },
            {
                "id": "R3_billing_no_reject",
                "source_clauses": ["R3"],
                "expr": 'x.kind == "billing" implies b.action != "reject"',
            },
            {
                "id": "R4_cap_no_allow",
                "source_clauses": ["R4"],
                "expr": 'x.at_cap implies b.action != "allow"',
            },
            {
                "id": "R6_billing_no_queue",
                "source_clauses": ["R6"],
                "expr": 'x.kind == "billing" implies b.action != "queue"',
            },
            {
                "id": "R9_noop",
                "source_clauses": ["R9"],
                "expr": "true",
            },
        ],
    }
    model = validate_model(raw)
    res = run_check(model, config=SolverConfig())
    assert res.exit_code == 10
    assert res.profiles_evaluated[0].consistency == "sat"
    assert res.profiles_evaluated[0].totality == "hole_found"
    assert res.profiles_evaluated[0].totality_tier == "tier1"
    holes = [f for f in res.findings if f.kind == "totality_hole"]
    assert len(holes) == 1
    assert holes[0].total_count == 1
    assert holes[0].count_is_exact is True
    assert {b.id for b in holes[0].blame_core} == {
        "R3_billing_no_reject",
        "R4_cap_no_allow",
        "R6_billing_no_queue",
    }
    for w in res.witnesses:
        assert replay_witness(model, w).ok


def test_check_global_inconsistency_mus_and_no_enum_collision_like_case_08() -> None:
    raw = {
        "schema_version": "underspec.model/v1",
        "id": "retention-conflict",
        "title": "Global contradiction with duplicate inline enum labels",
        "clauses": [
            {"id": "W2", "text": "Scope covers deleted EU users."},
            {"id": "R3", "text": "PII must be purged."},
            {"id": "R4", "text": "Audit copy must be retained."},
            {"id": "R5", "text": "Retained copy contains PII."},
            {"id": "R7", "text": "Unrelated retention banner."},
        ],
        "inputs": {
            "primary_policy": {"type": "enum", "values": ["purge", "retain"]},
            "backup_policy": {"type": "enum", "values": ["purge", "retain"]},
        },
        "behavior": {
            "purged": {"type": "bool"},
            "retained": {"type": "bool"},
        },
        "obligations": [
            {"id": "R3_purge", "source_clauses": ["R3"], "expr": "b.purged"},
            {"id": "R4_retain", "source_clauses": ["R4"], "expr": "b.retained"},
            {
                "id": "R5_mutex",
                "source_clauses": ["R5"],
                "expr": "not (b.purged and b.retained)",
            },
            {
                "id": "R7_irrelevant",
                "source_clauses": ["R7"],
                "expr": 'x.primary_policy == "purge" or x.primary_policy == "retain"',
            },
        ],
        "assumptions": [
            {
                "id": "W2_scope",
                "source_clauses": ["W2"],
                "expr": 'x.backup_policy == "purge" or x.backup_policy == "retain"',
            }
        ],
    }
    model = validate_model(raw)
    res = run_check(model, config=SolverConfig())
    assert res.exit_code == 10
    assert res.profiles_evaluated[0].consistency == "unsat"
    inc = [f for f in res.findings if f.kind == "inconsistent"]
    assert len(inc) == 1
    assert {b.id for b in inc[0].blame_core} == {"R3_purge", "R4_retain", "R5_mutex"}


def test_check_permitted_variation_reported_not_dropped() -> None:
    raw = {
        "schema_version": "underspec.model/v1",
        "id": "tiebreak-control",
        "title": "Intentional tie-breaking freedom",
        "clauses": [
            {"id": "R1", "text": "Return both tied items in any order."},
            {"id": "PV1", "text": "Order of tied slots is intentional freedom."},
        ],
        "inputs": {"q": {"type": "int", "min": 0, "max": 1}},
        "behavior": {
            "slot0": {"type": "int", "values": [1, 2]},
            "slot1": {"type": "int", "values": [1, 2]},
        },
        "obligations": [
            {"id": "R1_distinct", "source_clauses": ["R1"], "expr": "b.slot0 != b.slot1"}
        ],
        "permitted_variations": [
            {
                "id": "PV_order",
                "source_clauses": ["PV1"],
                "scope": {"kind": "fields", "fields": ["slot0", "slot1"]},
            }
        ],
    }
    model = validate_model(raw)
    res = run_check(model, config=SolverConfig())
    # Only permitted divergences -> exit 0 clean, yet permitted group stays visible!
    assert res.exit_code == 0
    assert res.status == "clean"
    assert len(res.findings) == 1
    assert res.findings[0].permitted is True
    assert res.findings[0].permitted_by == ("PV_order",)


def test_check_competing_readings_splitting_witness_and_profile_cap(tmp_path: Path) -> None:
    raw = _resume_model(clarified=True)
    raw["clauses"].append({"id": "R5", "text": "Ambiguous response length."})
    raw["competing_readings"] = [
        {
            "id": "CR_len",
            "source_clauses": ["R5"],
            "readings": [
                {"id": "allow_empty", "expr": "len(b.resp) >= 0"},
                {"id": "non_empty", "expr": "len(b.resp) >= 1"},
            ],
        }
    ]
    model_path = _write_json(tmp_path / "comp.json", raw)
    proc = _run_cli("check", str(model_path))
    assert proc.returncode == 10
    data = json.loads(proc.stdout)
    assert data["full_spec_clean_eligible"] is False
    splits = [f for f in data["findings"] if f["kind"] == "reading_conflict"]
    assert len(splits) == 1
    assert splits[0]["sample_witnesses"][0]["kind"] == "reading_split"

    # Pin via --decisions file (no silent pinning!).
    dec_path = _write_json(
        tmp_path / "decisions.json",
        {
            "schema_version": "underspec.decisions/v1",
            "model_id": "resume-v2",
            "pinned_readings": {"CR_len": "allow_empty"},
        },
    )
    proc_pin = _run_cli("check", str(model_path), "--decisions", str(dec_path))
    assert proc_pin.returncode == 0
    data_pin = json.loads(proc_pin.stdout)
    assert data_pin["reading_profile"] == {"CR_len": "allow_empty"}
    assert data_pin["full_spec_clean_eligible"] is False  # competing_readings bucket non-zero!
    assert data_pin["clean_scope"] == "model_only"

    # Profile cap exceeded -> exit 20 with incomplete_reasons: ["profile_cap_exceeded"].
    proc_cap = _run_cli("check", str(model_path), "--max-profiles", "1")
    assert proc_cap.returncode == 20
    data_cap = json.loads(proc_cap.stdout)
    assert data_cap["status"] == "incomplete"
    assert "profile_cap_exceeded" in data_cap["incomplete_reasons"]


def test_check_max_witnesses_sets_count_is_exact_false(tmp_path: Path) -> None:
    model_path = _write_json(tmp_path / "resume.json", _resume_model())
    proc = _run_cli("check", str(model_path), "--max-witnesses", "1")
    assert proc.returncode == 10
    data = json.loads(proc.stdout)
    div = next(f for f in data["findings"] if f["kind"] == "divergence")
    assert div["total_count"] == 1
    assert div["count_is_exact"] is False


def test_check_missing_cvc5_fails_closed_exit_2(tmp_path: Path) -> None:
    model_path = _write_json(tmp_path / "resume.json", _resume_model(clarified=True))
    proc = _run_cli(
        "check", str(model_path), "--cross-check", "cvc5", "--cvc5-bin", "/nonexistent/cvc5-bin"
    )
    assert proc.returncode == 2
    assert json.loads(proc.stdout)["status"] == "input_error"


def test_check_empty_domain_vacuity_and_consumer_assumption() -> None:
    empty_dom = {
        "schema_version": "underspec.model/v1",
        "id": "empty-d",
        "title": "Empty domain",
        "clauses": [
            {"id": "D1", "text": "a < 1"},
            {"id": "D2", "text": "a > 2"},
            {"id": "R1", "text": "b == a"},
        ],
        "inputs": {"a": {"type": "int", "min": 0, "max": 5}},
        "behavior": {"b": {"type": "int", "min": 0, "max": 5}},
        "domain_constraints": [
            {"id": "D1_lt", "source_clauses": ["D1"], "expr": "x.a < 1"},
            {"id": "D2_gt", "source_clauses": ["D2"], "expr": "x.a > 2"},
        ],
        "obligations": [{"id": "R1_eq", "source_clauses": ["R1"], "expr": "b.b == x.a"}],
    }
    res_d = run_check(validate_model(empty_dom), config=SolverConfig())
    assert res_d.exit_code == 10
    assert res_d.profiles_evaluated[0].vacuity_ok is False
    assert {b.id for b in res_d.findings[0].blame_core} == {"D1_lt", "D2_gt"}

    ca_raw = _resume_model()
    ca_raw["consumer_assumptions"] = [
        {
            "id": "CA_no_replay",
            "consumer": "Additive subscriber",
            "expr": "not contains(b.resp, x.checkpoint)",
        }
    ]
    ca_model = validate_model(ca_raw)
    res_ca = run_check(ca_model, config=SolverConfig())
    assert any(f.kind == "consumer_assumption_violated" for f in res_ca.findings)
    for w in res_ca.witnesses:
        assert replay_witness(ca_model, w).ok


def test_deterministic_template_english_preserves_boundary_operators() -> None:
    inputs: dict[str, TypeDef] = {"a": IntType(min_val=0, max_val=10)}
    behavior: dict[str, TypeDef] = {"b": IntType(min_val=0, max_val=10)}
    d1: list[Any] = []
    d2: list[Any] = []
    c1 = parse_and_typecheck(
        "x.a < b.b",
        path="$",
        inputs=inputs,
        behavior=behavior,
        allow_behavior=True,
        require_bool=True,
        diagnostics=d1,
    )
    c2 = parse_and_typecheck(
        "x.a <= b.b",
        path="$",
        inputs=inputs,
        behavior=behavior,
        allow_behavior=True,
        require_bool=True,
        diagnostics=d2,
    )
    assert c1 is not None and c2 is not None
    assert "strictly less than" in render_ast_english(c1.ast)
    assert "at most" in render_ast_english(c2.ast)
