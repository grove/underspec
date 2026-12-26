"""Focused tests for the disposable pointer-only Knowledge Index."""

from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest

from underspec import __version__
from underspec.cli import main
from underspec.drift import normalized_prose_sha256
from underspec.errors import UnderspecError
from underspec.fixture import export_fixture
from underspec.index import lookup_index, query_index, rebuild_index
from underspec.model import load_model_file, validate_model
from underspec.typesys import sha256_json


def _write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def _fixture(tmp_path: Path) -> tuple[Path, dict[str, Any]]:
    model_dir = tmp_path / ".underspec" / "demo"
    spec = "# Contract\nInput must be a positive one.\nOutput must report success.\n"
    (tmp_path / "spec.md").write_text(spec, encoding="utf-8")
    raw: dict[str, Any] = {
        "schema_version": "underspec.model/v1",
        "id": "demo",
        "title": "Index fixture",
        "source_file": "../../spec.md",
        "clauses": [
            {
                "id": "R1",
                "text": "Input must be a positive one.",
                "file": "../../spec.md",
                "line_start": 2,
                "line_end": 2,
                "sha256": normalized_prose_sha256("Input must be a positive one."),
            },
            {
                "id": "R2",
                "text": "Output must report success.",
                "file": "../../spec.md",
                "line_start": 3,
                "line_end": 3,
                "sha256": normalized_prose_sha256("Output must report success."),
            },
        ],
        "inputs": {"n": {"type": "int", "values": [1]}},
        "behavior": {"ok": {"type": "bool"}},
        "assumptions": [{"id": "A_positive", "source_clauses": ["R1"], "expr": "x.n == 1"}],
        "obligations": [{"id": "O_success", "source_clauses": ["R2"], "expr": "b.ok"}],
    }
    model = validate_model(raw)
    _write_json(model_dir / "model.json", raw)
    _write_json(model_dir / "baseline.json", raw)
    _write_json(
        model_dir / "witnesses" / "w_success.json",
        {
            "schema_version": "underspec.witness/v1",
            "witness_id": "w_success",
            "model_ast_digest": model.model_ast_digest,
            "reading_pin": {},
            "kind": "sanity_admitted",
            "input": {"n": 1},
            "behavior": {"ok": True},
            "expected_verdict": "admitted",
        },
    )
    clause_digests = {clause["id"]: clause["sha256"] for clause in raw["clauses"]}
    _write_json(
        model_dir / "decisions.json",
        {
            "schema_version": "underspec.decisions/v1",
            "model_id": "demo",
            "trust_gate": {
                "status": "approved",
                "approved_by": "@owner",
                "approved_at": "2026-12-25T12:00:00Z",
                "model_ast_digest": model.model_ast_digest,
                "source_clauses_digest": model.source_clauses_digest,
                "source_file_sha256": normalized_prose_sha256(spec),
                "reviewed_clauses": [
                    {"clause_id": clause_id, "sha256": digest}
                    for clause_id, digest in clause_digests.items()
                ],
            },
            "pinned_readings": {},
            "dispositions": [
                {
                    "id": "d_r1",
                    "target_kind": "assumption",
                    "target_id": "A_positive",
                    "action": "accept_assumption",
                    "source_clauses": ["R1"],
                    "clause_digests": {"R1": clause_digests["R1"]},
                    "owner": "@owner",
                    "decided_at": "2026-12-25T12:00:00Z",
                    "rationale": "Positive input is required.",
                    "witness_refs": ["w_success"],
                },
                {
                    "id": "d_r2",
                    "target_kind": "finding",
                    "target_id": "O_success",
                    "action": "clarify_prose",
                    "source_clauses": ["R2"],
                    "clause_digests": {"R2": clause_digests["R2"]},
                    "owner": "@owner",
                    "decided_at": "2026-12-25T12:00:00Z",
                    "rationale": "Success response is required.",
                    "witness_refs": [],
                },
            ],
            "regression_witnesses": [
                {
                    "witness_id": "w_success",
                    "file": "witnesses/w_success.json",
                    "origin": "trust_gate_sanity",
                    "expected_verdict": "admitted",
                    "linked_disposition_id": "d_r1",
                }
            ],
        },
    )
    return model_dir, raw


def _probe_raw() -> dict[str, Any]:
    return {
        "schema_version": "underspec.probe/v1",
        "id": "cache-probe",
        "title": "Cache probe",
        "inputs": {"n": {"type": "int", "values": [1]}},
        "behavior": {"ok": {"type": "bool"}},
        "assertions": [
            {
                "id": "success",
                "scope": "one admitted input",
                "expr": "b.ok",
                "origins": [
                    {
                        "kind": "agent_hypothesis",
                        "id": "success-hypothesis",
                        "text": "Output reports success.",
                    }
                ],
            }
        ],
    }


def _operation_artifacts(
    out_dir: Path,
    subjects: list[dict[str, Any]],
    *,
    operation: dict[str, Any],
    mode: str,
    witness_files: dict[str, str] | None = None,
) -> tuple[Path, Path]:
    import z3

    from underspec.solver import SolverConfig

    bounds = SolverConfig().to_metadata()
    if subjects[0]["mode"] == "contract":
        bounds = {k: bounds[k] for k in ("random_seed", "timeout_ms", "max_seconds", "cross_check")}
    common = {
        "tool_version": __version__,
        "status": "no_finding",
        "exit_code": 0,
        "incomplete_reasons": [],
        "findings": [],
        "operation": operation,
        "subjects": subjects,
    }
    summary = {
        "schema_version": "underspec.result/v1",
        **common,
        "bundle_path": str(out_dir),
        "solver_policy": bounds,
    }
    bundle = {
        "schema_version": "underspec.bundle/v1",
        **common,
        "z3_version": str(z3.get_version_string()),
        "cvc5_version": None,
        "solver_params": bounds,
        "witness_files": witness_files or {},
    }
    _write_json(out_dir / "summary.json", summary)
    _write_json(out_dir / "bundle.json", bundle)
    return out_dir / "summary.json", out_dir / "bundle.json"


def test_rebuild_is_deterministic_pointer_only_and_resists_index_tampering(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model_dir, _ = _fixture(tmp_path)
    from underspec import solver

    def fail_solver(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("solver invocation")

    monkeypatch.setattr(solver.SolverSession, "__init__", fail_solver)

    index = rebuild_index(tmp_path)
    index_path = tmp_path / ".underspec" / "index.json"
    first = index_path.read_bytes()
    assert rebuild_index(tmp_path) == index
    assert index_path.read_bytes() == first
    assert {record["kind"] for record in index["records"]} == {
        "formal_model",
        "baseline",
        "modeling_assumption",
        "decision_record",
        "witness",
    }
    assert all(record["locator"].startswith(".underspec/") for record in index["records"])
    pointer_json = json.dumps(index["records"])
    assert "Positive input is required." not in pointer_json
    assert "Input must be a positive one." not in pointer_json
    assert '"behavior"' not in pointer_json
    model_record = next(record for record in index["records"] if record["kind"] == "formal_model")
    for query in (
        {"model_id": "demo"},
        {"subject_digest": model_record["subject_digest"]},
        {"source_class": "audit"},
        {"mode": "contract"},
        {"authority": "owner_decided"},
        {"freshness": "fresh"},
    ):
        assert lookup_index(tmp_path, query)["count"] > 0

    canonical_paths = {
        path: path.read_bytes()
        for path in (
            model_dir / "model.json",
            model_dir / "baseline.json",
            model_dir / "decisions.json",
            model_dir / "witnesses" / "w_success.json",
        )
    }
    tampered = json.loads(first)
    assumption = next(
        record for record in tampered["records"] if record["kind"] == "modeling_assumption"
    )
    assumption["authority"] = "ratified"
    tampered["generation"]["records_digest"] = sha256_json(tampered["records"])
    _write_json(index_path, tampered)

    result = lookup_index(tmp_path, {"record_kind": "assumption"})
    repaired_assumption = result["records"][0]
    assert repaired_assumption["authority"] == "agent_authored"
    assert index_path.read_bytes() == first
    assert {path: path.read_bytes() for path in canonical_paths} == canonical_paths


def test_lookup_defaults_fresh_and_applies_clause_granular_drift(tmp_path: Path) -> None:
    model_dir, _ = _fixture(tmp_path)
    spec_path = tmp_path / "spec.md"
    spec_path.write_text(
        "# Contract\n\nInput must be a positive one.\nOutput must report success.\n",
        encoding="utf-8",
    )

    shifted = lookup_index(tmp_path, {"record_kind": "decision"})
    assert shifted["count"] == 2
    assert all(record["freshness"] == "fresh" for record in shifted["records"])

    spec_path.write_text(
        "# Contract\n\nInput must be exactly one.\nOutput must report success.\n",
        encoding="utf-8",
    )
    assert lookup_index(tmp_path, {"source_clause": "R1"})["count"] == 0
    stale_r1 = lookup_index(
        tmp_path,
        {"source_clause": "R1"},
        include_stale=True,
    )
    assert stale_r1["records"]
    assert all(record["freshness"] == "stale" for record in stale_r1["records"])

    fresh_r2 = lookup_index(
        tmp_path,
        {"source_clause": "R2", "record_kind": "decision"},
    )
    assert fresh_r2["count"] == 1
    assert fresh_r2["records"][0]["artifact_relative_id"] == "d_r2"
    assert (model_dir / "decisions.json").is_file()


def test_lookup_reports_missing_unverifiable_and_zero_matches(tmp_path: Path) -> None:
    _fixture(tmp_path)
    witness_path = tmp_path / ".underspec" / "demo" / "witnesses" / "w_success.json"
    witness_path.unlink()

    hidden = lookup_index(tmp_path, {"record_kind": "witness"})
    assert hidden["count"] == 0
    missing = lookup_index(tmp_path, {"record_kind": "witness"}, include_stale=True)
    assert missing["count"] == 1
    assert missing["records"][0]["freshness"] == "missing"
    assert missing["records"][0]["reuse_eligible"] is False

    model = validate_model(
        json.loads((tmp_path / ".underspec" / "demo" / "model.json").read_text(encoding="utf-8"))
    )
    _write_json(
        witness_path,
        {
            "schema_version": "underspec.witness/v1",
            "witness_id": "w_success",
            "model_ast_digest": model.model_ast_digest,
            "reading_pin": {},
            "kind": "sanity_admitted",
            "input": {"n": 1},
            "behavior": {"ok": False},
            "expected_verdict": "admitted",
        },
    )
    invalid_replay = lookup_index(
        tmp_path,
        {"record_kind": "witness"},
        include_stale=True,
    )
    assert invalid_replay["records"][0]["freshness"] == "unverifiable"

    no_match = lookup_index(tmp_path, {"model_id": "other"})
    assert no_match["status"] == "ok"
    assert no_match["exit_code"] == 0
    assert no_match["count"] == 0


def test_invalid_filters_source_and_tampered_document_are_rejected(tmp_path: Path) -> None:
    model_dir, _ = _fixture(tmp_path)
    with pytest.raises(UnderspecError, match="unknown lookup filter"):
        lookup_index(tmp_path, {"approval": "yes"})
    with pytest.raises(UnderspecError, match="invalid authority"):
        lookup_index(tmp_path, {"authority": "oracle"})

    document = rebuild_index(tmp_path)
    document["records"][0]["locator"] += "-tampered"
    with pytest.raises(UnderspecError, match="does not match"):
        query_index(document)

    (model_dir / "model.json").write_text("{}", encoding="utf-8")
    with pytest.raises(UnderspecError):
        rebuild_index(tmp_path)


def test_discovers_cache_records_and_reuses_only_exact_dependencies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model_dir, _ = _fixture(tmp_path)
    probe_path = model_dir / "probes" / "cache-probe.json"
    probe_raw = _probe_raw()
    _write_json(probe_path, probe_raw)
    from underspec.probe import validate_probe

    probe = validate_probe(probe_raw)
    out_dir = tmp_path / ".underspec" / "out" / "cache-probe-inspect"
    _run("inspect", probe_path, "totality", "--out", out_dir)
    from underspec import solver

    monkeypatch.setattr(
        solver.SolverSession,
        "__init__",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("solver invocation")),
    )

    fresh = lookup_index(tmp_path, {"source_class": "cache", "mode": "probe"})
    assert fresh["count"] == 3
    assert {record["kind"] for record in fresh["records"]} == {"probe", "operation_result"}
    assert all(record["reuse_eligible"] for record in fresh["records"])
    assert all(record["authority"] != "ratified" for record in fresh["records"])
    assert "Cache probe" not in json.dumps(fresh["records"])
    assert "Output reports success." not in json.dumps(fresh["records"])
    assert "declared_probe_scope" not in json.dumps(fresh["records"])

    changed_probe = deepcopy(probe_raw)
    changed_probe["assertions"][0]["expr"] = "b.ok == (x.n == 1)"
    _write_json(probe_path, changed_probe)
    stale = lookup_index(
        tmp_path,
        {"record_kind": "operation_result", "subject_digest": probe.probe_digest},
        include_stale=True,
    )
    assert stale["count"] == 2
    assert all(record["freshness"] == "stale" for record in stale["records"])
    assert all(
        "subject_digest_changed:cache-probe" in record["freshness_reasons"]
        for record in stale["records"]
    )

    _write_json(probe_path, probe_raw)
    bundle_path = out_dir / "bundle.json"
    bundle = json.loads(bundle_path.read_text(encoding="utf-8"))
    bundle["solver_params"]["timeout_ms"] += 1
    _write_json(bundle_path, bundle)
    bound_stale = lookup_index(
        tmp_path,
        {"record_kind": "operation_result"},
        include_stale=True,
    )
    assert bound_stale["count"] == 2
    assert all(record["freshness"] == "stale" for record in bound_stale["records"])
    assert any(
        "solver_bounds_mismatch" in reason
        for record in bound_stale["records"]
        for reason in record["freshness_reasons"]
    )

    bundle = json.loads(bundle_path.read_text(encoding="utf-8"))
    bundle["solver_params"] = {
        "random_seed": 0,
        "timeout_ms": 10_000,
        "max_seconds": 60.0,
        "cross_check": None,
    }
    bundle["z3_version"] = "0.0"
    _write_json(bundle_path, bundle)
    version_stale = lookup_index(
        tmp_path,
        {"record_kind": "operation_result"},
        include_stale=True,
    )
    assert all(record["freshness"] == "stale" for record in version_stale["records"])
    assert any(
        "solver_version_changed" in reason
        for record in version_stale["records"]
        for reason in record["freshness_reasons"]
    )


@pytest.mark.parametrize(
    ("mutation", "reason"),
    [
        (lambda data: data["subjects"][0].update({"reading_pin": {"G": "other"}}), "pins"),
        (
            lambda data: data["operation"].update({"assertion_id": "different"}),
            "operation",
        ),
        (lambda data: data.update({"tool_version": "old"}), "tool_version"),
        (
            lambda data: data.update({"schema_version": "underspec.result/v999"}),
            "schema",
        ),
    ],
)
def test_each_operation_dependency_mismatch_is_not_reusable(
    tmp_path: Path,
    mutation: Any,
    reason: str,
) -> None:
    model_dir, _ = _fixture(tmp_path)
    probe_path = model_dir / "probes" / "cache-probe.json"
    _write_json(probe_path, _probe_raw())
    from underspec.probe import validate_probe

    probe = validate_probe(_probe_raw())
    out_dir = tmp_path / ".underspec" / "out" / "cache-probe-refute"
    subjects = [
        {
            "schema_version": "underspec.probe/v1",
            "id": probe.id,
            "mode": "probe",
            "authority": "agent_authored",
            "digest": probe.probe_digest,
            "reading_pin": {},
            "observer_pin": "identity",
        }
    ]
    summary_path, _ = _operation_artifacts(
        out_dir,
        subjects,
        operation={"name": "refute", "assertion_id": "success", "mode": "probe"},
        mode="probe",
    )
    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    mutation(summary)
    _write_json(summary_path, summary)

    records = lookup_index(
        tmp_path,
        {"record_kind": "operation_result"},
        include_stale=True,
    )["records"]
    assert records
    assert all(record["freshness"] != "fresh" for record in records)
    if reason == "pins":
        assert "reading_pin_mismatch:cache-probe" in records[1]["freshness_reasons"]
    else:
        assert any(reason in item for record in records for item in record["freshness_reasons"])


def test_discovers_fixture_and_reports_missing_unverifiable_cache_dependencies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import z3

    model_dir, _ = _fixture(tmp_path)
    model = load_model_file(model_dir / "model.json")
    witness_path = tmp_path / ".underspec" / "out" / "demo-check" / "witnesses" / "w_success.json"
    witness = json.loads((model_dir / "witnesses" / "w_success.json").read_text(encoding="utf-8"))
    _write_json(witness_path, witness)
    subjects = [
        {
            "schema_version": "underspec.model/v1",
            "id": model.id,
            "mode": "contract",
            "authority": "model_only",
            "digest": model.model_ast_digest,
            "source_clauses_digest": model.source_clauses_digest,
            "reading_pin": {},
            "observer_pin": None,
        }
    ]
    operation = {"id": "check", "assertion_id": None, "mode": "contract"}
    _operation_artifacts(
        witness_path.parent.parent,
        subjects,
        operation=operation,
        mode="contract",
        witness_files={"w_success": "witnesses/w_success.json"},
    )
    lineage = {
        "source_locator": ".underspec/out/demo-check/witnesses/w_success.json",
        "model_locator": ".underspec/demo/model.json",
        "operation": {"id": "check", "assertion_id": None},
        "mode": "contract",
        "authority": "derived",
        "tool_version": __version__,
        "solver": {
            "z3_version": str(z3.get_version_string()),
            "cvc5_version": None,
            "bounds": {
                "random_seed": 0,
                "timeout_ms": 10_000,
                "max_seconds": 60.0,
                "cross_check": None,
            },
        },
    }
    fixture = export_fixture(model, witness, lineage=lineage)
    fixture_path = model_dir / "fixtures" / "w_success.fixture.json"
    _write_json(fixture_path, fixture)
    from underspec import solver

    monkeypatch.setattr(
        solver.SolverSession,
        "__init__",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("solver invocation")),
    )

    fresh = lookup_index(tmp_path, {"record_kind": "witness_fixture"})
    assert fresh["count"] == 1
    assert fresh["records"][0]["source_class"] == "cache"
    assert fresh["records"][0]["reuse_eligible"]
    assert fresh["records"][0]["authority"] == "derived"
    assert "Positive input is required." not in json.dumps(fresh["records"])

    witness_path.unlink()
    diagnostic = lookup_index(
        tmp_path,
        {"record_kind": "witness_fixture"},
        include_stale=True,
    )
    assert diagnostic["records"][0]["freshness"] == "missing"
    assert not diagnostic["records"][0]["reuse_eligible"]

    _write_json(witness_path, witness)
    tampered = json.loads(fixture_path.read_text(encoding="utf-8"))
    tampered["source_witness"]["behavior"] = {"ok": False}
    _write_json(fixture_path, tampered)
    invalid = lookup_index(
        tmp_path,
        {"record_kind": "witness_fixture"},
        include_stale=True,
    )
    assert invalid["records"][0]["freshness"] == "unverifiable"

    index = rebuild_index(tmp_path)
    fixture_record = next(
        record for record in index["records"] if record["kind"] == "witness_fixture"
    )
    fixture_record["authority"] = "ratified"
    index["generation"]["records_digest"] = sha256_json(index["records"])
    _write_json(tmp_path / ".underspec" / "index.json", index)
    repaired = lookup_index(tmp_path, {"record_kind": "witness_fixture"}, include_stale=True)
    assert repaired["records"][0]["authority"] == "derived"


def test_discovers_replay_verified_mixed_probe_contract_fixture(tmp_path: Path) -> None:
    model_dir, _ = _fixture(tmp_path)
    probe_path = model_dir / "probes" / "cache-probe.json"
    probe_raw = _probe_raw()
    probe_raw["assertions"][0]["expr"] = "not b.ok"
    _write_json(probe_path, probe_raw)
    out_dir = tmp_path / ".underspec" / "out" / "mixed-compare"
    _run(
        "compare",
        probe_path,
        model_dir / "model.json",
        "--right-decisions",
        model_dir / "decisions.json",
        "--out",
        out_dir,
        code=10,
    )
    witness_path = next((out_dir / "witnesses").glob("*.json"))
    fixture_path = model_dir / "fixtures" / "mixed.fixture.json"
    _run("fixture", "export", witness_path, "--out", fixture_path)
    _chain(tmp_path, "/mixed-compare/", 4)

    result = lookup_index(tmp_path, {"record_kind": "witness_fixture"}, include_stale=True)
    mixed = next(
        (record for record in result["records"] if record["mode"] == "mixed"),
        None,
    )
    assert mixed is not None, result
    assert mixed["freshness"] == "fresh", mixed["freshness_reasons"]
    assert mixed["reuse_eligible"]
    assert mixed["authority"] == "derived"
    assert len(mixed["subjects"]) == 2
    assert {(subject["mode"], subject["authority"]) for subject in mixed["subjects"]} == {
        ("probe", "agent_authored"),
        ("contract", "ratified"),
    }
    assert all("reading_pin" in subject for subject in mixed["subjects"])
    assert all("observer_pin" in subject for subject in mixed["subjects"])

    malformed = json.loads(fixture_path.read_text(encoding="utf-8"))
    malformed["origin"]["subjects"] = []
    _write_json(fixture_path, malformed)
    diagnosed = lookup_index(tmp_path, {"record_kind": "witness_fixture"}, include_stale=True)[
        "records"
    ]
    invalid = next(record for record in diagnosed if record["mode"] == "mixed")
    assert invalid["freshness"] == "unverifiable"
    assert "fixture_subject_unverifiable" in invalid["freshness_reasons"]


def test_lookup_cli_rebuilds_and_returns_fresh_records(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _fixture(tmp_path)
    monkeypatch.chdir(tmp_path)

    exit_code = main(["lookup", "--model-id", "demo", "--kind", "decision"])

    assert exit_code == 0
    result = json.loads(capsys.readouterr().out)
    assert result["schema_version"] == "underspec.lookup/v1"
    assert result["count"] == 2
    assert result["query"] == {"model_id": "demo", "record_kind": "decision_record"}
    assert all(record["freshness"] == "fresh" for record in result["records"])
    assert (tmp_path / ".underspec" / "index.json").is_file()


# Exposed development inputs. All operation artifacts except legacy.json use real CLI writers.
_DATA = Path(__file__).parent / "data" / "lineage"


def _seed(root: Path, name: str, *, nested: bool = False) -> Path:
    prose = "README.md" if name == "archive" else "thumbnail.md"
    (root / prose).write_bytes((_DATA / prose).read_bytes())
    directory = root / ".underspec" / ("shared/probes" if nested else "probes")
    path = directory / f"{name}.json"
    raw = (_DATA / path.name).read_text()
    _write_json(path, json.loads(raw.replace("../../", "../../../") if nested else raw))
    return path


def _run(*args: str | Path, code: int = 0) -> None:
    assert main([str(arg) for arg in args]) == code


def _chain(root: Path, part: str, count: int, reason: str = "") -> None:
    (root / ".underspec/index.json").unlink(missing_ok=True)
    for diagnostic in (True, False):
        records = lookup_index(root, {"source_class": "cache"}, include_stale=diagnostic)["records"]
        rows = [r for r in records if part in r["locator"]]
        assert len(rows) == (count if diagnostic or not reason else 0), rows
        for row in rows:
            assert row["reuse_eligible"] == (not reason), row["freshness_reasons"]
            if reason:
                assert any(reason in item for item in row["freshness_reasons"]), row


def test_source_drift_reaches_refutation_totality_and_no_finding(tmp_path: Path) -> None:
    probe = _seed(tmp_path, "archive")
    raw = json.loads(probe.read_text())
    raw["id"] = "bounded"
    raw["assertions"][0]["expr"] = "b.rows == 0"
    raw["assertions"][0]["origins"][0]["text"] = "Candidate returns zero rows."
    bounded = probe.with_name("bounded.json")
    _write_json(bounded, raw)
    out = tmp_path / ".underspec/out"
    _run("refute", probe, "--assertion", "capacity", "--out", out / "positive", code=10)
    _run("refute", bounded, "--assertion", "capacity", "--out", out / "negative")
    _run("inspect", probe, "totality", "--out", out / "totality", code=10)
    source = tmp_path / "README.md"
    original = source.read_text()
    _chain(tmp_path, "/out/", 13)
    source.write_text(original.replace("Archive export", "Title").replace("\n", "  \r\n"))
    _chain(tmp_path, "/out/", 13)
    for edit in (original.replace("eight", "nine"), "\n" + original):
        source.write_text(edit)
        _chain(tmp_path, "/out/", 13, "source_clause_changed:limit")
    source.write_text("short")
    _chain(tmp_path, "/out/", 13, "source_clause_missing:limit")
    source.unlink()
    _chain(tmp_path, "/out/", 13, "source_missing:limit")
    source.write_text(original)
    _chain(tmp_path, "/out/", 13)
    duplicate = probe.with_name("another.json")
    duplicate.write_bytes(probe.read_bytes())
    _chain(tmp_path, "/positive/", 3, "subject_ambiguous")
    duplicate.unlink()
    probe.unlink()
    _chain(tmp_path, "/positive/", 3, "subject_missing")
    _chain(tmp_path, "/negative/", 2)


def test_anchor_change_withholds_only_anchored_evidence(tmp_path: Path) -> None:
    model_dir, model = _fixture(tmp_path)
    probe = _seed(tmp_path, "archive")
    raw = json.loads(probe.read_text())
    raw["id"] = "bound"
    raw["anchor"] = {"id": "demo", "model_ast_digest": validate_model(model).model_ast_digest}
    bound = probe.with_name("bound.json")
    _write_json(bound, raw)
    for path in (probe, bound):
        out = tmp_path / ".underspec/out" / path.stem
        _run("refute", path, "--assertion", "capacity", "--out", out, code=10)
    _chain(tmp_path, "/bound/", 3)
    model["obligations"][0]["expr"] = "not b.ok"
    _write_json(model_dir / "model.json", model)
    _chain(tmp_path, "/bound/", 3, "anchor_digest_changed:demo")
    _chain(tmp_path, "/archive/", 3)
    model_dir.rename(tmp_path / "withdrawn")
    _chain(tmp_path, "/bound/", 3, "anchor_missing:demo")
    _chain(tmp_path, "/archive/", 3)


def test_incomplete_operation_is_history(tmp_path: Path) -> None:
    probe = _seed(tmp_path, "archive")
    out = tmp_path / ".underspec/out/timeout"
    _run("refute", probe, "--assertion", "capacity", "--max-seconds", "1e-9", "--out", out, code=20)
    _chain(tmp_path, "/timeout/", 2, "operation_incomplete")
    for reason in ("solver_unknown", "out_of_bounds"):
        for path in out.glob("*.json"):
            raw = json.loads(path.read_text())
            raw.update(status="no_finding", exit_code=0, incomplete_reasons=[reason])
            _write_json(path, raw)
        _chain(tmp_path, "/timeout/", 2, "operation_incomplete")


def test_probe_domain_origin_and_location(tmp_path: Path) -> None:
    probe = _seed(tmp_path, "archive")
    raw = json.loads(probe.read_text())
    origin = deepcopy(raw["assertions"][1]["origins"][0])
    origin.update(
        id="domain",
        file="../../domain%20rule.txt",
        line_start=1,
        line_end=1,
        text="Requests are nonnegative.",
        sha256=normalized_prose_sha256("Requests are nonnegative."),
    )
    raw["domain_constraints"] = [
        {"id": "valid", "scope": "requests", "expr": "x.n >= 0", "origins": [origin]}
    ]
    target = tmp_path / "domain rule.txt"
    target.write_text(origin["text"])
    _write_json(probe, raw)
    out = tmp_path / ".underspec/out/domain"
    _run("refute", probe, "--assertion", "capacity", "--out", out, code=10)
    _chain(tmp_path, "/domain/", 3)
    target.write_bytes(b"\xff")
    _chain(tmp_path, "/domain/", 3, "source_unverifiable:domain")
    origin["file"] = "../../../outside.txt"
    _write_json(probe, raw)
    _run("refute", probe, "--assertion", "capacity", "--out", out, code=10)
    _chain(tmp_path, "/domain/", 3, "source_outside_project:domain")


def _dispatch(root: Path, *, legacy: bool = False, nested: bool = False) -> Path:
    left, right = (_seed(root, n, nested=nested) for n in ("urgent", "retry"))
    out = root / ".underspec/out/dispatch"
    if legacy:
        # Unmodified 8b74c508 CLI output with operation authority "mixed" for two Probes.
        for name, payload in json.loads((_DATA / "legacy.json").read_text()).items():
            _write_json(out / name, payload)
    else:
        _run("compare", left, right, "--out", out, code=10)
    return out


@pytest.mark.parametrize("legacy", [True, False])
def test_comparison_v1_reuse_and_copied_digest(
    tmp_path: Path, legacy: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    from underspec import solver

    out = _dispatch(tmp_path, legacy=legacy)
    bundle = json.loads((out / "bundle.json").read_text())
    operation = bundle["operation"]
    assert operation["authority"] == ("mixed" if legacy else "agent_authored")
    witness_digest = bundle["evidence"]["witnesses"][0]["operation_pin_digest"]
    assert operation["pins_digest"] != witness_digest
    monkeypatch.setattr(
        solver.SolverSession, "__init__", lambda *_args, **_kwargs: pytest.fail("lookup solver")
    )
    before = {p: p.read_bytes() for p in out.rglob("*.json")}
    _chain(tmp_path, "/dispatch/", 5)
    assert all(p.read_bytes() == data for p, data in before.items())
    for path in out.glob("*.json"):
        data = json.loads(path.read_text())
        data["operation"]["pins_digest"] = witness_digest
        _write_json(path, data)
    _chain(tmp_path, "/dispatch/", 5, "operation_pin_mismatch")


@pytest.mark.parametrize(
    ("edit", "reason"),
    [
        ("observer", "observer_pin_mismatch:left"),
        ("reading", "reading_pin_mismatch:right"),
        ("swap", "comparison_roles"),
        ("duplicate", "comparison_roles"),
        ("remove", "comparison_roles"),
        ("hash", "witness_content_mismatch"),
        ("extra", "witness_bindings"),
        ("shape", "witness_bindings"),
        ("map", "witness_index_mismatch"),
        ("paths", "witness_identity_mismatch"),
        ("policy", "solver_bounds_mismatch"),
        ("removed_policy", "solver_bounds_mismatch"),
        ("profile", "comparison_reading_profile_mismatch"),
        ("version", "solver_version"),
        ("subject", "subject_digest_changed"),
        ("authority", "authority_mismatch"),
        ("unknown", "comparison_queries"),
        ("claim", "comparison_relation"),
    ],
)
def test_comparison_chain_tampering(tmp_path: Path, edit: str, reason: str) -> None:
    out = _dispatch(tmp_path, legacy=True)
    path = out / "bundle.json"
    data = json.loads(path.read_text())
    left, right = data["subjects"]
    files = data["witness_files"]
    first, second, _ = files
    if edit == "observer":
        left["observer_pin"] = "other"
    elif edit == "reading":
        right["reading_pin"] = {"g": "other"}
    elif edit == "swap":
        data["subjects"].reverse()
    elif edit == "duplicate":
        right["role"] = "left"
    elif edit == "remove":
        left.pop("role")
    elif edit in ("hash", "extra", "shape"):
        path = out / files[first]
        data = json.loads(path.read_text())
        if edit == "hash":
            data["operation_pin_digest"] = "wrong"
        elif edit == "extra":
            data["subject_digests"]["third"] = left["digest"]
        else:
            data["reading_pins"] = []
    elif edit == "map":
        data.pop("witness_files")
    elif edit == "paths":
        files[first], files[second] = files[second], files[first]
    elif edit == "profile":
        data["reading_profile"] = {"G": "other"}
    elif edit == "removed_policy":
        data.pop("solver_params")
    elif edit == "policy":
        data["solver_params"]["timeout_ms"] += 1
    elif edit == "version":
        data["z3_version"] = "old"
    elif edit == "subject":
        left["digest"] = right["digest"]
    elif edit == "authority":
        left["authority"] = "ratified"
    elif edit == "unknown":
        data["evidence"]["queries"][0]["status"] = "unknown"
    else:
        data["operation"]["claim"] = "clean"
    _write_json(path, data)
    _chain(tmp_path, "/dispatch/", 5, reason)


def test_same_subject_witnessless_pins(tmp_path: Path) -> None:
    probe = _seed(tmp_path, "urgent")
    out = tmp_path / ".underspec/out/equivalent"
    _run("compare", probe, probe, "--out", out)
    _chain(tmp_path, "/equivalent/", 2)
    for path in out.glob("*.json"):
        data = json.loads(path.read_text())
        data["operation"]["pins_digest"] = "invalid"
        _write_json(path, data)
    _chain(tmp_path, "/equivalent/", 2, "operation_pin_mismatch")


@pytest.mark.parametrize(("legacy", "nested"), [(False, False), (False, True), (True, False)])
def test_export_comparison_fixtures_and_revalidate_one_side(
    tmp_path: Path, legacy: bool, nested: bool
) -> None:
    out = _dispatch(tmp_path, legacy=legacy, nested=nested)
    fixtures = tmp_path / ".underspec/fixtures/dispatch"
    bundle = out / "bundle.json"
    _run("fixture", "export", bundle, "--out", fixtures)
    first = {p: p.read_bytes() for p in fixtures.glob("*.json")}
    assert len(first) == 3
    _run("fixture", "export", bundle, "--out", fixtures)
    for path, content in first.items():
        assert path.read_bytes() == content
        origin = json.loads(content)["origin"]
        assert (origin["mode"], origin["authority"]) == ("probe", "agent_authored")
        _run("fixture", "validate", path)
    _chain(tmp_path, "/dispatch/", 8)
    source = tmp_path / "thumbnail.md"
    # Both subjects cite the same prose in this pair.
    source.write_text(source.read_text().replace("two free slots", "three free slots"))
    _chain(tmp_path, "/dispatch/", 8, "source_clause_changed:C11")
    _run("fixture", "export", bundle, "--out", tmp_path / "refused", code=2)
    assert not (tmp_path / "refused").exists()
    source.unlink()
    _chain(tmp_path, "/dispatch/", 8, "source_missing:C11")
    _run("fixture", "validate", next(iter(first)))


def test_one_side_drift_and_orphan_comparison(tmp_path: Path) -> None:
    left, right = (_seed(tmp_path, n) for n in ("urgent", "retry"))
    right_doc = tmp_path / "right.md"
    right_doc.write_bytes((tmp_path / "thumbnail.md").read_bytes())
    right.write_text(right.read_text().replace("thumbnail.md", "right.md"))
    out = tmp_path / ".underspec/out/pair"
    _run("compare", left, right, "--out", out, code=10)
    _run("fixture", "export", out / "bundle.json", "--out", tmp_path / ".underspec/fixtures/pair")
    _chain(tmp_path, "/pair/", 8)
    right_doc.unlink()
    _chain(tmp_path, "/pair/", 8, "source_missing:C11:retry")
    _chain(tmp_path, "/urgent.json", 1)
    (out / "bundle.json").unlink()
    _chain(tmp_path, "/out/pair/", 4, "source_missing:C11:retry")


@pytest.mark.parametrize("nested", [True, False])
def test_real_refutation_fixture_and_anchor(tmp_path: Path, nested: bool) -> None:
    model_dir, model = _fixture(tmp_path)
    probe = _seed(tmp_path, "archive", nested=nested)
    data = json.loads(probe.read_text())
    data["anchor"] = {"id": "demo", "model_ast_digest": validate_model(model).model_ast_digest}
    _write_json(probe, data)
    out = tmp_path / ".underspec/out/capacity"
    _run("refute", probe, "--assertion", "capacity", "--out", out, code=10)
    fixture = tmp_path / ".underspec/fixtures/one.fixture.json"
    for path in [
        out / "summary.json",
        out / "bundle.json",
        next((out / "witnesses").glob("*.json")),
    ]:
        _run("fixture", "export", path, "--out", fixture)
        _run("fixture", "validate", fixture)
        _chain(tmp_path, "one.fixture", 1)
    model["obligations"][0]["expr"] = "not b.ok"
    _write_json(model_dir / "model.json", model)
    _chain(tmp_path, "one.fixture", 1, "anchor_digest_changed:demo")
    model_dir.rename(tmp_path / "saved")
    _chain(tmp_path, "one.fixture", 1, "anchor_missing:demo")
    _run("fixture", "export", out / "bundle.json", "--out", tmp_path / "refused", code=2)
    _run("fixture", "validate", fixture)


@pytest.mark.parametrize(
    ("edit", "reason"),
    [
        ("mode", "authority_mismatch"),
        ("authority", "authority_mismatch"),
        ("operation", "operation_"),
        ("scope", "scope_mismatch"),
        ("claim", "claim_mismatch"),
        ("bounds", "solver_bounds"),
        ("version", "solver_version"),
        ("sibling", "solver_bounds"),
        ("bundle", "operation_lineage"),
        ("missing", "bundle_missing"),
        ("map", "witness_index"),
        ("foreign", "subject_digest_changed"),
        ("origin", "origin_classes_mismatch"),
        ("duplicate", "subject_ambiguous"),
        ("alias", "operation_identity"),
        ("observer", "probe_binding"),
        ("role", "probe_binding"),
        ("pins", "operation_identity"),
        ("approval", "authority_mismatch"),
        ("permission", "findings_mismatch"),
        ("summary", "bundle_locator"),
        ("absent_summary", "missing_operation_summary"),
    ],
)
def test_refutation_fixture_chain_rejects_tampering(tmp_path: Path, edit: str, reason: str) -> None:
    probe = _seed(tmp_path, "archive")
    out = tmp_path / ".underspec/out/capacity"
    _run("refute", probe, "--assertion", "capacity", "--out", out, code=10)
    fixture = tmp_path / ".underspec/fixtures/one.fixture.json"
    bundle = out / "bundle.json"
    witness = next((out / "witnesses").glob("*.json"))
    _run("fixture", "export", bundle, "--out", fixture)
    _chain(tmp_path, "one.fixture", 1)
    if edit == "bundle":
        bundle.write_text("{")
    elif edit == "missing":
        bundle.unlink()
    elif edit == "absent_summary":
        (out / "summary.json").unlink()
    elif edit == "duplicate":
        probe.with_name("copy.json").write_bytes(probe.read_bytes())
    else:
        for path in out.glob("*.json"):
            data = json.loads(path.read_text())
            operation = data["operation"]
            if edit == "mode":
                operation["mode"] = "contract"
            elif edit == "authority":
                operation["authority"] = "ratified"
            elif edit == "operation":
                operation.update(name="inspect", query="totality")
                data["command"] = "inspect"
            elif edit == "scope":
                data["subjects"][0].pop("declared_scope")
            elif edit == "claim":
                operation["claim"] = "no_counterexample_to_named_assertion_in_declared_probe_scope"
            elif edit == "bounds":
                data["solver_params" if path == bundle else "solver_policy"] = {"timeout_ms": -1}
            elif edit == "version" and path == bundle:
                data["cvc5_version"] = "unexpected"
            elif edit == "sibling" and path != bundle:
                data["solver_policy"]["timeout_ms"] += 1
            elif edit == "map" and path == bundle:
                data["witness_files"] = {}
            elif edit == "alias":
                operation["id"] = operation.pop("name")
                data.pop("witness_files", None)
            elif edit == "role":
                data["subjects"][0]["role"] = "right"
            elif edit == "observer":
                data["subjects"][0]["observer_pin"] = "identity"
            elif edit == "pins":
                operation["pins_digest"] = "wrong"
            elif edit == "approval":
                data["authority"] = "ratified"
            elif edit == "permission":
                data["findings"][0].update(permitted=True, permitted_by=["owner"])
            elif edit == "summary" and path != bundle:
                data["bundle_path"] = ".underspec/out/other"
            elif edit == "origin":
                data["subjects"][0]["origin_classes"] = ["source_clause"]
            elif edit == "foreign":
                data["subjects"][0]["digest"] = "wrong"
            _write_json(path, data)
    _chain(tmp_path, "one.fixture", 1, reason)
    _run("fixture", "export", witness, "--out", tmp_path / "refused", code=2)
    assert not (tmp_path / "refused").exists()


def test_comparison_content_id_and_exact_file(tmp_path: Path) -> None:
    out = _dispatch(tmp_path, legacy=True)
    path = out / "bundle.json"
    bundle = json.loads(path.read_text())
    witness = bundle["evidence"]["witnesses"][0]
    key = witness["witness_id"]
    source = out / bundle["witness_files"][key]
    witness["replay_plan"]["strategy"] = "other"
    _write_json(source, witness)
    for plan in bundle["evidence"]["replay_plans"]:
        if plan["witness_id"] == key:
            plan["plan"] = witness["replay_plan"]
    _write_json(path, bundle)
    _chain(tmp_path, "/dispatch/", 5, "witness_identity_mismatch")
    source.rename(source.with_name("foreign.json"))
    bundle["witness_files"][key] = "witnesses/foreign.json"
    _write_json(path, bundle)
    _chain(tmp_path, "/dispatch/", 5, "witness_identity_mismatch")


def test_duplicate_role_keys_are_diagnostic(tmp_path: Path) -> None:
    out = _dispatch(tmp_path, legacy=True)
    bundle = out / "bundle.json"
    bundle.write_text(bundle.read_text().replace('"role":', '"role":"right","role":', 1))
    assert not lookup_index(tmp_path, {"record_kind": "operation_result"})["count"]
    _run("fixture", "export", bundle, "--out", tmp_path / "refused", code=2)


def test_batch_observer_and_portable_authority(tmp_path: Path) -> None:
    model_dir, model = _fixture(tmp_path)
    model["obligations"][0]["expr"] = "b.ok or not b.ok"
    _write_json(model_dir / "model.json", model)
    (model_dir / "decisions.json").unlink()
    out = tmp_path / ".underspec/out/check"
    fixtures = tmp_path / ".underspec/fixtures/batch"
    _run("check", model_dir / "model.json", "--out", out, code=10)
    _run("fixture", "export", out / "bundle.json", "--out", fixtures)
    _chain(tmp_path, "/batch/", 2)
    _chain(tmp_path, "/check/", 4)
    fixture = next(fixtures.glob("*.json"))
    data = json.loads(fixture.read_text())
    data["origin"].update(
        authority="owner_decided", operation={"id": "approve", "assertion_id": None}
    )
    data.pop("fixture_id")
    data["fixture_id"] = sha256_json(data)
    _write_json(fixture, data)
    _run("fixture", "validate", fixture, code=2)
    _chain(tmp_path, fixture.name, 1, "authority")
    summary = out / "summary.json"
    data = json.loads(summary.read_text())
    data["z3_version"] = "0.0"
    _write_json(summary, data)
    _chain(tmp_path, "/check/", 4, "solver_version")


def test_fixture_typed_claims_and_project_boundary(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    probe = _seed(root, "archive")
    out = root / ".underspec/out/capacity"
    _run("refute", probe, "--assertion", "capacity", "--out", out, code=10)
    fixture = root / ".underspec/fixtures/one.fixture.json"
    bundle = out / "bundle.json"
    _run("fixture", "export", bundle, "--out", fixture)
    before = fixture.read_bytes()
    data = json.loads(before)
    assert data["claims"][0]["expected"] is False
    data["claims"][0]["expected"] = 0
    _write_json(fixture, data)
    _run("fixture", "validate", fixture, code=2)
    _chain(root, fixture.name, 1, "fixture_mismatch")
    fixture.write_bytes(before)
    for path in (bundle, out / "summary.json"):
        external = path.rename(tmp_path / path.name)
        path.symlink_to(external)
        _chain(root, fixture.name, 1, "operation_locator")
        _run("fixture", "export", bundle, "--out", tmp_path / "refused", code=2)
        path.unlink()
        external.rename(path)
    _chain(root, fixture.name, 1)


def test_totality_limits_and_origin_classes(tmp_path: Path) -> None:
    probe = _seed(tmp_path, "archive")
    out = tmp_path / ".underspec/out/limited"
    _run("inspect", probe, "totality", "--max-witnesses", "2", "--out", out, code=10)
    _chain(tmp_path, "/limited/", 4)
    for path in out.glob("*.json"):
        raw = json.loads(path.read_text())
        raw["subjects"][0]["origin_classes"] = ["source_clause"]
        raw["operation"]["totality_tier"] = "unknown"
        _write_json(path, raw)
    _chain(tmp_path, "/limited/", 4, "origin_classes_mismatch")
    _chain(tmp_path, "/limited/", 4, "totality_tier")
