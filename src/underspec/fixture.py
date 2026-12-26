"""Offline export and validation for deterministic `underspec.fixture/v1` records."""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from copy import deepcopy
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

from underspec import MODEL_SCHEMA_VERSION, PROBE_SCHEMA_VERSION, WITNESS_SCHEMA_VERSION
from underspec.compare import replay_comparison_witness
from underspec.errors import Diagnostic, UnderspecError
from underspec.evaluate import eval_ast, parse_var_record, replay_witness, value_to_json
from underspec.model import FormalModel, load_model_file
from underspec.probe import Probe, load_probe_file
from underspec.typesys import canonical_json, sha256_json

FIXTURE_SCHEMA_VERSION = "underspec.fixture/v1"

_FIXTURE_KEYS = frozenset(
    {"schema_version", "fixture_id", "kind", "source_witness", "origin", "scenario", "claims"}
)
_LINEAGE_KEYS = frozenset(
    {
        "source_locator",
        "model_locator",
        "operation",
        "mode",
        "authority",
        "tool_version",
        "solver",
    }
)
_COMPARISON_LINEAGE_KEYS = _LINEAGE_KEYS - {"model_locator"} | {"subjects"}
_LINEAGE_SUBJECT_KEYS = frozenset({"role", "locator"})
_ORIGIN_KEYS = frozenset(
    {
        "source_locator",
        "source_witness_sha256",
        "subjects",
        "reading_pin",
        "observer_pin",
        "operation",
        "mode",
        "authority",
        "source_class",
        "tool",
        "solver",
    }
)
_SUBJECT_KEYS = frozenset(
    {
        "kind",
        "schema_version",
        "id",
        "locator",
        "model_ast_digest",
        "source_clauses_digest",
    }
)
_COMPARISON_SUBJECT_KEYS = _SUBJECT_KEYS | {
    "role",
    "reading_pin",
    "observer_pin",
    "mode",
    "authority",
}
_OPERATION_KEYS = frozenset({"id", "assertion_id"})
_SOLVER_KEYS = frozenset({"z3_version", "cvc5_version", "bounds"})
_MODES = frozenset({"contract", "probe", "mixed"})
_AUTHORITIES = frozenset(
    {"ratified", "owner_decided", "curated", "agent_authored", "derived", "mixed"}
)
_TOOL_POLICY = {
    "network": False,
    "solver": False,
    "framework": False,
    "adapter": False,
    "source_mutation": False,
}
_SUPPORTED_KINDS = frozenset(
    {
        "comparison_left_only",
        "comparison_right_only",
        "comparison_overlap",
        "assertion_counterexample",
        "divergence",
        "totality_hole",
        "reading_split",
        "consumer_assumption_violation",
        "sanity_admitted",
        "sanity_forbidden",
        "regression",
    }
)
_COMPARISON_KINDS = frozenset(
    {"comparison_left_only", "comparison_right_only", "comparison_overlap"}
)
FixtureSubject = FormalModel | Probe


def export_fixture(
    model: FixtureSubject | Sequence[FixtureSubject],
    witness: dict[str, Any],
    *,
    lineage: Mapping[str, Any],
    right: FixtureSubject | None = None,
) -> dict[str, Any]:
    """Build a fixture after independently replaying the exact source Witness."""
    subjects = _normalize_subjects(model, right)
    _require_supported_witness(subjects, witness, "$.source_witness")
    origin = _build_origin(subjects, witness, lineage)
    return _build_fixture(subjects, witness, origin)


def export_fixture_file(
    model: FixtureSubject | Sequence[FixtureSubject],
    witness: dict[str, Any],
    *,
    lineage: Mapping[str, Any],
    out: Path,
    right: FixtureSubject | None = None,
) -> dict[str, Any]:
    """Export one fixture, writing only after replay and validation succeed."""
    fixture = export_fixture(model, witness, lineage=lineage, right=right)
    out.write_text(canonical_fixture_json(fixture) + "\n", encoding="utf-8")
    return fixture


def validate_fixture(
    raw: Any,
    *,
    model: FixtureSubject | Sequence[FixtureSubject] | None = None,
    right: FixtureSubject | None = None,
    base_dir: Path | None = None,
    expected_lineage: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Validate and replay a fixture against its exact model dependency."""
    fixture = _require_object(raw, "$", "fixture must be a JSON object")
    _require_exact_keys(fixture, _FIXTURE_KEYS, "$")
    if fixture.get("schema_version") != FIXTURE_SCHEMA_VERSION:
        raise UnderspecError(
            [
                Diagnostic(
                    "unsupported_schema_version",
                    "$.schema_version",
                    f"expected {FIXTURE_SCHEMA_VERSION!r}, got {fixture.get('schema_version')!r}",
                )
            ]
        )
    witness = _require_object(
        fixture.get("source_witness"), "$.source_witness", "source_witness must be an object"
    )
    subjects = (
        _normalize_subjects(model, right)
        if model is not None
        else _load_origin_subjects(fixture, base_dir)
    )
    _require_supported_witness(subjects, witness, "$.source_witness")
    origin = _require_object(fixture.get("origin"), "$.origin", "origin must be an object")
    lineage = _lineage_from_origin(origin)
    if expected_lineage is not None:
        expected = _validate_lineage(expected_lineage, subject_count=len(subjects))
        actual = _validate_lineage(lineage, subject_count=len(subjects))
        if canonical_json(actual) != canonical_json(expected):
            raise UnderspecError(
                [
                    Diagnostic(
                        "stale_dependency",
                        "$.origin",
                        "fixture lineage does not match the current dependency context",
                    )
                ]
            )
    expected_fixture = _build_fixture(subjects, witness, _build_origin(subjects, witness, lineage))

    if not isinstance(fixture.get("fixture_id"), str) or not fixture["fixture_id"].strip():
        raise UnderspecError(
            [
                Diagnostic(
                    "invalid_fixture_id",
                    "$.fixture_id",
                    "fixture_id must be a non-empty string",
                )
            ]
        )
    for field in ("kind", "scenario", "claims"):
        if canonical_json(fixture.get(field)) != canonical_json(expected_fixture[field]):
            raise UnderspecError(
                [
                    Diagnostic(
                        "fixture_mismatch",
                        f"$.{field}",
                        f"{field} does not match the replay-verified source Witness",
                    )
                ]
            )
    if canonical_json(fixture.get("origin")) != canonical_json(expected_fixture["origin"]):
        raise UnderspecError(
            [
                Diagnostic(
                    "fixture_lineage_mismatch",
                    "$.origin",
                    "origin does not preserve the exact source and dependency lineage",
                )
            ]
        )
    if fixture.get("fixture_id") != expected_fixture["fixture_id"]:
        raise UnderspecError(
            [
                Diagnostic(
                    "fixture_id_mismatch",
                    "$.fixture_id",
                    f"fixture_id must be {expected_fixture['fixture_id']!r}",
                )
            ]
        )
    return deepcopy(expected_fixture)


def unique_fields(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("duplicate evidence field")
    return fields


def load_fixture_file(
    path: Path,
    *,
    model: FixtureSubject | Sequence[FixtureSubject] | None = None,
    right: FixtureSubject | None = None,
    base_dir: Path | None = None,
    expected_lineage: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Read, validate, and replay a local fixture without invoking a solver."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise UnderspecError(
            [Diagnostic("file_error", "$", f"cannot read fixture file {path}: {exc}")]
        ) from exc
    try:
        raw = json.loads(text, object_pairs_hook=unique_fields)
    except ValueError as exc:
        raise UnderspecError(
            [
                Diagnostic(
                    "json_error",
                    "$",
                    f"invalid fixture JSON: {exc}",
                )
            ]
        ) from exc
    return validate_fixture(
        raw,
        model=model,
        right=right,
        base_dir=base_dir or Path.cwd(),
        expected_lineage=expected_lineage,
    )


def canonical_fixture_json(fixture: Mapping[str, Any]) -> str:
    """Serialize a fixture with Underspec's canonical JSON rules."""
    return canonical_json(dict(fixture))


def _normalize_subjects(
    model: FixtureSubject | Sequence[FixtureSubject], right: FixtureSubject | None
) -> tuple[FixtureSubject, ...]:
    if isinstance(model, (FormalModel, Probe)):
        return (model, right) if right is not None else (model,)
    if isinstance(model, Sequence) and not isinstance(model, (str, bytes)):
        if right is not None:
            raise UnderspecError(
                [
                    Diagnostic(
                        "invalid_subjects",
                        "$.subjects",
                        "right is ambiguous with a subject list",
                    )
                ]
            )
        subjects = tuple(model)
    else:
        raise UnderspecError(
            [Diagnostic("invalid_subjects", "$.subjects", "subjects must be a model or Probe")]
        )
    if not 1 <= len(subjects) <= 2 or any(
        not isinstance(subject, (FormalModel, Probe)) for subject in subjects
    ):
        raise UnderspecError(
            [
                Diagnostic(
                    "invalid_subjects",
                    "$.subjects",
                    "fixture requires one subject, or exactly two comparison subjects",
                )
            ]
        )
    return subjects


def _semantic_model(subject: FixtureSubject) -> FormalModel:
    return subject.to_semantic_model() if isinstance(subject, Probe) else subject


def _require_supported_witness(
    subjects: tuple[FixtureSubject, ...], witness: dict[str, Any], path: str
) -> None:
    _ensure_json_data(witness, path)
    _reject_redacted(witness, path)
    if witness.get("schema_version") != WITNESS_SCHEMA_VERSION:
        raise UnderspecError(
            [
                Diagnostic(
                    "unsupported_witness_schema",
                    f"{path}.schema_version",
                    f"expected {WITNESS_SCHEMA_VERSION!r}, got {witness.get('schema_version')!r}",
                )
            ]
        )
    if not isinstance(witness.get("kind"), str) or witness.get("kind") not in _SUPPORTED_KINDS:
        raise UnderspecError(
            [
                Diagnostic(
                    "unsupported_fixture_evidence",
                    f"{path}.kind",
                    f"witness kind {witness.get('kind')!r} is not a concrete fixture kind",
                )
            ]
        )
    expected_subject_count = 2 if witness["kind"] in _COMPARISON_KINDS else 1
    if len(subjects) != expected_subject_count:
        raise UnderspecError(
            [
                Diagnostic(
                    "invalid_subjects",
                    "$.subjects",
                    f"witness kind {witness['kind']!r} requires "
                    f"{expected_subject_count} subject(s)",
                )
            ]
        )
    try:
        if expected_subject_count == 2:
            outcome = replay_comparison_witness(
                _semantic_model(subjects[0]), _semantic_model(subjects[1]), witness
            )
        else:
            outcome = replay_witness(_semantic_model(subjects[0]), witness)
    except UnderspecError as exc:
        raise UnderspecError(
            [
                Diagnostic(
                    "invalid_source_witness",
                    diagnostic.path.replace("$", path, 1),
                    diagnostic.message,
                    diagnostic.clause_ids,
                )
                for diagnostic in exc.diagnostics
            ]
        ) from exc
    if not outcome.ok or not outcome.digest_match:
        raise UnderspecError(
            [
                Diagnostic(
                    "unreplayed_source_witness",
                    path,
                    f"source Witness did not replay: {outcome.message}",
                )
            ]
        )


def _build_fixture(
    subjects: tuple[FixtureSubject, ...], witness: dict[str, Any], origin: dict[str, Any]
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "schema_version": FIXTURE_SCHEMA_VERSION,
        "kind": witness["kind"],
        "source_witness": deepcopy(witness),
        "origin": deepcopy(origin),
        "scenario": _build_scenario(subjects, witness),
        "claims": _build_claims(subjects, witness),
    }
    return {
        "schema_version": FIXTURE_SCHEMA_VERSION,
        "fixture_id": sha256_json(payload),
        **{key: payload[key] for key in payload if key != "schema_version"},
    }


def _validate_lineage(raw: Mapping[str, Any], *, subject_count: int = 1) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        raise UnderspecError(
            [Diagnostic("invalid_fixture_lineage", "$.lineage", "lineage must be an object")]
        )
    lineage = dict(raw)
    _ensure_json_data(lineage, "$.lineage")
    expected_keys = _LINEAGE_KEYS if subject_count == 1 else _COMPARISON_LINEAGE_KEYS
    _require_exact_keys(lineage, expected_keys, "$.lineage")
    _reject_redacted(lineage, "$.lineage")
    for field in ("source_locator", "tool_version"):
        _require_nonempty_string(lineage.get(field), f"$.lineage.{field}", field)
    if subject_count == 1:
        _require_nonempty_string(
            lineage.get("model_locator"), "$.lineage.model_locator", "model_locator"
        )
        subject_lineage = [
            {
                "role": "subject",
                "locator": lineage["model_locator"],
                "mode": lineage.get("mode"),
                "authority": lineage.get("authority"),
            }
        ]
    else:
        raw_subjects = lineage.get("subjects")
        if not isinstance(raw_subjects, list) or len(raw_subjects) != 2:
            raise UnderspecError(
                [
                    Diagnostic(
                        "invalid_fixture_subjects",
                        "$.lineage.subjects",
                        "comparison lineage must contain left and right subjects",
                    )
                ]
            )
        subject_lineage = []
        for index, raw_subject in enumerate(raw_subjects):
            subject = _require_object(
                raw_subject,
                f"$.lineage.subjects[{index}]",
                "lineage subject must be an object",
            )
            _require_exact_keys(subject, _LINEAGE_SUBJECT_KEYS, f"$.lineage.subjects[{index}]")
            locator = subject["locator"]
            _require_nonempty_string(
                locator, f"$.lineage.subjects[{index}].locator", "subject locator"
            )
            subject_lineage.append(
                {
                    "role": subject["role"],
                    "locator": locator,
                    "mode": None,
                    "authority": None,
                }
            )
        if {item["role"] for item in subject_lineage} != {"left", "right"}:
            raise UnderspecError(
                [
                    Diagnostic(
                        "invalid_fixture_subjects",
                        "$.lineage.subjects",
                        "comparison subject roles must be left and right",
                    )
                ]
            )
        subject_lineage.sort(key=lambda item: str(item["role"]))

    operation = _require_object(
        lineage.get("operation"), "$.lineage.operation", "operation must be an object"
    )
    _require_exact_keys(operation, _OPERATION_KEYS, "$.lineage.operation")
    _require_nonempty_string(operation.get("id"), "$.lineage.operation.id", "operation id")
    assertion_id = operation.get("assertion_id")
    if assertion_id is not None:
        _require_nonempty_string(assertion_id, "$.lineage.operation.assertion_id", "assertion_id")

    mode = lineage.get("mode")
    if not isinstance(mode, str) or mode not in _MODES:
        raise UnderspecError(
            [
                Diagnostic(
                    "invalid_lineage_mode",
                    "$.lineage.mode",
                    f"mode must be one of {sorted(_MODES)}, got {mode!r}",
                )
            ]
        )
    authority = lineage.get("authority")
    if not isinstance(authority, str) or authority not in _AUTHORITIES:
        raise UnderspecError(
            [
                Diagnostic(
                    "invalid_lineage_authority",
                    "$.lineage.authority",
                    f"authority must be one of {sorted(_AUTHORITIES)}, got {authority!r}",
                )
            ]
        )
    solver = _require_object(lineage.get("solver"), "$.lineage.solver", "solver must be an object")
    _require_exact_keys(solver, _SOLVER_KEYS, "$.lineage.solver")
    _require_nonempty_string(solver.get("z3_version"), "$.lineage.solver.z3_version", "z3_version")
    cvc5_version = solver.get("cvc5_version")
    if cvc5_version is not None:
        _require_nonempty_string(cvc5_version, "$.lineage.solver.cvc5_version", "cvc5_version")
    bounds = _require_object(
        solver.get("bounds"), "$.lineage.solver.bounds", "solver bounds must be an object"
    )
    if not bounds:
        raise UnderspecError(
            [
                Diagnostic(
                    "missing_solver_bounds",
                    "$.lineage.solver.bounds",
                    "at least one declared solver bound is required",
                )
            ]
        )
    normalized = deepcopy(lineage)
    normalized["subjects"] = subject_lineage
    normalized.pop("model_locator", None)
    return normalized


def _lineage_from_origin(origin: dict[str, Any]) -> dict[str, Any]:
    _require_exact_keys(origin, _ORIGIN_KEYS, "$.origin")
    source_class = origin.get("source_class")
    if source_class != "cache":
        raise UnderspecError(
            [
                Diagnostic(
                    "invalid_fixture_source_class",
                    "$.origin.source_class",
                    "Witness Fixtures are derived Cache Records only",
                )
            ]
        )
    tool = _require_object(origin.get("tool"), "$.origin.tool", "tool must be an object")
    _require_exact_keys(tool, frozenset({"name", "version", "policy"}), "$.origin.tool")
    if tool.get("name") != "underspec" or canonical_json(tool.get("policy")) != canonical_json(
        _TOOL_POLICY
    ):
        raise UnderspecError(
            [
                Diagnostic(
                    "invalid_fixture_tool_policy",
                    "$.origin.tool",
                    "fixture tool policy must be the offline, side-effect-free policy",
                )
            ]
        )
    subjects = origin.get("subjects")
    if not isinstance(subjects, list) or len(subjects) not in {1, 2}:
        raise UnderspecError(
            [
                Diagnostic(
                    "invalid_fixture_subjects",
                    "$.origin.subjects",
                    "fixtures must contain one subject or two comparison subjects",
                )
            ]
        )
    lineage_subjects = []
    for index, raw_subject in enumerate(subjects):
        path = f"$.origin.subjects[{index}]"
        subject = _require_object(raw_subject, path, "subject must be an object")
        expected = _SUBJECT_KEYS if len(subjects) == 1 else _COMPARISON_SUBJECT_KEYS
        _require_exact_keys(subject, expected, path)
        for field in {
            "kind",
            "schema_version",
            "id",
            "locator",
            "model_ast_digest",
            "source_clauses_digest",
        }:
            _require_nonempty_string(subject.get(field), f"{path}.{field}", field)
        if len(subjects) == 2:
            for field in ("role", "mode", "authority", "observer_pin"):
                _require_nonempty_string(subject.get(field), f"{path}.{field}", field)
            if not isinstance(subject.get("reading_pin"), dict):
                raise UnderspecError(
                    [
                        Diagnostic(
                            "invalid_schema",
                            f"{path}.reading_pin",
                            "reading_pin must be an object",
                        )
                    ]
                )
        lineage_subjects.append(
            {
                "role": subject.get("role", "subject"),
                "locator": subject["locator"],
                "mode": subject.get("mode", origin.get("mode")),
                "authority": subject.get("authority", origin.get("authority")),
            }
        )
    lineage = {
        "source_locator": origin.get("source_locator"),
        "operation": origin.get("operation"),
        "mode": origin.get("mode"),
        "authority": origin.get("authority"),
        "tool_version": tool.get("version"),
        "solver": origin.get("solver"),
    }
    if len(subjects) == 1:
        lineage["model_locator"] = lineage_subjects[0]["locator"]
    else:
        lineage["subjects"] = [
            {"role": item["role"], "locator": item["locator"]} for item in lineage_subjects
        ]
    return lineage


def _build_origin(
    subjects: tuple[FixtureSubject, ...], witness: dict[str, Any], lineage: Mapping[str, Any]
) -> dict[str, Any]:
    normalized = _validate_lineage(lineage, subject_count=len(subjects))
    source_modes = {"probe" if isinstance(subject, Probe) else "contract" for subject in subjects}
    expected_mode = source_modes.pop() if len(source_modes) == 1 else "mixed"
    source_authorities = {
        "agent_authored" if isinstance(subject, Probe) else "ratified" for subject in subjects
    }
    expected_authority = source_authorities.pop() if len(source_authorities) == 1 else "mixed"
    if (
        len(subjects) == 1
        and isinstance(subjects[0], Probe)
        and (normalized["mode"] != "probe" or normalized["authority"] != "agent_authored")
    ):
        raise UnderspecError(
            [
                Diagnostic(
                    "invalid_subject_authority",
                    "$.lineage",
                    "Probe evidence must remain agent-authored",
                )
            ]
        )
    if len(subjects) == 2 and (
        normalized["mode"] != expected_mode or normalized["authority"] != expected_authority
    ):
        raise UnderspecError(
            [
                Diagnostic(
                    "invalid_mixed_authority",
                    "$.lineage",
                    "comparison mode/authority must exactly classify its source subjects",
                )
            ]
        )
    operation = normalized["operation"]
    if (
        len(subjects) == 1
        and isinstance(subjects[0], FormalModel)
        and (
            normalized["mode"] != "contract"
            or normalized["authority"] != "derived"
            or operation["id"] not in ("check", "recheck")
        )
    ):
        raise UnderspecError(
            [
                Diagnostic(
                    "invalid_subject_authority",
                    "$.lineage",
                    "Single-model Fixtures preserve derived check evidence only",
                )
            ]
        )
    if witness["kind"] != "assertion_counterexample" and operation.get("assertion_id") is not None:
        raise UnderspecError(
            [
                Diagnostic(
                    "operation_lineage_mismatch",
                    "$.lineage.operation",
                    "Only refutation identifies an assertion",
                )
            ]
        )
    assertion_id = witness.get("assertion_id")
    expected_operation = (
        "compare"
        if witness["kind"] in _COMPARISON_KINDS
        else "refute"
        if witness["kind"] == "assertion_counterexample"
        else "inspect"
        if len(subjects) == 1
        and isinstance(subjects[0], Probe)
        and witness["kind"] == "totality_hole"
        else None
    )
    if expected_operation is not None and operation["id"] != expected_operation:
        raise UnderspecError(
            [
                Diagnostic(
                    "operation_lineage_mismatch",
                    "$.lineage.operation.id",
                    f"witness kind {witness['kind']!r} requires operation {expected_operation!r}",
                )
            ]
        )
    if witness["kind"] == "assertion_counterexample" and (
        operation["assertion_id"] != assertion_id
    ):
        raise UnderspecError(
            [
                Diagnostic(
                    "operation_lineage_mismatch",
                    "$.lineage.operation.assertion_id",
                    "refutation lineage must preserve the Witness assertion identity",
                )
            ]
        )
    subject_lineage = sorted(normalized["subjects"], key=lambda item: str(item["role"]))
    if len(subjects) == 2:
        subject_lineage = sorted(subject_lineage, key=lambda item: _role_order(item["role"]))
    observer_pin = (
        witness.get("observer_pins")
        if len(subjects) == 2
        else _observer_id(_semantic_model(subjects[0]), witness)
    )
    origin_subjects = [
        _origin_subject(subject, subject_lineage[index], witness, len(subjects))
        for index, subject in enumerate(subjects)
    ]
    return {
        "source_locator": normalized["source_locator"],
        "source_witness_sha256": sha256_json(witness),
        "subjects": origin_subjects,
        "reading_pin": deepcopy(
            witness.get("reading_pins")
            if len(subjects) == 2
            else (witness.get("reading_pin") or {})
        ),
        "observer_pin": observer_pin,
        "operation": deepcopy(normalized["operation"]),
        "mode": normalized["mode"],
        "authority": normalized["authority"],
        "source_class": "cache",
        "tool": {
            "name": "underspec",
            "version": normalized["tool_version"],
            "policy": deepcopy(_TOOL_POLICY),
        },
        "solver": deepcopy(normalized["solver"]),
    }


def _origin_subject(
    subject: FixtureSubject,
    lineage: Mapping[str, Any],
    witness: dict[str, Any],
    subject_count: int,
) -> dict[str, Any]:
    semantic = _semantic_model(subject)
    payload = {
        "kind": "probe" if isinstance(subject, Probe) else "model",
        "schema_version": subject.schema_version,
        "id": subject.id,
        "locator": lineage["locator"],
        "model_ast_digest": subject.model_ast_digest,
        "source_clauses_digest": semantic.source_clauses_digest,
    }
    if subject_count == 1:
        return payload
    role = lineage["role"]
    expected_mode = "probe" if isinstance(subject, Probe) else "contract"
    expected_authority = "agent_authored" if isinstance(subject, Probe) else "ratified"
    mode = lineage.get("mode") or expected_mode
    authority = lineage.get("authority") or expected_authority
    if mode != expected_mode or authority != expected_authority:
        raise UnderspecError(
            [
                Diagnostic(
                    "invalid_subject_authority",
                    f"$.lineage.subjects[{role}]",
                    f"subject {role!r} mode/authority must match its source type",
                )
            ]
        )
    return {
        **payload,
        "role": role,
        "reading_pin": deepcopy(witness["reading_pins"][role]),
        "observer_pin": deepcopy(witness["observer_pins"][role]),
        "mode": mode,
        "authority": authority,
    }


def _role_order(role: str) -> int:
    return {"left": 0, "right": 1}.get(role, 2)


def _build_scenario(
    subjects: tuple[FixtureSubject, ...], witness: dict[str, Any]
) -> dict[str, Any]:
    if witness["kind"] in _COMPARISON_KINDS:
        return _build_comparison_scenario(subjects, witness)
    model = _semantic_model(subjects[0])
    scenario_subjects: list[dict[str, Any]] = []
    for subject_id in ("behavior", "behavior_alt"):
        if subject_id in witness and witness[subject_id] is not None:
            scenario_subjects.append(
                {
                    "id": subject_id,
                    "kind": "behavior",
                    "type": _record_type(model.behavior),
                    "value": deepcopy(witness[subject_id]),
                }
            )

    observations: list[dict[str, Any]] = []
    if witness["kind"] == "divergence" or (
        witness["kind"] == "regression" and witness.get("behavior_alt") is not None
    ):
        obs_id = _observer_id(model, witness)
        if obs_id is None:
            raise AssertionError("replay-verified pairwise witness has no observer")
        observer = next(o for o in model.observers if o.id == obs_id)
        x_value = parse_var_record(witness["input"], model.inputs, "$.input", "root.x")
        for subject_id in ("behavior", "behavior_alt"):
            b_value = parse_var_record(
                witness[subject_id], model.behavior, f"$.{subject_id}", "root.b"
            )
            observations.append(
                {
                    "subject": subject_id,
                    "observer_id": obs_id,
                    "type": deepcopy(observer.ast["type"]),
                    "value": value_to_json(eval_ast(observer.ast, {"x": x_value, "b": b_value})),
                }
            )
    return {
        "input": {
            "type": _record_type(model.inputs),
            "value": deepcopy(witness["input"]),
        },
        "subjects": scenario_subjects,
        "observations": observations,
    }


def _build_comparison_scenario(
    subjects: tuple[FixtureSubject, ...], witness: dict[str, Any]
) -> dict[str, Any]:
    left, right = (_semantic_model(item) for item in subjects)
    scenario_subjects: list[dict[str, Any]] = []
    observations: list[dict[str, Any]] = []
    behavior_roles: list[tuple[str, Any]]
    if witness["kind"] == "comparison_left_only":
        behavior_roles = [("left", witness["behavior"])]
    elif witness["kind"] == "comparison_right_only":
        behavior_roles = [("right", witness["behavior"])]
    else:
        behavior_roles = [
            ("left", witness["behavior"]),
            ("right", witness["behavior_alt"]),
        ]
    for index, (role, behavior) in enumerate(behavior_roles):
        model = left if role == "left" else right
        scenario_subjects.append(
            {
                "id": role,
                "kind": "behavior",
                "type": _record_type(model.behavior),
                "value": deepcopy(behavior),
            }
        )
        observer_pin = witness["observer_pins"][role]
        observer_id = None if observer_pin == "identity" else observer_pin
        if observer_id is None:
            observer_type = _record_type(model.behavior)
        else:
            observer = next(item for item in model.observers if item.id == observer_id)
            observer_type = deepcopy(observer.ast["type"])
        observations.append(
            {
                "subject": role,
                "observer_id": observer_id,
                "type": observer_type,
                "value": deepcopy(witness["observer_values"][index]),
            }
        )
    return {
        "input": {
            "type": _record_type(left.inputs),
            "value": deepcopy(witness["input"]),
        },
        "subjects": scenario_subjects,
        "observations": observations,
    }


def _build_claims(
    subjects: tuple[FixtureSubject, ...], witness: dict[str, Any]
) -> list[dict[str, Any]]:
    kind = witness["kind"]
    draft: list[dict[str, Any]] = []
    if kind in _COMPARISON_KINDS:
        draft.extend(_comparison_claims(witness, _build_scenario(subjects, witness)))
        return _claim_records(draft)
    model = _semantic_model(subjects[0])
    if kind == "divergence" or (kind == "regression" and witness.get("behavior_alt") is not None):
        observer_id = _observer_id(model, witness)
        for observation in _build_scenario(subjects, witness)["observations"]:
            draft.append(
                {
                    "subject": observation["subject"],
                    "relation": "observer_value",
                    "observer": observer_id,
                    "expected": observation["value"],
                }
            )
            draft.append(
                {
                    "subject": observation["subject"],
                    "relation": "admitted_by_model",
                    "observer": None,
                    "expected": True,
                }
            )
    elif kind == "totality_hole":
        draft.append(
            {
                "subject": "input",
                "relation": "is_totality_hole",
                "observer": None,
                "expected": True,
            }
        )
        if witness.get("behavior") is not None:
            draft.append(
                {
                    "subject": "behavior",
                    "relation": "admitted_by_model",
                    "observer": None,
                    "expected": False,
                }
            )
    elif kind == "reading_split":
        for reading_id in (witness["reading_a"], witness["reading_b"]):
            draft.append(
                {
                    "subject": f"reading:{reading_id}",
                    "relation": "accepts_behavior",
                    "observer": None,
                    "expected": reading_id == witness["accepted_by"],
                }
            )
    elif kind == "consumer_assumption_violation":
        draft.extend(
            [
                {
                    "subject": "behavior",
                    "relation": "admitted_by_model",
                    "observer": None,
                    "expected": True,
                },
                {
                    "subject": f"assumption:{witness['assumption_id']}",
                    "relation": "holds_for_behavior",
                    "observer": None,
                    "expected": False,
                },
            ]
        )
    elif kind == "assertion_counterexample":
        draft.extend(
            [
                {
                    "subject": "behavior",
                    "relation": "admitted_by_model",
                    "observer": None,
                    "expected": False,
                },
                {
                    "subject": f"assertion:{witness['assertion_id']}",
                    "relation": "holds_for_behavior",
                    "observer": None,
                    "expected": False,
                },
            ]
        )
    else:
        expected = kind == "sanity_admitted" or kind == "regression"
        draft.append(
            {
                "subject": "behavior",
                "relation": "admitted_by_model",
                "observer": None,
                "expected": expected,
            }
        )

    return _claim_records(draft)


def _comparison_claims(witness: dict[str, Any], scenario: dict[str, Any]) -> list[dict[str, Any]]:
    claims: list[dict[str, Any]] = []
    for observation in scenario["observations"]:
        role = observation["subject"]
        claims.extend(
            [
                {
                    "subject": role,
                    "relation": "observer_value",
                    "observer": observation["observer_id"],
                    "expected": observation["value"],
                },
                {
                    "subject": role,
                    "relation": "admitted_by_model",
                    "observer": None,
                    "expected": True,
                },
            ]
        )
    if witness["kind"] != "comparison_overlap":
        source = "left" if witness["kind"] == "comparison_left_only" else "right"
        target = "right" if source == "left" else "left"
        claims.append(
            {
                "subject": target,
                "relation": "admits_observation_equivalent",
                "observer": scenario["observations"][0]["observer_id"],
                "expected": False,
            }
        )
    return claims


def _claim_records(draft: list[dict[str, Any]]) -> list[dict[str, Any]]:
    draft.sort(
        key=lambda claim: (
            str(claim["subject"]),
            str(claim["relation"]),
            canonical_json(claim["observer"]),
            canonical_json(claim["expected"]),
        )
    )
    return [
        {
            "claim_id": sha256_json(claim),
            "subject": claim["subject"],
            "relation": claim["relation"],
            "observer": claim["observer"],
            "expected": claim["expected"],
        }
        for claim in draft
    ]


def _record_type(raw: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "type": "record",
        "fields": {name: raw[name].to_ast_dict() for name in sorted(raw)},
    }


def _observer_id(model: FormalModel, witness: dict[str, Any]) -> str | None:
    if witness["kind"] not in {"divergence", "regression"}:
        return None
    raw_id = witness.get("observer_id")
    if raw_id is not None:
        return str(raw_id)
    if len(model.observers) == 1:
        return model.observers[0].id
    return None


def _load_origin_subjects(
    raw: Mapping[str, Any], base_dir: Path | None
) -> tuple[FixtureSubject, ...]:
    origin = _require_object(raw.get("origin"), "$.origin", "origin must be an object")
    _lineage_from_origin(origin)
    records = origin["subjects"]
    loaded: list[FixtureSubject] = []
    for index, subject in enumerate(records):
        locator = _resolve_local_locator(
            str(subject["locator"]), base_dir or Path.cwd(), f"$.origin.subjects[{index}].locator"
        )
        if subject["schema_version"] == MODEL_SCHEMA_VERSION:
            loaded.append(load_model_file(locator))
        elif subject["schema_version"] == PROBE_SCHEMA_VERSION:
            loaded.append(load_probe_file(locator))
        else:
            raise UnderspecError(
                [
                    Diagnostic(
                        "unsupported_schema_version",
                        f"$.origin.subjects[{index}].schema_version",
                        f"unsupported fixture subject schema {subject['schema_version']!r}",
                    )
                ]
            )
    return tuple(loaded)


def _resolve_local_locator(locator: str, base_dir: Path, path: str = "$.origin.subjects") -> Path:
    parsed = urlsplit(locator)
    if parsed.scheme and parsed.scheme != "file":
        raise UnderspecError(
            [
                Diagnostic(
                    "nonlocal_fixture_locator",
                    path,
                    f"fixture model locator must be local, got {locator!r}",
                )
            ]
        )
    if parsed.scheme == "file":
        if parsed.netloc not in {"", "localhost"}:
            raise UnderspecError(
                [
                    Diagnostic(
                        "nonlocal_fixture_locator",
                        path,
                        f"file locator must target this host, got {locator!r}",
                    )
                ]
            )
        return Path(unquote(parsed.path))
    return base_dir / Path(unquote(locator))


def _require_exact_keys(raw: dict[str, Any], expected: frozenset[str], path: str) -> None:
    missing = sorted(expected - raw.keys())
    unknown = sorted(raw.keys() - expected)
    diagnostics = [
        Diagnostic("missing_field", f"{path}.{field}", f"missing required field {field!r}")
        for field in missing
    ]
    diagnostics.extend(
        Diagnostic("unknown_field", f"{path}.{field}", f"unexpected field {field!r}")
        for field in unknown
    )
    if diagnostics:
        raise UnderspecError(diagnostics)


def _require_object(raw: Any, path: str, message: str) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise UnderspecError([Diagnostic("invalid_schema", path, message)])
    return raw


def _require_nonempty_string(raw: Any, path: str, field: str) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise UnderspecError(
            [Diagnostic("invalid_field", path, f"{field} must be a non-empty string")]
        )
    return raw


def _ensure_json_data(raw: Any, path: str) -> None:
    if raw is None or isinstance(raw, (str, bool, int)):
        return
    if isinstance(raw, float):
        if not math.isfinite(raw):
            raise UnderspecError(
                [Diagnostic("invalid_json_value", path, "non-finite numbers are not allowed")]
            )
        return
    if isinstance(raw, list):
        for idx, item in enumerate(raw):
            _ensure_json_data(item, f"{path}[{idx}]")
        return
    if isinstance(raw, dict) and all(isinstance(key, str) for key in raw):
        for key, value in raw.items():
            _ensure_json_data(value, f"{path}.{key}")
        return
    raise UnderspecError(
        [Diagnostic("invalid_json_value", path, "value must be canonical JSON data")]
    )


def _reject_redacted(raw: Any, path: str) -> None:
    markers = {"<redacted>", "[redacted]", "<hidden>", "[hidden]"}
    if isinstance(raw, str) and raw.strip().lower() in markers:
        raise UnderspecError(
            [
                Diagnostic(
                    "redacted_evidence", path, "display-only redacted evidence is not exportable"
                )
            ]
        )
    if isinstance(raw, list):
        for index, value in enumerate(raw):
            _reject_redacted(value, f"{path}[{index}]")
    elif isinstance(raw, dict):
        for key, value in raw.items():
            if key in {"redacted", "display_only"}:
                raise UnderspecError(
                    [
                        Diagnostic(
                            "redacted_evidence",
                            f"{path}.{key}",
                            "display-only redacted evidence is not exportable",
                        )
                    ]
                )
            _reject_redacted(value, f"{path}.{key}")
