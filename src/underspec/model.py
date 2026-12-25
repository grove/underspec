"""`underspec.model/v1` envelope validation, Coverage Ledger, and dual SHA-256 digests."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from underspec import MODEL_SCHEMA_VERSION
from underspec.errors import Diagnostic, UnderspecError
from underspec.expr import parse_and_typecheck
from underspec.typesys import (
    EnumType,
    RecordType,
    TypeDef,
    is_strict_int,
    parse_type_def,
    sha256_json,
)

_MODEL_ID_RE = re.compile(r"^[a-zA-Z0-9_-]+$")
_TOP_LEVEL_KEYS = frozenset(
    {
        "schema_version",
        "id",
        "title",
        "source_file",
        "clauses",
        "types",
        "inputs",
        "behavior",
        "domain_constraints",
        "assumptions",
        "obligations",
        "competing_readings",
        "permitted_variations",
        "observers",
        "consumer_assumptions",
        "coverage",
    }
)
_OVERRIDE_STATUSES = frozenset({"abstracted", "unmodeled_unsupported", "non_normative"})


@dataclass(frozen=True, slots=True)
class Clause:
    id: str
    text: str
    file: str | None
    line_start: int | None
    line_end: int | None
    sha256: str | None

    def to_digest_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "text": self.text,
            "file": self.file,
            "line_start": self.line_start,
            "line_end": self.line_end,
            "sha256": self.sha256,
        }


@dataclass(frozen=True, slots=True)
class ProvenancedExpr:
    id: str
    source_clauses: tuple[str, ...]
    expr: str
    ast: dict[str, Any]
    note: str | None = None


@dataclass(frozen=True, slots=True)
class Reading:
    id: str
    expr: str
    ast: dict[str, Any]
    note: str | None = None


@dataclass(frozen=True, slots=True)
class CompetingGroup:
    id: str
    source_clauses: tuple[str, ...]
    readings: tuple[Reading, ...]


@dataclass(frozen=True, slots=True)
class PermittedVariation:
    id: str
    source_clauses: tuple[str, ...]
    scope_kind: str  # "fields" | "observer" | "expr"
    scope_ast: dict[str, Any]
    note: str | None = None


@dataclass(frozen=True, slots=True)
class Observer:
    id: str
    consumer: str
    expr: str
    ast: dict[str, Any]
    source_clauses: tuple[str, ...] = ()
    is_default: bool = False


@dataclass(frozen=True, slots=True)
class ConsumerAssumption:
    id: str
    consumer: str
    expr: str
    ast: dict[str, Any]
    source_clauses: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class CoverageOverride:
    clause_id: str
    status: str  # "abstracted" | "unmodeled_unsupported" | "non_normative"
    reason: str


@dataclass(frozen=True, slots=True)
class FormalModel:
    schema_version: str
    id: str
    title: str
    source_file: str | None
    clauses: tuple[Clause, ...]
    types: dict[str, TypeDef]
    inputs: dict[str, TypeDef]
    behavior: dict[str, TypeDef]
    domain_constraints: tuple[ProvenancedExpr, ...]
    assumptions: tuple[ProvenancedExpr, ...]
    obligations: tuple[ProvenancedExpr, ...]
    competing_readings: tuple[CompetingGroup, ...]
    permitted_variations: tuple[PermittedVariation, ...]
    observers: tuple[Observer, ...]
    consumer_assumptions: tuple[ConsumerAssumption, ...]
    coverage_overrides: tuple[CoverageOverride, ...]
    coverage_ledger: dict[str, str]
    coverage_summary: dict[str, int]
    model_ast_digest: str
    source_clauses_digest: str

    @property
    def full_spec_clean_eligible(self) -> bool:
        return (
            self.coverage_summary["competing_readings"] == 0
            and self.coverage_summary["abstracted"] == 0
            and self.coverage_summary["unmodeled_unsupported"] == 0
        )


def load_model_file(path: Path) -> FormalModel:
    """Read, parse, and validate a `underspec.model/v1` JSON file."""
    try:
        raw_text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise UnderspecError(
            [Diagnostic("file_error", "$", f"cannot read model file: {exc}")]
        ) from exc
    try:
        raw = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise UnderspecError(
            [Diagnostic("json_error", "$", f"invalid JSON: {exc.msg} (line {exc.lineno})")]
        ) from exc
    return validate_model(raw)


def validate_model(raw: Any) -> FormalModel:
    """Validate a decoded JSON object against `underspec.model/v1`."""
    diagnostics: list[Diagnostic] = []
    if not isinstance(raw, dict):
        raise UnderspecError([Diagnostic("invalid_schema", "$", "model must be a JSON object")])

    for key in sorted(raw):
        if key not in _TOP_LEVEL_KEYS:
            diagnostics.append(
                Diagnostic("unknown_field", f"$.{key}", f"unexpected top-level field {key!r}")
            )

    schema_version = raw.get("schema_version")
    if schema_version != MODEL_SCHEMA_VERSION:
        diagnostics.append(
            Diagnostic(
                "unsupported_schema_version",
                "$.schema_version",
                f"expected schema_version {MODEL_SCHEMA_VERSION!r}, got {schema_version!r}",
            )
        )

    model_id = raw.get("id")
    if not isinstance(model_id, str) or not _MODEL_ID_RE.match(model_id):
        diagnostics.append(
            Diagnostic(
                "invalid_id",
                "$.id",
                "id must be a non-empty string matching [a-zA-Z0-9_-]+",
            )
        )
        model_id = ""

    title = raw.get("title")
    if not isinstance(title, str) or not title.strip():
        diagnostics.append(
            Diagnostic("invalid_field", "$.title", "title must be a non-empty string")
        )
        title = ""

    source_file = raw.get("source_file")
    if source_file is not None and (not isinstance(source_file, str) or not source_file.strip()):
        diagnostics.append(
            Diagnostic(
                "invalid_field",
                "$.source_file",
                "source_file must be a non-empty string when present",
            )
        )
        source_file = None

    clauses, clause_ids = _parse_clauses(raw.get("clauses"), source_file, diagnostics)
    named_types = _parse_named_types(raw.get("types"), diagnostics)
    inputs = _parse_var_map(raw.get("inputs"), "$.inputs", named_types, diagnostics)
    behavior = _parse_var_map(raw.get("behavior"), "$.behavior", named_types, diagnostics)

    # Reject empty required sections cleanly.
    if not inputs and "inputs" not in raw:
        diagnostics.append(Diagnostic("missing_field", "$.inputs", "inputs is required"))
    if not behavior and "behavior" not in raw:
        diagnostics.append(Diagnostic("missing_field", "$.behavior", "behavior is required"))

    domain_constraints = _parse_provenanced_expr_list(
        raw.get("domain_constraints"),
        "$.domain_constraints",
        required=False,
        allow_behavior=False,
        clause_ids=clause_ids,
        inputs=inputs,
        behavior=behavior,
        diagnostics=diagnostics,
    )
    assumptions = _parse_provenanced_expr_list(
        raw.get("assumptions"),
        "$.assumptions",
        required=False,
        allow_behavior=True,
        clause_ids=clause_ids,
        inputs=inputs,
        behavior=behavior,
        diagnostics=diagnostics,
    )
    obligations = _parse_provenanced_expr_list(
        raw.get("obligations"),
        "$.obligations",
        required=True,
        allow_behavior=True,
        clause_ids=clause_ids,
        inputs=inputs,
        behavior=behavior,
        diagnostics=diagnostics,
    )
    competing_readings = _parse_competing_readings(
        raw.get("competing_readings"), clause_ids, inputs, behavior, diagnostics
    )
    observers = _parse_observers(raw.get("observers"), clause_ids, inputs, behavior, diagnostics)
    observer_ids = {obs.id for obs in observers}
    permitted_variations = _parse_permitted_variations(
        raw.get("permitted_variations"),
        clause_ids,
        inputs,
        behavior,
        observer_ids,
        diagnostics,
    )
    consumer_assumptions = _parse_consumer_assumptions(
        raw.get("consumer_assumptions"), clause_ids, inputs, behavior, diagnostics
    )
    coverage_overrides = _parse_coverage_overrides(raw.get("coverage"), clause_ids, diagnostics)

    coverage_ledger, coverage_summary = _derive_coverage_ledger(
        clauses=clauses,
        domain_constraints=domain_constraints,
        assumptions=assumptions,
        obligations=obligations,
        competing_readings=competing_readings,
        permitted_variations=permitted_variations,
        observers=observers,
        coverage_overrides=coverage_overrides,
        diagnostics=diagnostics,
    )

    if diagnostics:
        raise UnderspecError(diagnostics)

    model_ast_digest = _compute_model_ast_digest(
        schema_version=MODEL_SCHEMA_VERSION,
        model_id=model_id,
        types=named_types,
        inputs=inputs,
        behavior=behavior,
        domain_constraints=domain_constraints,
        assumptions=assumptions,
        obligations=obligations,
        competing_readings=competing_readings,
        permitted_variations=permitted_variations,
        observers=observers,
        consumer_assumptions=consumer_assumptions,
        coverage_ledger=coverage_ledger,
    )
    source_clauses_digest = sha256_json(
        {
            "source_file": source_file,
            "clauses": [c.to_digest_dict() for c in sorted(clauses, key=lambda c: c.id)],
        }
    )

    return FormalModel(
        schema_version=MODEL_SCHEMA_VERSION,
        id=model_id,
        title=title,
        source_file=source_file,
        clauses=tuple(clauses),
        types=named_types,
        inputs=inputs,
        behavior=behavior,
        domain_constraints=tuple(domain_constraints),
        assumptions=tuple(assumptions),
        obligations=tuple(obligations),
        competing_readings=tuple(competing_readings),
        permitted_variations=tuple(permitted_variations),
        observers=tuple(observers),
        consumer_assumptions=tuple(consumer_assumptions),
        coverage_overrides=tuple(coverage_overrides),
        coverage_ledger=coverage_ledger,
        coverage_summary=coverage_summary,
        model_ast_digest=model_ast_digest,
        source_clauses_digest=source_clauses_digest,
    )


# ---------------------------------------------------------------------------
# Section parsers
# ---------------------------------------------------------------------------


def _parse_clauses(
    raw: Any, source_file: str | None, diagnostics: list[Diagnostic]
) -> tuple[list[Clause], set[str]]:
    if not isinstance(raw, list) or not raw:
        diagnostics.append(
            Diagnostic("missing_clauses", "$.clauses", "clauses must be a non-empty list")
        )
        return [], set()

    clauses: list[Clause] = []
    seen: set[str] = set()
    for idx, entry in enumerate(raw):
        path = f"$.clauses[{idx}]"
        if not isinstance(entry, dict):
            diagnostics.append(Diagnostic("invalid_clause", path, "clause must be an object"))
            continue
        _check_keys(
            entry, {"id", "text", "file", "line_start", "line_end", "sha256"}, path, diagnostics
        )
        cid = entry.get("id")
        text = entry.get("text")
        if not isinstance(cid, str) or not cid.strip():
            diagnostics.append(
                Diagnostic("invalid_clause", f"{path}.id", "clause id must be a non-empty string")
            )
            continue
        if cid in seen:
            diagnostics.append(
                Diagnostic("duplicate_id", f"{path}.id", f"duplicate clause id {cid!r}", (cid,))
            )
            continue
        seen.add(cid)
        if not isinstance(text, str) or not text.strip():
            diagnostics.append(
                Diagnostic(
                    "invalid_clause",
                    f"{path}.text",
                    "clause text must be a non-empty string",
                    (cid,),
                )
            )
            continue

        cfile = entry.get("file")
        lstart = entry.get("line_start")
        lend = entry.get("line_end")
        csha = entry.get("sha256")
        if source_file is not None:
            if not isinstance(cfile, str) or not cfile.strip():
                diagnostics.append(
                    Diagnostic(
                        "missing_field",
                        f"{path}.file",
                        "file is required when source_file is set",
                        (cid,),
                    )
                )
            if not is_strict_int(lstart) or lstart < 1:
                diagnostics.append(
                    Diagnostic(
                        "invalid_field",
                        f"{path}.line_start",
                        "line_start must be an integer >= 1 when source_file is set",
                        (cid,),
                    )
                )
            if not is_strict_int(lend) or lend < 1:
                diagnostics.append(
                    Diagnostic(
                        "invalid_field",
                        f"{path}.line_end",
                        "line_end must be an integer >= 1 when source_file is set",
                        (cid,),
                    )
                )
            elif is_strict_int(lstart) and lend < lstart:
                diagnostics.append(
                    Diagnostic(
                        "invalid_field",
                        f"{path}.line_end",
                        "line_end must be >= line_start",
                        (cid,),
                    )
                )
            if not isinstance(csha, str) or not csha.strip():
                diagnostics.append(
                    Diagnostic(
                        "missing_field",
                        f"{path}.sha256",
                        "sha256 is required when source_file is set",
                        (cid,),
                    )
                )
        else:
            if cfile is not None and (not isinstance(cfile, str) or not cfile.strip()):
                diagnostics.append(
                    Diagnostic(
                        "invalid_field", f"{path}.file", "file must be a non-empty string", (cid,)
                    )
                )
            if lstart is not None and (not is_strict_int(lstart) or lstart < 1):
                diagnostics.append(
                    Diagnostic(
                        "invalid_field",
                        f"{path}.line_start",
                        "line_start must be an integer >= 1",
                        (cid,),
                    )
                )
            if lend is not None and (not is_strict_int(lend) or lend < 1):
                diagnostics.append(
                    Diagnostic(
                        "invalid_field",
                        f"{path}.line_end",
                        "line_end must be an integer >= 1",
                        (cid,),
                    )
                )
            if is_strict_int(lstart) and is_strict_int(lend) and lend < lstart:
                diagnostics.append(
                    Diagnostic(
                        "invalid_field",
                        f"{path}.line_end",
                        "line_end must be >= line_start",
                        (cid,),
                    )
                )
            if csha is not None and (not isinstance(csha, str) or not csha.strip()):
                diagnostics.append(
                    Diagnostic(
                        "invalid_field",
                        f"{path}.sha256",
                        "sha256 must be a non-empty string",
                        (cid,),
                    )
                )

        clauses.append(
            Clause(
                id=cid,
                text=text,
                file=cfile if isinstance(cfile, str) else None,
                line_start=lstart if is_strict_int(lstart) else None,
                line_end=lend if is_strict_int(lend) else None,
                sha256=csha if isinstance(csha, str) else None,
            )
        )
    return clauses, seen


def _parse_named_types(raw: Any, diagnostics: list[Diagnostic]) -> dict[str, TypeDef]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        diagnostics.append(Diagnostic("invalid_type", "$.types", "types must be an object"))
        return {}
    named: dict[str, TypeDef] = {}
    for name in sorted(raw):
        if name in named:
            continue
        parsed = parse_type_def(
            raw[name],
            f"$.types.{name}",
            named,
            diagnostics,
            allow_refs=True,
            resolving={name},
            raw_named_defs=raw,
        )
        if parsed is not None:
            named[name] = parsed
    return named


def _parse_var_map(
    raw: Any, path: str, named_types: dict[str, TypeDef], diagnostics: list[Diagnostic]
) -> dict[str, TypeDef]:
    if raw is None:
        return {}
    if not isinstance(raw, dict) or not raw:
        diagnostics.append(
            Diagnostic(
                "invalid_field", path, f"{path} must be a non-empty object of variable types"
            )
        )
        return {}
    result: dict[str, TypeDef] = {}
    for name in sorted(raw):
        if (
            not name
            or not (name[0].isalpha() or name[0] == "_")
            or not all(ch.isalnum() or ch == "_" for ch in name)
        ):
            diagnostics.append(
                Diagnostic(
                    "invalid_identifier", f"{path}.{name}", f"invalid variable name {name!r}"
                )
            )
            continue
        parsed = parse_type_def(raw[name], f"{path}.{name}", named_types, diagnostics)
        if parsed is not None:
            result[name] = parsed
    return result


def _parse_source_clauses(
    raw: Any, path: str, clause_ids: set[str], diagnostics: list[Diagnostic], *, required: bool
) -> tuple[str, ...]:
    if raw is None:
        if required:
            diagnostics.append(
                Diagnostic(
                    "missing_provenance", path, "source_clauses is required and must be non-empty"
                )
            )
        return ()
    if not isinstance(raw, list) or not all(isinstance(c, str) and c for c in raw):
        diagnostics.append(
            Diagnostic(
                "invalid_provenance", path, "source_clauses must be a list of clause id strings"
            )
        )
        return ()
    if required and not raw:
        diagnostics.append(
            Diagnostic("orphan_constraint", path, "source_clauses must be non-empty")
        )
        return ()
    unknown = [cid for cid in raw if cid not in clause_ids]
    if unknown:
        diagnostics.append(
            Diagnostic(
                "unknown_clause",
                path,
                f"source_clauses references unknown clause(s): {', '.join(unknown)}",
                tuple(unknown),
            )
        )
    return tuple(dict.fromkeys(raw))


def _parse_provenanced_expr_list(
    raw: Any,
    path: str,
    *,
    required: bool,
    allow_behavior: bool,
    clause_ids: set[str],
    inputs: dict[str, TypeDef],
    behavior: dict[str, TypeDef],
    diagnostics: list[Diagnostic],
) -> list[ProvenancedExpr]:
    if raw is None:
        if required:
            diagnostics.append(
                Diagnostic(
                    "missing_field", path, f"{path} is required and must be a non-empty list"
                )
            )
        return []
    if not isinstance(raw, list):
        diagnostics.append(Diagnostic("invalid_field", path, f"{path} must be a list"))
        return []
    if required and not raw:
        diagnostics.append(Diagnostic("missing_field", path, f"{path} must be non-empty"))
        return []

    items: list[ProvenancedExpr] = []
    seen: set[str] = set()
    for idx, entry in enumerate(raw):
        epath = f"{path}[{idx}]"
        if not isinstance(entry, dict):
            diagnostics.append(
                Diagnostic(
                    "invalid_provenanced_expr",
                    epath,
                    (
                        "entry must be an object with id, source_clauses, and expr "
                        "(bare strings are forbidden)"
                    ),
                )
            )
            continue
        _check_keys(entry, {"id", "source_clauses", "expr", "note"}, epath, diagnostics)
        eid = entry.get("id")
        if not isinstance(eid, str) or not eid.strip():
            diagnostics.append(
                Diagnostic("invalid_id", f"{epath}.id", "id must be a non-empty string")
            )
            continue
        if eid in seen:
            diagnostics.append(Diagnostic("duplicate_id", f"{epath}.id", f"duplicate id {eid!r}"))
            continue
        seen.add(eid)
        sc = _parse_source_clauses(
            entry.get("source_clauses"),
            f"{epath}.source_clauses",
            clause_ids,
            diagnostics,
            required=True,
        )
        note = entry.get("note")
        if note is not None and not isinstance(note, str):
            diagnostics.append(
                Diagnostic("invalid_field", f"{epath}.note", "note must be a string")
            )
            note = None
        checked = parse_and_typecheck(
            entry.get("expr"),
            path=f"{epath}.expr",
            inputs=inputs,
            behavior=behavior,
            allow_behavior=allow_behavior,
            require_bool=True,
            diagnostics=diagnostics,
            clause_ids=sc,
        )
        if checked is not None and isinstance(entry.get("expr"), str):
            items.append(
                ProvenancedExpr(
                    id=eid, source_clauses=sc, expr=entry["expr"], ast=checked.ast, note=note
                )
            )
    return items


def _parse_competing_readings(
    raw: Any,
    clause_ids: set[str],
    inputs: dict[str, TypeDef],
    behavior: dict[str, TypeDef],
    diagnostics: list[Diagnostic],
) -> list[CompetingGroup]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        diagnostics.append(
            Diagnostic("invalid_field", "$.competing_readings", "competing_readings must be a list")
        )
        return []
    groups: list[CompetingGroup] = []
    seen_groups: set[str] = set()
    for idx, entry in enumerate(raw):
        gpath = f"$.competing_readings[{idx}]"
        if not isinstance(entry, dict):
            diagnostics.append(
                Diagnostic("invalid_field", gpath, "competing reading group must be an object")
            )
            continue
        _check_keys(entry, {"id", "source_clauses", "readings"}, gpath, diagnostics)
        gid = entry.get("id")
        if not isinstance(gid, str) or not gid.strip():
            diagnostics.append(
                Diagnostic("invalid_id", f"{gpath}.id", "group id must be a non-empty string")
            )
            continue
        if gid in seen_groups:
            diagnostics.append(
                Diagnostic("duplicate_id", f"{gpath}.id", f"duplicate group id {gid!r}")
            )
            continue
        seen_groups.add(gid)
        sc = _parse_source_clauses(
            entry.get("source_clauses"),
            f"{gpath}.source_clauses",
            clause_ids,
            diagnostics,
            required=True,
        )
        readings_raw = entry.get("readings")
        if not isinstance(readings_raw, list) or len(readings_raw) < 2:
            diagnostics.append(
                Diagnostic(
                    "invalid_competing_group",
                    f"{gpath}.readings",
                    "each competing_readings group must have at least 2 readings",
                    sc,
                )
            )
            continue
        readings: list[Reading] = []
        seen_rids: set[str] = set()
        seen_asts: set[str] = set()
        for ridx, rraw in enumerate(readings_raw):
            rpath = f"{gpath}.readings[{ridx}]"
            if not isinstance(rraw, dict):
                diagnostics.append(
                    Diagnostic("invalid_field", rpath, "reading must be an object", sc)
                )
                continue
            _check_keys(rraw, {"id", "expr", "note"}, rpath, diagnostics)
            rid = rraw.get("id")
            if not isinstance(rid, str) or not rid.strip():
                diagnostics.append(
                    Diagnostic(
                        "invalid_id", f"{rpath}.id", "reading id must be a non-empty string", sc
                    )
                )
                continue
            if rid in seen_rids:
                diagnostics.append(
                    Diagnostic("duplicate_id", f"{rpath}.id", f"duplicate reading id {rid!r}", sc)
                )
                continue
            seen_rids.add(rid)
            note = rraw.get("note")
            if note is not None and not isinstance(note, str):
                diagnostics.append(
                    Diagnostic("invalid_field", f"{rpath}.note", "note must be a string", sc)
                )
                note = None
            checked = parse_and_typecheck(
                rraw.get("expr"),
                path=f"{rpath}.expr",
                inputs=inputs,
                behavior=behavior,
                allow_behavior=True,
                require_bool=True,
                diagnostics=diagnostics,
                clause_ids=sc,
            )
            if checked is not None and isinstance(rraw.get("expr"), str):
                ast_hash = sha256_json(checked.ast)
                if ast_hash in seen_asts:
                    diagnostics.append(
                        Diagnostic(
                            "duplicate_reading_expr",
                            f"{rpath}.expr",
                            f"reading {rid!r} duplicates another reading AST in group {gid!r}",
                            sc,
                        )
                    )
                    continue
                seen_asts.add(ast_hash)
                readings.append(Reading(id=rid, expr=rraw["expr"], ast=checked.ast, note=note))
        if len(readings) >= 2:
            groups.append(CompetingGroup(id=gid, source_clauses=sc, readings=tuple(readings)))
    return groups


def _parse_observers(
    raw: Any,
    clause_ids: set[str],
    inputs: dict[str, TypeDef],
    behavior: dict[str, TypeDef],
    diagnostics: list[Diagnostic],
) -> list[Observer]:
    if raw is None or (isinstance(raw, list) and len(raw) == 0):
        b_rec = RecordType(tuple(sorted(behavior.items())), nominal_id="root.b")
        return [
            Observer(
                id="default_identity",
                consumer="Default full-output identity observer",
                expr="b",
                ast={"op": "var", "type": b_rec.to_ast_dict(), "name": "b"},
                source_clauses=(),
                is_default=True,
            )
        ]
    if not isinstance(raw, list):
        diagnostics.append(Diagnostic("invalid_field", "$.observers", "observers must be a list"))
        return []

    observers: list[Observer] = []
    seen: set[str] = set()
    for idx, entry in enumerate(raw):
        opath = f"$.observers[{idx}]"
        if not isinstance(entry, dict):
            diagnostics.append(Diagnostic("invalid_field", opath, "observer must be an object"))
            continue
        _check_keys(entry, {"id", "consumer", "expr", "source_clauses"}, opath, diagnostics)
        oid = entry.get("id")
        if not isinstance(oid, str) or not oid.strip():
            diagnostics.append(
                Diagnostic("invalid_id", f"{opath}.id", "observer id must be a non-empty string")
            )
            continue
        if oid in seen:
            diagnostics.append(
                Diagnostic("duplicate_id", f"{opath}.id", f"duplicate observer id {oid!r}")
            )
            continue
        seen.add(oid)
        consumer = entry.get("consumer")
        if not isinstance(consumer, str) or not consumer.strip():
            diagnostics.append(
                Diagnostic(
                    "invalid_field", f"{opath}.consumer", "consumer must be a non-empty string"
                )
            )
            continue
        sc = _parse_source_clauses(
            entry.get("source_clauses"),
            f"{opath}.source_clauses",
            clause_ids,
            diagnostics,
            required=False,
        )
        checked = parse_and_typecheck(
            entry.get("expr"),
            path=f"{opath}.expr",
            inputs=inputs,
            behavior=behavior,
            allow_behavior=True,
            require_bool=False,
            diagnostics=diagnostics,
            clause_ids=sc,
        )
        if checked is not None and isinstance(entry.get("expr"), str):
            observers.append(
                Observer(
                    id=oid,
                    consumer=consumer,
                    expr=entry["expr"],
                    ast=checked.ast,
                    source_clauses=sc,
                )
            )
    return observers


def _parse_permitted_variations(
    raw: Any,
    clause_ids: set[str],
    inputs: dict[str, TypeDef],
    behavior: dict[str, TypeDef],
    observer_ids: set[str],
    diagnostics: list[Diagnostic],
) -> list[PermittedVariation]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        diagnostics.append(
            Diagnostic(
                "invalid_field", "$.permitted_variations", "permitted_variations must be a list"
            )
        )
        return []

    items: list[PermittedVariation] = []
    seen: set[str] = set()
    for idx, entry in enumerate(raw):
        vpath = f"$.permitted_variations[{idx}]"
        if not isinstance(entry, dict):
            diagnostics.append(
                Diagnostic("invalid_field", vpath, "permitted_variation must be an object")
            )
            continue
        _check_keys(entry, {"id", "source_clauses", "scope", "note"}, vpath, diagnostics)
        vid = entry.get("id")
        if not isinstance(vid, str) or not vid.strip():
            diagnostics.append(
                Diagnostic("invalid_id", f"{vpath}.id", "id must be a non-empty string")
            )
            continue
        if vid in seen:
            diagnostics.append(Diagnostic("duplicate_id", f"{vpath}.id", f"duplicate id {vid!r}"))
            continue
        seen.add(vid)
        sc = _parse_source_clauses(
            entry.get("source_clauses"),
            f"{vpath}.source_clauses",
            clause_ids,
            diagnostics,
            required=True,
        )
        note = entry.get("note")
        if note is not None and not isinstance(note, str):
            diagnostics.append(
                Diagnostic("invalid_field", f"{vpath}.note", "note must be a string")
            )
            note = None
        scope = entry.get("scope")
        spath = f"{vpath}.scope"
        if not isinstance(scope, dict):
            diagnostics.append(Diagnostic("invalid_scope", spath, "scope must be an object", sc))
            continue
        kind = scope.get("kind")
        when_ast: dict[str, Any] | None = None
        if "when" in scope:
            when_checked = parse_and_typecheck(
                scope.get("when"),
                path=f"{spath}.when",
                inputs=inputs,
                behavior=behavior,
                allow_behavior=False,
                require_bool=True,
                diagnostics=diagnostics,
                clause_ids=sc,
            )
            when_ast = when_checked.ast if when_checked is not None else None

        scope_ast: dict[str, Any] | None = None
        if kind == "fields":
            _check_keys(scope, {"kind", "fields", "when"}, spath, diagnostics)
            fields = scope.get("fields")
            if (
                not isinstance(fields, list)
                or not fields
                or not all(isinstance(f, str) for f in fields)
            ):
                diagnostics.append(
                    Diagnostic(
                        "invalid_scope",
                        f"{spath}.fields",
                        "fields must be a non-empty list of strings",
                        sc,
                    )
                )
            else:
                unknown = [f for f in fields if f not in behavior]
                if unknown:
                    diagnostics.append(
                        Diagnostic(
                            "unknown_field",
                            f"{spath}.fields",
                            f"unknown behavior field(s): {', '.join(unknown)}",
                            sc,
                        )
                    )
                scope_ast = {"kind": "fields", "fields": sorted(set(fields))}
        elif kind == "observer":
            _check_keys(scope, {"kind", "observer", "when"}, spath, diagnostics)
            obs_id = scope.get("observer")
            if not isinstance(obs_id, str) or obs_id not in observer_ids:
                diagnostics.append(
                    Diagnostic(
                        "unknown_observer", f"{spath}.observer", f"unknown observer {obs_id!r}", sc
                    )
                )
            else:
                scope_ast = {"kind": "observer", "observer": obs_id}
        elif kind == "expr":
            _check_keys(scope, {"kind", "expr", "invariant_expr", "when"}, spath, diagnostics)
            expr_c = parse_and_typecheck(
                scope.get("expr"),
                path=f"{spath}.expr",
                inputs=inputs,
                behavior=behavior,
                allow_behavior=True,
                require_bool=False,
                diagnostics=diagnostics,
                clause_ids=sc,
            )
            inv_ast: dict[str, Any] | None = None
            if "invariant_expr" in scope:
                inv_c = parse_and_typecheck(
                    scope.get("invariant_expr"),
                    path=f"{spath}.invariant_expr",
                    inputs=inputs,
                    behavior=behavior,
                    allow_behavior=True,
                    require_bool=False,
                    diagnostics=diagnostics,
                    clause_ids=sc,
                )
                inv_ast = inv_c.ast if inv_c is not None else None
            if expr_c is not None:
                scope_ast = {"kind": "expr", "expr": expr_c.ast}
                if inv_ast is not None:
                    scope_ast["invariant_expr"] = inv_ast
        else:
            diagnostics.append(
                Diagnostic(
                    "invalid_scope",
                    f"{spath}.kind",
                    f"scope.kind must be 'fields', 'observer', or 'expr', got {kind!r}",
                    sc,
                )
            )
            continue

        if scope_ast is not None:
            if when_ast is not None:
                scope_ast["when"] = when_ast
            items.append(
                PermittedVariation(
                    id=vid, source_clauses=sc, scope_kind=kind, scope_ast=scope_ast, note=note
                )
            )
    return items


def _parse_consumer_assumptions(
    raw: Any,
    clause_ids: set[str],
    inputs: dict[str, TypeDef],
    behavior: dict[str, TypeDef],
    diagnostics: list[Diagnostic],
) -> list[ConsumerAssumption]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        diagnostics.append(
            Diagnostic(
                "invalid_field", "$.consumer_assumptions", "consumer_assumptions must be a list"
            )
        )
        return []
    items: list[ConsumerAssumption] = []
    seen: set[str] = set()
    for idx, entry in enumerate(raw):
        cpath = f"$.consumer_assumptions[{idx}]"
        if not isinstance(entry, dict):
            diagnostics.append(
                Diagnostic("invalid_field", cpath, "consumer_assumption must be an object")
            )
            continue
        _check_keys(entry, {"id", "consumer", "expr", "source_clauses"}, cpath, diagnostics)
        cid = entry.get("id")
        if not isinstance(cid, str) or not cid.strip():
            diagnostics.append(
                Diagnostic("invalid_id", f"{cpath}.id", "id must be a non-empty string")
            )
            continue
        if cid in seen:
            diagnostics.append(Diagnostic("duplicate_id", f"{cpath}.id", f"duplicate id {cid!r}"))
            continue
        seen.add(cid)
        consumer = entry.get("consumer")
        if not isinstance(consumer, str) or not consumer.strip():
            diagnostics.append(
                Diagnostic(
                    "invalid_field", f"{cpath}.consumer", "consumer must be a non-empty string"
                )
            )
            continue
        sc = _parse_source_clauses(
            entry.get("source_clauses"),
            f"{cpath}.source_clauses",
            clause_ids,
            diagnostics,
            required=False,
        )
        checked = parse_and_typecheck(
            entry.get("expr"),
            path=f"{cpath}.expr",
            inputs=inputs,
            behavior=behavior,
            allow_behavior=True,
            require_bool=True,
            diagnostics=diagnostics,
            clause_ids=sc,
        )
        if checked is not None and isinstance(entry.get("expr"), str):
            items.append(
                ConsumerAssumption(
                    id=cid,
                    consumer=consumer,
                    expr=entry["expr"],
                    ast=checked.ast,
                    source_clauses=sc,
                )
            )
    return items


def _parse_coverage_overrides(
    raw: Any, clause_ids: set[str], diagnostics: list[Diagnostic]
) -> list[CoverageOverride]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        diagnostics.append(Diagnostic("invalid_field", "$.coverage", "coverage must be a list"))
        return []
    overrides: list[CoverageOverride] = []
    seen: set[str] = set()
    for idx, entry in enumerate(raw):
        cpath = f"$.coverage[{idx}]"
        if not isinstance(entry, dict):
            diagnostics.append(
                Diagnostic("invalid_field", cpath, "coverage entry must be an object")
            )
            continue
        _check_keys(entry, {"clause_id", "status", "reason"}, cpath, diagnostics)
        cid = entry.get("clause_id")
        status = entry.get("status")
        reason = entry.get("reason")
        if not isinstance(cid, str) or cid not in clause_ids:
            diagnostics.append(
                Diagnostic("unknown_clause", f"{cpath}.clause_id", f"unknown clause_id {cid!r}")
            )
            continue
        if cid in seen:
            diagnostics.append(
                Diagnostic(
                    "duplicate_id",
                    f"{cpath}.clause_id",
                    f"duplicate coverage override for {cid!r}",
                    (cid,),
                )
            )
            continue
        seen.add(cid)
        if status not in _OVERRIDE_STATUSES:
            diagnostics.append(
                Diagnostic(
                    "invalid_coverage_status",
                    f"{cpath}.status",
                    f"status must be one of {sorted(_OVERRIDE_STATUSES)}, got {status!r}",
                    (cid,),
                )
            )
            continue
        if not isinstance(reason, str) or not reason.strip():
            diagnostics.append(
                Diagnostic(
                    "missing_reason",
                    f"{cpath}.reason",
                    "coverage override reason must be non-empty",
                    (cid,),
                )
            )
            continue
        overrides.append(CoverageOverride(clause_id=cid, status=status, reason=reason))
    return overrides


def _derive_coverage_ledger(
    *,
    clauses: list[Clause],
    domain_constraints: list[ProvenancedExpr],
    assumptions: list[ProvenancedExpr],
    obligations: list[ProvenancedExpr],
    competing_readings: list[CompetingGroup],
    permitted_variations: list[PermittedVariation],
    observers: list[Observer],
    coverage_overrides: list[CoverageOverride],
    diagnostics: list[Diagnostic],
) -> tuple[dict[str, str], dict[str, int]]:
    competing_refs: set[str] = set()
    for grp in competing_readings:
        competing_refs.update(grp.source_clauses)

    obligation_refs: set[str] = set()
    for ob in obligations:
        obligation_refs.update(ob.source_clauses)

    modeled_refs: set[str] = set(obligation_refs)
    for item in (*domain_constraints, *assumptions):
        modeled_refs.update(item.source_clauses)
    for pv in permitted_variations:
        modeled_refs.update(pv.source_clauses)
    for obs in observers:
        modeled_refs.update(obs.source_clauses)

    override_map = {ov.clause_id: ov.status for ov in coverage_overrides}

    ledger: dict[str, str] = {}
    summary: dict[str, int] = {
        "modeled": 0,
        "competing_readings": 0,
        "abstracted": 0,
        "unmodeled_unsupported": 0,
        "non_normative": 0,
    }

    for clause in clauses:
        cid = clause.id
        if cid in override_map and (cid in obligation_refs or cid in competing_refs):
            diagnostics.append(
                Diagnostic(
                    "coverage_conflict",
                    "$.coverage",
                    f"clause {cid!r} is declared {override_map[cid]!r} in coverage "
                    "but is also referenced by obligations or competing_readings",
                    (cid,),
                )
            )
            continue
        if cid in override_map:
            bucket = override_map[cid]
        elif cid in competing_refs:
            bucket = "competing_readings"
        elif cid in modeled_refs:
            bucket = "modeled"
        else:
            diagnostics.append(
                Diagnostic(
                    "unaccounted_clause",
                    "$.clauses",
                    f"clause {cid!r} is unreferenced and has no explicit coverage override",
                    (cid,),
                )
            )
            continue
        ledger[cid] = bucket
        summary[bucket] += 1

    return ledger, summary


def _compute_model_ast_digest(
    *,
    schema_version: str,
    model_id: str,
    types: dict[str, TypeDef],
    inputs: dict[str, TypeDef],
    behavior: dict[str, TypeDef],
    domain_constraints: list[ProvenancedExpr],
    assumptions: list[ProvenancedExpr],
    obligations: list[ProvenancedExpr],
    competing_readings: list[CompetingGroup],
    permitted_variations: list[PermittedVariation],
    observers: list[Observer],
    consumer_assumptions: list[ConsumerAssumption],
    coverage_ledger: dict[str, str],
) -> str:
    # Excludes title, note, consumer, clauses[].text, file paths, lines, sha256, and tool versions.
    payload = {
        "schema_version": schema_version,
        "id": model_id,
        "types": {k: _type_for_digest(v) for k, v in sorted(types.items())},
        "inputs": {k: _type_for_digest(v) for k, v in sorted(inputs.items())},
        "behavior": {k: _type_for_digest(v) for k, v in sorted(behavior.items())},
        "domain_constraints": [
            {"id": d.id, "source_clauses": sorted(d.source_clauses), "ast": d.ast}
            for d in sorted(domain_constraints, key=lambda d: d.id)
        ],
        "assumptions": [
            {"id": a.id, "source_clauses": sorted(a.source_clauses), "ast": a.ast}
            for a in sorted(assumptions, key=lambda a: a.id)
        ],
        "obligations": [
            {"id": o.id, "source_clauses": sorted(o.source_clauses), "ast": o.ast}
            for o in sorted(obligations, key=lambda o: o.id)
        ],
        "competing_readings": [
            {
                "id": g.id,
                "source_clauses": sorted(g.source_clauses),
                "readings": [
                    {"id": r.id, "ast": r.ast} for r in sorted(g.readings, key=lambda r: r.id)
                ],
            }
            for g in sorted(competing_readings, key=lambda g: g.id)
        ],
        "permitted_variations": [
            {"id": pv.id, "source_clauses": sorted(pv.source_clauses), "scope": pv.scope_ast}
            for pv in sorted(permitted_variations, key=lambda pv: pv.id)
        ],
        "observers": [
            {"id": obs.id, "source_clauses": sorted(obs.source_clauses), "ast": obs.ast}
            for obs in sorted(observers, key=lambda obs: obs.id)
        ],
        "consumer_assumptions": [
            {"id": ca.id, "source_clauses": sorted(ca.source_clauses), "ast": ca.ast}
            for ca in sorted(consumer_assumptions, key=lambda ca: ca.id)
        ],
        "coverage": dict(sorted(coverage_ledger.items())),
    }
    return sha256_json(payload)


def _type_for_digest(typ: TypeDef) -> dict[str, Any]:
    if isinstance(typ, (EnumType, RecordType)):
        return typ.to_ast_dict()
    return typ.to_ast_dict()


def _check_keys(
    raw: dict[str, Any], allowed: set[str], path: str, diagnostics: list[Diagnostic]
) -> None:
    for key in sorted(raw):
        if key not in allowed:
            diagnostics.append(
                Diagnostic("unknown_field", f"{path}.{key}", f"unexpected field {key!r}")
            )
