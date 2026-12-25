"""Shared focused inspection operations for Probe and Contract subjects."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from underspec import RESULT_SCHEMA_VERSION, __version__
from underspec.analysis import (
    BlameItem,
    _behavior_constraint_items,
    _domain_constraint_items,
)
from underspec.decisions import DecisionsFreshness
from underspec.model import FormalModel
from underspec.probe import Probe
from underspec.smt import SmtContext, SmtLoweringError
from underspec.solver import SolverConfig, SolverSession
from underspec.typesys import TypeDef

SemanticSubject = Probe | FormalModel


@dataclass(frozen=True, slots=True)
class MusInspectResult:
    subject: SemanticSubject
    mode: str
    authority: str
    reading_profile: dict[str, str]
    decisions_freshness: DecisionsFreshness | None
    status: str
    exit_code: int
    blame_core: tuple[dict[str, Any], ...]
    incomplete_reasons: tuple[str, ...]
    z3_version: str
    cvc5_version: str | None
    solver_params: dict[str, Any]


def inspect_mus(
    subject: SemanticSubject,
    config: SolverConfig,
    *,
    reading_profile: dict[str, str] | None = None,
    authority: str | None = None,
    decisions_freshness: DecisionsFreshness | None = None,
    out_dir: Path | None = None,
) -> MusInspectResult:
    profile = dict(reading_profile or {})
    semantic = subject.to_semantic_model() if isinstance(subject, Probe) else subject
    mode, effective_authority = _authority(subject, authority)
    smt_dir = (out_dir / "smt") if out_dir is not None else None
    session = SolverSession(config, smt_dir=smt_dir)

    try:
        ctx = SmtContext(semantic)
        x_env: dict[str, tuple[Any, TypeDef]] = {"x": ("x", ctx.x_type)}
        xb_env: dict[str, tuple[Any, TypeDef]] = {"x": ("x", ctx.x_type), "b": ("b", ctx.b_type)}
        x_invs = ctx.type_invariant("x", ctx.x_type)
        b_invs = ctx.type_invariant("b", ctx.b_type)
        domain_items = _domain_constraint_items(semantic, ctx, x_env)
        behavior_items = _behavior_constraint_items(semantic, ctx, xb_env, profile)
    except SmtLoweringError as exc:
        return MusInspectResult(
            subject,
            mode,
            effective_authority,
            profile,
            decisions_freshness,
            "incomplete",
            20,
            (),
            (exc.reason,),
            session.z3_version,
            session.cvc5_version,
            config.to_metadata(),
        )

    items = [*domain_items, *behavior_items]
    core_ids, incomplete_reason = session.minimal_unsat_core(
        "inspect_mus",
        build_script_fn=lambda exprs: ctx.build_script(
            const_decls=[("x", ctx.x_sort), ("b", ctx.b_sort)],
            assertions=[*x_invs, *b_invs, *exprs],
        ),
        items=[(item.id, expression) for item, expression in items],
    )
    lookup = {item.id: item for item, _ in items}
    incomplete_reasons = (incomplete_reason,) if incomplete_reason else ()
    core: tuple[dict[str, Any], ...]
    if incomplete_reasons:
        status, exit_code, core = "incomplete", 20, ()
    elif core_ids is None:
        status, exit_code, core = "no_finding", 0, ()
    else:
        status, exit_code, core = (
            "findings",
            10,
            tuple(_serialize_blame(lookup[core_id], subject) for core_id in core_ids),
        )

    return MusInspectResult(
        subject=subject,
        mode=mode,
        authority=effective_authority,
        reading_profile=profile,
        decisions_freshness=decisions_freshness,
        status=status,
        exit_code=exit_code,
        blame_core=core,
        incomplete_reasons=incomplete_reasons,
        z3_version=session.z3_version,
        cvc5_version=session.cvc5_version,
        solver_params=config.to_metadata(),
    )


def build_mus_inspect_summary(
    result: MusInspectResult, *, bundle_path: str | None = None
) -> dict[str, Any]:
    claim = (
        "minimal_conflict_core_found"
        if result.exit_code == 10
        else "no_unsat_core_found_in_declared_scope"
        if result.exit_code == 0
        else "inspect_result_incomplete"
    )
    subject = _subject_record(result)
    return {
        "schema_version": RESULT_SCHEMA_VERSION,
        "tool_version": __version__,
        "command": "inspect",
        "status": result.status,
        "exit_code": result.exit_code,
        "model_id": result.subject.id,
        "model_ast_digest": result.subject.model_ast_digest,
        "source_clauses_digest": (
            result.subject.source_clauses_digest
            if isinstance(result.subject, FormalModel)
            else None
        ),
        "full_spec_clean_eligible": False,
        "clean_scope": None,
        "reading_profile": dict(result.reading_profile),
        "coverage_summary": (
            dict(result.subject.coverage_summary)
            if isinstance(result.subject, FormalModel)
            else {
                "modeled": 0,
                "competing_readings": 0,
                "abstracted": 0,
                "unmodeled_unsupported": 0,
                "non_normative": 0,
            }
        ),
        "incomplete_reasons": list(result.incomplete_reasons),
        "findings": (
            [
                {
                    "group_id": "inspect_mus",
                    "kind": "minimal_unsat_core",
                    "observer_id": None,
                    "permitted": False,
                    "permitted_by": [],
                    "total_count": 1,
                    "count_is_exact": True,
                    "blame_core": list(result.blame_core),
                    "witness_ids": [],
                }
            ]
            if result.blame_core
            else []
        ),
        "errors": [],
        "bundle_path": bundle_path,
        "operation": {
            "name": "inspect",
            "query": "mus",
            "claim": claim,
            "portable_witness": False,
        },
        "subjects": [subject],
        "solver_policy": result.solver_params,
    }


def write_mus_evidence_bundle(result: MusInspectResult, out_dir: Path) -> dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    summary = build_mus_inspect_summary(result, bundle_path=str(out_dir))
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
        "findings": summary["findings"],
        "witness_files": {},
    }
    (out_dir / "bundle.json").write_text(json.dumps(bundle, indent=2) + "\n", encoding="utf-8")
    return summary


def _authority(subject: SemanticSubject, authority: str | None) -> tuple[str, str]:
    if isinstance(subject, Probe):
        return "probe", "agent_authored"
    return "contract", authority or "model_only"


def _serialize_blame(item: BlameItem, subject: SemanticSubject) -> dict[str, Any]:
    payload = item.to_dict()
    if isinstance(subject, Probe):
        assertion = next(
            (
                assertion
                for assertion in (*subject.domain_constraints, *subject.assertions)
                if assertion.id == item.id
            ),
            None,
        )
        if assertion is not None:
            payload["scope"] = assertion.scope
            payload["origin_classes"] = sorted({origin.kind for origin in assertion.origins})
            payload["origins"] = [origin.to_dict() for origin in assertion.origins]
    return payload


def _subject_record(result: MusInspectResult) -> dict[str, Any]:
    subject = result.subject
    payload: dict[str, Any] = {
        "schema_version": subject.schema_version,
        "id": subject.id,
        "mode": result.mode,
        "authority": result.authority,
        "digest": subject.model_ast_digest,
    }
    if isinstance(subject, Probe):
        payload["declared_scope"] = list(subject.declared_scope)
        payload["origin_classes"] = sorted(
            {
                origin.kind
                for assertion in (*subject.domain_constraints, *subject.assertions)
                for origin in assertion.origins
            }
        )
        payload["anchor"] = subject.anchor
    else:
        payload["source_clauses_digest"] = subject.source_clauses_digest
        payload["reading_profile"] = dict(result.reading_profile)
        if result.decisions_freshness is not None:
            payload["decisions_freshness"] = result.decisions_freshness.to_dict()
    return payload
