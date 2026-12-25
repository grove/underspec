"""Tests for `underspec.model/v1` validation, Coverage Ledger, and dual SHA-256 digests."""

from __future__ import annotations

import copy
from typing import Any

import pytest

from underspec.errors import UnderspecError
from underspec.model import validate_model


def _base_model() -> dict[str, Any]:
    return {
        "schema_version": "underspec.model/v1",
        "id": "resume-v1",
        "title": "Resume stream checkpoint",
        "clauses": [
            {"id": "R1", "text": "Client supplies a checkpoint."},
            {"id": "R2", "text": "Send every event with higher ID and no lower ID."},
            {"id": "R3", "text": "Response IDs must be strictly increasing."},
            {"id": "W1", "text": "Checkpoint is within {6, 7, 8}."},
            {"id": "O1", "text": "Consumer sums every delivered event."},
        ],
        "types": {
            "EventId": {"type": "int", "values": [7, 8]},
        },
        "inputs": {
            "checkpoint": {"type": "int", "values": [6, 7, 8]},
        },
        "behavior": {
            "resp": {"type": "seq", "of": {"type": "ref", "name": "EventId"}, "max_len": 2},
        },
        "domain_constraints": [
            {"id": "W1_cp", "source_clauses": ["W1"], "expr": "x.checkpoint >= 6"}
        ],
        "assumptions": [
            {
                "id": "A_fixed_log",
                "source_clauses": ["R1"],
                "expr": "len(b.resp) <= 2",
                "note": "Fixed two-event log.",
            }
        ],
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
                "consumer": "Additive counter subscriber",
                "source_clauses": ["O1"],
                "expr": "sum e in b.resp: if e == 7 then 5 else 2",
            }
        ],
    }


def test_valid_model_and_coverage_ledger() -> None:
    model = validate_model(_base_model())
    assert model.id == "resume-v1"
    assert model.coverage_summary == {
        "modeled": 5,
        "competing_readings": 0,
        "abstracted": 0,
        "unmodeled_unsupported": 0,
        "non_normative": 0,
    }
    assert model.full_spec_clean_eligible is True
    assert model.model_ast_digest.startswith("sha256:")
    assert model.source_clauses_digest.startswith("sha256:")


def test_omitted_observers_auto_generates_default_identity() -> None:
    raw = _base_model()
    del raw["observers"]
    raw["coverage"] = [
        {"clause_id": "O1", "status": "non_normative", "reason": "Example consumer omitted."}
    ]
    model = validate_model(raw)
    assert len(model.observers) == 1
    assert model.observers[0].id == "default_identity"
    assert model.observers[0].is_default is True
    assert model.full_spec_clean_eligible is True


def test_dual_digest_invariance_and_prose_sensitivity() -> None:
    m1 = _base_model()
    m2 = copy.deepcopy(m1)
    m2["title"] = "Updated display title"
    m2["assumptions"][0]["note"] = "Changed editorial note"
    m2["observers"][0]["consumer"] = "Renamed consumer label"
    m2["clauses"][0]["text"] = "Client supplies a checkpoint ID."
    m2["obligations"][0]["expr"] = (
        "(forall e in [7, 8]: (e > x.checkpoint) implies contains(b.resp, e))"
    )
    v1 = validate_model(m1)
    v2 = validate_model(m2)
    assert v1.model_ast_digest == v2.model_ast_digest
    assert v1.source_clauses_digest != v2.source_clauses_digest


def test_rejects_unknown_schema_version_and_unbounded_int() -> None:
    raw = _base_model()
    raw["schema_version"] = "underspec.model/v2"
    raw["inputs"]["bad"] = {"type": "int"}
    with pytest.raises(UnderspecError) as exc:
        validate_model(raw)
    codes = {d.code for d in exc.value.diagnostics}
    assert "unsupported_schema_version" in codes
    assert "unbounded_int" in codes


def test_rejects_bare_string_domain_constraint_and_orphan_clause() -> None:
    raw = _base_model()
    raw["domain_constraints"] = ["x.checkpoint >= 6"]
    raw["obligations"][0]["source_clauses"] = []
    with pytest.raises(UnderspecError) as exc:
        validate_model(raw)
    codes = {d.code for d in exc.value.diagnostics}
    assert "invalid_provenanced_expr" in codes
    assert "orphan_constraint" in codes


def test_rejects_cyclic_named_types_and_duplicate_enum() -> None:
    raw = _base_model()
    raw["types"]["A"] = {"type": "ref", "name": "B"}
    raw["types"]["B"] = {"type": "ref", "name": "A"}
    raw["inputs"]["bad_enum"] = {"type": "enum", "values": ["x", "x"]}
    with pytest.raises(UnderspecError) as exc:
        validate_model(raw)
    codes = {d.code for d in exc.value.diagnostics}
    assert "cyclic_type" in codes
    assert "invalid_type" in codes


def test_competing_readings_coverage_and_blocks_full_spec_clean() -> None:
    raw = _base_model()
    raw["clauses"].append({"id": "R4", "text": "Apply discount carefully."})
    raw["competing_readings"] = [
        {
            "id": "CR_R4",
            "source_clauses": ["R4"],
            "readings": [
                {"id": "len_ge_1", "expr": "len(b.resp) >= 1"},
                {"id": "len_eq_1", "expr": "len(b.resp) == 1"},
            ],
        }
    ]
    model = validate_model(raw)
    assert model.coverage_ledger["R4"] == "competing_readings"
    assert model.coverage_summary["competing_readings"] == 1
    assert model.full_spec_clean_eligible is False


def test_competing_readings_rejects_duplicate_reading_ast() -> None:
    raw = _base_model()
    raw["clauses"].append({"id": "R4", "text": "Ambiguous clause."})
    raw["competing_readings"] = [
        {
            "id": "CR_R4",
            "source_clauses": ["R4"],
            "readings": [
                {"id": "a", "expr": "len(b.resp) >= 1"},
                {"id": "b", "expr": "(len(b.resp) >= 1)"},
            ],
        }
    ]
    with pytest.raises(UnderspecError) as exc:
        validate_model(raw)
    assert any(d.code == "duplicate_reading_expr" for d in exc.value.diagnostics)


def test_permitted_variations_scopes_and_consumer_assumption_coverage_rule() -> None:
    raw = _base_model()
    raw["clauses"].append({"id": "PV1", "text": "Response order freedom allowed."})
    raw["clauses"].append({"id": "CA_ONLY", "text": "Unreferenced spec clause."})
    raw["permitted_variations"] = [
        {
            "id": "PV_fields",
            "source_clauses": ["PV1"],
            "scope": {"kind": "fields", "fields": ["resp"], "when": "x.checkpoint == 8"},
        },
        {
            "id": "PV_obs",
            "source_clauses": ["PV1"],
            "scope": {"kind": "observer", "observer": "sum_all"},
        },
        {
            "id": "PV_expr",
            "source_clauses": ["PV1"],
            "scope": {
                "kind": "expr",
                "expr": "len(b.resp)",
                "invariant_expr": "contains(b.resp, 8)",
                "when": "x.checkpoint >= 7",
            },
        },
    ]
    # consumer_assumptions must NOT mark CA_ONLY as modeled.
    raw["consumer_assumptions"] = [
        {
            "id": "CA1",
            "consumer": "Caller",
            "source_clauses": ["CA_ONLY"],
            "expr": "len(b.resp) <= 2",
        }
    ]
    with pytest.raises(UnderspecError) as exc:
        validate_model(raw)
    assert any(
        d.code == "unaccounted_clause" and "CA_ONLY" in d.clause_ids for d in exc.value.diagnostics
    )


def test_coverage_conflict_with_obligation_rejected() -> None:
    raw = _base_model()
    raw["coverage"] = [
        {"clause_id": "R2", "status": "unmodeled_unsupported", "reason": "Conflicts with R2."}
    ]
    with pytest.raises(UnderspecError) as exc:
        validate_model(raw)
    assert any(
        d.code == "coverage_conflict" and "R2" in d.clause_ids for d in exc.value.diagnostics
    )
