"""Strict validation for external `underspec.adapter-result/v1` records."""

from __future__ import annotations

import json
import math
import re
from collections.abc import Mapping
from copy import deepcopy
from pathlib import Path
from typing import Any

from underspec.errors import Diagnostic, UnderspecError
from underspec.typesys import canonical_json

ADAPTER_RESULT_SCHEMA_VERSION = "underspec.adapter-result/v1"

_RESULT_KEYS = frozenset(
    {
        "schema_version",
        "fixture_id",
        "adapter",
        "observations",
        "claim_results",
        "diagnostics",
    }
)
_ADAPTER_KEYS = frozenset({"name", "version"})
_OBSERVATION_KEYS = frozenset({"subject", "observer_id", "value"})
_CLAIM_RESULT_KEYS = frozenset({"claim_id", "status"})
_DIAGNOSTIC_KEYS = frozenset({"code", "path", "message", "clause_ids"})
_CLAIM_STATUSES = frozenset({"pass", "fail", "not_evaluable"})
_REDACTED_MARKERS = frozenset({"<redacted>", "[redacted]", "<hidden>", "[hidden]"})
_FIXTURE_ID_RE = re.compile(r"^sha256:[0-9a-f]{64}$")


def validate_adapter_result(raw: Any, *, fixture: Mapping[str, Any]) -> dict[str, Any]:
    """Validate adapter output without importing or invoking the named adapter."""
    result = _require_object(raw, "$", "adapter result must be a JSON object")
    _require_exact_keys(result, _RESULT_KEYS, "$")
    _ensure_json_data(result, "$")
    _reject_redacted(result, "$")
    if result.get("schema_version") != ADAPTER_RESULT_SCHEMA_VERSION:
        raise UnderspecError(
            [
                Diagnostic(
                    "unsupported_schema_version",
                    "$.schema_version",
                    f"expected {ADAPTER_RESULT_SCHEMA_VERSION!r}",
                )
            ]
        )

    expected_fixture_id = fixture.get("fixture_id")
    if not isinstance(expected_fixture_id, str) or not expected_fixture_id.strip():
        raise UnderspecError(
            [
                Diagnostic(
                    "invalid_fixture",
                    "$.fixture.fixture_id",
                    "fixture must have a non-empty fixture_id",
                )
            ]
        )
    fixture_id = result.get("fixture_id")
    if not isinstance(fixture_id, str) or not _FIXTURE_ID_RE.fullmatch(fixture_id):
        raise UnderspecError(
            [
                Diagnostic(
                    "invalid_fixture_id",
                    "$.fixture_id",
                    "fixture_id must be a sha256 digest",
                )
            ]
        )
    if fixture_id != expected_fixture_id:
        raise UnderspecError(
            [
                Diagnostic(
                    "stale_fixture",
                    "$.fixture_id",
                    "adapter result does not target the supplied fixture",
                )
            ]
        )

    adapter = _require_object(
        result.get("adapter"), "$.adapter", "adapter identity must be an object"
    )
    _require_exact_keys(adapter, _ADAPTER_KEYS, "$.adapter")
    _require_string(adapter.get("name"), "$.adapter.name", "adapter name")
    _require_string(adapter.get("version"), "$.adapter.version", "adapter version")

    scenario = fixture.get("scenario")
    claims = fixture.get("claims")
    if not isinstance(scenario, dict) or not isinstance(claims, list):
        raise UnderspecError(
            [Diagnostic("invalid_fixture", "$.fixture", "fixture lacks scenario or claims")]
        )
    _validate_observations(result.get("observations"), fixture)
    _validate_claim_results(result.get("claim_results"), claims)
    _validate_diagnostics(result.get("diagnostics"))
    return deepcopy(result)


def load_adapter_result_file(path: Path, *, fixture: Mapping[str, Any]) -> dict[str, Any]:
    """Load and strictly validate an adapter result."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise UnderspecError(
            [Diagnostic("file_error", "$", f"cannot read adapter result {path}: {exc}")]
        ) from exc
    except json.JSONDecodeError as exc:
        raise UnderspecError(
            [
                Diagnostic(
                    "json_error",
                    "$",
                    f"invalid adapter result JSON: {exc.msg} (line {exc.lineno})",
                )
            ]
        ) from exc
    return validate_adapter_result(raw, fixture=fixture)


def canonical_adapter_result_json(result: Mapping[str, Any]) -> str:
    """Serialize an adapter result using Underspec's canonical JSON rules."""
    return canonical_json(dict(result))


def _validate_observations(raw: Any, fixture: Mapping[str, Any]) -> None:
    if not isinstance(raw, list):
        raise UnderspecError(
            [Diagnostic("invalid_adapter_result", "$.observations", "observations must be a list")]
        )
    scenario = fixture.get("scenario")
    if not isinstance(scenario, dict):
        raise UnderspecError(
            [Diagnostic("invalid_fixture", "$.fixture.scenario", "scenario must be an object")]
        )
    scenario_subjects = scenario.get("subjects")
    if not isinstance(scenario_subjects, list):
        raise UnderspecError(
            [Diagnostic("invalid_fixture", "$.scenario.subjects", "subjects must be a list")]
        )
    known_subjects = {
        item.get("id")
        for item in scenario_subjects
        if isinstance(item, dict) and isinstance(item.get("id"), str)
    }
    known_subjects.add("input")
    origin = fixture.get("origin")
    if isinstance(origin, dict) and isinstance(origin.get("subjects"), list):
        known_subjects.update(
            item["role"]
            for item in origin["subjects"]
            if isinstance(item, dict) and isinstance(item.get("role"), str)
        )
    seen: set[tuple[str, str | None]] = set()
    for index, item in enumerate(raw):
        path = f"$.observations[{index}]"
        observation = _require_object(item, path, "observation must be an object")
        _require_exact_keys(observation, _OBSERVATION_KEYS, path)
        subject = _require_string(observation.get("subject"), f"{path}.subject", "subject")
        if subject not in known_subjects:
            raise UnderspecError(
                [
                    Diagnostic(
                        "unknown_observation_subject",
                        f"{path}.subject",
                        f"subject {subject!r} is not present in the fixture scenario",
                    )
                ]
            )
        observer_id = observation.get("observer_id")
        if observer_id is not None:
            _require_string(observer_id, f"{path}.observer_id", "observer_id")
        key = (subject, observer_id)
        if key in seen:
            raise UnderspecError(
                [
                    Diagnostic(
                        "duplicate_observation",
                        path,
                        "each subject/Observer pair may be observed once",
                    )
                ]
            )
        seen.add(key)


def _validate_claim_results(raw: Any, fixture_claims: list[Any]) -> None:
    if not isinstance(raw, list):
        raise UnderspecError(
            [
                Diagnostic(
                    "invalid_adapter_result",
                    "$.claim_results",
                    "claim_results must be a list",
                )
            ]
        )
    expected = set()
    for index, claim in enumerate(fixture_claims):
        if not isinstance(claim, dict) or not isinstance(claim.get("claim_id"), str):
            raise UnderspecError(
                [
                    Diagnostic(
                        "invalid_fixture",
                        f"$.claims[{index}].claim_id",
                        "fixture claim is malformed",
                    )
                ]
            )
        expected.add(claim["claim_id"])

    actual: set[str] = set()
    for index, item in enumerate(raw):
        path = f"$.claim_results[{index}]"
        claim_result = _require_object(item, path, "claim result must be an object")
        _require_exact_keys(claim_result, _CLAIM_RESULT_KEYS, path)
        claim_id = _require_string(claim_result.get("claim_id"), f"{path}.claim_id", "claim_id")
        if claim_id in actual:
            raise UnderspecError(
                [Diagnostic("duplicate_claim_result", path, f"duplicate claim {claim_id!r}")]
            )
        status = claim_result.get("status")
        if status not in _CLAIM_STATUSES:
            raise UnderspecError(
                [
                    Diagnostic(
                        "invalid_claim_status",
                        f"{path}.status",
                        f"status must be one of {sorted(_CLAIM_STATUSES)}",
                    )
                ]
            )
        actual.add(claim_id)
    if actual != expected:
        missing = sorted(expected - actual)
        unknown = sorted(actual - expected)
        raise UnderspecError(
            [
                Diagnostic(
                    "stale_claim_results",
                    "$.claim_results",
                    "claim results do not match fixture claims: "
                    f"missing={missing}, unknown={unknown}",
                )
            ]
        )


def _validate_diagnostics(raw: Any) -> None:
    if not isinstance(raw, list):
        raise UnderspecError(
            [Diagnostic("invalid_adapter_result", "$.diagnostics", "diagnostics must be a list")]
        )
    for index, item in enumerate(raw):
        path = f"$.diagnostics[{index}]"
        diagnostic = _require_object(item, path, "diagnostic must be an object")
        _require_exact_keys(diagnostic, _DIAGNOSTIC_KEYS, path)
        for field in ("code", "path", "message"):
            _require_string(diagnostic.get(field), f"{path}.{field}", field)
        clause_ids = diagnostic.get("clause_ids")
        if not isinstance(clause_ids, list) or any(
            not isinstance(item, str) for item in clause_ids
        ):
            raise UnderspecError(
                [
                    Diagnostic(
                        "invalid_adapter_result",
                        f"{path}.clause_ids",
                        "clause_ids must be a list of strings",
                    )
                ]
            )


def _require_exact_keys(raw: dict[str, Any], expected: frozenset[str], path: str) -> None:
    missing = sorted(expected - raw.keys())
    unknown = sorted(raw.keys() - expected)
    diagnostics = [
        Diagnostic("missing_field", f"{path}.{field}", f"missing required field {field!r}")
        for field in missing
    ] + [
        Diagnostic("unknown_field", f"{path}.{field}", f"unexpected field {field!r}")
        for field in unknown
    ]
    if diagnostics:
        raise UnderspecError(diagnostics)


def _require_object(raw: Any, path: str, message: str) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise UnderspecError([Diagnostic("invalid_schema", path, message)])
    return raw


def _require_string(raw: Any, path: str, field: str) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise UnderspecError(
            [Diagnostic("invalid_field", path, f"{field} must be a non-empty string")]
        )
    return raw


def _ensure_json_data(raw: Any, path: str) -> None:
    if raw is None or isinstance(raw, (str, bool, int)):
        return
    if isinstance(raw, float):
        if math.isfinite(raw):
            return
        raise UnderspecError(
            [Diagnostic("invalid_json_value", path, "non-finite numbers are not allowed")]
        )
    if isinstance(raw, list):
        for index, value in enumerate(raw):
            _ensure_json_data(value, f"{path}[{index}]")
        return
    if isinstance(raw, dict) and all(isinstance(key, str) for key in raw):
        for key, value in raw.items():
            _ensure_json_data(value, f"{path}.{key}")
        return
    raise UnderspecError(
        [Diagnostic("invalid_json_value", path, "value must be canonical JSON data")]
    )


def _reject_redacted(raw: Any, path: str) -> None:
    if isinstance(raw, str) and raw.strip().lower() in _REDACTED_MARKERS:
        raise UnderspecError(
            [Diagnostic("redacted_evidence", path, "redacted adapter observations are invalid")]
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
                            "display-only adapter output is invalid",
                        )
                    ]
                )
            _reject_redacted(value, f"{path}.{key}")
