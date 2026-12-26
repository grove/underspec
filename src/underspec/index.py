"""Deterministic pointer-only Knowledge Index rebuilding and lookup."""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

from underspec import (
    DECISIONS_SCHEMA_VERSION,
    MODEL_SCHEMA_VERSION,
    PROBE_SCHEMA_VERSION,
    RESULT_SCHEMA_VERSION,
    WITNESS_SCHEMA_VERSION,
    __version__,
)
from underspec.decisions import (
    DecisionsLedger,
    DispositionRecord,
    RegressionWitnessRef,
    evaluate_decisions_freshness,
    load_decisions_file,
)
from underspec.drift import DriftReport, check_prose_drift, normalized_prose_sha256
from underspec.errors import Diagnostic, UnderspecError
from underspec.evaluate import ReplayOutcome, load_witness_file, replay_witness
from underspec.fixture import FIXTURE_SCHEMA_VERSION, unique_fields, validate_fixture
from underspec.model import FormalModel, load_model_file
from underspec.probe import Probe, load_probe_file
from underspec.solver import SolverConfig
from underspec.typesys import canonical_json, sha256_bytes, sha256_json

INDEX_SCHEMA_VERSION = "underspec.index/v1"
LOOKUP_SCHEMA_VERSION = "underspec.lookup/v1"

_SOURCE_CLASSES = frozenset({"audit", "cache"})
_MODES = frozenset({"contract", "probe", "mixed"})
_AUTHORITIES = frozenset({"agent_authored", "ratified", "owner_decided", "curated", "derived"})
_FRESHNESS_VALUES = frozenset({"fresh", "stale", "missing", "unverifiable"})
_WITNESS_KEYS = frozenset(
    {
        "schema_version",
        "witness_id",
        "model_ast_digest",
        "reading_pin",
        "kind",
        "input",
        "behavior",
        "behavior_alt",
        "observer_id",
        "observer_values",
        "competing_group_id",
        "reading_a",
        "reading_b",
        "accepted_by",
        "rejected_by",
        "assumption_id",
        "permitted_by",
        "blame_core",
        "expected_verdict",
    }
)
_WITNESS_KIND_TO_VERDICT = {
    "divergence": "divergence",
    "totality_hole": "totality_hole",
    "reading_split": "reading_split",
    "consumer_assumption_violation": "assumption_violated",
    "sanity_admitted": "admitted",
    "sanity_forbidden": "forbidden",
    "regression": "regression",
}
_COMPARISON_WITNESS_KINDS = frozenset(
    {"comparison_left_only", "comparison_right_only", "comparison_overlap"}
)
_TOOL_POLICY = {
    "network": False,
    "solver": False,
    "framework": False,
    "adapter": False,
    "source_mutation": False,
}
_FILTER_KEYS = {
    "model_id": "model_id",
    "kind": "record_kind",
    "record_kind": "record_kind",
    "source_clause": "source_clause",
    "clause": "source_clause",
    "subject_digest": "subject_digest",
    "source_class": "source_class",
    "mode": "mode",
    "authority": "authority",
    "freshness": "freshness",
}
_KIND_ALIASES = {
    "model": "formal_model",
    "formal_model": "formal_model",
    "baseline": "baseline",
    "assumption": "modeling_assumption",
    "modeling_assumption": "modeling_assumption",
    "decision": "decision_record",
    "decision_record": "decision_record",
    "probe": "probe",
    "fixture": "witness_fixture",
    "witness_fixture": "witness_fixture",
    "result": "operation_result",
    "operation_result": "operation_result",
    "witness": "witness",
}


def build_index(root: Path) -> dict[str, Any]:
    """Scan canonical `.underspec/` artifacts and return a deterministic index document."""
    underspec_dir = _underspec_dir(root)
    records: list[dict[str, Any]] = []
    if underspec_dir.is_dir():
        for model_dir in sorted(
            (path for path in underspec_dir.iterdir() if path.is_dir()),
            key=lambda path: path.name,
        ):
            if model_dir.name == "out":
                continue
            records.extend(_scan_model_dir(model_dir, underspec_dir))
        records.extend(_scan_cache_records(root, underspec_dir))

    records.sort(key=_record_sort_key)
    return {
        "schema_version": INDEX_SCHEMA_VERSION,
        "generation": {
            "algorithm": "canonical-rescan/v1",
            "record_count": len(records),
            "records_digest": sha256_json(records),
        },
        "records": records,
    }


def rebuild_index(root: Path) -> dict[str, Any]:
    """Rebuild `.underspec/index.json`, replacing any disposable prior contents."""
    document = build_index(root)
    index_path = _underspec_dir(root) / "index.json"
    index_path.parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(document, sort_keys=True, indent=2, ensure_ascii=True) + "\n"
    index_path.write_text(serialized, encoding="utf-8", newline="")
    return document


def lookup_index(
    root: Path,
    filters: Mapping[str, str] | None = None,
    *,
    include_stale: bool = False,
) -> dict[str, Any]:
    """Repair the index from canonical artifacts and return fresh pointer matches."""
    normalized = _normalize_filters(filters or {})
    document = rebuild_index(root)
    records = query_index(document, normalized, include_stale=include_stale)
    return {
        "schema_version": LOOKUP_SCHEMA_VERSION,
        "status": "ok",
        "exit_code": 0,
        "query": normalized,
        "include_stale": include_stale,
        "index": document["generation"],
        "count": len(records),
        "records": records,
    }


def query_index(
    document: Mapping[str, Any],
    filters: Mapping[str, str] | None = None,
    *,
    include_stale: bool = False,
) -> list[dict[str, Any]]:
    """Query an index document without dereferencing or copying canonical records."""
    if not isinstance(document, dict) or document.get("schema_version") != INDEX_SCHEMA_VERSION:
        raise _index_error("index_schema", "$.schema_version", "invalid Knowledge Index schema")
    records = document.get("records")
    generation = document.get("generation")
    if not isinstance(records, list) or not isinstance(generation, dict):
        raise _index_error("index_schema", "$", "Knowledge Index records or generation are invalid")
    if generation.get("records_digest") != sha256_json(records):
        raise _index_error(
            "index_tampered",
            "$.generation.records_digest",
            "Knowledge Index records digest does not match",
        )

    normalized = _normalize_filters(filters or {})
    result: list[dict[str, Any]] = []
    for item in records:
        if not isinstance(item, dict):
            raise _index_error("index_schema", "$.records", "index record must be an object")
        if not include_stale and item.get("freshness") != "fresh":
            continue
        if _record_matches(item, normalized):
            result.append(dict(item))
    return result


def _scan_model_dir(model_dir: Path, underspec_dir: Path) -> list[dict[str, Any]]:
    model_path = model_dir / "model.json"
    if not model_path.is_file():
        if (
            any(
                path.is_file()
                for path in (
                    model_dir / "baseline.json",
                    model_dir / "decisions.json",
                )
            )
            or (model_dir / "witnesses").is_dir()
        ):
            raise _index_error(
                "invalid_source_state",
                _path_locator(model_dir, underspec_dir),
                "canonical model directory is missing model.json",
            )
        return []

    model = load_model_file(model_path)
    if model.id != model_dir.name:
        raise _index_error(
            "model_id_mismatch",
            "$.id",
            f"model id {model.id!r} does not match directory {model_dir.name!r}",
        )

    decisions_path = model_dir / "decisions.json"
    ledger = load_decisions_file(decisions_path, model=model) if decisions_path.is_file() else None
    source_sha = (
        ledger.trust_gate.source_file_sha256
        if ledger is not None and ledger.trust_gate is not None
        else None
    )
    drift = _check_index_prose_drift(
        model,
        base_dir=model_dir,
        expected_source_file_sha256=source_sha,
    )
    decisions_freshness = (
        evaluate_decisions_freshness(model, ledger, drift) if ledger is not None else None
    )
    effective_trust_gate = (
        decisions_freshness.effective_trust_gate_status
        if decisions_freshness is not None
        else "unreviewed"
    )
    reading_pin = dict(ledger.pinned_readings) if ledger is not None else {}

    records: list[dict[str, Any]] = [
        _record(
            underspec_dir,
            model_path,
            kind="formal_model",
            schema_version=MODEL_SCHEMA_VERSION,
            artifact_relative_id=model.id,
            model_id=model.id,
            subject_digest=model.model_ast_digest,
            source_clauses=(clause.id for clause in model.clauses),
            authority="agent_authored",
            authority_state=(
                "ratified" if effective_trust_gate == "approved" else effective_trust_gate
            ),
            freshness=_freshness(_drift_reasons(drift)),
            freshness_reasons=_drift_reasons(drift),
            pins={"reading_pin": reading_pin},
            digests={
                "model_ast": model.model_ast_digest,
                "source_clauses": model.source_clauses_digest,
            },
            reuse_eligible=(not drift.substantive and effective_trust_gate == "approved"),
        )
    ]

    baseline_path = model_dir / "baseline.json"
    if baseline_path.is_file():
        baseline = load_model_file(baseline_path)
        if baseline.id != model.id:
            raise _index_error(
                "model_id_mismatch",
                "$.id",
                f"baseline model id {baseline.id!r} does not match {model.id!r}",
            )
        baseline_drift = _check_index_prose_drift(
            baseline,
            base_dir=model_dir,
            expected_source_file_sha256=source_sha,
        )
        baseline_reasons = _drift_reasons(baseline_drift)
        if baseline.model_ast_digest != model.model_ast_digest:
            baseline_reasons.append("model_ast_digest_changed")
        baseline_freshness = _freshness(baseline_reasons)
        records.append(
            _record(
                underspec_dir,
                baseline_path,
                kind="baseline",
                schema_version=MODEL_SCHEMA_VERSION,
                artifact_relative_id=baseline.id,
                model_id=model.id,
                subject_digest=baseline.model_ast_digest,
                source_clauses=(clause.id for clause in baseline.clauses),
                authority="ratified",
                authority_state="approved" if baseline_freshness == "fresh" else "stale",
                freshness=baseline_freshness,
                freshness_reasons=baseline_reasons,
                pins={},
                digests={
                    "model_ast": baseline.model_ast_digest,
                    "source_clauses": baseline.source_clauses_digest,
                },
                reuse_eligible=baseline_freshness == "fresh",
            )
        )

    records.extend(
        _assumption_records(
            model,
            model_path,
            underspec_dir,
            drift,
            effective_trust_gate,
        )
    )
    if ledger is not None and decisions_path.is_file() and decisions_freshness is not None:
        records.extend(
            _decision_records(
                ledger,
                decisions_path,
                underspec_dir,
                model,
                drift,
                decisions_freshness.invalidated_disposition_ids,
                reading_pin,
            )
        )
    records.extend(
        _witness_records(
            model,
            model_dir,
            underspec_dir,
            drift,
            ledger,
            decisions_freshness.invalidated_disposition_ids if decisions_freshness else (),
        )
    )
    return records


# Per-scan only. A bundle can have many Witness and Fixture pointers.
_Validation = tuple[dict[str, Any], dict[str, Any], list[str]]
_Bundles = dict[Path, _Validation]


def _scan_cache_records(root: Path, underspec_dir: Path) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    seen: set[Path] = set()
    bundles: _Bundles = {}
    for path in sorted(underspec_dir.rglob("*.json"), key=lambda item: item.as_posix()):
        if (
            path == underspec_dir / "index.json"
            or not path.is_file()
            or not path.resolve().is_relative_to(underspec_dir.resolve())
        ):
            continue
        relative = path.relative_to(underspec_dir)
        parts = relative.parts
        if parts[0] == "out":
            raw = _load_cache_json(path)
            schema = raw.get("schema_version") if isinstance(raw, dict) else None
            if schema == "underspec.bundle/v1" or path.name == "bundle.json":
                records.append(_operation_cache_record(path, raw, root, underspec_dir, "bundle"))
                seen.add(path)
            elif schema == RESULT_SCHEMA_VERSION or path.name == "summary.json":
                records.append(_operation_cache_record(path, raw, root, underspec_dir, "result"))
                seen.add(path)
            elif schema == WITNESS_SCHEMA_VERSION or "witnesses" in parts[:-1]:
                records.append(_cache_witness_record(path, raw, root, underspec_dir, bundles))
                seen.add(path)
            elif (
                schema == FIXTURE_SCHEMA_VERSION
                or "fixtures" in parts[:-1]
                or path.name.endswith(".fixture.json")
            ):
                records.append(_fixture_cache_record(path, raw, root, underspec_dir, bundles))
                seen.add(path)
            continue
        if "probes" in parts[:-1]:
            raw = _load_cache_json(path)
            records.append(_probe_cache_record(path, raw, root, underspec_dir))
            seen.add(path)
        elif "fixtures" in parts[:-1] or path.name.endswith(".fixture.json"):
            raw = _load_cache_json(path)
            records.append(_fixture_cache_record(path, raw, root, underspec_dir, bundles))
            seen.add(path)

    for bundle_path in sorted(
        (
            path
            for path in underspec_dir.rglob("bundle.json")
            if path.relative_to(underspec_dir).parts[0] == "out"
            and path.resolve().is_relative_to(underspec_dir.resolve())
        ),
        key=lambda item: item.as_posix(),
    ):
        raw = _load_cache_json(bundle_path)
        if not isinstance(raw, dict) or raw.get("schema_version") != "underspec.bundle/v1":
            continue
        witness_files = raw.get("witness_files")
        if not isinstance(witness_files, dict):
            continue
        for relative in sorted(witness_files.values(), key=str):
            if not isinstance(relative, str) or "\0" in relative:
                continue
            witness_path = (bundle_path.parent / relative).resolve()
            try:
                witness_path.relative_to(underspec_dir.resolve())
            except ValueError:
                continue
            if witness_path not in seen and not witness_path.is_file():
                records.append(
                    _missing_cache_record(
                        witness_path,
                        underspec_dir,
                        kind="witness",
                        schema_version=WITNESS_SCHEMA_VERSION,
                        artifact_relative_id=Path(relative).stem,
                        mode=_operation_mode(raw),
                    )
                )
    return records


def _probe_dependencies(probe: Probe, path: Path, root: Path) -> tuple[set[str], list[str]]:
    """The digest binds declared origins. Resolve their current contents at the Probe."""
    underspec_dir = _underspec_dir(root)
    reasons: list[str] = []
    source_clauses: set[str] = set()
    origins = [
        origin
        for assertion in (*probe.domain_constraints, *probe.assertions)
        for origin in assertion.origins
    ]
    for origin in origins:
        if origin.kind == "source_clause":
            source_clauses.add(origin.id)
            if origin.file is None or origin.line_start is None or origin.line_end is None:
                reasons.append(f"source_unverifiable:{origin.id}")
                continue
            try:
                source_path = (path.parent / unquote(origin.file)).resolve()
            except (OSError, RuntimeError, ValueError):
                reasons.append(f"source_unverifiable:{origin.id}")
                continue
            project_root = _project_root(root).resolve()
            try:
                source_path.relative_to(project_root)
            except ValueError:
                reasons.append(f"source_outside_project:{origin.id}")
                continue
            try:
                source_text = source_path.read_text(encoding="utf-8")
            except FileNotFoundError:
                reasons.append(f"source_missing:{origin.id}")
                continue
            except (OSError, UnicodeError):
                reasons.append(f"source_unverifiable:{origin.id}")
                continue
            lines = source_text.splitlines()
            if not 1 <= origin.line_start <= origin.line_end <= len(lines):
                reasons.append(f"source_clause_missing:{origin.id}")
                continue
            current = "\n".join(lines[origin.line_start - 1 : origin.line_end])
            if normalized_prose_sha256(current) != origin.sha256:
                reasons.append(f"source_clause_changed:{origin.id}")

    anchor = probe.anchor
    if anchor is not None:
        expected = anchor.get("model_ast_digest")
        anchor_path = underspec_dir / anchor["id"] / "model.json"
        if (
            "\0" in anchor["id"]
            or Path(anchor["id"]).name != anchor["id"]
            or not anchor_path.resolve().is_relative_to(underspec_dir.resolve())
        ):
            reasons.append(f"anchor_unverifiable:{anchor['id']}")
        elif not anchor_path.is_file():
            reasons.append(f"anchor_missing:{anchor['id']}")
        else:
            try:
                anchored = load_model_file(anchor_path)
                if anchored.id != anchor["id"] or anchored.model_ast_digest != expected:
                    reasons.append(f"anchor_digest_changed:{anchor['id']}")
            except UnderspecError:
                reasons.append(f"anchor_unverifiable:{anchor['id']}")

    return source_clauses, reasons


def _probe_cache_record(
    path: Path,
    raw: Any,
    root: Path,
    underspec_dir: Path,
) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return _unverifiable_cache_record(
            path,
            underspec_dir,
            kind="probe",
            schema_version=PROBE_SCHEMA_VERSION,
            reason="invalid_json_object",
        )
    try:
        probe = load_probe_file(path)
    except UnderspecError as exc:
        return _unverifiable_cache_record(
            path,
            underspec_dir,
            kind="probe",
            schema_version=PROBE_SCHEMA_VERSION,
            artifact_relative_id=str(raw.get("id") or path.stem),
            model_id=str(raw.get("id") or ""),
            reason=_diagnostic_reason(exc),
        )

    source_clauses, reasons = _probe_dependencies(probe, path, root)
    _, error = _resolve_subject_path(PROBE_SCHEMA_VERSION, probe.id, None, root, underspec_dir)
    if error:
        reasons.append(f"{error}:{probe.id}")
    anchor = probe.anchor
    freshness, reuse = _cache_freshness(reasons)
    return _cache_record(
        underspec_dir,
        path,
        kind="probe",
        schema_version=PROBE_SCHEMA_VERSION,
        artifact_relative_id=probe.id,
        model_id=probe.id,
        subject_digest=probe.probe_digest,
        subjects=[
            {
                "schema_version": PROBE_SCHEMA_VERSION,
                "id": probe.id,
                "digest": probe.probe_digest,
                "mode": "probe",
                "authority": "agent_authored",
            }
        ],
        source_clauses=source_clauses,
        mode="probe",
        authority="agent_authored",
        authority_state="scoped_probe" if freshness == "fresh" else freshness,
        freshness=freshness,
        freshness_reasons=reasons,
        pins={"anchor": anchor},
        operation=None,
        tool={"name": "underspec", "version": __version__, "policy": _TOOL_POLICY},
        solver=None,
        reuse_eligible=reuse,
        assertion_ids=sorted(
            assertion.id for assertion in (*probe.domain_constraints, *probe.assertions)
        ),
    )


def _bundle_dependencies(
    bundles: _Bundles, path: Path, raw: dict[str, Any], root: Path
) -> _Validation:
    if path not in bundles:
        bundles[path] = validate_operation(path, raw, root)
    metadata, state, reasons = bundles[path]
    return metadata, state, reasons.copy()


def validate_operation(
    path: Path,
    raw: dict[str, Any],
    root: Path,
    artifact: str = "bundle",
) -> _Validation:
    """Validate one operation and its required lineage without consulting the index."""
    underspec_dir = _underspec_dir(root)
    metadata = _operation_metadata(raw, artifact)
    reasons = metadata.pop("_reasons")
    sibling_path = path.parent / ("summary.json" if artifact == "bundle" else "bundle.json")
    sibling_raw = None
    if not path.resolve().is_relative_to(
        _project_root(root).resolve()
    ) or not sibling_path.resolve().is_relative_to(_project_root(root).resolve()):
        reasons.append("operation_locator_unverifiable")
    if sibling_path.is_file():
        sibling_raw = _load_cache_json(sibling_path)
        sibling_kind = "result" if artifact == "bundle" else "bundle"
        sibling = _operation_metadata(sibling_raw, sibling_kind)
        sibling_reasons = sibling.pop("_reasons")
        # v1 batch check summaries intentionally omit bounds. Only their bundle supplies them.
        if (
            isinstance(sibling_raw, dict)
            and "subjects" not in raw
            and "subjects" not in sibling_raw
        ):
            summary, bundle = (metadata, sibling) if artifact == "result" else (sibling, metadata)
            summary_reasons = reasons if artifact == "result" else sibling_reasons
            if "missing_solver_bounds" in summary_reasons and bundle["solver_bounds"]:
                summary["solver_bounds"] = bundle["solver_bounds"]
                summary_reasons.remove("missing_solver_bounds")
        reasons.extend(f"sibling_{reason}" for reason in sibling_reasons)
        if isinstance(sibling_raw, dict):
            fields = ["incomplete_reasons"]
            if "subjects" in raw:
                fields.extend(["operation", "subjects", "findings", "relation"])
            else:
                fields.extend(["clean_scope", "full_spec_clean_eligible"])
            for field in fields:
                if canonical_json(raw.get(field)) != canonical_json(sibling_raw.get(field)):
                    reasons.append(f"{field}_mismatch")
            for field in ("z3_version", "cvc5_version"):
                if field in raw and field in sibling_raw and raw[field] != sibling_raw[field]:
                    reasons.append("solver_version_mismatch")
        for field in ("operation", "subjects", "mode", "status", "exit_code", "solver_bounds"):
            if canonical_json(metadata.get(field)) != canonical_json(sibling.get(field)):
                reasons.append(f"{field}_mismatch")
        if metadata.get("tool_version") != sibling.get("tool_version"):
            reasons.append("tool_version_mismatch")
        if metadata.get("z3_version") is None:
            metadata["z3_version"] = sibling.get("z3_version")
        if metadata.get("cvc5_version") is None:
            metadata["cvc5_version"] = sibling.get("cvc5_version")
    elif artifact == "result":
        reasons.append("missing_operation_bundle")
    elif "subjects" in raw:
        reasons.append("missing_operation_summary")
    summary_raw = raw if artifact == "result" else sibling_raw
    if isinstance(summary_raw, dict) and (
        "subjects" in summary_raw or "bundle_path" in summary_raw
    ):
        target = summary_raw.get("bundle_path")
        if (
            not isinstance(target, str)
            or not target
            or "\0" in target
            or (_project_root(root) / target).resolve() != path.parent.resolve()
        ):
            reasons.append("bundle_locator_mismatch")

    subject_state, subject_reasons = _validate_cache_subjects(
        metadata["subjects"], root, underspec_dir
    )
    reasons.extend(subject_reasons)
    bundle_context = raw if artifact == "bundle" else None
    if bundle_context is None and (
        isinstance(sibling_raw, dict) and sibling_raw.get("schema_version") == "underspec.bundle/v1"
    ):
        bundle_context = sibling_raw
        if metadata["subjects"] != sibling["subjects"]:
            _, sibling_dependencies = _validate_cache_subjects(
                sibling["subjects"], root, underspec_dir
            )
            reasons.extend(f"sibling_{item}" for item in sibling_dependencies)
    if bundle_context is not None:
        bundle_path = path if artifact == "bundle" else sibling_path
        if (
            "subjects" not in bundle_context
            and isinstance(summary_raw, dict)
            and not _batch_findings_match(bundle_context, summary_raw, bundle_path)
        ):
            reasons.append("findings_mismatch")
        reasons.extend(
            _operation_witness_reasons(
                bundle_context,
                bundle_path,
                subject_state["loaded"],
            )
        )
    operation = metadata["operation"] or {}
    if operation.get("name") == "refute" and subject_state["loaded"]:
        target = subject_state["loaded"][0]
        if not isinstance(target, Probe) or not any(
            a.id == operation.get("assertion_id") for a in target.assertions
        ):
            reasons.append("operation_assertion_mismatch")
    raw_subjects = raw.get("subjects")
    if isinstance(raw_subjects, list) and len(raw_subjects) == len(subject_state["loaded"]):
        for entry, current in zip(raw_subjects, subject_state["loaded"], strict=True):
            if (
                isinstance(current, FormalModel)
                and operation.get("name") == "compare"
                and (
                    entry.get("declared_scope") != "fully_typed_pinned_contract"
                    or entry.get("source_clauses_digest") != current.source_clauses_digest
                )
            ):
                reasons.append(f"contract_scope_mismatch:{current.id}")
            if isinstance(current, Probe):
                if operation.get("name") == "inspect" or "origin_classes" in entry:
                    classes = sorted(
                        {
                            o.kind
                            for a in (*current.domain_constraints, *current.assertions)
                            for o in a.origins
                        }
                    )
                    if entry.get("origin_classes") != classes:
                        reasons.append(f"origin_classes_mismatch:{current.id}")
                if "anchor" not in entry or entry.get("anchor") != current.anchor:
                    reasons.append(f"anchor_mismatch:{current.id}")
                if entry.get("declared_scope") != list(current.declared_scope):
                    reasons.append(f"scope_mismatch:{current.id}")
    if metadata["tool_version"] and metadata["tool_version"] != __version__:
        reasons.append("tool_version_changed")
    runtime_z3 = _runtime_z3_version()
    if runtime_z3 is None:
        reasons.append("solver_version_unverifiable")
    elif metadata["z3_version"] not in (None, runtime_z3):
        reasons.append("solver_version_changed")

    if (
        not underspec_dir.exists()
        and "subjects" not in raw
        and raw.get("model_id")
        and "reading_profile" not in raw
    ):
        # Legacy standalone batch bundles record per-Witness pins and the producer version.
        # Export preserves those fields. They cannot serve an indexed reuse request here.
        reasons = [
            r
            for r in reasons
            if r not in ("solver_version_changed", f"reading_pin_mismatch:{raw['model_id']}")
        ]
    return metadata, subject_state, reasons


def _operation_cache_record(
    path: Path,
    raw: Any,
    root: Path,
    underspec_dir: Path,
    artifact: str,
) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return _unverifiable_cache_record(
            path,
            underspec_dir,
            kind="operation_result",
            schema_version="underspec.bundle/v1" if artifact == "bundle" else RESULT_SCHEMA_VERSION,
            reason="invalid_json_object",
        )
    metadata, subject_state, reasons = validate_operation(path, raw, root, artifact)
    freshness, reuse = _cache_freshness(reasons)
    model_ids = sorted(
        {str(subject.get("id")) for subject in metadata["subjects"] if subject.get("id")}
    )
    subject_digests = sorted(
        {
            str(subject.get("digest"))
            for subject in metadata["subjects"]
            if isinstance(subject.get("digest"), str)
        }
    )
    operation = metadata["operation"]
    operation_id = sha256_json(operation) if operation else sha256_json({"artifact": artifact})
    return _cache_record(
        underspec_dir,
        path,
        kind="operation_result",
        schema_version=raw.get("schema_version", RESULT_SCHEMA_VERSION),
        artifact_relative_id=operation_id,
        model_id=model_ids[0] if len(model_ids) == 1 else sha256_json(model_ids),
        subject_digest=subject_digests[0]
        if len(subject_digests) == 1
        else sha256_json(subject_digests),
        subjects=metadata["subjects"],
        source_clauses=set(subject_state["source_clauses"]),
        mode=metadata["mode"],
        authority="derived",
        authority_state=f"{metadata['mode']}_scoped_result" if freshness == "fresh" else freshness,
        freshness=freshness,
        freshness_reasons=reasons,
        pins=metadata["pins"],
        operation=operation,
        tool={
            "name": "underspec",
            "version": metadata["tool_version"],
            "policy": _TOOL_POLICY,
        },
        solver={
            "z3_version": metadata["z3_version"],
            "cvc5_version": metadata["cvc5_version"],
            "bounds": metadata["solver_bounds"],
        },
        reuse_eligible=reuse,
        model_ids=model_ids,
        subject_digests=subject_digests,
        result_status=metadata["status"],
        result_exit_code=metadata["exit_code"],
    )


def _cache_witness_record(
    path: Path,
    raw: Any,
    root: Path,
    underspec_dir: Path,
    bundles: _Bundles,
) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return _unverifiable_cache_record(
            path,
            underspec_dir,
            kind="witness",
            schema_version=WITNESS_SCHEMA_VERSION,
            reason="invalid_json_object",
        )
    bundle_path = path.parent.parent / "bundle.json"
    bundle_raw = _load_cache_json(bundle_path) if bundle_path.is_file() else None
    if isinstance(bundle_raw, dict) and bundle_raw.get("schema_version") == "underspec.bundle/v1":
        metadata, subject_state, reasons = _bundle_dependencies(
            bundles, bundle_path, bundle_raw, root
        )
        if not witness_member(path, raw, bundle_path, bundle_raw):
            reasons.append("operation_witness_unreferenced")
    else:
        summary = _load_cache_json(bundle_path.with_name("summary.json"))
        subjects = _operation_metadata(summary, "result")["subjects"] or _witness_subjects(
            raw, underspec_dir
        )
        metadata = {
            "operation": None,
            "subjects": subjects,
            "mode": "mixed",
            "status": None,
            "exit_code": None,
            "pins": {},
            "tool_version": None,
            "z3_version": None,
            "cvc5_version": None,
            "solver_bounds": {},
        }
        reasons = ["operation_lineage_unverifiable"]

        subject_state, subject_reasons = _validate_cache_subjects(
            metadata["subjects"], root, underspec_dir
        )
        reasons.extend(subject_reasons)

    freshness, reuse = _cache_freshness(reasons)
    subjects = metadata["subjects"]
    digests = sorted(
        {
            str(subject.get("digest"))
            for subject in subjects
            if isinstance(subject.get("digest"), str)
        }
    )
    return _cache_record(
        underspec_dir,
        path,
        kind="witness",
        schema_version=WITNESS_SCHEMA_VERSION,
        artifact_relative_id=str(raw.get("witness_id") or path.stem),
        model_id=(
            str(subjects[0].get("id"))
            if len(subjects) == 1 and subjects[0].get("id")
            else sha256_json(subjects)
        ),
        subject_digest=digests[0] if len(digests) == 1 else sha256_json(digests),
        subjects=subjects,
        source_clauses=set(subject_state["source_clauses"]),
        mode=metadata["mode"],
        authority="derived",
        authority_state="replayed" if freshness == "fresh" else freshness,
        freshness=freshness,
        freshness_reasons=reasons,
        pins=metadata["pins"],
        operation=metadata["operation"],
        tool={
            "name": "underspec",
            "version": metadata["tool_version"],
            "policy": _TOOL_POLICY,
        },
        solver={
            "z3_version": metadata["z3_version"],
            "cvc5_version": metadata["cvc5_version"],
            "bounds": metadata["solver_bounds"],
        },
        reuse_eligible=reuse,
        subject_digests=digests,
    )


def fixture_lineage(
    metadata: Mapping[str, Any], paths: list[Path], source: Path, root: Path
) -> dict[str, Any]:
    """Derive export and lookup expectations from the same validated operation."""
    operation = metadata["operation"]
    mode = metadata["mode"]
    # Older two-Probe comparisons carry a coarse mixed operation label.
    authority = (
        "agent_authored"
        if mode == "probe"
        else "mixed"
        if mode == "mixed"
        else "ratified"
        if len(paths) == 2
        else "derived"
    )
    project = _project_root(root).resolve()
    lineage: dict[str, Any] = {
        "source_locator": source.resolve().relative_to(project).as_posix(),
        "operation": {
            "id": operation.get("name", operation.get("id")),
            "assertion_id": operation.get("assertion_id"),
        },
        "mode": mode,
        "authority": authority,
        "tool_version": metadata["tool_version"],
        "solver": {
            "bounds": metadata["solver_bounds"],
            "z3_version": metadata["z3_version"],
            "cvc5_version": metadata["cvc5_version"],
        },
    }
    locators = [p.resolve().relative_to(project).as_posix() for p in paths]
    if len(locators) == 1:
        lineage["model_locator"] = locators[0]
    else:
        lineage["subjects"] = [
            {"role": role, "locator": locator}
            for role, locator in zip(("left", "right"), locators, strict=True)
        ]
    return lineage


def _fixture_cache_record(
    path: Path,
    raw: Any,
    root: Path,
    underspec_dir: Path,
    bundles: _Bundles,
) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return _unverifiable_cache_record(
            path,
            underspec_dir,
            kind="witness_fixture",
            schema_version=FIXTURE_SCHEMA_VERSION,
            reason="invalid_json_object",
        )
    origin = raw.get("origin")
    raw_subjects = origin.get("subjects") if isinstance(origin, dict) else None
    subjects = _fixture_subjects(raw_subjects, origin)
    reasons: list[str] = []
    subject_state, subject_reasons = _validate_cache_subjects(subjects, root, underspec_dir)
    reasons.extend(subject_reasons)
    loaded = subject_state["loaded"]
    expected_lineage = None
    if isinstance(origin, dict):
        source_path = _resolve_local_locator(origin.get("source_locator"), root)
        if (
            source_path is None
            or source_path.parent.name != "witnesses"
            or not source_path.is_relative_to((underspec_dir / "out").resolve())
        ):
            reasons.append("source_witness_locator_unverifiable")
        elif not source_path.is_file():
            reasons.append("source_witness_missing")
        else:
            source_raw = _load_cache_json(source_path)
            bundle_path = source_path.parent.parent / "bundle.json"
            bundle = _load_cache_json(bundle_path)
            if not isinstance(source_raw, dict):
                reasons.append("source_witness_unverifiable")
            elif sha256_json(source_raw) != origin.get(
                "source_witness_sha256"
            ) or source_raw != raw.get("source_witness"):
                reasons.append("source_witness_sha256_changed")
            if not isinstance(bundle, dict):
                reasons.append(
                    "operation_lineage_unverifiable"
                    if bundle_path.exists()
                    else "operation_bundle_missing"
                )
            else:
                metadata, state, failures = _bundle_dependencies(bundles, bundle_path, bundle, root)
                reasons.extend(failures)
                if not isinstance(source_raw, dict) or not witness_member(
                    source_path, source_raw, bundle_path, bundle
                ):
                    reasons.append("operation_witness_unreferenced")
                if not failures:
                    expected_lineage = fixture_lineage(metadata, state["paths"], source_path, root)
                    for field in ("mode", "authority", "operation", "solver", "tool_version"):
                        actual = origin.get(field)
                        if field == "tool_version":
                            tool = origin.get("tool")
                            actual = tool.get("version") if isinstance(tool, dict) else None
                        if actual != expected_lineage[field]:
                            reasons.append(f"fixture_{field}_mismatch")
    try:
        if len(subjects) not in {1, 2} or len(loaded) != len(subjects):
            reasons.append("fixture_subject_unverifiable")
        else:
            validate_fixture(
                raw, model=loaded, base_dir=_project_root(root), expected_lineage=expected_lineage
            )
    except UnderspecError as exc:
        reasons.append(_diagnostic_reason(exc))

    solver = origin.get("solver") if isinstance(origin, dict) else None
    runtime_z3 = _runtime_z3_version()
    if not isinstance(solver, dict) or not solver.get("z3_version"):
        reasons.append("solver_version_unverifiable")
    elif runtime_z3 is None or solver.get("z3_version") != runtime_z3:
        reasons.append("solver_version_changed")
    tool = origin.get("tool") if isinstance(origin, dict) else None
    if not isinstance(tool, dict) or tool.get("version") != __version__:
        reasons.append("tool_version_changed")

    freshness, reuse = _cache_freshness(reasons)
    operation = origin.get("operation") if isinstance(origin, dict) else None
    subjects = subjects or []
    subject_digests = sorted(
        {
            str(subject.get("digest"))
            for subject in subjects
            if isinstance(subject.get("digest"), str)
        }
    )
    mode = str(origin.get("mode")) if isinstance(origin, dict) else "mixed"
    if mode not in _MODES:
        mode = "mixed"
        reasons.append("fixture_mode_unverifiable")
        freshness, reuse = _cache_freshness(reasons)
    return _cache_record(
        underspec_dir,
        path,
        kind="witness_fixture",
        schema_version=FIXTURE_SCHEMA_VERSION,
        artifact_relative_id=str(raw.get("fixture_id") or path.stem),
        model_id=str(subjects[0].get("id") or "") if len(subjects) == 1 else "",
        subject_digest=subject_digests[0]
        if len(subject_digests) == 1
        else sha256_json(subject_digests),
        subjects=subjects,
        source_clauses=set(subject_state["source_clauses"]),
        mode=mode,
        authority="derived",
        authority_state=f"{mode}_fixture" if freshness == "fresh" else freshness,
        freshness=freshness,
        freshness_reasons=reasons,
        pins={
            "reading_pin": origin.get("reading_pin") if isinstance(origin, dict) else None,
            "observer_pin": origin.get("observer_pin") if isinstance(origin, dict) else None,
        },
        operation=operation if isinstance(operation, dict) else None,
        tool=tool if isinstance(tool, dict) else None,
        solver=solver if isinstance(solver, dict) else None,
        reuse_eligible=reuse,
        subject_digests=subject_digests,
    )


def _comparison_reasons(
    raw: Mapping[str, Any], operation: Mapping[str, Any], subjects: list[dict[str, Any]]
) -> list[str]:
    from underspec.compare import comparison_pins_digest, comparison_relation, relation_claim

    if [s.get("role") for s in subjects] != ["left", "right"]:
        return ["comparison_roles_unverifiable"]
    reasons = []
    for subject in subjects:
        role = subject["role"]
        if (
            not isinstance(subject.get("digest"), str)
            or not isinstance(subject.get("reading_pin"), dict)
            or not isinstance(subject.get("observer_pin"), str)
            or not subject["observer_pin"]
        ):
            return [f"comparison_pins_unverifiable:{role}"]
        is_probe = subject.get("schema_version") == PROBE_SCHEMA_VERSION
        if subject.get("mode") != ("probe" if is_probe else "contract") or subject.get(
            "authority"
        ) != ("agent_authored" if is_probe else "ratified"):
            reasons.append(f"subject_authority_mismatch:{role}")
    if comparison_pins_digest(subjects) != operation.get("pins_digest"):
        reasons.append("operation_pin_mismatch")
    probes = sum(s.get("schema_version") == PROBE_SCHEMA_VERSION for s in subjects)
    mode = ("contract", "mixed", "probe")[probes]
    # The original semantic writer marked a Probe-only pair mixed at operation level.
    allowed = (("ratified",), ("mixed",), ("agent_authored", "mixed"))[probes]
    if (
        operation.get("mode") != mode
        or operation.get("authority") not in allowed
        or raw.get("mode", mode) != mode
    ):
        reasons.append("comparison_authority_mismatch")
    relation = operation.get("relation")
    if (
        operation.get("query") != "semantic_relation"
        or operation.get("assertion_id") is not None
        or relation
        not in ("equivalent", "left_refines_right", "right_refines_left", "overlapping", "disjoint")
        or raw.get("relation") != relation
        or raw.get("exit_code") != (0 if relation == "equivalent" else 10)
        or operation.get("claim")
        != (f"{relation}_within_declared_probe_scope" if probes else relation_claim(relation))
    ):
        reasons.append("comparison_relation_mismatch")
    if raw.get("schema_version") == "underspec.bundle/v1":
        evidence = raw.get("evidence")
        if not isinstance(evidence, dict):
            return [*reasons, "comparison_evidence_unverifiable"]
        for field in ("z3_version", "cvc5_version"):
            if raw.get(field) != evidence.get(field):
                reasons.append("solver_version_mismatch")
        queries = evidence.get("queries")
        if (
            not isinstance(queries, list)
            or len(queries) != 3
            or not all(isinstance(q, dict) for q in queries)
        ):
            return [*reasons, "comparison_queries_unverifiable"]
        for q in queries:
            cross = "unsat" if q.get("status") == "unsat" and raw.get("cvc5_version") else None
            if q.get("reason") is not None or q.get("cross_check_status") != cross:
                return [*reasons, "comparison_queries_unverifiable"]
        statuses = {str(q.get("name")): str(q.get("status")) for q in queries}
        kinds = ("left_only", "right_only", "overlap")
        left, right, overlap = (statuses.get("compare_" + k, "") for k in kinds)
        if any(status not in ("sat", "unsat") for status in (left, right, overlap)):
            return [*reasons, "comparison_queries_unverifiable"]

        if relation != comparison_relation(left, right, overlap):
            reasons.append("comparison_relation_mismatch")
        expected = sorted(
            "comparison_" + k
            for k in kinds
            if statuses["compare_" + k] == "sat" and relation != "equivalent"
        )
        witnesses = evidence.get("witnesses")
        if (
            not isinstance(witnesses, list)
            or not all(isinstance(w, dict) for w in witnesses)
            or raw.get("findings")
            != [{"kind": w.get("kind"), "witness_ids": [w.get("witness_id")]} for w in witnesses]
            or sorted(str(w.get("kind")) for w in witnesses) != expected
            or not isinstance(raw.get("witness_files", {}), dict)
            or sorted(str(w.get("witness_id")) for w in witnesses)
            != sorted(raw.get("witness_files", {}))
            or operation.get("portable_witness") is not bool(expected)
            or evidence.get("replay_plans")
            != [
                {"witness_id": w.get("witness_id"), "plan": w.get("replay_plan")} for w in witnesses
            ]
        ):
            reasons.append("comparison_witness_mismatch")
    return reasons


def _valid_solver_bounds(bounds: Mapping[str, Any]) -> bool:
    if set(bounds) != set(SolverConfig().to_metadata()):
        return False
    for key, value in bounds.items():
        if key == "cross_check":
            if value not in (None, "cvc5"):
                return False
        elif key == "max_seconds":
            if (
                type(value) not in (int, float)
                or value <= 0
                or (isinstance(value, float) and not math.isfinite(value))
            ):
                return False
        elif type(value) is not int or value < (0 if "seed" in key else 1):
            return False
    return True


def _probe_operation_reasons(
    raw: Mapping[str, Any], operation: Mapping[str, Any], subject: Mapping[str, Any]
) -> list[str]:
    reasons = []
    if (
        operation.get("mode", "probe") != "probe"
        or raw.get("mode", "probe") != "probe"
        or operation.get("authority", "agent_authored") != "agent_authored"
    ):
        reasons.append("probe_authority_mismatch")
    if (
        "role" in subject
        or subject.get("observer_pin") is not None
        or subject.get("reading_pin", {}) != {}
    ):
        reasons.append("probe_binding_mismatch")
    name = operation.get("name")
    code = raw.get("exit_code")
    if name == "refute":
        allowed = {"assertion_id"}
        if not isinstance(operation.get("assertion_id"), str):
            reasons.append("operation_assertion_mismatch")
        claim = (
            "named_assertion_refuted_in_declared_probe_scope"
            if code
            else "no_counterexample_to_named_assertion_in_declared_probe_scope"
        )
        kind = "assertion_counterexample"
    elif name == "inspect" and operation.get("query") == "totality":
        allowed = {"query", "totality_tier"}
        if operation.get("totality_tier") not in ("tier1", "tier2", "tier3"):
            reasons.append("totality_tier_unverifiable")
        claim = (
            "probe_totality_finding" if code else "no_totality_hole_found_in_declared_probe_scope"
        )
        kind = "totality_hole"
    elif name == "inspect" and operation.get("query") == "mus":
        allowed = {"query", "portable_witness"}
        if operation.get("portable_witness") is not False:
            reasons.append("operation_witness_mismatch")
        claim = "minimal_conflict_core_found" if code else "no_unsat_core_found_in_declared_scope"
        kind = "minimal_unsat_core"
    else:
        return [*reasons, "operation_identity_unverifiable"]
    if set(operation) - {"name", "mode", "authority", "claim"} - allowed:
        reasons.append("operation_identity_mismatch")
    if code not in (0, 10):
        return reasons
    if operation.get("claim") != claim:
        reasons.append("operation_claim_mismatch")
    findings = raw.get("findings")
    if not isinstance(findings, list) or len(findings) != int(code == 10):
        return [*reasons, "operation_findings_mismatch"]
    for f in findings:
        if (
            not isinstance(f, dict)
            or f.get("kind") != kind
            or f.get("permitted") is not False
            or f.get("permitted_by") != []
            or f.get("observer_id") is not None
        ):
            return [*reasons, "operation_findings_mismatch"]
        ids = f.get("witness_ids")
        count = f.get("total_count")
        bounds = raw.get("solver_params", raw.get("solver_policy"))
        if not isinstance(bounds, dict) or not _valid_solver_bounds(bounds):
            return [*reasons, "solver_bounds_mismatch"]
        expected_count = 0 if kind == "minimal_unsat_core" else 1
        if kind == "totality_hole" and operation.get("totality_tier") == "tier1":
            if type(count) is not int or count < 1 or f.get("count_is_exact") is not True:
                return [*reasons, "operation_findings_mismatch"]
            expected_count = min(count, bounds["max_witnesses_per_group"])
        elif count != 1:
            reasons.append("operation_findings_mismatch")
        if not isinstance(ids, list) or len(ids) != expected_count:
            reasons.append("witness_index_mismatch")
    return reasons


def _operation_metadata(raw: Any, artifact: str) -> dict[str, Any]:
    reasons: list[str] = []
    if not isinstance(raw, dict):
        return {
            "operation": None,
            "subjects": [],
            "mode": "mixed",
            "status": None,
            "exit_code": None,
            "pins": {},
            "tool_version": None,
            "z3_version": None,
            "cvc5_version": None,
            "solver_bounds": {},
            "_reasons": ["invalid_json_object"],
        }
    expected_schema = "underspec.bundle/v1" if artifact == "bundle" else RESULT_SCHEMA_VERSION
    if raw.get("schema_version") != expected_schema:
        reasons.append("schema_version_mismatch")
    code = raw.get("exit_code")
    if (
        type(code) is not int
        or code not in (0, 10)
        or raw.get("status") not in (("no_finding", "clean") if code == 0 else ("findings",))
        or raw.get("incomplete_reasons")
        or raw.get("errors")
    ):
        reasons.append("operation_incomplete")
    operation = raw.get("operation")
    if not isinstance(operation, dict):
        if "subjects" in raw:
            reasons.append("operation_identity_unverifiable")
        operation = {
            "id": raw.get("command") if isinstance(raw.get("command"), str) else "check",
            "assertion_id": None,
        }
    subjects_raw = raw.get("subjects")
    if isinstance(subjects_raw, list):
        subjects = [
            _normalize_cache_subject(item) for item in subjects_raw if isinstance(item, dict)
        ]
    else:
        subjects = []
        if isinstance(raw.get("model_id"), str) and isinstance(raw.get("model_ast_digest"), str):
            subjects = [
                {
                    "role": "subject",
                    "schema_version": MODEL_SCHEMA_VERSION,
                    "id": raw["model_id"],
                    "digest": raw["model_ast_digest"],
                    "source_clauses_digest": raw.get("source_clauses_digest"),
                    "mode": "contract",
                    "authority": "model_only",
                    "reading_pin": raw.get("reading_profile")
                    if isinstance(raw.get("reading_profile"), dict)
                    else {},
                    "observer_pin": "identity",
                }
            ]
    if not subjects:
        reasons.append("missing_subjects")
    if isinstance(subjects_raw, list):
        if any(
            isinstance(entry, dict)
            and "model_ast_digest" in entry
            and entry.get("digest") != entry["model_ast_digest"]
            for entry in subjects_raw
        ):
            reasons.append("subject_digest_mismatch")
        if any(
            key in operation
            for key in ("subject_digests", "observer_pins", "reading_pins", "operation_pin_digest")
        ):
            reasons.append("operation_pin_mismatch")
        if len(subjects_raw) != len(subjects):
            reasons.append("subject_identity_unverifiable")
        name = operation.get("name", operation.get("id"))
        if name != "check" and "name" not in operation:
            reasons.append("operation_identity_unverifiable")
        if (
            any(
                field in part
                for part in (raw, *subjects_raw)
                if isinstance(part, dict)
                for field in (
                    "approved",
                    "selected_side",
                    "owner_decided",
                    "ratified",
                    "trust_gate",
                )
            )
            or "authority" in raw
        ):
            reasons.append("operation_authority_mismatch")
        if name == "compare":
            if raw.get("reading_profile") != {}:
                reasons.append("comparison_reading_profile_mismatch")
            if "solver_policy" not in raw or (artifact == "bundle" and "solver_params" not in raw):
                reasons.append("solver_bounds_mismatch")
            if set(operation) != {
                "name",
                "query",
                "claim",
                "relation",
                "mode",
                "authority",
                "pins_digest",
                "portable_witness",
            }:
                reasons.append("operation_identity_mismatch")
            reasons.extend(_comparison_reasons(raw, operation, subjects))
        elif (
            len(subjects) != 1
            or name not in ("inspect", "refute", "check")
            or (name == "inspect" and operation.get("query") not in ("mus", "totality"))
        ):
            reasons.append("operation_identity_unverifiable")
        elif subjects[0].get("schema_version") == PROBE_SCHEMA_VERSION:
            reasons.extend(_probe_operation_reasons(raw, operation, subjects[0]))
        if ("command" in raw and raw["command"] != name) or (
            "id" in operation and operation["id"] != name
        ):
            reasons.append("operation_identity_mismatch")
        if "solver_params" in raw and canonical_json(
            raw.get("solver_policy", raw["solver_params"])
        ) != canonical_json(raw["solver_params"]):
            reasons.append("solver_bounds_mismatch")
        if any(sub.get("mode") == "probe" for sub in subjects) and (
            raw.get("full_spec_clean_eligible")
            or raw.get("clean_scope")
            or raw.get("status") == "clean"
        ):
            reasons.append("probe_authority_mismatch")
    operation = (
        {
            key: operation[key]
            for key in (
                "id",
                "name",
                "query",
                "assertion_id",
                "pins_digest",
            )
            if key in operation
        }
        if isinstance(operation, dict)
        else None
    )
    if not operation:
        operation = None
        reasons.append("operation_identity_unverifiable")
    mode = raw.get("mode")
    if not isinstance(mode, str):
        mode = _operation_mode(raw)
    if mode not in _MODES:
        reasons.append("invalid_mode")
        mode = "mixed"
    tool_version = raw.get("tool_version")
    if not isinstance(tool_version, str) or not tool_version:
        reasons.append("missing_tool_version")
        tool_version = None
    solver_bounds = raw.get("solver_params") or raw.get("solver_policy")
    if not isinstance(solver_bounds, dict) or not solver_bounds:
        reasons.append("missing_solver_bounds")
        solver_bounds = {}
    z3_version = raw.get("z3_version")
    cvc5_version = raw.get("cvc5_version")
    if artifact == "bundle" and (not isinstance(z3_version, str) or not z3_version):
        reasons.append("missing_solver_versions")
        z3_version = None
    if cvc5_version is not None and not isinstance(cvc5_version, str):
        reasons.append("invalid_solver_version")
        cvc5_version = None
    if any(sub.get("schema_version") == PROBE_SCHEMA_VERSION for sub in subjects) or (
        operation and operation.get("name") == "compare"
    ):
        if not _valid_solver_bounds(solver_bounds):
            reasons.append("solver_bounds_mismatch")
        if artifact == "bundle" and (solver_bounds.get("cross_check") == "cvc5") != bool(
            cvc5_version
        ):
            reasons.append("solver_version_mismatch")
    pins = {
        "reading_pins": {
            str(subject.get("role") or subject.get("id") or index): dict(
                subject.get("reading_pin") or {}
            )
            for index, subject in enumerate(subjects)
            if isinstance(subject.get("reading_pin"), dict)
        },
        "observer_pins": {
            str(subject.get("role") or subject.get("id") or index): subject.get("observer_pin")
            for index, subject in enumerate(subjects)
            if "observer_pin" in subject
        },
        "pins_digest": operation.get("pins_digest") if operation else None,
    }
    return {
        "operation": operation,
        "subjects": subjects,
        "mode": mode,
        "status": raw.get("status"),
        "exit_code": raw.get("exit_code"),
        "pins": pins,
        "tool_version": tool_version,
        "z3_version": z3_version,
        "cvc5_version": cvc5_version,
        "solver_bounds": solver_bounds,
        "_reasons": sorted(set(reasons)),
    }


def _operation_mode(raw: Mapping[str, Any]) -> str:
    operation = raw.get("operation")
    if (
        isinstance(operation, dict)
        and isinstance(operation.get("mode"), str)
        and operation.get("mode") in _MODES
    ):
        return str(operation["mode"])
    subjects = raw.get("subjects")
    if isinstance(subjects, list):
        modes = {
            subject.get("mode")
            for subject in subjects
            if isinstance(subject, dict)
            and isinstance(subject.get("mode"), str)
            and subject.get("mode") in _MODES
        }
        if modes == {"probe"}:
            return "probe"
        if modes == {"contract"}:
            return "contract"
        if len(modes) > 1 or "mixed" in modes:
            return "mixed"
    return "contract"


def _normalize_cache_subject(raw: Mapping[str, Any]) -> dict[str, Any]:
    subject = {
        key: raw[key]
        for key in (
            "role",
            "schema_version",
            "id",
            "locator",
            "source_clauses_digest",
            "reading_pin",
            "observer_pin",
            "mode",
            "authority",
        )
        if key in raw
    }
    digest = raw.get("digest", raw.get("model_ast_digest"))
    if isinstance(digest, str):
        subject["digest"] = digest
    return subject


def _validate_cache_subjects(
    subjects: list[dict[str, Any]],
    root: Path,
    underspec_dir: Path,
) -> tuple[dict[str, Any], list[str]]:
    paths: list[Path] = []
    loaded: list[Probe | FormalModel] = []
    source_clauses: set[str] = set()
    reasons: list[str] = []
    for subject in subjects:
        schema_version = subject.get("schema_version")
        subject_id = subject.get("id")
        digest = subject.get("digest")
        if not isinstance(subject_id, str) or "\0" in subject_id or not isinstance(digest, str):
            reasons.append("subject_identity_unverifiable")
            continue
        path, resolution = _resolve_subject_path(
            schema_version, subject_id, subject.get("locator"), root, underspec_dir
        )
        if resolution:
            reasons.append(f"{resolution}:{subject_id}")
            continue
        if path is None:
            reasons.append(f"subject_unverifiable:{subject_id}")
            continue
        try:
            current: Probe | FormalModel = (
                load_probe_file(path)
                if schema_version == PROBE_SCHEMA_VERSION
                else load_model_file(path)
            )
        except (UnderspecError, OSError, UnicodeError):
            reasons.append(f"subject_unverifiable:{subject_id}")
            continue
        if current.id != subject_id:
            reasons.append(f"subject_unverifiable:{subject_id}")
            continue
        if current.model_ast_digest != digest:
            reasons.append(f"subject_digest_changed:{subject_id}")
            continue
        loaded.append(current)
        paths.append(path)
        if isinstance(current, FormalModel):
            source_clauses.update(clause.id for clause in current.clauses)
            expected_source_digest = subject.get("source_clauses_digest")
            if (
                isinstance(expected_source_digest, str)
                and current.source_clauses_digest != expected_source_digest
            ):
                reasons.append(f"source_clauses_digest_changed:{subject_id}")
            drift = _check_index_prose_drift(
                current,
                base_dir=path.parent,
                expected_source_file_sha256=None,
            )
            reasons.extend(f"source_{item.kind}:{item.clause_id}" for item in drift.clause_drifts)
            if drift.unindexed_file_change:
                reasons.append("unindexed_file_change")
            if subject.get("authority") == "ratified":
                reasons.extend(_validate_ratified_cache_subject(current, subject, root))
        else:
            clauses, dependencies = _probe_dependencies(current, path, root)
            source_clauses.update(clauses)
            reasons.extend(f"{reason}:{subject_id}" for reason in dependencies)
            if subject.get("mode") != "probe" or subject.get("authority") != "agent_authored":
                reasons.append(f"probe_authority_mismatch:{subject_id}")
        reading_pin = subject.get("reading_pin")
        if not isinstance(reading_pin, dict) and "reading_pin" in subject:
            reasons.append(f"reading_pin_mismatch:{subject_id}")
        if isinstance(reading_pin, dict):
            if isinstance(current, Probe):
                if reading_pin:
                    reasons.append(f"reading_pin_mismatch:{subject_id}")
            else:
                groups = {
                    group.id: {reading.id for reading in group.readings}
                    for group in current.competing_readings
                }
                if set(reading_pin) != set(groups) or any(
                    not isinstance(reading_pin.get(group_id), str)
                    or reading_pin.get(group_id) not in allowed
                    for group_id, allowed in groups.items()
                ):
                    reasons.append(f"reading_pin_mismatch:{subject_id}")
        observer_pin = subject.get("observer_pin")
        if observer_pin not in (None, "identity") and (
            not isinstance(observer_pin, str)
            or isinstance(current, Probe)
            or observer_pin not in {observer.id for observer in current.observers}
        ):
            reasons.append(f"observer_pin_mismatch:{subject_id}")
    return {"loaded": loaded, "paths": paths, "source_clauses": sorted(source_clauses)}, sorted(
        set(reasons)
    )


def _resolve_subject_path(
    schema_version: Any,
    subject_id: str,
    locator: Any,
    root: Path,
    underspec_dir: Path,
) -> tuple[Path | None, str | None]:
    """A stored locator must agree with unique canonical discovery, never bypass it."""
    if not underspec_dir.exists() and schema_version in (
        MODEL_SCHEMA_VERSION,
        PROBE_SCHEMA_VERSION,
    ):
        # An explicit CLI export may have adjacent subjects instead of a Knowledge Index.
        choices = []
        for candidate in root.glob("*.json"):
            if candidate.resolve().is_relative_to(root.resolve()):
                item = _load_cache_json(candidate)
                if (
                    isinstance(item, dict)
                    and item.get("schema_version") == schema_version
                    and item.get("id") == subject_id
                ):
                    choices.append(candidate)
        if len(choices) != 1:
            return None, "subject_ambiguous_unverifiable" if choices else "subject_missing"
        path = choices[0]
    elif schema_version == MODEL_SCHEMA_VERSION:
        if Path(subject_id).name != subject_id or subject_id in ("", ".", ".."):
            return None, "subject_locator_unverifiable"
        path = underspec_dir / subject_id / "model.json"
    elif schema_version == PROBE_SCHEMA_VERSION:
        matches = []
        for candidate in underspec_dir.rglob("*.json"):
            parts = candidate.relative_to(underspec_dir).parts
            if parts[0] == "out" or "probes" not in parts[:-1]:
                continue
            if not candidate.resolve().is_relative_to(underspec_dir.resolve()):
                continue
            raw = _load_cache_json(candidate)
            if isinstance(raw, dict) and raw.get("id") == subject_id:
                matches.append(candidate)
        if not matches:
            return None, "subject_missing"
        if len(matches) != 1:
            return None, "subject_ambiguous_unverifiable"
        path = matches[0]
    else:
        return None, "subject_schema_unverifiable"
    if not path.resolve().is_relative_to(_project_root(root).resolve()):
        return None, "subject_locator_unverifiable"
    if locator is not None and _resolve_local_locator(locator, root) != path.resolve():
        return None, "subject_locator_unverifiable"
    if not path.is_file():
        return None, "subject_missing"
    return path, None


def _validate_ratified_cache_subject(
    model: FormalModel,
    subject: Mapping[str, Any],
    root: Path,
) -> list[str]:
    reasons: list[str] = []
    decisions_path = (
        _underspec_dir(root) / model.id if _underspec_dir(root).exists() else root
    ) / "decisions.json"
    if not decisions_path.resolve().is_relative_to(_project_root(root).resolve()):
        return ["ratified_decisions_unverifiable"]
    if not decisions_path.is_file():
        return ["ratified_decisions_missing"]
    try:
        ledger = load_decisions_file(decisions_path, model=model)
        drift = _check_index_prose_drift(
            model,
            base_dir=decisions_path.parent,
            expected_source_file_sha256=(
                ledger.trust_gate.source_file_sha256 if ledger.trust_gate is not None else None
            ),
        )
        freshness = evaluate_decisions_freshness(model, ledger, drift)
        if freshness.effective_trust_gate_status != "approved":
            return list(_drift_reasons(drift)) or ["contract_not_ratified"]
        reading_pin = subject.get("reading_pin")
        if isinstance(reading_pin, dict) and reading_pin != dict(ledger.pinned_readings):
            reasons.append("reading_pin_mismatch")
    except UnderspecError:
        reasons.append("ratified_decisions_unverifiable")
    return reasons


def _replay_cache_witness(
    subjects: list[Probe | FormalModel],
    raw: Mapping[str, Any],
    *,
    source_file: str,
) -> ReplayOutcome:
    witness = dict(raw)
    kind = witness.get("kind")
    if isinstance(kind, str) and kind in _COMPARISON_WITNESS_KINDS:
        if len(subjects) != 2:
            raise _index_error(
                "subject_unverifiable",
                "$.subjects",
                "comparison Witness requires two exact subjects",
            )
        from underspec.compare import replay_comparison_witness

        left, right = subjects
        left_model = left.to_semantic_model() if isinstance(left, Probe) else left
        right_model = right.to_semantic_model() if isinstance(right, Probe) else right
        return replay_comparison_witness(
            left_model,
            right_model,
            witness,
            source_file=source_file,
        )
    if len(subjects) != 1:
        raise _index_error(
            "subject_unverifiable",
            "$.subjects",
            "single-subject Witness requires one exact subject",
        )
    subject = subjects[0]
    model = subject.to_semantic_model() if isinstance(subject, Probe) else subject
    return replay_witness(model, witness, source_file=source_file)


def witness_member(
    path: Path, raw: Mapping[str, Any], bundle_path: Path, bundle: Mapping[str, Any]
) -> bool:
    files = bundle.get("witness_files")
    key = raw.get("witness_id")
    return (
        isinstance(files, dict)
        and isinstance(key, str)
        and files.get(key) == path.relative_to(bundle_path.parent).as_posix()
    )


def _batch_findings_match(
    bundle: Mapping[str, Any], summary: Mapping[str, Any], path: Path
) -> bool:
    """Batch v1 summarizes at most three concrete Witnesses per group."""
    groups = bundle.get("findings")
    files = bundle.get("witness_files")
    if not isinstance(groups, list) or not isinstance(files, dict):
        return False
    projected = []
    for group in groups:
        if not isinstance(group, dict) or not isinstance(group.get("witness_ids"), list):
            return False
        sample: list[Any] = []
        for key in group["witness_ids"]:
            if not isinstance(key, str) or key not in files or Path(key).name != key or "\0" in key:
                return False
            if len(sample) < 3:
                sample.append(_load_cache_json(path.parent / "witnesses" / f"{key}.json"))
        fields = {k: v for k, v in group.items() if k not in ("witness_ids", "reading_profile")}
        projected.append({**fields, "sample_witnesses": sample})
    return canonical_json(projected) == canonical_json(summary.get("findings"))


def _operation_witness_reasons(
    bundle: Mapping[str, Any],
    bundle_path: Path,
    subjects: list[Probe | FormalModel],
) -> list[str]:
    witness_files = bundle.get("witness_files")
    if witness_files is None:
        witness_files = {}
    if not isinstance(witness_files, dict):
        return ["witness_index_unverifiable"]
    metadata = _operation_metadata(bundle, "bundle")
    reasons: list[str] = []
    operation = metadata["operation"] or {}
    expected: dict[str, str] = {}
    if operation.get("name") in ("refute", "compare", "inspect"):
        findings = bundle.get("findings")
        if not isinstance(findings, list):
            return ["findings_unverifiable"]
        for finding in findings:
            if not isinstance(finding, dict) or not isinstance(finding.get("witness_ids"), list):
                return ["findings_unverifiable"]
            for key in finding["witness_ids"]:
                if not isinstance(key, str) or key in expected:
                    return ["witness_index_unverifiable"]
                expected[key] = str(finding.get("kind"))
        if set(expected) != set(witness_files) or (
            bundle.get("exit_code") == 10 and not expected and operation.get("query") != "mus"
        ):
            reasons.append("witness_index_mismatch")
        if bool(findings) != (bundle.get("exit_code") == 10):
            reasons.append("findings_mismatch")
    for witness_id, relative in sorted(witness_files.items()):
        if not isinstance(witness_id, str) or not isinstance(relative, str):
            reasons.append("witness_index_unverifiable")
            continue
        if (
            "subjects" in bundle or "reading_profile" in bundle
        ) and relative != f"witnesses/{witness_id}.json":
            reasons.append(f"witness_identity_mismatch:{witness_id}")
        if (
            Path(relative).parent != Path("witnesses")
            or Path(relative).as_posix() != relative
            or Path(witness_id).name != witness_id
            or not witness_id
            or "\0" in relative
            or "\0" in witness_id
        ):
            reasons.append(f"witness_locator_unverifiable:{witness_id}")
            continue
        path = (bundle_path.parent / relative).resolve()
        if path != bundle_path.parent.resolve() / relative:
            reasons.append(f"witness_locator_unverifiable:{witness_id}")
            continue
        try:
            path.relative_to(bundle_path.parent.resolve())
        except ValueError:
            reasons.append(f"witness_locator_unverifiable:{witness_id}")
            continue
        if not path.is_file():
            reasons.append(f"witness_missing:{witness_id}")
            continue
        raw = _load_cache_json(path)
        if not isinstance(raw, dict):
            reasons.append(f"witness_unverifiable:{witness_id}")
            continue
        if raw.get("witness_id") != witness_id:
            reasons.append(f"witness_identity_mismatch:{witness_id}")
            continue
        if witness_id in expected and raw.get("kind") != expected[witness_id]:
            reasons.append(f"witness_kind_mismatch:{witness_id}")
        if operation.get("name") == "compare":
            from underspec.compare import comparison_witness_id

            if comparison_witness_id(raw) != witness_id:
                reasons.append(f"witness_identity_mismatch:{witness_id}")
            evidence = bundle.get("evidence")
            if (
                not isinstance(evidence, dict)
                or not isinstance(evidence.get("witnesses"), list)
                or not any(canonical_json(raw) == canonical_json(w) for w in evidence["witnesses"])
            ):
                reasons.append(f"witness_content_mismatch:{witness_id}")
        if "subjects" in bundle:
            reasons.extend(_witness_dependency_reasons(raw, metadata))
        elif "reading_profile" in bundle:
            # Batch checks bind Observers per finding, never globally on the model.
            groups = bundle.get("findings")
            if not isinstance(groups, list):
                return ["findings_unverifiable"]
            for group in groups:
                if not isinstance(group, dict) or not isinstance(group.get("witness_ids"), list):
                    return ["findings_unverifiable"]
                if witness_id in group["witness_ids"] and (
                    group.get("kind") != raw.get("kind")
                    or group.get("observer_id") != raw.get("observer_id")
                    or group.get("reading_profile") != raw.get("reading_pin")
                ):
                    reasons.append(f"finding_binding_mismatch:{witness_id}")
        try:
            outcome = _replay_cache_witness(subjects, raw, source_file=str(path))
            if not outcome.ok or not outcome.digest_match:
                reasons.append(f"witness_replay_failed:{witness_id}")
        except UnderspecError:
            reasons.append(f"witness_unverifiable:{witness_id}")
    return reasons


def _witness_dependency_reasons(
    raw: Mapping[str, Any],
    metadata: Mapping[str, Any],
) -> list[str]:
    subjects = metadata.get("subjects")
    if not isinstance(subjects, list):
        return ["witness_subjects_unverifiable"]
    reasons: list[str] = []
    raw_reading_pins = raw.get("reading_pins")
    raw_observer_pins = raw.get("observer_pins")
    if len(subjects) > 1:
        digests = raw.get("subject_digests")
        if not all(
            isinstance(m, dict) and set(m) == {"left", "right"}
            for m in (raw_reading_pins, raw_observer_pins, digests)
        ):
            return ["witness_bindings_unverifiable"]
        assert isinstance(digests, dict)
        assert isinstance(raw_reading_pins, dict)
        assert isinstance(raw_observer_pins, dict)
        for subject in subjects:
            role = str(subject.get("role"))
            if role not in digests:
                return ["witness_bindings_unverifiable"]
            if digests[role] != subject.get("digest"):
                reasons.append(f"subject_digest_mismatch:{role}")
            if raw_reading_pins[role] != subject.get("reading_pin"):
                reasons.append(f"reading_pin_mismatch:{role}")
            if raw_observer_pins[role] != subject.get("observer_pin"):
                reasons.append(f"observer_pin_mismatch:{role}")
        # replay_comparison_witness verifies the independent field-grouped v1 digest.
    elif len(subjects) == 1:
        subject = subjects[0]
        if raw.get("reading_pin", {}) != subject.get("reading_pin", {}):
            reasons.append(f"reading_pin_mismatch:{subject.get('id')}")
        expected_observer = subject.get("observer_pin")
        if expected_observer == "identity":
            expected_observer = None
        if raw.get("observer_id") != expected_observer:
            reasons.append(f"observer_pin_mismatch:{subject.get('id')}")
        operation = metadata.get("operation")
        if (
            isinstance(operation, dict)
            and "assertion_id" in operation
            and operation.get("assertion_id") != raw.get("assertion_id")
            and raw.get("kind") == "assertion_counterexample"
        ):
            reasons.append("operation_assertion_mismatch")
    return sorted(set(reasons))


def _witness_subjects(
    raw: Mapping[str, Any],
    underspec_dir: Path,
) -> list[dict[str, Any]]:
    digests = raw.get("subject_digests")
    if isinstance(digests, dict):
        pins_raw = raw.get("reading_pins")
        pins = pins_raw if isinstance(pins_raw, dict) else {}
        observers_raw = raw.get("observer_pins")
        observers = observers_raw if isinstance(observers_raw, dict) else {}
        return [
            {
                "role": role,
                "schema_version": MODEL_SCHEMA_VERSION,
                "id": str(raw.get(f"{role}_id") or ""),
                "digest": digest,
                "reading_pin": pins.get(role, {}),
                "observer_pin": observers.get(role, "identity"),
            }
            for role, digest in sorted(digests.items())
            if isinstance(digest, str)
        ]
    digest = raw.get("model_ast_digest")
    if not isinstance(digest, str):
        return []
    candidates = _subjects_from_digest(digest, underspec_dir)
    return [
        {
            **candidate,
            "reading_pin": raw.get("reading_pin")
            if isinstance(raw.get("reading_pin"), dict)
            else {},
        }
        for candidate in candidates[:1]
    ]


def _subjects_from_digest(
    digest: str,
    underspec_dir: Path,
) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for path in sorted(underspec_dir.glob("*/model.json")):
        try:
            model = load_model_file(path)
        except UnderspecError:
            continue
        if model.model_ast_digest == digest:
            result.append(
                {
                    "schema_version": MODEL_SCHEMA_VERSION,
                    "id": model.id,
                    "digest": model.model_ast_digest,
                    "source_clauses_digest": model.source_clauses_digest,
                    "mode": "contract",
                    "authority": "model_only",
                    "observer_pin": "identity",
                }
            )
    for path in sorted(
        item
        for item in underspec_dir.rglob("*.json")
        if "probes" in item.relative_to(underspec_dir).parts[:-1]
    ):
        try:
            probe = load_probe_file(path)
        except UnderspecError:
            continue
        if probe.probe_digest == digest:
            result.append(
                {
                    "schema_version": PROBE_SCHEMA_VERSION,
                    "id": probe.id,
                    "digest": probe.probe_digest,
                    "mode": "probe",
                    "authority": "agent_authored",
                    "observer_pin": "identity",
                }
            )
    return result


def _fixture_subjects(raw: Any, origin: Any = None) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    origin_map = origin if isinstance(origin, dict) else {}
    result: list[dict[str, Any]] = []
    for subject in raw:
        if not isinstance(subject, dict):
            continue
        schema = subject.get("schema_version")
        mode = subject.get("mode") or ("contract" if schema == MODEL_SCHEMA_VERSION else "probe")
        payload = {
            "schema_version": schema,
            "id": subject.get("id"),
            "digest": subject.get("model_ast_digest", subject.get("digest")),
            "locator": subject.get("locator"),
            "source_clauses_digest": subject.get("source_clauses_digest"),
            "mode": mode,
            "authority": subject.get("authority")
            or origin_map.get("authority")
            or ("agent_authored" if mode == "probe" else "model_only"),
        }
        for key in ("role", "reading_pin", "observer_pin"):
            if key in subject:
                payload[key] = subject[key]
        if len(raw) == 1:
            payload["reading_pin"] = origin_map.get("reading_pin")
            payload["observer_pin"] = origin_map.get("observer_pin")
        result.append(payload)
    return result


def _cache_freshness(reasons: list[str]) -> tuple[str, bool]:
    unique = sorted(set(reasons))
    reasons[:] = unique
    kinds = [reason.split(":", 1)[0] for reason in unique]
    if any("unverifiable" in kind for kind in kinds):
        return "unverifiable", False
    if any("missing" in kind or "ambiguous" in kind for kind in kinds):
        return "missing", False
    if unique:
        return "stale", False
    return "fresh", True


def _load_cache_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_fields)
    except (OSError, ValueError):
        return None


def _runtime_z3_version() -> str | None:
    try:
        import z3
    except ImportError:
        return None
    return str(z3.get_version_string())


def _diagnostic_reason(exc: UnderspecError) -> str:
    diagnostic = exc.diagnostics[0] if exc.diagnostics else None
    return f"{diagnostic.code}_unverifiable" if diagnostic is not None else "unverifiable"


def _project_root(root: Path) -> Path:
    return root.parent if root.name == ".underspec" else root


def _resolve_local_locator(raw: Any, root: Path) -> Path | None:
    if not isinstance(raw, str) or not raw:
        return None
    try:
        parsed = urlsplit(raw)
    except ValueError:
        return None
    if parsed.scheme not in {"", "file"}:
        return None
    if parsed.scheme == "file":
        if parsed.netloc not in {"", "localhost"}:
            return None
        path = Path(unquote(parsed.path))
    else:
        path = _project_root(root) / Path(unquote(raw))
    try:
        resolved = path.resolve()
        resolved.relative_to(_project_root(root).resolve())
    except (OSError, RuntimeError, ValueError):
        return None
    return resolved


def _assumption_records(
    model: FormalModel,
    model_path: Path,
    underspec_dir: Path,
    drift: DriftReport,
    effective_trust_gate: str,
) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    stale_clauses = drift.stale_clause_ids
    for assumption in model.assumptions:
        affected = sorted(set(assumption.source_clauses) & stale_clauses)
        reasons = [f"source_clause_changed:{clause_id}" for clause_id in affected]
        freshness = _freshness(reasons)
        records.append(
            _record(
                underspec_dir,
                model_path,
                kind="modeling_assumption",
                schema_version=MODEL_SCHEMA_VERSION,
                artifact_relative_id=assumption.id,
                model_id=model.id,
                subject_digest=model.model_ast_digest,
                source_clauses=assumption.source_clauses,
                authority="agent_authored",
                authority_state=(
                    "ratified"
                    if effective_trust_gate == "approved" and freshness == "fresh"
                    else effective_trust_gate
                ),
                freshness=freshness,
                freshness_reasons=reasons,
                pins={},
                digests={
                    "model_ast": model.model_ast_digest,
                    "source_clauses": model.source_clauses_digest,
                },
                reuse_eligible=(freshness == "fresh" and effective_trust_gate == "approved"),
            )
        )
    return records


def _decision_records(
    ledger: DecisionsLedger,
    decisions_path: Path,
    underspec_dir: Path,
    model: FormalModel,
    drift: DriftReport,
    invalidated_ids: tuple[str, ...],
    reading_pin: dict[str, str],
) -> list[dict[str, Any]]:
    invalidated = set(invalidated_ids)
    records: list[dict[str, Any]] = []
    for disposition in ledger.dispositions:
        reasons: list[str] = []
        if disposition.id in invalidated:
            changed_clauses = sorted(set(disposition.source_clauses) & drift.stale_clause_ids)
            reasons = (
                [f"source_clause_changed:{clause_id}" for clause_id in changed_clauses]
                if changed_clauses
                else ["clause_digest_changed"]
            )
        freshness = _freshness(reasons)
        is_owner_decided = bool(disposition.owner and disposition.decided_at)
        records.append(
            _record(
                underspec_dir,
                decisions_path,
                kind="decision_record",
                schema_version=DECISIONS_SCHEMA_VERSION,
                artifact_relative_id=disposition.id,
                model_id=model.id,
                subject_digest=model.model_ast_digest,
                source_clauses=disposition.source_clauses,
                authority="owner_decided" if is_owner_decided else "agent_authored",
                authority_state="approved" if is_owner_decided else "pending",
                freshness=freshness,
                freshness_reasons=reasons,
                pins={"reading_pin": reading_pin},
                digests={
                    "model_ast": model.model_ast_digest,
                    "source_clauses": model.source_clauses_digest,
                },
                reuse_eligible=freshness == "fresh" and is_owner_decided,
            )
        )
    return records


def _witness_records(
    model: FormalModel,
    model_dir: Path,
    underspec_dir: Path,
    drift: DriftReport,
    ledger: DecisionsLedger | None,
    invalidated_decision_ids: tuple[str, ...],
) -> list[dict[str, Any]]:
    references = _witness_references(ledger)
    witness_dir = model_dir / "witnesses"
    actual_paths = (
        sorted(witness_dir.glob("*.json"), key=lambda path: path.name)
        if witness_dir.is_dir()
        else []
    )
    records: list[dict[str, Any]] = []
    seen_paths: set[str] = set()
    seen_witness_ids: set[str] = set()
    disposition_by_id = {item.id: item for item in ledger.dispositions} if ledger else {}

    for witness_path in actual_paths:
        relative_path = witness_path.relative_to(model_dir).as_posix()
        seen_paths.add(relative_path)
        raw = load_witness_file(witness_path)
        witness_id, model_digest = _validate_witness_envelope(raw, relative_path)
        if witness_id in seen_witness_ids:
            raise _index_error(
                "duplicate_witness_id",
                "$.witness_id",
                f"duplicate curated witness id {witness_id!r}",
            )
        seen_witness_ids.add(witness_id)
        reference = references.get(relative_path)
        if reference is not None and reference.witness_id != witness_id:
            raise _index_error(
                "witness_id_mismatch",
                "$.witness_id",
                f"{relative_path} contains {witness_id!r}, expected {reference.witness_id!r}",
            )
        if reference is not None and reference.expected_verdict != raw.get("expected_verdict"):
            raise _index_error(
                "witness_verdict_mismatch",
                "$.expected_verdict",
                f"{relative_path} expected verdict does not match decisions.json",
            )

        reasons: list[str] = []
        outcome: ReplayOutcome | None = None
        digest_matches = model_digest == model.model_ast_digest
        if not digest_matches:
            reasons.append("model_ast_digest_changed")
        else:
            outcome = replay_witness(model, raw, source_file=witness_path.as_posix())
            if not outcome.ok:
                reasons.append(f"witness_replay_failed:{outcome.message}")

        linked_disposition = (
            disposition_by_id.get(reference.linked_disposition_id)
            if reference is not None and reference.linked_disposition_id is not None
            else None
        )
        source_clauses = (
            set(linked_disposition.source_clauses)
            if linked_disposition is not None
            else set(_witness_source_clauses(raw))
        )
        affected = sorted(source_clauses & drift.stale_clause_ids)
        reasons.extend(f"source_clause_changed:{clause_id}" for clause_id in affected)
        if linked_disposition is not None and linked_disposition.id in invalidated_decision_ids:
            reasons.append(f"decision_stale:{linked_disposition.id}")
        if drift.unindexed_file_change:
            reasons.append("unindexed_file_change")
        reasons = sorted(set(reasons))

        freshness = (
            "unverifiable"
            if any(reason.startswith("witness_replay_failed:") for reason in reasons)
            else _freshness(reasons)
        )
        records.append(
            _record(
                underspec_dir,
                witness_path,
                kind="witness",
                schema_version=WITNESS_SCHEMA_VERSION,
                artifact_relative_id=witness_id,
                model_id=model.id,
                subject_digest=model_digest,
                source_clauses=source_clauses,
                authority="curated",
                authority_state="verified" if outcome is not None and outcome.ok else "unverified",
                freshness=freshness,
                freshness_reasons=reasons,
                pins={"reading_pin": _string_map(raw.get("reading_pin"))},
                digests={"model_ast": model_digest},
                reuse_eligible=freshness == "fresh",
            )
        )

    for relative_path, reference in sorted(references.items()):
        if relative_path in seen_paths:
            continue
        linked = disposition_by_id.get(reference.linked_disposition_id or "")
        records.append(
            _missing_witness_record(
                model_dir,
                underspec_dir,
                relative_path,
                reference.witness_id,
                model,
                linked,
            )
        )
    return records


def _validate_witness_envelope(raw: dict[str, Any], relative_path: str) -> tuple[str, str]:
    diagnostics: list[Diagnostic] = []
    for key in sorted(raw):
        if key not in _WITNESS_KEYS:
            diagnostics.append(
                Diagnostic(
                    "unknown_field",
                    f"{relative_path}.{key}",
                    f"unexpected witness field {key!r}",
                )
            )
    if raw.get("schema_version") != WITNESS_SCHEMA_VERSION:
        diagnostics.append(
            Diagnostic(
                "unsupported_schema_version",
                f"{relative_path}.schema_version",
                f"expected {WITNESS_SCHEMA_VERSION!r}",
            )
        )
    witness_id = raw.get("witness_id")
    if not isinstance(witness_id, str) or not witness_id:
        diagnostics.append(
            Diagnostic(
                "invalid_witness",
                f"{relative_path}.witness_id",
                "witness_id must be a non-empty string",
            )
        )
        witness_id = ""
    model_digest = raw.get("model_ast_digest")
    if not isinstance(model_digest, str) or not model_digest:
        diagnostics.append(
            Diagnostic(
                "invalid_witness",
                f"{relative_path}.model_ast_digest",
                "model_ast_digest must be a non-empty string",
            )
        )
        model_digest = ""
    kind = raw.get("kind")
    if not isinstance(kind, str) or kind not in _WITNESS_KIND_TO_VERDICT:
        diagnostics.append(
            Diagnostic(
                "invalid_witness_kind",
                f"{relative_path}.kind",
                f"unsupported witness kind {kind!r}",
            )
        )
    elif raw.get("expected_verdict") != _WITNESS_KIND_TO_VERDICT[kind]:
        diagnostics.append(
            Diagnostic(
                "invalid_expected_verdict",
                f"{relative_path}.expected_verdict",
                "expected_verdict does not match witness kind",
            )
        )
    reading_pin = raw.get("reading_pin")
    if reading_pin is not None and (
        not isinstance(reading_pin, dict)
        or not all(
            isinstance(key, str) and isinstance(value, str) for key, value in reading_pin.items()
        )
    ):
        diagnostics.append(
            Diagnostic(
                "invalid_reading_pin",
                f"{relative_path}.reading_pin",
                "reading_pin must map group IDs to reading IDs",
            )
        )
    if diagnostics:
        raise UnderspecError(diagnostics)
    return witness_id, model_digest


def _witness_references(
    ledger: DecisionsLedger | None,
) -> dict[str, RegressionWitnessRef]:
    references: dict[str, RegressionWitnessRef] = {}
    if ledger is None:
        return references
    dispositions = {item.id for item in ledger.dispositions}
    for reference in ledger.regression_witnesses:
        relative = Path(reference.file)
        if relative.is_absolute() or ".." in relative.parts:
            raise _index_error(
                "invalid_witness_reference",
                "$.regression_witnesses",
                f"witness reference {reference.file!r} escapes the model directory",
            )
        if not relative.parts or relative.parts[0] != "witnesses" or relative.suffix != ".json":
            raise _index_error(
                "invalid_witness_reference",
                "$.regression_witnesses",
                f"witness reference {reference.file!r} must point below witnesses/",
            )
        if (
            reference.linked_disposition_id is not None
            and reference.linked_disposition_id not in dispositions
        ):
            raise _index_error(
                "invalid_witness_reference",
                "$.regression_witnesses",
                f"unknown linked disposition {reference.linked_disposition_id!r}",
            )
        key = relative.as_posix()
        if key in references:
            raise _index_error(
                "duplicate_witness_reference",
                "$.regression_witnesses",
                f"duplicate witness reference {key!r}",
            )
        references[key] = reference
    return references


def _missing_witness_record(
    model_dir: Path,
    underspec_dir: Path,
    relative_path: str,
    witness_id: str,
    model: FormalModel,
    disposition: DispositionRecord | None,
) -> dict[str, Any]:
    locator = _path_locator(model_dir / relative_path, underspec_dir)
    identity = {
        "locator": locator,
        "schema_version": WITNESS_SCHEMA_VERSION,
        "artifact_relative_id": witness_id,
    }
    return {
        "identity": identity,
        "record_id": sha256_json(identity),
        "model_id": model.id,
        "kind": "witness",
        "source_class": "audit",
        "mode": "contract",
        "authority": "curated",
        "authority_state": "missing",
        "locator": locator,
        "schema_version": WITNESS_SCHEMA_VERSION,
        "artifact_relative_id": witness_id,
        "subject_digest": model.model_ast_digest,
        "digests": {"model_ast": model.model_ast_digest},
        "source_clauses": (sorted(disposition.source_clauses) if disposition is not None else []),
        "pins": {},
        "freshness": "missing",
        "freshness_reasons": ["canonical_artifact_missing"],
        "reuse_eligible": False,
    }


def _cache_record(
    underspec_dir: Path,
    artifact_path: Path,
    *,
    kind: str,
    schema_version: str,
    artifact_relative_id: str,
    model_id: str,
    subject_digest: str,
    subjects: list[dict[str, Any]],
    source_clauses: Any,
    mode: str,
    authority: str,
    authority_state: str,
    freshness: str,
    freshness_reasons: list[str],
    pins: dict[str, Any],
    operation: dict[str, Any] | None,
    tool: dict[str, Any] | None,
    solver: dict[str, Any] | None,
    reuse_eligible: bool,
    **extra: Any,
) -> dict[str, Any]:
    locator = _path_locator(artifact_path, underspec_dir)
    identity = {
        "locator": locator,
        "schema_version": schema_version,
        "artifact_relative_id": artifact_relative_id,
    }
    record = {
        "identity": identity,
        "record_id": sha256_json(identity),
        "model_id": model_id,
        "kind": kind,
        "source_class": "cache",
        "mode": mode,
        "authority": authority,
        "authority_state": authority_state,
        "locator": locator,
        "schema_version": schema_version,
        "artifact_relative_id": artifact_relative_id,
        "subject_digest": subject_digest,
        "digests": {
            "artifact": sha256_bytes(artifact_path.read_bytes()),
            **{
                f"subject:{index}": str(subject.get("digest"))
                for index, subject in enumerate(subjects)
                if subject.get("digest")
            },
        },
        "subjects": subjects,
        "source_clauses": sorted(set(source_clauses)),
        "pins": pins,
        "operation": operation,
        "tool": tool,
        "solver": solver,
        "freshness": freshness,
        "freshness_reasons": sorted(set(freshness_reasons)),
        "reuse_eligible": bool(reuse_eligible and freshness == "fresh"),
    }
    record.update(extra)
    return record


def _unverifiable_cache_record(
    artifact_path: Path,
    underspec_dir: Path,
    *,
    kind: str,
    schema_version: str,
    reason: str,
    artifact_relative_id: str | None = None,
    model_id: str = "",
) -> dict[str, Any]:
    return _cache_record(
        underspec_dir,
        artifact_path,
        kind=kind,
        schema_version=schema_version,
        artifact_relative_id=artifact_relative_id or artifact_path.stem,
        model_id=model_id,
        subject_digest="",
        subjects=[],
        source_clauses=(),
        mode="mixed",
        authority="derived",
        authority_state="unverifiable",
        freshness="unverifiable",
        freshness_reasons=[reason],
        pins={},
        operation=None,
        tool=None,
        solver=None,
        reuse_eligible=False,
    )


def _missing_cache_record(
    artifact_path: Path,
    underspec_dir: Path,
    *,
    kind: str,
    schema_version: str,
    artifact_relative_id: str,
    mode: str,
) -> dict[str, Any]:
    locator = _path_locator(artifact_path, underspec_dir)
    identity = {
        "locator": locator,
        "schema_version": schema_version,
        "artifact_relative_id": artifact_relative_id,
    }
    return {
        "identity": identity,
        "record_id": sha256_json(identity),
        "model_id": "",
        "kind": kind,
        "source_class": "cache",
        "mode": mode,
        "authority": "derived",
        "authority_state": "missing",
        "locator": locator,
        "schema_version": schema_version,
        "artifact_relative_id": artifact_relative_id,
        "subject_digest": "",
        "digests": {},
        "subjects": [],
        "source_clauses": [],
        "pins": {},
        "operation": None,
        "tool": None,
        "solver": None,
        "freshness": "missing",
        "freshness_reasons": ["canonical_artifact_missing"],
        "reuse_eligible": False,
    }


def _record(
    underspec_dir: Path,
    artifact_path: Path,
    *,
    kind: str,
    schema_version: str,
    artifact_relative_id: str,
    model_id: str,
    subject_digest: str,
    source_clauses: Any,
    authority: str,
    authority_state: str,
    freshness: str,
    freshness_reasons: list[str],
    pins: dict[str, Any],
    digests: dict[str, str],
    reuse_eligible: bool,
) -> dict[str, Any]:
    locator = _path_locator(artifact_path, underspec_dir)
    identity = {
        "locator": locator,
        "schema_version": schema_version,
        "artifact_relative_id": artifact_relative_id,
    }
    all_digests = {"artifact": sha256_bytes(artifact_path.read_bytes()), **digests}
    return {
        "identity": identity,
        "record_id": sha256_json(identity),
        "model_id": model_id,
        "kind": kind,
        "source_class": "audit",
        "mode": "contract",
        "authority": authority,
        "authority_state": authority_state,
        "locator": locator,
        "schema_version": schema_version,
        "artifact_relative_id": artifact_relative_id,
        "subject_digest": subject_digest,
        "digests": all_digests,
        "source_clauses": sorted(set(source_clauses)),
        "pins": pins,
        "freshness": freshness,
        "freshness_reasons": freshness_reasons,
        "reuse_eligible": bool(reuse_eligible and freshness == "fresh"),
    }


def _normalize_filters(filters: Mapping[str, str]) -> dict[str, str]:
    if not isinstance(filters, Mapping):
        raise _index_error("invalid_filter", "$", "lookup filters must be a mapping")
    normalized: dict[str, str] = {}
    for raw_key, raw_value in sorted(filters.items()):
        if raw_key not in _FILTER_KEYS:
            raise _index_error(
                "invalid_filter",
                f"$.{raw_key}",
                f"unknown lookup filter {raw_key!r}",
            )
        if not isinstance(raw_value, str) or not raw_value:
            raise _index_error(
                "invalid_filter",
                f"$.{raw_key}",
                "lookup filter values must be non-empty strings",
            )
        key = _FILTER_KEYS[raw_key]
        value = raw_value
        if key == "record_kind":
            value = _KIND_ALIASES.get(_normalize_value(value), "")
            if not value:
                raise _index_error(
                    "invalid_filter",
                    f"$.{raw_key}",
                    f"record kind must be one of {sorted(_KIND_ALIASES.values())}",
                )
        elif key == "source_class" and value not in _SOURCE_CLASSES:
            raise _index_error("invalid_filter", f"$.{raw_key}", "invalid source class")
        elif key == "mode" and value not in _MODES:
            raise _index_error("invalid_filter", f"$.{raw_key}", "invalid mode")
        elif key == "authority":
            value = _normalize_value(value)
            if value not in _AUTHORITIES:
                raise _index_error("invalid_filter", f"$.{raw_key}", "invalid authority")
        elif key == "freshness" and value not in _FRESHNESS_VALUES:
            raise _index_error("invalid_filter", f"$.{raw_key}", "invalid freshness")
        normalized[key] = value
    return normalized


def _record_matches(record: Mapping[str, Any], filters: Mapping[str, str]) -> bool:
    subject_digests = record.get("subject_digests")
    model_ids = record.get("model_ids")
    checks = {
        "model_id": filters.get("model_id")
        in {record.get("model_id"), *(model_ids if isinstance(model_ids, list) else [])},
        "record_kind": record.get("kind") == filters.get("record_kind"),
        "subject_digest": filters.get("subject_digest")
        in {
            record.get("subject_digest"),
            *(subject_digests if isinstance(subject_digests, list) else []),
        },
        "source_class": record.get("source_class") == filters.get("source_class"),
        "mode": record.get("mode") == filters.get("mode"),
        "authority": filters.get("authority")
        in {record.get("authority"), record.get("authority_state")},
        "freshness": record.get("freshness") == filters.get("freshness"),
    }
    for key, result in checks.items():
        if key in filters and not result:
            return False
    if "source_clause" in filters:
        clauses = record.get("source_clauses")
        if not isinstance(clauses, list) or filters["source_clause"] not in clauses:
            return False
    return True


def _underspec_dir(root: Path) -> Path:
    return root if root.name == ".underspec" else root / ".underspec"


def _path_locator(path: Path, underspec_dir: Path) -> str:
    return f".underspec/{path.relative_to(underspec_dir).as_posix()}"


def _drift_reasons(drift: DriftReport) -> list[str]:
    reasons = [
        f"{item.kind}:{item.clause_id}"
        for item in drift.clause_drifts
        if item.kind in {"text_changed", "clause_missing"}
    ]
    if drift.unindexed_file_change:
        reasons.append("unindexed_file_change")
    return sorted(set(reasons))


def _check_index_prose_drift(
    model: FormalModel,
    *,
    base_dir: Path,
    expected_source_file_sha256: str | None,
) -> DriftReport:
    drift = check_prose_drift(
        model,
        base_dir=base_dir,
        expected_source_file_sha256=expected_source_file_sha256,
    )
    if (
        drift.unindexed_file_change
        and drift.clause_drifts
        and all(item.kind == "line_shifted" for item in drift.clause_drifts)
    ):
        return DriftReport(
            warnings=drift.warnings,
            clause_drifts=drift.clause_drifts,
            unindexed_file_change=False,
            current_source_file_sha256=drift.current_source_file_sha256,
        )
    return drift


def _freshness(reasons: list[str]) -> str:
    return "stale" if reasons else "fresh"


def _witness_source_clauses(raw: Mapping[str, Any]) -> list[str]:
    result: list[str] = []
    blame_core = raw.get("blame_core")
    if not isinstance(blame_core, list):
        return result
    for item in blame_core:
        if not isinstance(item, dict):
            continue
        clauses = item.get("source_clauses")
        if isinstance(clauses, list):
            result.extend(clause for clause in clauses if isinstance(clause, str))
    return result


def _string_map(raw: Any) -> dict[str, str]:
    if not isinstance(raw, dict):
        return {}
    return {
        key: value for key, value in raw.items() if isinstance(key, str) and isinstance(value, str)
    }


def _normalize_value(value: str) -> str:
    return value.strip().lower().replace("-", "_").replace(" ", "_")


def _record_sort_key(record: Mapping[str, Any]) -> tuple[str, str, str]:
    return (
        str(record.get("locator", "")),
        str(record.get("kind", "")),
        str(record.get("artifact_relative_id", "")),
    )


def _index_error(code: str, path: str, message: str) -> UnderspecError:
    return UnderspecError([Diagnostic(code, path, message)])
