"""Validation and focused inspection for `underspec.probe/v1`."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from underspec import PROBE_SCHEMA_VERSION, RESULT_SCHEMA_VERSION, __version__
from underspec.analysis import (
    _behavior_constraint_items,
    _check_totality,
    _domain_constraint_items,
)
from underspec.drift import normalized_prose_sha256
from underspec.errors import Diagnostic, UnderspecError
from underspec.expr import parse_and_typecheck
from underspec.model import FormalModel, ProvenancedExpr, _parse_named_types, _parse_var_map
from underspec.smt import SmtContext, SmtLoweringError
from underspec.solver import SolverConfig, SolverSession
from underspec.typesys import TypeDef, sha256_json

_PROBE_ID_RE = re.compile(r"^[a-zA-Z0-9_-]+$")
_DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
_ORIGIN_KINDS = frozenset(
    {"source_clause", "owner_statement", "agent_hypothesis", "environment_fact"}
)
_TOP_LEVEL_KEYS = frozenset(
    {
        "schema_version",
        "id",
        "title",
        "anchor",
        "types",
        "inputs",
        "behavior",
        "domain_constraints",
        "assertions",
    }
)
_ASSERTION_KEYS = frozenset({"id", "scope", "expr", "origins"})
_ORIGIN_KEYS = frozenset({"kind", "id", "text", "sha256", "file", "line_start", "line_end"})


@dataclass(frozen=True, slots=True)
class ProbeOrigin:
    kind: str
    id: str
    text: str
    sha256: str | None = None
    file: str | None = None
    line_start: int | None = None
    line_end: int | None = None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"kind": self.kind, "id": self.id, "text": self.text}
        if self.sha256 is not None:
            payload["sha256"] = self.sha256
        if self.file is not None:
            payload["file"] = self.file
        if self.line_start is not None:
            payload["line_start"] = self.line_start
        if self.line_end is not None:
            payload["line_end"] = self.line_end
        return payload


@dataclass(frozen=True, slots=True)
class ProbeAssertion:
    id: str
    scope: str
    expr: str
    ast: dict[str, Any]
    origins: tuple[ProbeOrigin, ...]

    def to_digest_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "scope": self.scope,
            "ast": self.ast,
            "origins": [origin.to_dict() for origin in self.origins],
        }


@dataclass(frozen=True, slots=True)
class Probe:
    schema_version: str
    id: str
    title: str
    anchor: dict[str, str] | None
    types: dict[str, TypeDef]
    inputs: dict[str, TypeDef]
    behavior: dict[str, TypeDef]
    domain_constraints: tuple[ProbeAssertion, ...]
    assertions: tuple[ProbeAssertion, ...]
    probe_digest: str

    @property
    def declared_scope(self) -> tuple[str, ...]:
        items = (*self.domain_constraints, *self.assertions)
        return tuple(dict.fromkeys(item.scope for item in items))

    @property
    def model_ast_digest(self) -> str:
        """Compatibility name used by standalone witness replay."""
        return self.probe_digest

    def to_semantic_model(self) -> FormalModel:
        """Create an internal solver-only view without authorizing promotion."""
        domain = tuple(
            ProvenancedExpr(
                item.id,
                tuple(origin.id for origin in item.origins),
                item.expr,
                item.ast,
                note=item.scope,
            )
            for item in self.domain_constraints
        )
        assertions = tuple(
            ProvenancedExpr(
                item.id,
                tuple(origin.id for origin in item.origins),
                item.expr,
                item.ast,
                note=item.scope,
            )
            for item in self.assertions
        )
        return FormalModel(
            schema_version=PROBE_SCHEMA_VERSION,
            id=self.id,
            title=self.title,
            source_file=None,
            clauses=(),
            types=self.types,
            inputs=self.inputs,
            behavior=self.behavior,
            domain_constraints=domain,
            assumptions=assertions,
            obligations=(),
            competing_readings=(),
            permitted_variations=(),
            observers=(),
            consumer_assumptions=(),
            coverage_overrides=(),
            coverage_ledger={},
            coverage_summary={
                "modeled": 0,
                "competing_readings": 0,
                "abstracted": 0,
                "unmodeled_unsupported": 0,
                "non_normative": 0,
            },
            model_ast_digest=self.probe_digest,
            source_clauses_digest=sha256_json(
                [origin.to_dict() for item in self.assertions for origin in item.origins]
            ),
        )


@dataclass(frozen=True, slots=True)
class ProbeInspectResult:
    probe: Probe
    status: str
    exit_code: int
    totality_tier: str
    witnesses: tuple[dict[str, Any], ...]
    findings: tuple[dict[str, Any], ...]
    incomplete_reasons: tuple[str, ...]
    z3_version: str
    cvc5_version: str | None
    solver_params: dict[str, Any]


def load_probe_file(path: Path) -> Probe:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise UnderspecError(
            [Diagnostic("file_error", "$", f"cannot read probe file: {exc}")]
        ) from exc
    except json.JSONDecodeError as exc:
        raise UnderspecError(
            [Diagnostic("json_error", "$", f"invalid JSON: {exc.msg} (line {exc.lineno})")]
        ) from exc
    return validate_probe(raw)


def validate_probe(raw: Any) -> Probe:
    diagnostics: list[Diagnostic] = []
    if not isinstance(raw, dict):
        raise UnderspecError([Diagnostic("invalid_schema", "$", "probe must be a JSON object")])

    for key in sorted(raw):
        if key not in _TOP_LEVEL_KEYS:
            diagnostics.append(
                Diagnostic("unknown_field", f"$.{key}", f"unexpected top-level field {key!r}")
            )

    if raw.get("schema_version") != PROBE_SCHEMA_VERSION:
        diagnostics.append(
            Diagnostic(
                "unsupported_schema_version",
                "$.schema_version",
                f"expected {PROBE_SCHEMA_VERSION!r}, got {raw.get('schema_version')!r}",
            )
        )

    probe_id = raw.get("id")
    if not isinstance(probe_id, str) or not _PROBE_ID_RE.match(probe_id):
        diagnostics.append(
            Diagnostic(
                "invalid_id",
                "$.id",
                "id must be a non-empty string matching [a-zA-Z0-9_-]+",
            )
        )
        probe_id = ""

    title = raw.get("title")
    if not isinstance(title, str) or not title.strip():
        diagnostics.append(
            Diagnostic("invalid_field", "$.title", "title must be a non-empty string")
        )
        title = ""

    anchor = _parse_anchor(raw.get("anchor"), diagnostics)
    named_types = _parse_named_types(raw.get("types"), diagnostics)
    inputs = _parse_var_map(raw.get("inputs"), "$.inputs", named_types, diagnostics)
    behavior = _parse_var_map(raw.get("behavior"), "$.behavior", named_types, diagnostics)
    domain_constraints = _parse_assertions(
        raw.get("domain_constraints"),
        "$.domain_constraints",
        required=False,
        allow_behavior=False,
        inputs=inputs,
        behavior=behavior,
        diagnostics=diagnostics,
    )
    assertions = _parse_assertions(
        raw.get("assertions"),
        "$.assertions",
        required=True,
        allow_behavior=True,
        inputs=inputs,
        behavior=behavior,
        diagnostics=diagnostics,
    )

    if diagnostics:
        raise UnderspecError(diagnostics)

    digest_payload = {
        "schema_version": PROBE_SCHEMA_VERSION,
        "id": probe_id,
        "anchor": anchor,
        "types": {name: typ.to_ast_dict() for name, typ in sorted(named_types.items())},
        "inputs": {name: typ.to_ast_dict() for name, typ in sorted(inputs.items())},
        "behavior": {name: typ.to_ast_dict() for name, typ in sorted(behavior.items())},
        "domain_constraints": [item.to_digest_dict() for item in domain_constraints],
        "assertions": [item.to_digest_dict() for item in assertions],
    }
    return Probe(
        schema_version=PROBE_SCHEMA_VERSION,
        id=probe_id,
        title=title,
        anchor=anchor,
        types=named_types,
        inputs=inputs,
        behavior=behavior,
        domain_constraints=tuple(domain_constraints),
        assertions=tuple(assertions),
        probe_digest=sha256_json(digest_payload),
    )


def inspect_probe_totality(
    probe: Probe, config: SolverConfig, *, out_dir: Path | None = None
) -> ProbeInspectResult:
    semantic = probe.to_semantic_model()
    smt_dir = (out_dir / "smt") if out_dir is not None else None
    session = SolverSession(config, smt_dir=smt_dir)
    incomplete: set[str] = set()
    witness_counter = 0

    def next_wid() -> str:
        nonlocal witness_counter
        witness_counter += 1
        return f"probe_w_{witness_counter:03d}"

    try:
        ctx = SmtContext(semantic)
        x_env: dict[str, tuple[Any, TypeDef]] = {"x": ("x", ctx.x_type)}
        xb_env: dict[str, tuple[Any, TypeDef]] = {"x": ("x", ctx.x_type), "b": ("b", ctx.b_type)}
        x_invs = ctx.type_invariant("x", ctx.x_type)
        b_invs = ctx.type_invariant("b", ctx.b_type)
        domain_items = _domain_constraint_items(semantic, ctx, x_env)
        behavior_items = _behavior_constraint_items(semantic, ctx, xb_env, {})
    except SmtLoweringError as exc:
        incomplete.add(exc.reason)
        return ProbeInspectResult(
            probe,
            "incomplete",
            20,
            "skipped",
            (),
            (),
            tuple(sorted(incomplete)),
            session.z3_version,
            session.cvc5_version,
            config.to_metadata(),
        )

    blame_lookup = {item.id: item for item, _ in (*domain_items, *behavior_items)}
    totality, tier, findings, witnesses, query_incomplete = _check_totality(
        semantic,
        ctx,
        {},
        prof_tag="probe",
        x_invs=x_invs,
        b_invs=b_invs,
        domain_items=domain_items,
        beh_items=behavior_items,
        blame_lookup=blame_lookup,
        session=session,
        config=config,
        next_wid=next_wid,
    )
    incomplete.update(query_incomplete)

    normalized_findings = [
        {
            "group_id": finding.group_id,
            "kind": finding.kind,
            "observer_id": finding.observer_id,
            "permitted": finding.permitted,
            "permitted_by": list(finding.permitted_by),
            "total_count": finding.total_count,
            "count_is_exact": finding.count_is_exact,
            "blame_core": [item.to_dict() for item in finding.blame_core],
            "witness_ids": [witness["witness_id"] for witness in finding.witnesses],
        }
        for finding in findings
    ]
    if incomplete or totality == "unknown":
        status, exit_code = "incomplete", 20
    elif findings:
        status, exit_code = "findings", 10
    else:
        status, exit_code = "no_finding", 0

    return ProbeInspectResult(
        probe=probe,
        status=status,
        exit_code=exit_code,
        totality_tier=tier,
        witnesses=tuple(witnesses),
        findings=tuple(normalized_findings),
        incomplete_reasons=tuple(sorted(incomplete)),
        z3_version=session.z3_version,
        cvc5_version=session.cvc5_version,
        solver_params=config.to_metadata(),
    )


def build_probe_inspect_summary(
    result: ProbeInspectResult, *, bundle_path: str | None = None
) -> dict[str, Any]:
    probe = result.probe
    claim = (
        "no_totality_hole_found_in_declared_probe_scope"
        if result.exit_code == 0
        else "probe_totality_finding"
        if result.exit_code == 10
        else "probe_result_incomplete"
    )
    return {
        "schema_version": RESULT_SCHEMA_VERSION,
        "tool_version": __version__,
        "command": "inspect",
        "status": result.status,
        "exit_code": result.exit_code,
        "model_id": None,
        "model_ast_digest": None,
        "source_clauses_digest": None,
        "full_spec_clean_eligible": False,
        "clean_scope": None,
        "reading_profile": {},
        "coverage_summary": {
            "modeled": 0,
            "competing_readings": 0,
            "abstracted": 0,
            "unmodeled_unsupported": 0,
            "non_normative": 0,
        },
        "incomplete_reasons": list(result.incomplete_reasons),
        "findings": list(result.findings),
        "errors": [],
        "bundle_path": bundle_path,
        "operation": {
            "name": "inspect",
            "query": "totality",
            "claim": claim,
            "totality_tier": result.totality_tier,
        },
        "subjects": [
            {
                "schema_version": PROBE_SCHEMA_VERSION,
                "id": probe.id,
                "mode": "probe",
                "authority": "agent_authored",
                "digest": probe.probe_digest,
                "anchor": probe.anchor,
                "declared_scope": list(probe.declared_scope),
                "origin_classes": sorted(
                    {
                        origin.kind
                        for item in (*probe.domain_constraints, *probe.assertions)
                        for origin in item.origins
                    }
                ),
            }
        ],
        "solver_policy": result.solver_params,
    }


def write_probe_evidence_bundle(result: ProbeInspectResult, out_dir: Path) -> dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    witnesses_dir = out_dir / "witnesses"
    witnesses_dir.mkdir(parents=True, exist_ok=True)
    saved: dict[str, str] = {}
    for witness in result.witnesses:
        relative = f"witnesses/{witness['witness_id']}.json"
        (out_dir / relative).write_text(json.dumps(witness, indent=2) + "\n", encoding="utf-8")
        saved[witness["witness_id"]] = relative

    summary = build_probe_inspect_summary(result, bundle_path=str(out_dir))
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    bundle = {
        "schema_version": "underspec.bundle/v1",
        "tool_version": __version__,
        "z3_version": result.z3_version,
        "cvc5_version": result.cvc5_version,
        "solver_params": result.solver_params,
        "operation": summary["operation"],
        "subjects": summary["subjects"],
        "status": result.status,
        "exit_code": result.exit_code,
        "incomplete_reasons": list(result.incomplete_reasons),
        "findings": list(result.findings),
        "witness_files": saved,
    }
    (out_dir / "bundle.json").write_text(json.dumps(bundle, indent=2) + "\n", encoding="utf-8")
    return summary


def _parse_anchor(raw: Any, diagnostics: list[Diagnostic]) -> dict[str, str] | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        diagnostics.append(Diagnostic("invalid_anchor", "$.anchor", "anchor must be an object"))
        return None
    for key in sorted(raw):
        if key not in {"id", "model_ast_digest"}:
            diagnostics.append(
                Diagnostic("unknown_field", f"$.anchor.{key}", f"unexpected anchor field {key!r}")
            )
    model_id = raw.get("id")
    digest = raw.get("model_ast_digest")
    if not isinstance(model_id, str) or not model_id.strip():
        diagnostics.append(
            Diagnostic("invalid_anchor", "$.anchor.id", "anchor id must be a non-empty string")
        )
    if not isinstance(digest, str) or not _DIGEST_RE.match(digest):
        diagnostics.append(
            Diagnostic(
                "invalid_anchor",
                "$.anchor.model_ast_digest",
                "model_ast_digest must be a sha256 digest",
            )
        )
    if diagnostics:
        return None
    assert isinstance(model_id, str)
    assert isinstance(digest, str)
    return {"id": model_id, "model_ast_digest": digest}


def _parse_assertions(
    raw: Any,
    path: str,
    *,
    required: bool,
    allow_behavior: bool,
    inputs: dict[str, TypeDef],
    behavior: dict[str, TypeDef],
    diagnostics: list[Diagnostic],
) -> list[ProbeAssertion]:
    if raw is None:
        if required:
            diagnostics.append(
                Diagnostic("missing_field", path, f"{path} must be a non-empty list")
            )
        return []
    if not isinstance(raw, list):
        diagnostics.append(Diagnostic("invalid_field", path, f"{path} must be a list"))
        return []
    if required and not raw:
        diagnostics.append(Diagnostic("missing_field", path, f"{path} must be non-empty"))
        return []

    result: list[ProbeAssertion] = []
    seen: set[str] = set()
    for idx, raw_item in enumerate(raw):
        item_path = f"{path}[{idx}]"
        if not isinstance(raw_item, dict):
            diagnostics.append(
                Diagnostic(
                    "invalid_probe_assertion",
                    item_path,
                    "assertion must be an object, not a bare expression",
                )
            )
            continue
        for key in sorted(raw_item):
            if key not in _ASSERTION_KEYS:
                diagnostics.append(
                    Diagnostic(
                        "unknown_field", f"{item_path}.{key}", f"unexpected assertion field {key!r}"
                    )
                )
        assertion_id = raw_item.get("id")
        if not isinstance(assertion_id, str) or not assertion_id.strip():
            diagnostics.append(
                Diagnostic("invalid_id", f"{item_path}.id", "assertion id is required")
            )
            continue
        if assertion_id in seen:
            diagnostics.append(
                Diagnostic(
                    "duplicate_id", f"{item_path}.id", f"duplicate assertion id {assertion_id!r}"
                )
            )
            continue
        seen.add(assertion_id)
        scope = raw_item.get("scope")
        if not isinstance(scope, str) or not scope.strip():
            diagnostics.append(
                Diagnostic(
                    "invalid_scope",
                    f"{item_path}.scope",
                    "scope must explicitly describe the bounded claim",
                )
            )
            scope = ""
        origins = _parse_origins(raw_item.get("origins"), f"{item_path}.origins", diagnostics)
        checked = parse_and_typecheck(
            raw_item.get("expr"),
            path=f"{item_path}.expr",
            inputs=inputs,
            behavior=behavior,
            allow_behavior=allow_behavior,
            require_bool=True,
            diagnostics=diagnostics,
        )
        if checked is not None and scope and origins:
            result.append(
                ProbeAssertion(
                    assertion_id,
                    scope,
                    raw_item["expr"],
                    checked.ast,
                    tuple(origins),
                )
            )
    return result


def _parse_origins(raw: Any, path: str, diagnostics: list[Diagnostic]) -> list[ProbeOrigin]:
    if not isinstance(raw, list) or not raw:
        diagnostics.append(
            Diagnostic(
                "orphan_assertion",
                path,
                "at least one classified origin is required",
            )
        )
        return []
    result: list[ProbeOrigin] = []
    seen: set[tuple[str, str]] = set()
    for idx, raw_origin in enumerate(raw):
        origin_path = f"{path}[{idx}]"
        if not isinstance(raw_origin, dict):
            diagnostics.append(
                Diagnostic("invalid_origin", origin_path, "origin must be an object")
            )
            continue
        for key in sorted(raw_origin):
            if key not in _ORIGIN_KEYS:
                diagnostics.append(
                    Diagnostic(
                        "unknown_field",
                        f"{origin_path}.{key}",
                        f"unexpected origin field {key!r}",
                    )
                )
        kind = raw_origin.get("kind")
        origin_id = raw_origin.get("id")
        text = raw_origin.get("text")
        if kind not in _ORIGIN_KINDS:
            diagnostics.append(
                Diagnostic(
                    "invalid_origin_class",
                    f"{origin_path}.kind",
                    f"kind must be one of {sorted(_ORIGIN_KINDS)}",
                )
            )
            continue
        if not isinstance(origin_id, str) or not origin_id.strip():
            diagnostics.append(
                Diagnostic(
                    "invalid_origin",
                    f"{origin_path}.id",
                    "origin id/reference or hypothesis label is required",
                )
            )
            continue
        if not isinstance(text, str) or not text.strip():
            diagnostics.append(
                Diagnostic(
                    "invalid_origin",
                    f"{origin_path}.text",
                    "origin text is required and cannot be empty",
                )
            )
            continue
        key = (kind, origin_id)
        if key in seen:
            diagnostics.append(
                Diagnostic(
                    "duplicate_origin",
                    f"{origin_path}.id",
                    f"duplicate origin {kind}:{origin_id}",
                )
            )
            continue
        seen.add(key)
        digest = raw_origin.get("sha256")
        if kind == "source_clause":
            expected = normalized_prose_sha256(text)
            if digest != expected:
                diagnostics.append(
                    Diagnostic(
                        "invalid_source_digest",
                        f"{origin_path}.sha256",
                        f"source clause sha256 must equal normalized text digest {expected}",
                    )
                )
        elif digest is not None and not isinstance(digest, str):
            diagnostics.append(
                Diagnostic("invalid_origin", f"{origin_path}.sha256", "sha256 must be a string")
            )
            digest = None
        file_value = raw_origin.get("file")
        if file_value is not None and not isinstance(file_value, str):
            diagnostics.append(
                Diagnostic("invalid_origin", f"{origin_path}.file", "file must be a string")
            )
            file_value = None
        line_start = raw_origin.get("line_start")
        line_end = raw_origin.get("line_end")
        if line_start is not None and (
            not isinstance(line_start, int) or isinstance(line_start, bool)
        ):
            diagnostics.append(
                Diagnostic(
                    "invalid_origin", f"{origin_path}.line_start", "line_start must be an integer"
                )
            )
            line_start = None
        if line_end is not None and (not isinstance(line_end, int) or isinstance(line_end, bool)):
            diagnostics.append(
                Diagnostic(
                    "invalid_origin", f"{origin_path}.line_end", "line_end must be an integer"
                )
            )
            line_end = None
        result.append(ProbeOrigin(kind, origin_id, text, digest, file_value, line_start, line_end))
    return result
