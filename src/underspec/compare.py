"""Focused contract-to-contract semantic comparison."""

from __future__ import annotations

import itertools
import json
import math
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from underspec import RESULT_SCHEMA_VERSION, WITNESS_SCHEMA_VERSION, __version__
from underspec.analysis import (
    _build_nominal_id_map,
    _rebase_nominal_ids,
    _types_structurally_match,
)
from underspec.errors import Diagnostic, UnderspecError
from underspec.evaluate import (
    RecordValue,
    ReplayOutcome,
    RuntimeValue,
    ValueValidationError,
    eval_ast,
    eval_behavior_failures,
    eval_domain_ok,
    parse_var_record,
    value_to_json,
    values_equal,
)
from underspec.model import FormalModel, Observer
from underspec.probe import Probe
from underspec.smt import SmtContext, SmtLoweringError, _ast_type_to_typedef
from underspec.solver import SolverConfig, SolverSession
from underspec.typesys import (
    BoolType,
    EnumType,
    IntType,
    OptionalType,
    RecordType,
    SeqType,
    SetType,
    TypeDef,
    canonical_json,
    sha256_json,
)

RELATIONS = frozenset(
    {
        "equivalent",
        "left_refines_right",
        "right_refines_left",
        "overlapping",
        "disjoint",
        "unknown",
    }
)
MAX_DIRECTIONAL_REPLAY_VALUES = 4096


@dataclass(frozen=True, slots=True)
class CompareQuery:
    name: str
    status: str
    reason: str | None
    smt2: str
    cross_check_status: str | None

    def to_dict(self, *, full: bool = False) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "name": self.name,
            "status": self.status,
            "reason": self.reason,
            "cross_check_status": self.cross_check_status,
        }
        if full:
            payload["smt2"] = self.smt2
        return payload


@dataclass(frozen=True, slots=True)
class CompareResult:
    left: FormalModel
    right: FormalModel
    left_reading_pin: dict[str, str]
    right_reading_pin: dict[str, str]
    left_observer_id: str | None
    right_observer_id: str | None
    relation: str
    exit_code: int
    witnesses: tuple[dict[str, Any], ...]
    incomplete_reasons: tuple[str, ...]
    queries: tuple[CompareQuery, ...]
    z3_version: str
    cvc5_version: str | None
    solver_params: dict[str, Any]

    @property
    def status(self) -> str:
        if self.relation == "unknown":
            return "incomplete"
        return "no_finding" if self.exit_code == 0 else "findings"


@dataclass(frozen=True, slots=True)
class SemanticCompareResult:
    comparison: CompareResult
    left: Probe | FormalModel
    right: Probe | FormalModel

    @property
    def relation(self) -> str:
        return self.comparison.relation

    @property
    def exit_code(self) -> int:
        return self.comparison.exit_code


def compare_contracts(
    left: FormalModel,
    right: FormalModel,
    config: SolverConfig,
    *,
    left_reading_pin: Mapping[str, str],
    right_reading_pin: Mapping[str, str],
    left_observer_id: str | None = None,
    right_observer_id: str | None = None,
    out_dir: Path | None = None,
) -> CompareResult:
    """Compare the observation sets of two explicitly pinned Ratified Contracts."""
    left_pin = _validate_reading_pin(left, left_reading_pin, "left")
    right_pin = _validate_reading_pin(right, right_reading_pin, "right")
    left_observer = _resolve_observer(left, left_observer_id, "left")
    right_observer = _resolve_observer(right, right_observer_id, "right")
    _validate_interfaces(left, right, left_observer, right_observer)

    session = SolverSession(
        config,
        smt_dir=(out_dir / "smt") if out_dir is not None else None,
    )

    queries: list[CompareQuery] = []
    witnesses: list[dict[str, Any]] = []
    unknown: list[str] = []
    try:
        ctx = SmtContext(left)
        nominal_map = _build_nominal_id_map(right, left)
        if left_observer is not None and right_observer is not None:
            _extend_nominal_id_map(
                nominal_map,
                _ast_type_to_typedef(right_observer.ast["type"]),
                _ast_type_to_typedef(left_observer.ast["type"]),
            )
        x_type = ctx.x_type
        b_type = ctx.b_type
        x_invs = ctx.type_invariant("x", x_type)
        bl_invs = ctx.type_invariant("bl", b_type)
        br_invs = ctx.type_invariant("br", b_type)
        left_x_env: dict[str, tuple[Any, TypeDef]] = {"x": ("x", x_type)}
        left_bl_env: dict[str, tuple[Any, TypeDef]] = {
            "x": ("x", x_type),
            "b": ("bl", b_type),
        }
        right_bl_env: dict[str, tuple[Any, TypeDef]] = {
            "x": ("x", x_type),
            "b": ("br", b_type),
        }
        left_domain = _domain_exprs(left, ctx, left_x_env)
        left_behavior = _behavior_exprs(left, ctx, left_bl_env, left_pin)
        right_domain = _domain_exprs(right, ctx, left_x_env, nominal_map=nominal_map)
        right_behavior = _behavior_exprs(
            right, ctx, right_bl_env, right_pin, nominal_map=nominal_map
        )
        left_obs = _observer_expr(left_observer, ctx, left_bl_env, "bl")
        right_obs = _observer_expr(
            right_observer,
            ctx,
            right_bl_env,
            "br",
            nominal_map=nominal_map,
        )
        left_admitted = _and([*left_domain, *left_behavior])
        right_admitted = _and([*right_domain, *right_behavior])
        x_left = [*x_invs, left_admitted]
        x_right = [*x_invs, right_admitted]
        same_observation = _equality(left_obs, right_obs)

        left_only_body = _and(
            [
                *x_left,
                *bl_invs,
                (
                    f"(forall ((br {ctx.b_sort})) "
                    f"(=> {_and(br_invs)} (or (not {right_admitted}) "
                    f"(not {same_observation}))))"
                ),
            ]
        )
        left_only_smt = ctx.build_script(
            const_decls=[("x", ctx.x_sort), ("bl", ctx.b_sort)],
            assertions=[left_only_body],
        )
        right_only_body = _and(
            [
                *x_right,
                *br_invs,
                (
                    f"(forall ((bl {ctx.b_sort})) "
                    f"(=> {_and(bl_invs)} (or (not {left_admitted}) "
                    f"(not {same_observation}))))"
                ),
            ]
        )
        right_only_smt = ctx.build_script(
            const_decls=[("x", ctx.x_sort), ("br", ctx.b_sort)],
            assertions=[right_only_body],
        )
        overlap_body = _and(
            [
                *x_invs,
                *bl_invs,
                *br_invs,
                left_admitted,
                right_admitted,
                same_observation,
            ]
        )
        overlap_smt = ctx.build_script(
            const_decls=[("x", ctx.x_sort), ("bl", ctx.b_sort), ("br", ctx.b_sort)],
            assertions=[overlap_body],
        )
        scripts = (
            ("compare_left_only", left_only_smt),
            ("compare_right_only", right_only_smt),
            ("compare_overlap", overlap_smt),
        )
        results = {}
        for name, script in scripts:
            result = session.check_smt(name, script)
            query = CompareQuery(
                name,
                result.status,
                result.reason,
                result.smt2,
                result.cross_check_status,
            )
            queries.append(query)
            results[name] = result

        unknown = sorted({q.reason or "solver_unknown" for q in queries if q.status == "unknown"})
        if unknown:
            relation = "unknown"
        else:
            left_only = results["compare_left_only"]
            right_only = results["compare_right_only"]
            overlap = results["compare_overlap"]
            replay_limited = False
            if left_only.status == "sat" and _record_cardinality(right.behavior) > (
                MAX_DIRECTIONAL_REPLAY_VALUES
            ):
                unknown.append("directional_replay_cap_exceeded")
                replay_limited = True
            if right_only.status == "sat" and _record_cardinality(left.behavior) > (
                MAX_DIRECTIONAL_REPLAY_VALUES
            ):
                unknown.append("directional_replay_cap_exceeded")
                replay_limited = True
            if replay_limited:
                relation = "unknown"
            else:
                relation = comparison_relation(left_only.status, right_only.status, overlap.status)

            if relation != "unknown" and left_only.status == "sat":
                witnesses.append(
                    _directional_witness(
                        left,
                        right,
                        ctx,
                        left_only.model,
                        "comparison_left_only",
                        "left",
                        left_pin,
                        right_pin,
                        left_observer,
                        right_observer,
                        left_observer_id,
                        right_observer_id,
                    )
                )
            if relation != "unknown" and right_only.status == "sat":
                witnesses.append(
                    _directional_witness(
                        left,
                        right,
                        ctx,
                        right_only.model,
                        "comparison_right_only",
                        "right",
                        left_pin,
                        right_pin,
                        left_observer,
                        right_observer,
                        left_observer_id,
                        right_observer_id,
                    )
                )
            if relation != "unknown" and overlap.status == "sat":
                witnesses.append(
                    _overlap_witness(
                        left,
                        right,
                        ctx,
                        overlap.model,
                        left_pin,
                        right_pin,
                        left_observer,
                        right_observer,
                        left_observer_id,
                        right_observer_id,
                    )
                )
    except SmtLoweringError as exc:
        unknown = [exc.reason]
        relation = "unknown"

    if relation != "unknown":
        _filter_relation_witnesses(relation, witnesses)
        for witness in witnesses:
            outcome = replay_comparison_witness(left, right, witness)
            if not outcome.ok or not outcome.digest_match:
                raise RuntimeError(f"comparison witness failed internal replay: {outcome.message}")
    exit_code = 0 if relation == "equivalent" else 20 if relation == "unknown" else 10
    return CompareResult(
        left=left,
        right=right,
        left_reading_pin=left_pin,
        right_reading_pin=right_pin,
        left_observer_id=left_observer_id,
        right_observer_id=right_observer_id,
        relation=relation,
        exit_code=exit_code,
        witnesses=tuple(witnesses),
        incomplete_reasons=tuple(sorted(set(unknown))),
        queries=tuple(queries),
        z3_version=session.z3_version,
        cvc5_version=session.cvc5_version,
        solver_params=config.to_metadata(),
    )


def compare_subjects(
    left: Probe | FormalModel,
    right: Probe | FormalModel,
    config: SolverConfig,
    *,
    left_reading_pin: Mapping[str, str],
    right_reading_pin: Mapping[str, str],
    left_observer_id: str | None = None,
    right_observer_id: str | None = None,
    out_dir: Path | None = None,
) -> SemanticCompareResult:
    """Compare Probe/Contract semantic subjects without transferring authority."""
    comparison = compare_contracts(
        left.to_semantic_model() if isinstance(left, Probe) else left,
        right.to_semantic_model() if isinstance(right, Probe) else right,
        config,
        left_reading_pin=left_reading_pin,
        right_reading_pin=right_reading_pin,
        left_observer_id=left_observer_id,
        right_observer_id=right_observer_id,
        out_dir=out_dir,
    )
    return SemanticCompareResult(comparison=comparison, left=left, right=right)


def build_compare_summary(
    result: CompareResult, *, full: bool = False, bundle_path: str | None = None
) -> dict[str, Any]:
    """Return concise result JSON, optionally including full solver evidence."""
    subjects = [_subject_record(result, "left"), _subject_record(result, "right")]
    payload: dict[str, Any] = {
        "schema_version": RESULT_SCHEMA_VERSION,
        "tool_version": __version__,
        "command": "compare",
        "status": result.status,
        "relation": result.relation,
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
        "findings": [
            {"kind": witness["kind"], "witness_ids": [witness["witness_id"]]}
            for witness in result.witnesses
        ],
        "errors": [],
        "bundle_path": bundle_path,
        "operation": {
            "name": "compare",
            "query": "semantic_relation",
            "claim": relation_claim(result.relation),
            "relation": result.relation,
            "mode": "contract",
            "authority": "ratified",
            "pins_digest": comparison_pins_digest(subjects),
            "portable_witness": bool(result.witnesses),
        },
        "subjects": subjects,
        "solver_policy": result.solver_params,
    }
    if full:
        payload["evidence"] = {
            "z3_version": result.z3_version,
            "cvc5_version": result.cvc5_version,
            "queries": [query.to_dict(full=True) for query in result.queries],
            "witnesses": list(result.witnesses),
            "replay_plans": [
                {
                    "witness_id": witness["witness_id"],
                    "plan": witness["replay_plan"],
                }
                for witness in result.witnesses
            ],
        }
    return payload


def write_compare_evidence_bundle(result: CompareResult, out_dir: Path) -> dict[str, Any]:
    """Write concise summary plus full replayable comparison evidence."""
    out_dir.mkdir(parents=True, exist_ok=True)
    witnesses_dir = out_dir / "witnesses"
    witnesses_dir.mkdir(parents=True, exist_ok=True)
    summary = build_compare_summary(result, bundle_path=str(out_dir))
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    witness_files: dict[str, str] = {}
    for witness in result.witnesses:
        relative = f"witnesses/{witness['witness_id']}.json"
        (out_dir / relative).write_text(json.dumps(witness, indent=2) + "\n", encoding="utf-8")
        witness_files[witness["witness_id"]] = relative
    bundle = build_compare_summary(result, full=True, bundle_path=str(out_dir))
    bundle["schema_version"] = "underspec.bundle/v1"
    bundle["witness_files"] = witness_files
    bundle["z3_version"] = result.z3_version
    bundle["cvc5_version"] = result.cvc5_version
    bundle["solver_params"] = result.solver_params
    (out_dir / "bundle.json").write_text(json.dumps(bundle, indent=2) + "\n", encoding="utf-8")
    return summary


def build_semantic_compare_summary(
    result: SemanticCompareResult,
    *,
    bundle_path: str | None = None,
) -> dict[str, Any]:
    summary = build_compare_summary(result.comparison, bundle_path=bundle_path)
    modes = [
        "probe" if isinstance(subject, Probe) else "contract"
        for subject in (result.left, result.right)
    ]
    summary["subjects"] = [
        _semantic_subject_record(result.left, result.comparison, "left"),
        _semantic_subject_record(result.right, result.comparison, "right"),
    ]
    operation = summary["operation"]
    operation["mode"] = "mixed" if len(set(modes)) > 1 else modes[0]
    operation["authority"] = {"probe": "agent_authored", "mixed": "mixed", "contract": "ratified"}[
        operation["mode"]
    ]
    if any(mode == "probe" for mode in modes):
        operation["claim"] = f"{result.relation}_within_declared_probe_scope"
    return summary


def write_semantic_compare_evidence_bundle(
    result: SemanticCompareResult, out_dir: Path
) -> dict[str, Any]:
    summary = build_semantic_compare_summary(result, bundle_path=str(out_dir))
    write_compare_evidence_bundle(result.comparison, out_dir)
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    bundle_path = out_dir / "bundle.json"
    bundle = json.loads(bundle_path.read_text(encoding="utf-8"))
    bundle.update(
        {
            "operation": summary["operation"],
            "subjects": summary["subjects"],
        }
    )
    bundle_path.write_text(json.dumps(bundle, indent=2) + "\n", encoding="utf-8")
    return summary


def replay_comparison_witness(
    left: FormalModel,
    right: FormalModel,
    raw: Mapping[str, Any],
    *,
    allow_digest_mismatch: bool = False,
    source_file: str | None = None,
) -> ReplayOutcome:
    """Replay comparison witnesses without importing or invoking a solver."""
    diagnostics: list[Diagnostic] = []
    if raw.get("schema_version") != WITNESS_SCHEMA_VERSION:
        diagnostics.append(
            Diagnostic(
                "unsupported_schema_version",
                "$.schema_version",
                f"expected {WITNESS_SCHEMA_VERSION!r}",
            )
        )
    witness_id = raw.get("witness_id")
    if not isinstance(witness_id, str) or not witness_id:
        diagnostics.append(Diagnostic("invalid_id", "$.witness_id", "witness_id must be non-empty"))
        witness_id = ""
    kind = raw.get("kind")
    if not isinstance(kind, str) or kind not in {
        "comparison_left_only",
        "comparison_right_only",
        "comparison_overlap",
    }:
        diagnostics.append(
            Diagnostic("invalid_witness_kind", "$.kind", f"unsupported kind {kind!r}")
        )
    digests = raw.get("subject_digests")
    pins = raw.get("reading_pins")
    observers = raw.get("observer_pins")
    if (
        not isinstance(digests, dict)
        or not isinstance(pins, dict)
        or not isinstance(observers, dict)
    ):
        diagnostics.append(
            Diagnostic("invalid_witness", "$", "comparison bindings must be objects")
        )
    if diagnostics:
        raise UnderspecError(diagnostics)
    assert isinstance(digests, dict)
    assert isinstance(pins, dict)
    assert isinstance(observers, dict)
    if any(set(fields) != {"left", "right"} for fields in (digests, pins, observers)):
        raise UnderspecError(
            [Diagnostic("invalid_witness", "$", "expected exact left/right bindings")]
        )
    binding = {
        "subject_digests": digests,
        "reading_pins": pins,
        "observer_pins": observers,
    }
    if raw.get("operation_pin_digest") != sha256_json(binding):
        raise UnderspecError(
            [
                Diagnostic(
                    "operation_pin_mismatch",
                    "$.operation_pin_digest",
                    "comparison Witness operation pins do not match",
                )
            ]
        )
    if raw.get("expected_verdict") != kind:
        raise UnderspecError(
            [
                Diagnostic(
                    "invalid_expected_verdict",
                    "$.expected_verdict",
                    f"kind {kind!r} requires the same expected_verdict",
                )
            ]
        )
    left_pin = _validate_reading_pin(left, pins.get("left"), "left")
    right_pin = _validate_reading_pin(right, pins.get("right"), "right")
    left_obs_id = _decode_observer_pin(observers.get("left"))
    right_obs_id = _decode_observer_pin(observers.get("right"))
    left_observer = _resolve_observer(left, left_obs_id, "left")
    right_observer = _resolve_observer(right, right_obs_id, "right")
    digest_match = (
        digests.get("left") == left.model_ast_digest
        and digests.get("right") == right.model_ast_digest
    )
    if not digest_match and not allow_digest_mismatch:
        raise UnderspecError(
            [
                Diagnostic(
                    "digest_mismatch",
                    "$.subject_digests",
                    "comparison Witness does not match both exact subject digests",
                )
            ]
        )
    try:
        x_left = parse_var_record(raw.get("input"), left.inputs, "$.input", "root.x")
        x_right = parse_var_record(raw.get("input"), right.inputs, "$.input", "root.x")
    except ValueValidationError as exc:
        return ReplayOutcome(
            witness_id,
            str(kind),
            False,
            digest_match,
            f"invalid input at {exc.path}: {exc.message}",
            source_file,
        )
    input_fails = [
        *(f"left:{item}" for item in eval_domain_ok(left, x_left)),
        *(f"right:{item}" for item in eval_domain_ok(right, x_right)),
    ]
    if input_fails and kind == "comparison_overlap":
        return ReplayOutcome(
            witness_id,
            str(kind),
            False,
            digest_match,
            f"input violates domains: {', '.join(input_fails)}",
            source_file,
        )

    source = (
        "left"
        if kind == "comparison_left_only"
        else "right"
        if kind == "comparison_right_only"
        else None
    )
    if source is not None:
        subject = left if source == "left" else right
        target = right if source == "left" else left
        subject_pin = left_pin if source == "left" else right_pin
        target_pin = right_pin if source == "left" else left_pin
        subject_observer = left_observer if source == "left" else right_observer
        target_observer = right_observer if source == "left" else left_observer
        subject_x = x_left if source == "left" else x_right
        target_x = x_right if source == "left" else x_left
        try:
            source_json = raw.get("behavior")
            source_b = parse_var_record(source_json, subject.behavior, "$.behavior", "root.b")
        except ValueValidationError as exc:
            return ReplayOutcome(
                witness_id,
                str(kind),
                False,
                digest_match,
                f"invalid behavior at {exc.path}: {exc.message}",
                source_file,
            )
        if eval_domain_ok(subject, subject_x):
            return ReplayOutcome(
                witness_id,
                str(kind),
                False,
                digest_match,
                "source input is outside the source domain",
                source_file,
            )
        failures = eval_behavior_failures(subject, subject_x, source_b, subject_pin)
        if failures:
            return ReplayOutcome(
                witness_id,
                str(kind),
                False,
                digest_match,
                f"source behavior rejected: {', '.join(failures)}",
                source_file,
            )
        source_obs = _observe(subject_observer, subject_x, source_b)
        expected = raw.get("observer_values")
        if not isinstance(expected, list) or len(expected) != 1:
            return ReplayOutcome(
                witness_id,
                str(kind),
                False,
                digest_match,
                "directional observer_values must contain one value",
                source_file,
            )
        identity_type = RecordType(tuple(sorted(subject.behavior.items())), nominal_id="root.b")
        expected_value = _parse_observer_json(expected[0], subject_observer, identity_type)
        if not values_equal(source_obs, expected_value):
            return ReplayOutcome(
                witness_id,
                str(kind),
                False,
                digest_match,
                "recorded source observation does not replay",
                source_file,
            )
        target_cardinality = _record_cardinality(target.behavior)
        if target_cardinality > MAX_DIRECTIONAL_REPLAY_VALUES:
            return ReplayOutcome(
                witness_id,
                str(kind),
                False,
                digest_match,
                "directional comparison replay exceeds the bounded value cap",
                source_file,
            )
        if not eval_domain_ok(target, target_x):
            for target_json in _record_values(target.behavior):
                target_b = parse_var_record(
                    target_json, target.behavior, "$.target_behavior", "root.b"
                )
                if eval_behavior_failures(target, target_x, target_b, target_pin):
                    continue
                if values_equal(
                    source_obs,
                    _observe(target_observer, target_x, target_b),
                ):
                    return ReplayOutcome(
                        witness_id,
                        str(kind),
                        False,
                        digest_match,
                        "an admitted observation-equivalent counterpart exists",
                        source_file,
                    )
        return ReplayOutcome(
            witness_id,
            str(kind),
            True,
            digest_match,
            f"{source}-only observation verified by finite replay",
            source_file,
        )

    try:
        left_b = parse_var_record(raw.get("behavior"), left.behavior, "$.behavior", "root.b")
        right_b = parse_var_record(
            raw.get("behavior_alt"), right.behavior, "$.behavior_alt", "root.b"
        )
    except ValueValidationError as exc:
        return ReplayOutcome(
            witness_id,
            str(kind),
            False,
            digest_match,
            f"invalid comparison behavior at {exc.path}: {exc.message}",
            source_file,
        )
    left_failures = eval_behavior_failures(left, x_left, left_b, left_pin)
    right_failures = eval_behavior_failures(right, x_right, right_b, right_pin)
    if left_failures or right_failures:
        return ReplayOutcome(
            witness_id,
            str(kind),
            False,
            digest_match,
            f"overlap behaviors rejected: left={left_failures}, right={right_failures}",
            source_file,
        )
    left_value = _observe(left_observer, x_left, left_b)
    right_value = _observe(right_observer, x_right, right_b)
    if not values_equal(left_value, right_value):
        return ReplayOutcome(
            witness_id,
            str(kind),
            False,
            digest_match,
            "overlap observations are not equal",
            source_file,
        )
    values = raw.get("observer_values")
    if not isinstance(values, list) or len(values) != 2:
        return ReplayOutcome(
            witness_id,
            str(kind),
            False,
            digest_match,
            "overlap observer_values must contain two values",
            source_file,
        )
    left_type = RecordType(tuple(sorted(left.behavior.items())), nominal_id="root.b")
    right_type = RecordType(tuple(sorted(right.behavior.items())), nominal_id="root.b")
    expected_left = _parse_observer_json(values[0], left_observer, left_type)
    expected_right = _parse_observer_json(values[1], right_observer, right_type)
    if not values_equal(left_value, expected_left) or not values_equal(right_value, expected_right):
        return ReplayOutcome(
            witness_id,
            str(kind),
            False,
            digest_match,
            "recorded overlap observations do not replay",
            source_file,
        )
    return ReplayOutcome(
        witness_id,
        str(kind),
        True,
        digest_match,
        "shared observation verified",
        source_file,
    )


def _validate_interfaces(
    left: FormalModel,
    right: FormalModel,
    left_observer: Observer | None,
    right_observer: Observer | None,
) -> None:
    diagnostics: list[Diagnostic] = []
    for path, a_map, b_map in (
        ("$.inputs", left.inputs, right.inputs),
        ("$.behavior", left.behavior, right.behavior),
    ):
        if set(a_map) != set(b_map):
            diagnostics.append(
                Diagnostic(
                    "incompatible_interfaces",
                    path,
                    f"left fields {sorted(a_map)} != right fields {sorted(b_map)}",
                )
            )
            continue
        for name in sorted(a_map):
            if not _types_structurally_match(a_map[name], b_map[name]):
                diagnostics.append(
                    Diagnostic(
                        "incompatible_interfaces",
                        f"{path}.{name}",
                        f"field {name!r} has incompatible left/right types",
                    )
                )
    left_output = (
        _ast_type_to_typedef(left_observer.ast["type"])
        if left_observer is not None
        else RecordType(tuple(sorted(left.behavior.items())), nominal_id="root.b")
    )
    right_output = (
        _ast_type_to_typedef(right_observer.ast["type"])
        if right_observer is not None
        else RecordType(tuple(sorted(right.behavior.items())), nominal_id="root.b")
    )
    if not _types_structurally_match(left_output, right_output):
        diagnostics.append(
            Diagnostic(
                "incompatible_observers",
                "$.observers",
                "selected Observer output interfaces are incompatible",
            )
        )
    if diagnostics:
        raise UnderspecError(diagnostics)


def _validate_reading_pin(
    model: FormalModel, raw: Mapping[str, str] | Any, side: str
) -> dict[str, str]:
    if not isinstance(raw, Mapping) or not all(
        isinstance(key, str) and isinstance(value, str) for key, value in raw.items()
    ):
        raise UnderspecError(
            [
                Diagnostic(
                    "invalid_reading_pin",
                    f"--{side}-reading",
                    "reading pin must be a group-to-reading mapping",
                )
            ]
        )
    pin = dict(raw)
    groups = {group.id: group for group in model.competing_readings}
    diagnostics: list[Diagnostic] = []
    for group_id in sorted(groups):
        if group_id not in pin:
            diagnostics.append(
                Diagnostic(
                    "missing_reading_pin",
                    f"--{side}-reading",
                    f"reading group {group_id!r} must be explicitly pinned",
                )
            )
        elif pin[group_id] not in {reading.id for reading in groups[group_id].readings}:
            diagnostics.append(
                Diagnostic(
                    "invalid_reading_pin",
                    f"--{side}-reading",
                    f"unknown reading {pin[group_id]!r} for group {group_id!r}",
                )
            )
    for group_id in sorted(set(pin) - set(groups)):
        diagnostics.append(
            Diagnostic(
                "invalid_reading_pin",
                f"--{side}-reading",
                f"unknown reading group {group_id!r}",
            )
        )
    if diagnostics:
        raise UnderspecError(diagnostics)
    return pin


def _resolve_observer(model: FormalModel, observer_id: str | None, side: str) -> Observer | None:
    if observer_id is None:
        return None
    observer = next((item for item in model.observers if item.id == observer_id), None)
    if observer is None:
        raise UnderspecError(
            [
                Diagnostic(
                    "invalid_observer_pin",
                    f"--{side}-observer",
                    f"unknown Observer {observer_id!r}; omit it only for identity observation",
                )
            ]
        )
    return observer


def _domain_exprs(
    model: FormalModel,
    ctx: SmtContext,
    env: dict[str, tuple[Any, TypeDef]],
    *,
    nominal_map: dict[str, str] | None = None,
) -> list[str]:
    return [
        _lower(
            ctx,
            _rebase_nominal_ids(constraint.ast, nominal_map or {}),
            env,
        )
        for constraint in model.domain_constraints
    ]


def _behavior_exprs(
    model: FormalModel,
    ctx: SmtContext,
    env: dict[str, tuple[Any, TypeDef]],
    pin: dict[str, str],
    *,
    nominal_map: dict[str, str] | None = None,
) -> list[str]:
    expressions: list[str] = []
    for item in (*model.assumptions, *model.obligations):
        expressions.append(_lower(ctx, _rebase_nominal_ids(item.ast, nominal_map or {}), env))
    for group in sorted(model.competing_readings, key=lambda item: item.id):
        reading = next(item for item in group.readings if item.id == pin[group.id])
        expressions.append(_lower(ctx, _rebase_nominal_ids(reading.ast, nominal_map or {}), env))
    return expressions


def _observer_expr(
    observer: Observer | None,
    ctx: SmtContext,
    env: dict[str, tuple[Any, TypeDef]],
    identity_term: str,
    *,
    nominal_map: dict[str, str] | None = None,
) -> str:
    if observer is None:
        return identity_term
    return ctx._ls(_rebase_nominal_ids(observer.ast, nominal_map or {}), env)


def _lower(ctx: SmtContext, ast: dict[str, Any], env: dict[str, tuple[Any, TypeDef]]) -> str:
    value = ctx.lower(ast, env)
    assert isinstance(value, str)
    return value


def _and(parts: list[str]) -> str:
    if not parts:
        return "true"
    if len(parts) == 1:
        return parts[0]
    return f"(and {' '.join(parts)})"


def _equality(left: str, right: str) -> str:
    return f"(= {left} {right})"


def _extend_nominal_id_map(mapping: dict[str, str], source: TypeDef, target: TypeDef) -> None:
    if isinstance(source, EnumType) and isinstance(target, EnumType):
        mapping[source.nominal_id] = target.nominal_id
    elif isinstance(source, RecordType) and isinstance(target, RecordType):
        if source.nominal_id is not None and target.nominal_id is not None:
            mapping[source.nominal_id] = target.nominal_id
        for (_, source_field), (_, target_field) in zip(source.fields, target.fields, strict=True):
            _extend_nominal_id_map(mapping, source_field, target_field)
    elif (
        (isinstance(source, OptionalType) and isinstance(target, OptionalType))
        or (isinstance(source, SeqType) and isinstance(target, SeqType))
        or (isinstance(source, SetType) and isinstance(target, SetType))
    ):
        _extend_nominal_id_map(mapping, source.of, target.of)


def _directional_witness(
    left: FormalModel,
    right: FormalModel,
    ctx: SmtContext,
    model: Any,
    kind: str,
    source: str,
    left_pin: dict[str, str],
    right_pin: dict[str, str],
    left_observer: Observer | None,
    right_observer: Observer | None,
    left_observer_id: str | None,
    right_observer_id: str | None,
) -> dict[str, Any]:
    x_json = ctx.decode_z3_var(model, "x", left.inputs, "root.x")
    term = "bl" if source == "left" else "br"
    behavior = ctx.decode_z3_var(model, term, left.behavior, "root.b")
    subject = left if source == "left" else right
    subject_observer = left_observer if source == "left" else right_observer
    x_value = parse_var_record(x_json, subject.inputs, "$.input", "root.x")
    b_value = parse_var_record(behavior, subject.behavior, "$.behavior", "root.b")
    observation = value_to_json(_observe(subject_observer, x_value, b_value))
    return _comparison_witness(
        left,
        right,
        left_pin,
        right_pin,
        left_observer_id,
        right_observer_id,
        kind=kind,
        input_value=x_json,
        behavior=behavior,
        behavior_alt=None,
        observer_values=[observation],
        source=source,
    )


def _overlap_witness(
    left: FormalModel,
    right: FormalModel,
    ctx: SmtContext,
    model: Any,
    left_pin: dict[str, str],
    right_pin: dict[str, str],
    left_observer: Observer | None,
    right_observer: Observer | None,
    left_observer_id: str | None,
    right_observer_id: str | None,
) -> dict[str, Any]:
    x_json = ctx.decode_z3_var(model, "x", left.inputs, "root.x")
    left_json = ctx.decode_z3_var(model, "bl", left.behavior, "root.b")
    right_json = ctx.decode_z3_var(model, "br", left.behavior, "root.b")
    x_left = parse_var_record(x_json, left.inputs, "$.input", "root.x")
    x_right = parse_var_record(x_json, right.inputs, "$.input", "root.x")
    left_b = parse_var_record(left_json, left.behavior, "$.behavior", "root.b")
    right_b = parse_var_record(right_json, right.behavior, "$.behavior_alt", "root.b")
    observations = [
        value_to_json(_observe(left_observer, x_left, left_b)),
        value_to_json(_observe(right_observer, x_right, right_b)),
    ]
    return _comparison_witness(
        left,
        right,
        left_pin,
        right_pin,
        left_observer_id,
        right_observer_id,
        kind="comparison_overlap",
        input_value=x_json,
        behavior=left_json,
        behavior_alt=right_json,
        observer_values=observations,
    )


def _comparison_witness(
    left: FormalModel,
    right: FormalModel,
    left_pin: dict[str, str],
    right_pin: dict[str, str],
    left_observer_id: str | None,
    right_observer_id: str | None,
    *,
    kind: str,
    input_value: dict[str, Any],
    behavior: dict[str, Any],
    behavior_alt: dict[str, Any] | None,
    observer_values: list[Any],
    source: str | None = None,
) -> dict[str, Any]:
    observer_pins = {
        "left": _observer_pin(left_observer_id),
        "right": _observer_pin(right_observer_id),
    }
    digest_payload = {
        "subject_digests": {
            "left": left.model_ast_digest,
            "right": right.model_ast_digest,
        },
        "reading_pins": {"left": dict(left_pin), "right": dict(right_pin)},
        "observer_pins": observer_pins,
    }
    plan = {
        "engine": "pure-typed-ast",
        "strategy": "finite-enumeration" if source is not None else "concrete-pair",
        "source": source,
        "checks": (
            [
                {"subject": source, "admitted": True},
                {
                    "subject": "right" if source == "left" else "left",
                    "observation_equivalent_counterpart": False,
                },
            ]
            if source is not None
            else [
                {"subject": "left", "admitted": True},
                {"subject": "right", "admitted": True},
                {"observations": "equal"},
            ]
        ),
    }
    witness: dict[str, Any] = {
        "schema_version": WITNESS_SCHEMA_VERSION,
        **digest_payload,
        "operation_pin_digest": sha256_json(digest_payload),
        "witness_id": "",
        "kind": kind,
        "input": input_value,
        "behavior": behavior,
        "observer_values": observer_values,
        "replay_plan": plan,
        "expected_verdict": kind,
    }
    if behavior_alt is not None:
        witness["behavior_alt"] = behavior_alt
    witness["witness_id"] = comparison_witness_id(witness)
    return witness


def comparison_witness_id(witness: Mapping[str, Any]) -> str:
    digest = sha256_json({**witness, "witness_id": ""})
    return f"compare_{digest.split(':')[1][:12]}"


def _filter_relation_witnesses(relation: str, witnesses: list[dict[str, Any]]) -> None:
    keep: set[str]
    if relation == "equivalent":
        keep = set()
    elif relation == "left_refines_right":
        keep = {"comparison_right_only", "comparison_overlap"}
    elif relation == "right_refines_left":
        keep = {"comparison_left_only", "comparison_overlap"}
    else:
        keep = {
            "comparison_left_only",
            "comparison_right_only",
            "comparison_overlap",
        }
    witnesses[:] = [witness for witness in witnesses if witness["kind"] in keep]


def _subject_record(result: CompareResult, side: str) -> dict[str, Any]:
    model = result.left if side == "left" else result.right
    pin = result.left_reading_pin if side == "left" else result.right_reading_pin
    observer = result.left_observer_id if side == "left" else result.right_observer_id
    return {
        "role": side,
        "schema_version": model.schema_version,
        "id": model.id,
        "mode": "contract",
        "authority": "ratified",
        "digest": model.model_ast_digest,
        "source_clauses_digest": model.source_clauses_digest,
        "reading_pin": dict(pin),
        "observer_pin": _observer_pin(observer),
        "declared_scope": "fully_typed_pinned_contract",
    }


def _semantic_subject_record(
    subject: Probe | FormalModel,
    comparison: CompareResult,
    side: str,
) -> dict[str, Any]:
    pin = comparison.left_reading_pin if side == "left" else comparison.right_reading_pin
    observer = comparison.left_observer_id if side == "left" else comparison.right_observer_id
    payload: dict[str, Any] = {
        "role": side,
        "schema_version": subject.schema_version,
        "id": subject.id,
        "digest": subject.model_ast_digest,
        "reading_pin": dict(pin),
        "observer_pin": _observer_pin(observer),
    }
    if isinstance(subject, Probe):
        payload.update(
            {
                "mode": "probe",
                "authority": "agent_authored",
                "declared_scope": list(subject.declared_scope),
                "anchor": subject.anchor,
            }
        )
    else:
        payload.update(
            {
                "mode": "contract",
                "authority": "ratified",
                "source_clauses_digest": subject.source_clauses_digest,
                "declared_scope": "fully_typed_pinned_contract",
            }
        )
    return payload


def comparison_pins_digest(subjects: list[dict[str, Any]]) -> str:
    """v1 operations group by side. Witness replay separately verifies the field maps."""
    return sha256_json(
        {
            subject["role"]: {
                "subject_digest": subject["digest"],
                "reading_pin": subject["reading_pin"],
                "observer_pin": subject["observer_pin"],
            }
            for subject in subjects
        }
    )


def _observer_pin(observer_id: str | None) -> str:
    return "identity" if observer_id is None else observer_id


def _decode_observer_pin(raw: Any) -> str | None:
    if raw == "identity":
        return None
    if isinstance(raw, str) and raw:
        return raw
    return ""


def comparison_relation(left_only: str, right_only: str, overlap: str) -> str:
    """Classify three completed directional and intersection queries."""
    if left_only == right_only == "unsat":
        return "equivalent"
    if overlap == "unsat":
        return "disjoint"
    if left_only == "unsat":
        return "left_refines_right"
    if right_only == "unsat":
        return "right_refines_left"
    return "overlapping"


def relation_claim(relation: str) -> str:
    return {
        "equivalent": "pinned_contracts_observationally_equivalent",
        "left_refines_right": "left_subset_of_right_proper_refinement",
        "right_refines_left": "right_subset_of_left_proper_refinement",
        "overlapping": "pinned_contract_observation_sets_overlap_without_refinement",
        "disjoint": "pinned_contract_observation_sets_are_disjoint",
        "unknown": "comparison_result_incomplete",
    }[relation]


def _observe(observer: Observer | None, x_value: RecordValue, b_value: RecordValue) -> RuntimeValue:
    if observer is None:
        return b_value
    return eval_ast(observer.ast, {"x": x_value, "b": b_value})


def _parse_observer_json(
    raw: Any, observer: Observer | None, identity_type: TypeDef
) -> RuntimeValue:
    from underspec.evaluate import parse_value

    typ = _ast_type_to_typedef(observer.ast["type"]) if observer is not None else identity_type
    return parse_value(raw, typ, "$.observer_value")


def _record_values(var_map: Mapping[str, TypeDef]) -> Iterator[dict[str, Any]]:
    fields = sorted(var_map)
    for values in itertools.product(*(_type_values(var_map[name]) for name in fields)):
        yield dict(zip(fields, values, strict=True))


def _record_cardinality(var_map: Mapping[str, TypeDef]) -> int | float:
    return math.prod(_type_cardinality(var_map[name]) for name in sorted(var_map))


def _type_cardinality(typ: TypeDef) -> int | float:
    if isinstance(typ, BoolType):
        return 2
    if isinstance(typ, IntType):
        if typ.values is not None:
            return len(typ.values)
        if typ.min_val is None or typ.max_val is None:
            return math.inf
        return typ.max_val - typ.min_val + 1
    if isinstance(typ, EnumType):
        return len(typ.values)
    if isinstance(typ, OptionalType):
        return 1 + _type_cardinality(typ.of)
    if isinstance(typ, RecordType):
        return math.prod(_type_cardinality(field_type) for _, field_type in typ.fields)
    if isinstance(typ, SeqType):
        elem = _type_cardinality(typ.of)
        return sum(elem**size for size in range(typ.max_len + 1))
    if isinstance(typ, SetType):
        elem = _type_cardinality(typ.of)
        if isinstance(elem, float):
            return elem
        return sum(math.comb(elem, size) for size in range(min(typ.max_len, elem) + 1))
    raise AssertionError(f"unsupported finite type {type(typ).__name__}")


def _type_values(typ: TypeDef) -> Iterator[Any]:
    if isinstance(typ, BoolType):
        yield False
        yield True
    elif isinstance(typ, IntType):
        if typ.values is not None:
            yield from typ.values
        else:
            assert typ.min_val is not None and typ.max_val is not None
            yield from range(typ.min_val, typ.max_val + 1)
    elif isinstance(typ, EnumType):
        yield from typ.values
    elif isinstance(typ, OptionalType):
        yield None
        for value in _type_values(typ.of):
            yield {"$some": value} if isinstance(typ.of, OptionalType) else value
    elif isinstance(typ, RecordType):
        names = [name for name, _ in typ.fields]
        value_iters = [_type_values(field_type) for _, field_type in typ.fields]
        for field_values in itertools.product(*value_iters):
            yield dict(zip(names, field_values, strict=True))
    elif isinstance(typ, SeqType):
        for size in range(typ.max_len + 1):
            for sequence_values in itertools.product(*(_type_values(typ.of) for _ in range(size))):
                yield list(sequence_values)
    elif isinstance(typ, SetType):
        finite_values = list(_type_values(typ.of))
        for size in range(typ.max_len + 1):
            for selected in itertools.combinations(finite_values, size):
                yield sorted(selected, key=canonical_json)
    else:
        raise AssertionError(f"unsupported finite type {type(typ).__name__}")
