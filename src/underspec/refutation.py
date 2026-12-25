"""Focused named-assertion refutation for Exploratory Probes."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from underspec import PROBE_SCHEMA_VERSION, RESULT_SCHEMA_VERSION, __version__
from underspec.analysis import (
    _assert_replay_ok,
    _behavior_constraint_items,
    _domain_constraint_items,
)
from underspec.errors import Diagnostic, UnderspecError
from underspec.evaluate import replay_witness
from underspec.probe import Probe
from underspec.smt import SmtContext, SmtLoweringError
from underspec.solver import SolverConfig, SolverSession
from underspec.typesys import TypeDef


@dataclass(frozen=True, slots=True)
class RefuteResult:
    probe: Probe
    assertion_id: str
    status: str
    exit_code: int
    witness: dict[str, Any] | None
    incomplete_reasons: tuple[str, ...]
    z3_version: str
    cvc5_version: str | None
    solver_params: dict[str, Any]


def refute_probe_assertion(
    probe: Probe,
    assertion_id: str,
    config: SolverConfig,
    *,
    out_dir: Path | None = None,
) -> RefuteResult:
    candidate = next((item for item in probe.assertions if item.id == assertion_id), None)
    if candidate is None:
        raise UnderspecError(
            [
                Diagnostic(
                    "unknown_assertion",
                    "--assertion",
                    f"Probe assertion {assertion_id!r} does not exist",
                )
            ]
        )

    semantic = probe.to_semantic_model()
    smt_dir = (out_dir / "smt") if out_dir is not None else None
    session = SolverSession(config, smt_dir=smt_dir)
    try:
        ctx = SmtContext(semantic)
        x_env: dict[str, tuple[Any, TypeDef]] = {"x": ("x", ctx.x_type)}
        xb_env: dict[str, tuple[Any, TypeDef]] = {"x": ("x", ctx.x_type), "b": ("b", ctx.b_type)}
        x_invs = ctx.type_invariant("x", ctx.x_type)
        b_invs = ctx.type_invariant("b", ctx.b_type)
        domain_items = _domain_constraint_items(semantic, ctx, x_env)
        behavior_items = _behavior_constraint_items(semantic, ctx, xb_env, {})
        candidate_item = next(item for item in behavior_items if item[0].id == assertion_id)
        candidate_expr = candidate_item[1]
        background = [expression for item, expression in behavior_items if item.id != assertion_id]
    except SmtLoweringError as exc:
        return _incomplete_result(probe, assertion_id, session, config, exc.reason)

    background_smt = ctx.build_script(
        const_decls=[("x", ctx.x_sort), ("b", ctx.b_sort)],
        assertions=[
            *x_invs,
            *b_invs,
            *(expression for _, expression in domain_items),
            *background,
        ],
    )
    background_result = session.check_smt("refute_background", background_smt)
    if background_result.status == "unknown":
        return _incomplete_result(
            probe,
            assertion_id,
            session,
            config,
            background_result.reason or "solver_unknown",
        )
    if background_result.status == "unsat":
        return _incomplete_result(
            probe,
            assertion_id,
            session,
            config,
            "probe_background_inconsistent",
        )

    counterexample_smt = ctx.build_script(
        const_decls=[("x", ctx.x_sort), ("b", ctx.b_sort)],
        assertions=[
            *x_invs,
            *b_invs,
            *(expression for _, expression in domain_items),
            *background,
            f"(not {candidate_expr})",
        ],
    )
    counterexample_result = session.check_smt("refute_assertion", counterexample_smt)
    if counterexample_result.status == "unknown":
        return _incomplete_result(
            probe,
            assertion_id,
            session,
            config,
            counterexample_result.reason or "solver_unknown",
        )
    if counterexample_result.status == "unsat":
        return RefuteResult(
            probe=probe,
            assertion_id=assertion_id,
            status="no_finding",
            exit_code=0,
            witness=None,
            incomplete_reasons=(),
            z3_version=session.z3_version,
            cvc5_version=session.cvc5_version,
            solver_params=config.to_metadata(),
        )

    input_value = ctx.decode_z3_var(counterexample_result.model, "x", semantic.inputs, "root.x")
    behavior_value = ctx.decode_z3_var(
        counterexample_result.model, "b", semantic.behavior, "root.b"
    )
    witness = {
        "schema_version": "underspec.witness/v1",
        "witness_id": "refute_assertion_counterexample_w_001",
        "model_ast_digest": probe.probe_digest,
        "reading_pin": {},
        "kind": "assertion_counterexample",
        "input": input_value,
        "behavior": behavior_value,
        "assertion_id": assertion_id,
        "expected_verdict": "assertion_counterexample",
    }
    _assert_replay_ok(semantic, witness)
    outcome = replay_witness(semantic, witness)
    if not outcome.ok or not outcome.digest_match:
        raise RuntimeError(f"refutation witness failed replay: {outcome.message}")

    return RefuteResult(
        probe=probe,
        assertion_id=assertion_id,
        status="findings",
        exit_code=10,
        witness=witness,
        incomplete_reasons=(),
        z3_version=session.z3_version,
        cvc5_version=session.cvc5_version,
        solver_params=config.to_metadata(),
    )


def build_refute_summary(result: RefuteResult, *, bundle_path: str | None = None) -> dict[str, Any]:
    if result.exit_code == 10:
        claim = "named_assertion_refuted_in_declared_probe_scope"
    elif result.exit_code == 0:
        claim = "no_counterexample_to_named_assertion_in_declared_probe_scope"
    else:
        claim = "probe_refutation_incomplete"
    finding: list[dict[str, Any]] = []
    if result.witness is not None:
        finding.append(
            {
                "group_id": f"refute_{result.assertion_id}",
                "kind": "assertion_counterexample",
                "observer_id": None,
                "permitted": False,
                "permitted_by": [],
                "total_count": 1,
                "count_is_exact": False,
                "blame_core": [],
                "witness_ids": [result.witness["witness_id"]],
            }
        )
    return {
        "schema_version": RESULT_SCHEMA_VERSION,
        "tool_version": __version__,
        "command": "refute",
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
        "findings": finding,
        "errors": [],
        "bundle_path": bundle_path,
        "operation": {
            "name": "refute",
            "assertion_id": result.assertion_id,
            "claim": claim,
        },
        "subjects": [
            {
                "schema_version": PROBE_SCHEMA_VERSION,
                "id": result.probe.id,
                "mode": "probe",
                "authority": "agent_authored",
                "digest": result.probe.probe_digest,
                "anchor": result.probe.anchor,
                "declared_scope": list(result.probe.declared_scope),
            }
        ],
        "solver_policy": result.solver_params,
    }


def write_refute_evidence_bundle(result: RefuteResult, out_dir: Path) -> dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    witness_files: dict[str, str] = {}
    if result.witness is not None:
        witnesses_dir = out_dir / "witnesses"
        witnesses_dir.mkdir(parents=True, exist_ok=True)
        relative = f"witnesses/{result.witness['witness_id']}.json"
        (out_dir / relative).write_text(
            json.dumps(result.witness, indent=2) + "\n", encoding="utf-8"
        )
        witness_files[result.witness["witness_id"]] = relative
    summary = build_refute_summary(result, bundle_path=str(out_dir))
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
        "witness_files": witness_files,
    }
    (out_dir / "bundle.json").write_text(json.dumps(bundle, indent=2) + "\n", encoding="utf-8")
    return summary


def _incomplete_result(
    probe: Probe,
    assertion_id: str,
    session: SolverSession,
    config: SolverConfig,
    reason: str,
) -> RefuteResult:
    return RefuteResult(
        probe=probe,
        assertion_id=assertion_id,
        status="incomplete",
        exit_code=20,
        witness=None,
        incomplete_reasons=(reason,),
        z3_version=session.z3_version,
        cvc5_version=session.cvc5_version,
        solver_params=config.to_metadata(),
    )
