"""Tests for the solver-free O(1) concrete AST evaluator and `underspec replay` CLI."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from underspec.errors import Diagnostic, UnderspecError
from underspec.evaluate import (
    RecordValue,
    euclidean_div,
    euclidean_mod,
    eval_ast,
    replay_witness,
)
from underspec.expr import parse_and_typecheck
from underspec.model import validate_model
from underspec.typesys import EnumType, IntType, OptionalType, SeqType, SetType, TypeDef


def _resume_model_raw() -> dict[str, Any]:
    return {
        "schema_version": "underspec.model/v1",
        "id": "resume-v1",
        "title": "Resume stream checkpoint",
        "clauses": [
            {"id": "R1", "text": "Client supplies a checkpoint."},
            {"id": "R2", "text": "Send every higher ID and no lower ID."},
            {"id": "R3", "text": "Response IDs must be strictly increasing."},
            {"id": "O1", "text": "Subscriber adds every delivered event."},
            {"id": "O2", "text": "Subscriber ignores already-applied events."},
        ],
        "types": {"EventId": {"type": "int", "values": [7, 8]}},
        "inputs": {"checkpoint": {"type": "int", "values": [6, 7, 8]}},
        "behavior": {
            "resp": {"type": "seq", "of": {"type": "ref", "name": "EventId"}, "max_len": 2}
        },
        "obligations": [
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
                    "distinct(b.resp) and "
                    "(len(b.resp) < 2 or get(b.resp, 0, 0) < get(b.resp, 1, 0))"
                ),
            },
        ],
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
        "consumer_assumptions": [
            {
                "id": "CA_no_replay",
                "consumer": "Additive subscriber",
                "source_clauses": ["O1"],
                "expr": "not contains(b.resp, x.checkpoint)",
            }
        ],
        "coverage": [
            {"clause_id": "R1", "status": "non_normative", "reason": "Input declaration context."}
        ],
    }


def _resume_witness(digest: str, **overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "schema_version": "underspec.witness/v1",
        "witness_id": "w_001",
        "model_ast_digest": digest,
        "reading_pin": {},
        "kind": "divergence",
        "input": {"checkpoint": 7},
        "behavior": {"resp": [8]},
        "behavior_alt": {"resp": [7, 8]},
        "observer_id": "sum_all",
        "observer_values": [7, 12],
        "expected_verdict": "divergence",
    }
    base.update(overrides)
    return base


def _run_cli(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "underspec.cli", *args],
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.parametrize(
    ("a", "b", "q", "r"),
    [
        (7, 3, 2, 1),
        (-7, 3, -3, 2),
        (7, -3, -2, 1),
        (-7, -3, 3, 2),
    ],
)
def test_euclidean_div_mod_matches_smtlib2(a: int, b: int, q: int, r: int) -> None:
    assert euclidean_div(a, b) == q
    assert euclidean_mod(a, b) == r
    assert a == b * q + r
    assert 0 <= r < abs(b)


def test_eval_ast_covers_all_operators_and_empty_folds() -> None:
    status_t = EnumType(("a", "b"), nominal_id="types.S")
    inputs: dict[str, TypeDef] = {
        "n": IntType(min_val=-10, max_val=10),
        "d": IntType(min_val=-5, max_val=5),
        "opt": OptionalType(status_t),
        "s": SetType(IntType(min_val=0, max_val=5), max_len=3),
        "q": SeqType(IntType(min_val=0, max_val=5), max_len=3),
    }
    behavior: dict[str, TypeDef] = {"out": IntType(min_val=-10, max_val=10)}
    diags: list[Diagnostic] = []
    expr = (
        "let k = abs(x.n) in "
        "(div(x.n, 3) == -3) and (mod(x.n, 3) == 2) "
        "and (div_or(x.n, x.d, 99) == 99) and (mod_or(x.n, x.d, 88) == 88) "
        'and is_none(x.opt) and (coalesce(x.opt, "b") == "b") '
        "and (min(k, 4) == 4) and (max(k, 4) == 7) "
        "and (get(x.q, 5, 42) == 42) and (len(union(x.s, {2})) == 2) "
        "and (len(inter(x.s, {1, 3})) == 1) and (len(diff(x.s, {1})) == 0) "
        "and subset(x.s, {1, 2}) "
        "and (forall i in range(5, 5): false) "
        "and not (exists i in range(5, 5): true) "
        "and ((sum i in range(5, 5): i) == 0) "
        "and ((count v in x.q: v == 1) == 2)"
    )
    checked = parse_and_typecheck(
        expr,
        path="$.expr",
        inputs=inputs,
        behavior=behavior,
        allow_behavior=True,
        require_bool=True,
        diagnostics=diags,
    )
    assert not diags and checked is not None
    x_val = RecordValue(
        (
            ("d", 0),
            ("n", -7),
            ("opt", None),
            ("q", (1, 1)),
            ("s", frozenset({1})),
        )
    )
    b_val = RecordValue((("out", 0),))
    assert eval_ast(checked.ast, {"x": x_val, "b": b_val}) is True


def test_replay_resume_valid_and_mismatch_cases(tmp_path: Path) -> None:
    model_raw = _resume_model_raw()
    model = validate_model(model_raw)
    model_path = tmp_path / "model.json"
    model_path.write_text(json.dumps(model_raw), encoding="utf-8")

    def write_w(name: str, w: dict[str, Any]) -> Path:
        p = tmp_path / name
        p.write_text(json.dumps(w), encoding="utf-8")
        return p

    # Valid divergence: [8] (7) vs [7, 8] (12) under sum_all
    w_ok = write_w("ok.json", _resume_witness(model.model_ast_digest))
    proc_ok = _run_cli("replay", str(model_path), str(w_ok))
    assert proc_ok.returncode == 0
    data_ok = json.loads(proc_ok.stdout)
    assert data_ok["status"] == "replay_ok"
    assert data_ok["digest_match"] is True
    assert data_ok["replayed_witnesses"][0]["ok"] is True

    # Forged observer total: 99 instead of 12
    w_forged = write_w(
        "forged.json", _resume_witness(model.model_ast_digest, observer_values=[7, 99])
    )
    proc_forged = _run_cli("replay", str(model_path), str(w_forged))
    assert proc_forged.returncode == 10
    data_forged = json.loads(proc_forged.stdout)
    assert data_forged["status"] == "findings"
    assert data_forged["findings"][0]["kind"] == "replay_failed"

    # Invalid event ID: 9 not in [7, 8]
    w_bad_ev = write_w(
        "bad_ev.json", _resume_witness(model.model_ast_digest, behavior_alt={"resp": [7, 9]})
    )
    proc_bad_ev = _run_cli("replay", str(model_path), str(w_bad_ev))
    assert proc_bad_ev.returncode == 10

    # Deduplicating observer sees no divergence (7 == 7)
    w_dedup = write_w(
        "dedup.json",
        _resume_witness(model.model_ast_digest, observer_id="dedup", observer_values=[7, 7]),
    )
    proc_dedup = _run_cli("replay", str(model_path), str(w_dedup))
    assert proc_dedup.returncode == 10

    # Stale digest: exit 2 by default, exit 0 with digest_match=False under --allow-digest-mismatch
    w_stale = write_w("stale.json", _resume_witness("sha256:deadbeef"))
    proc_stale = _run_cli("replay", str(model_path), str(w_stale))
    assert proc_stale.returncode == 2
    assert json.loads(proc_stale.stdout)["status"] == "input_error"

    proc_allow = _run_cli("replay", str(model_path), str(w_stale), "--allow-digest-mismatch")
    assert proc_allow.returncode == 0
    data_allow = json.loads(proc_allow.stdout)
    assert data_allow["status"] == "replay_ok"
    assert data_allow["digest_match"] is False


def test_replay_imports_zero_z3(tmp_path: Path) -> None:
    model_raw = _resume_model_raw()
    model = validate_model(model_raw)
    model_path = tmp_path / "model.json"
    model_path.write_text(json.dumps(model_raw), encoding="utf-8")
    w_path = tmp_path / "w.json"
    w_path.write_text(json.dumps(_resume_witness(model.model_ast_digest)), encoding="utf-8")

    code = (
        "import sys; from underspec.cli import main; "
        f"rc = main(['replay', {str(model_path)!r}, {str(w_path)!r}]); "
        "assert rc == 0; assert 'z3' not in sys.modules, 'z3 must not be imported during replay'"
    )
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr


def test_replay_reading_split_consumer_assumption_and_sanity() -> None:
    raw = _resume_model_raw()
    raw["clauses"].append({"id": "R4", "text": "Ambiguous length rule."})
    raw["competing_readings"] = [
        {
            "id": "CR_len",
            "source_clauses": ["R4"],
            "readings": [
                {"id": "exact_one", "expr": "len(b.resp) == 1"},
                {"id": "at_least_one", "expr": "len(b.resp) >= 1"},
            ],
        }
    ]
    model = validate_model(raw)

    # Valid reading_split: [7, 8] accepted by at_least_one, rejected by exact_one
    split_ok = {
        "schema_version": "underspec.witness/v1",
        "witness_id": "w_split",
        "model_ast_digest": model.model_ast_digest,
        "reading_pin": {},
        "kind": "reading_split",
        "input": {"checkpoint": 7},
        "behavior": {"resp": [7, 8]},
        "competing_group_id": "CR_len",
        "reading_a": "exact_one",
        "reading_b": "at_least_one",
        "accepted_by": "at_least_one",
        "rejected_by": "exact_one",
        "expected_verdict": "reading_split",
    }
    assert replay_witness(model, split_ok).ok is True

    # Swapped accepted_by/rejected_by fails replay
    split_bad = dict(split_ok, accepted_by="exact_one", rejected_by="at_least_one")
    assert replay_witness(model, split_bad).ok is False

    # Consumer assumption violation with explicit pin
    ca_ok = {
        "schema_version": "underspec.witness/v1",
        "witness_id": "w_ca",
        "model_ast_digest": model.model_ast_digest,
        "reading_pin": {"CR_len": "at_least_one"},
        "kind": "consumer_assumption_violation",
        "input": {"checkpoint": 7},
        "behavior": {"resp": [7, 8]},
        "assumption_id": "CA_no_replay",
        "expected_verdict": "assumption_violated",
    }
    assert replay_witness(model, ca_ok).ok is True

    # Missing reading pin on non-split kind raises UnderspecError (exit 2)
    with pytest.raises(UnderspecError):
        replay_witness(model, dict(ca_ok, reading_pin={}))


def test_replay_sanity_totality_and_permitted_by() -> None:
    raw = _resume_model_raw()
    raw["clauses"].append({"id": "PV1", "text": "Replay allowed when checkpoint is 7."})
    raw["permitted_variations"] = [
        {
            "id": "PV_cp7",
            "source_clauses": ["PV1"],
            "scope": {"kind": "fields", "fields": ["resp"], "when": "x.checkpoint == 7"},
        },
        {
            "id": "PV_dedup_obs",
            "source_clauses": ["PV1"],
            "scope": {"kind": "observer", "observer": "dedup"},
        },
    ]
    model = validate_model(raw)

    assert replay_witness(
        model,
        {
            "schema_version": "underspec.witness/v1",
            "witness_id": "w_adm",
            "model_ast_digest": model.model_ast_digest,
            "reading_pin": {},
            "kind": "sanity_admitted",
            "input": {"checkpoint": 7},
            "behavior": {"resp": [8]},
            "expected_verdict": "admitted",
        },
    ).ok

    assert replay_witness(
        model,
        {
            "schema_version": "underspec.witness/v1",
            "witness_id": "w_forb",
            "model_ast_digest": model.model_ast_digest,
            "reading_pin": {},
            "kind": "sanity_forbidden",
            "input": {"checkpoint": 7},
            "behavior": {"resp": [8, 7]},
            "expected_verdict": "forbidden",
        },
    ).ok

    assert not replay_witness(
        model,
        {
            "schema_version": "underspec.witness/v1",
            "witness_id": "w_hole_bad",
            "model_ast_digest": model.model_ast_digest,
            "reading_pin": {},
            "kind": "totality_hole",
            "input": {"checkpoint": 7},
            "behavior": {"resp": [8]},
            "expected_verdict": "totality_hole",
        },
    ).ok

    assert replay_witness(
        model,
        _resume_witness(model.model_ast_digest, permitted_by=["PV_cp7"]),
    ).ok

    assert not replay_witness(
        model,
        _resume_witness(model.model_ast_digest, permitted_by=["PV_dedup_obs"]),
    ).ok
