"""Primitives 1-5: vacuity, consistency/MUS, 3-tier totality, divergence, competing readings."""

from __future__ import annotations

import itertools
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from underspec import WITNESS_SCHEMA_VERSION
from underspec.decisions import (
    DecisionsFreshness,
    DecisionsLedger,
    evaluate_decisions_freshness,
)
from underspec.drift import DriftReport, check_prose_drift
from underspec.errors import Diagnostic, UnderspecError
from underspec.evaluate import (
    eval_behavior_failures,
    eval_domain_ok,
    load_witness_file,
    matching_permitted_variations,
    parse_var_record,
    replay_witness,
)
from underspec.model import CompetingGroup, FormalModel, Observer
from underspec.smt import SmtContext, SmtLoweringError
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

# Tier thresholds for 3-tier totality solving (ADR-0002).
TIER1_DOMAIN_CAP = 64
TIER2_BEHAVIOR_CAP = 32
MAX_SANITY_WITNESSES = 2


@dataclass(frozen=True, slots=True)
class BlameItem:
    id: str
    kind: str  # "obligation" | "assumption" | "domain_constraint" | "reading"
    source_clauses: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "source_clauses": list(self.source_clauses),
        }


@dataclass(frozen=True, slots=True)
class FindingGroup:
    group_id: str
    kind: str
    observer_id: str | None
    permitted: bool
    permitted_by: tuple[str, ...]
    total_count: int
    count_is_exact: bool
    blame_core: tuple[BlameItem, ...]
    witnesses: tuple[dict[str, Any], ...]
    reading_profile: dict[str, str] = field(default_factory=dict)

    def to_summary_dict(self, *, sample_cap: int = 3) -> dict[str, Any]:
        return {
            "group_id": self.group_id,
            "kind": self.kind,
            "observer_id": self.observer_id,
            "permitted": self.permitted,
            "permitted_by": list(self.permitted_by),
            "total_count": self.total_count,
            "count_is_exact": self.count_is_exact,
            "blame_core": [b.to_dict() for b in self.blame_core],
            "sample_witnesses": list(self.witnesses[:sample_cap]),
        }

    def to_bundle_dict(self) -> dict[str, Any]:
        return {
            "group_id": self.group_id,
            "kind": self.kind,
            "observer_id": self.observer_id,
            "permitted": self.permitted,
            "permitted_by": list(self.permitted_by),
            "total_count": self.total_count,
            "count_is_exact": self.count_is_exact,
            "blame_core": [b.to_dict() for b in self.blame_core],
            "reading_profile": dict(self.reading_profile),
            "witness_ids": [w["witness_id"] for w in self.witnesses],
        }


@dataclass(frozen=True, slots=True)
class ProfileVerdict:
    profile: dict[str, str]
    vacuity_ok: bool | None
    consistency: str  # "sat" | "unsat" | "unknown"
    totality: str  # "total" | "hole_found" | "unknown"
    totality_tier: str  # "tier1" | "tier2" | "tier3" | "skipped"
    divergence_by_observer: dict[str, str]  # "found" | "none" | "unknown" | "skipped"
    incomplete_reasons: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "profile": dict(self.profile),
            "vacuity_ok": self.vacuity_ok,
            "consistency": self.consistency,
            "totality": self.totality,
            "totality_tier": self.totality_tier,
            "divergence_by_observer": dict(self.divergence_by_observer),
            "incomplete_reasons": list(self.incomplete_reasons),
        }


@dataclass(frozen=True, slots=True)
class CheckResult:
    model: FormalModel
    reading_profile: dict[str, str]
    profiles_evaluated: tuple[ProfileVerdict, ...]
    total_profile_count: int
    findings: tuple[FindingGroup, ...]
    witnesses: tuple[dict[str, Any], ...]
    sanity_witnesses: tuple[dict[str, Any], ...]
    warnings: tuple[Diagnostic, ...]
    incomplete_reasons: tuple[str, ...]
    drift: DriftReport
    skip_source_check: bool
    z3_version: str
    cvc5_version: str | None
    solver_params: dict[str, Any]
    command: str = "check"
    decisions_freshness: DecisionsFreshness | None = None

    @property
    def has_actionable_findings(self) -> bool:
        return any(not f.permitted for f in self.findings)

    @property
    def status(self) -> str:
        # Precedence: actionable findings (10) -> incomplete (20) -> clean (0).
        if self.has_actionable_findings:
            return "findings"
        if self.incomplete_reasons:
            return "incomplete"
        return "clean"

    @property
    def exit_code(self) -> int:
        s = self.status
        if s == "findings":
            return 10
        if s == "incomplete":
            return 20
        return 0

    @property
    def full_spec_clean_eligible(self) -> bool:
        if self.status != "clean":
            return False
        if self.skip_source_check or self.drift.substantive:
            return False
        return self.model.full_spec_clean_eligible

    @property
    def clean_scope(self) -> str | None:
        if self.status != "clean":
            return None
        return "full_spec" if self.full_spec_clean_eligible else "model_only"


# ---------------------------------------------------------------------------
# Reading pin / profile resolution
# ---------------------------------------------------------------------------


def parse_reading_flags(flags: list[str] | None) -> dict[str, str]:
    pins: dict[str, str] = {}
    for item in flags or []:
        if "=" not in item:
            raise UnderspecError(
                [
                    Diagnostic(
                        "invalid_reading_pin",
                        "--reading",
                        f"expected <group>=<reading>, got {item!r}",
                    )
                ]
            )
        gid, rid = item.split("=", 1)
        gid, rid = gid.strip(), rid.strip()
        if not gid or not rid:
            raise UnderspecError(
                [
                    Diagnostic(
                        "invalid_reading_pin",
                        "--reading",
                        f"invalid reading pin {item!r}",
                    )
                ]
            )
        pins[gid] = rid
    return pins


def load_decision_pins(decisions_path: Path | None) -> dict[str, str]:
    if decisions_path is None:
        return {}
    try:
        raw = json.loads(decisions_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise UnderspecError(
            [Diagnostic("decisions_error", "--decisions", f"cannot read decisions file: {exc}")]
        ) from exc
    if not isinstance(raw, dict):
        raise UnderspecError(
            [Diagnostic("decisions_error", "--decisions", "decisions file must be a JSON object")]
        )
    pins = raw.get("pinned_readings", {})
    if not isinstance(pins, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in pins.items()
    ):
        raise UnderspecError(
            [
                Diagnostic(
                    "invalid_reading_pin",
                    "$.pinned_readings",
                    "pinned_readings must be an object mapping group->reading",
                )
            ]
        )
    return dict(pins)


def validate_pins_against_model(model: FormalModel, pins: dict[str, str]) -> None:
    group_map = {g.id: g for g in model.competing_readings}
    diags: list[Diagnostic] = []
    for gid, rid in sorted(pins.items()):
        if gid not in group_map:
            diags.append(
                Diagnostic(
                    "invalid_reading_pin",
                    "--reading",
                    f"unknown competing_readings group {gid!r}",
                )
            )
            continue
        if rid not in {r.id for r in group_map[gid].readings}:
            diags.append(
                Diagnostic(
                    "invalid_reading_pin",
                    "--reading",
                    f"unknown reading {rid!r} in group {gid!r}",
                )
            )
    if diags:
        raise UnderspecError(diags)


def expand_profiles(model: FormalModel, pins: dict[str, str]) -> tuple[list[dict[str, str]], int]:
    """Expand unpinned competing_readings into labeled profiles (never silently pinning)."""
    validate_pins_against_model(model, pins)
    if not model.competing_readings:
        return [{}], 1
    choices: list[list[tuple[str, str]]] = []
    for grp in sorted(model.competing_readings, key=lambda g: g.id):
        if grp.id in pins:
            choices.append([(grp.id, pins[grp.id])])
        else:
            choices.append([(grp.id, r.id) for r in grp.readings])
    total = 1
    for ch in choices:
        total *= len(ch)
    profiles = [dict(combo) for combo in itertools.product(*choices)]
    return profiles, total


# ---------------------------------------------------------------------------
# Main `check` runner (primitives 1-5)
# ---------------------------------------------------------------------------


def run_check(
    model: FormalModel,
    *,
    config: SolverConfig,
    cli_pins: dict[str, str] | None = None,
    decision_pins: dict[str, str] | None = None,
    decisions_ledger: DecisionsLedger | None = None,
    skip_source_check: bool = False,
    model_dir: Path | None = None,
    out_dir: Path | None = None,
) -> CheckResult:
    """Run primitives 1-5 against `model` with deterministic Z3 defaults."""
    merged_pins = dict(decisions_ledger.pinned_readings if decisions_ledger else {})
    merged_pins.update(decision_pins or {})
    merged_pins.update(cli_pins or {})
    profiles, total_profiles = expand_profiles(model, merged_pins)

    expected_src_sha = (
        decisions_ledger.trust_gate.source_file_sha256
        if (decisions_ledger is not None and decisions_ledger.trust_gate is not None)
        else None
    )
    drift = (
        DriftReport()
        if skip_source_check
        else check_prose_drift(
            model, base_dir=model_dir, expected_source_file_sha256=expected_src_sha
        )
    )
    freshness = (
        evaluate_decisions_freshness(model, decisions_ledger, drift)
        if decisions_ledger is not None
        else None
    )

    warnings: list[Diagnostic] = list(drift.warnings)
    incomplete_reasons: set[str] = set(drift.incomplete_reasons)

    smt_dir = (out_dir / "smt") if (out_dir is not None and config.keep_smt) else None
    session = SolverSession(config, smt_dir=smt_dir)

    findings: list[FindingGroup] = []
    all_witnesses: list[dict[str, Any]] = []
    sanity_witnesses: list[dict[str, Any]] = []
    witness_counter = 0

    def next_wid() -> str:
        nonlocal witness_counter
        witness_counter += 1
        return f"w_{witness_counter:03d}"

    # Check profile cap before solving.
    if total_profiles > config.max_profiles:
        incomplete_reasons.add("profile_cap_exceeded")
        warnings.append(
            Diagnostic(
                "profile_cap_exceeded",
                "$.competing_readings",
                (
                    f"unpinned profile count ({total_profiles}) exceeds "
                    f"max_profiles ({config.max_profiles})"
                ),
            )
        )
        return CheckResult(
            model=model,
            reading_profile=merged_pins,
            profiles_evaluated=(),
            total_profile_count=total_profiles,
            findings=(),
            witnesses=(),
            sanity_witnesses=(),
            warnings=tuple(warnings),
            incomplete_reasons=tuple(sorted(incomplete_reasons)),
            drift=drift,
            skip_source_check=skip_source_check,
            z3_version=session.z3_version,
            cvc5_version=session.cvc5_version,
            solver_params=config.to_metadata(),
        )

    # Primitive 5: splitting witnesses for all unpinned competing_readings groups.
    for grp in sorted(model.competing_readings, key=lambda g: g.id):
        if grp.id in merged_pins:
            continue
        split_findings, split_ws, split_inc = _check_competing_group(
            model, grp, merged_pins, session, next_wid
        )
        findings.extend(split_findings)
        all_witnesses.extend(split_ws)
        incomplete_reasons.update(split_inc)

    # Evaluate each explicit profile independently.
    profile_verdicts: list[ProfileVerdict] = []
    seen_finding_keys: set[str] = set()
    for prof_idx, profile in enumerate(profiles):
        pv, prof_findings, prof_ws, prof_sanity, prof_warns = _check_single_profile(
            model,
            profile,
            prof_tag=f"p{prof_idx}",
            session=session,
            config=config,
            next_wid=next_wid,
        )
        profile_verdicts.append(pv)
        incomplete_reasons.update(pv.incomplete_reasons)
        warnings.extend(prof_warns)
        for fg in prof_findings:
            dedup_key = sha256_json(
                {
                    "kind": fg.kind,
                    "observer_id": fg.observer_id,
                    "permitted": fg.permitted,
                    "blame": [b.id for b in fg.blame_core],
                    "profile": fg.reading_profile if len(profiles) > 1 else {},
                }
            )
            if dedup_key not in seen_finding_keys:
                seen_finding_keys.add(dedup_key)
                findings.append(fg)
        all_witnesses.extend(prof_ws)
        for sw in prof_sanity:
            if len(sanity_witnesses) < MAX_SANITY_WITNESSES:
                sanity_witnesses.append(sw)

    # Deterministic root-cause ranking (never drops lower-priority or permitted findings).
    findings.sort(key=_finding_sort_key)

    return CheckResult(
        model=model,
        reading_profile=merged_pins,
        profiles_evaluated=tuple(profile_verdicts),
        total_profile_count=total_profiles,
        findings=tuple(findings),
        witnesses=tuple(all_witnesses),
        sanity_witnesses=tuple(sanity_witnesses),
        warnings=tuple(warnings),
        incomplete_reasons=tuple(sorted(incomplete_reasons)),
        drift=drift,
        skip_source_check=skip_source_check,
        z3_version=session.z3_version,
        cvc5_version=session.cvc5_version,
        solver_params=config.to_metadata(),
        command="check",
        decisions_freshness=freshness,
    )


def _finding_sort_key(fg: FindingGroup) -> tuple[int, int, str, str]:
    rank_map = {
        "inconsistent": 0,
        "totality_hole": 1,
        "reading_conflict": 2,
        "consumer_assumption_violated": 3,
        "divergence": 4,
        "regression": 0,
    }
    perm_rank = 1 if fg.permitted else 0
    obs = fg.observer_id or ""
    return (perm_rank, rank_map.get(fg.kind, 9), obs, fg.group_id)


def _check_single_profile(
    model: FormalModel,
    profile: dict[str, str],
    *,
    prof_tag: str,
    session: SolverSession,
    config: SolverConfig,
    next_wid: Any,
) -> tuple[
    ProfileVerdict,
    list[FindingGroup],
    list[dict[str, Any]],
    list[dict[str, Any]],
    list[Diagnostic],
]:
    findings: list[FindingGroup] = []
    witnesses: list[dict[str, Any]] = []
    sanity: list[dict[str, Any]] = []
    warnings: list[Diagnostic] = []
    inc_reasons: set[str] = set()
    div_status: dict[str, str] = {}

    try:
        ctx = SmtContext(model)
        x_env: dict[str, tuple[Any, TypeDef]] = {"x": ("x", ctx.x_type)}
        xb_env: dict[str, tuple[Any, TypeDef]] = {"x": ("x", ctx.x_type), "b": ("b", ctx.b_type)}
        xb1_env: dict[str, tuple[Any, TypeDef]] = {"x": ("x", ctx.x_type), "b": ("b1", ctx.b_type)}
        xb2_env: dict[str, tuple[Any, TypeDef]] = {"x": ("x", ctx.x_type), "b": ("b2", ctx.b_type)}

        x_invs = ctx.type_invariant("x", ctx.x_type)
        b_invs = ctx.type_invariant("b", ctx.b_type)
        b1_invs = ctx.type_invariant("b1", ctx.b_type)
        b2_invs = ctx.type_invariant("b2", ctx.b_type)

        domain_items = _domain_constraint_items(model, ctx, x_env)
        beh_items = _behavior_constraint_items(model, ctx, xb_env, profile)
        beh1_items = _behavior_constraint_items(model, ctx, xb1_env, profile)
        beh2_items = _behavior_constraint_items(model, ctx, xb2_env, profile)
    except SmtLoweringError as exc:
        inc_reasons.add(exc.reason)
        return (
            ProfileVerdict(
                profile=profile,
                vacuity_ok=None,
                consistency="unknown",
                totality="unknown",
                totality_tier="skipped",
                divergence_by_observer={o.id: "skipped" for o in model.observers},
                incomplete_reasons=tuple(sorted(inc_reasons)),
            ),
            findings,
            witnesses,
            sanity,
            warnings,
        )

    blame_lookup = {b.id: b for b, _ in (*domain_items, *beh_items)}

    # Primitive 1: Vacuity (non-empty D(x)).
    vac_smt = ctx.build_script(
        const_decls=[("x", ctx.x_sort)],
        assertions=[*x_invs, *(expr for _, expr in domain_items)],
    )
    vac_res = session.check_smt(f"{prof_tag}_vacuity", vac_smt)
    if vac_res.status == "unknown":
        inc_reasons.add(vac_res.reason or "solver_unknown")
        vacuity_ok: bool | None = None
    elif vac_res.status == "unsat":
        vacuity_ok = False
        core_ids, mus_inc = session.minimal_unsat_core(
            f"{prof_tag}_vacuity",
            build_script_fn=lambda exprs: ctx.build_script(
                const_decls=[("x", ctx.x_sort)],
                assertions=[*x_invs, *exprs],
            ),
            items=[(b.id, e) for b, e in domain_items],
        )
        if mus_inc:
            inc_reasons.add(mus_inc)
        core = tuple(blame_lookup[cid] for cid in (core_ids or []) if cid in blame_lookup)
        findings.append(
            FindingGroup(
                group_id=f"{prof_tag}_empty_domain",
                kind="inconsistent",
                observer_id=None,
                permitted=False,
                permitted_by=(),
                total_count=1,
                count_is_exact=True,
                blame_core=core,
                witnesses=(),
                reading_profile=profile,
            )
        )
        return (
            ProfileVerdict(
                profile=profile,
                vacuity_ok=False,
                consistency="unsat",
                totality="skipped",
                totality_tier="skipped",
                divergence_by_observer={o.id: "skipped" for o in model.observers},
                incomplete_reasons=tuple(sorted(inc_reasons)),
            ),
            findings,
            witnesses,
            sanity,
            warnings,
        )
    else:
        vacuity_ok = True

    # Primitive 2: Consistency (∃x, b: D(x) ∧ S(x, b)).
    all_cons_items = [*domain_items, *beh_items]
    cons_smt = ctx.build_script(
        const_decls=[("x", ctx.x_sort), ("b", ctx.b_sort)],
        assertions=[*x_invs, *b_invs, *(e for _, e in all_cons_items)],
    )
    cons_res = session.check_smt(f"{prof_tag}_consistency", cons_smt)
    if cons_res.status == "unknown":
        inc_reasons.add(cons_res.reason or "solver_unknown")
        return (
            ProfileVerdict(
                profile=profile,
                vacuity_ok=vacuity_ok,
                consistency="unknown",
                totality="unknown",
                totality_tier="skipped",
                divergence_by_observer={o.id: "skipped" for o in model.observers},
                incomplete_reasons=tuple(sorted(inc_reasons)),
            ),
            findings,
            witnesses,
            sanity,
            warnings,
        )

    if cons_res.status == "unsat":
        core_ids, mus_inc = session.minimal_unsat_core(
            f"{prof_tag}_consistency",
            build_script_fn=lambda exprs: ctx.build_script(
                const_decls=[("x", ctx.x_sort), ("b", ctx.b_sort)],
                assertions=[*x_invs, *b_invs, *exprs],
            ),
            items=[(b.id, e) for b, e in all_cons_items],
        )
        if mus_inc:
            inc_reasons.add(mus_inc)
        core = tuple(blame_lookup[cid] for cid in (core_ids or []) if cid in blame_lookup)
        findings.append(
            FindingGroup(
                group_id=f"{prof_tag}_inconsistent",
                kind="inconsistent",
                observer_id=None,
                permitted=False,
                permitted_by=(),
                total_count=1,
                count_is_exact=True,
                blame_core=core,
                witnesses=(),
                reading_profile=profile,
            )
        )
        return (
            ProfileVerdict(
                profile=profile,
                vacuity_ok=vacuity_ok,
                consistency="unsat",
                totality="hole_found",
                totality_tier="skipped",
                divergence_by_observer={o.id: "skipped" for o in model.observers},
                incomplete_reasons=tuple(sorted(inc_reasons)),
            ),
            findings,
            witnesses,
            sanity,
            warnings,
        )

    # Record one O(1)-verified admitted sanity witness.
    admitted_x = ctx.decode_z3_var(cons_res.model, "x", model.inputs, "root.x")
    admitted_b = ctx.decode_z3_var(cons_res.model, "b", model.behavior, "root.b")
    sanity_w = {
        "schema_version": WITNESS_SCHEMA_VERSION,
        "witness_id": next_wid(),
        "model_ast_digest": model.model_ast_digest,
        "reading_pin": dict(profile),
        "kind": "sanity_admitted",
        "input": admitted_x,
        "behavior": admitted_b,
        "expected_verdict": "admitted",
    }
    _assert_replay_ok(model, sanity_w)
    sanity.append(sanity_w)

    # Primitive 3: 3-tier Totality (∀x: D(x) ⇒ ∃b: S(x, b)).
    tot_status, tot_tier, tot_findings, tot_ws, tot_inc = _check_totality(
        model,
        ctx,
        profile,
        prof_tag=prof_tag,
        x_invs=x_invs,
        b_invs=b_invs,
        domain_items=domain_items,
        beh_items=beh_items,
        blame_lookup=blame_lookup,
        session=session,
        config=config,
        next_wid=next_wid,
    )
    findings.extend(tot_findings)
    witnesses.extend(tot_ws)
    inc_reasons.update(tot_inc)

    # Primitive 4: Self-composed Divergence per Observer.
    for obs in model.observers:
        d_stat, obs_findings, obs_ws, obs_inc, obs_warns = _check_observer_divergence(
            model,
            ctx,
            obs,
            profile,
            prof_tag=prof_tag,
            x_invs=x_invs,
            b1_invs=b1_invs,
            b2_invs=b2_invs,
            domain_items=domain_items,
            beh1_items=beh1_items,
            beh2_items=beh2_items,
            xb1_env=xb1_env,
            xb2_env=xb2_env,
            admitted_x=admitted_x,
            admitted_b=admitted_b,
            session=session,
            config=config,
            next_wid=next_wid,
        )
        div_status[obs.id] = d_stat
        findings.extend(obs_findings)
        witnesses.extend(obs_ws)
        inc_reasons.update(obs_inc)
        warnings.extend(obs_warns)

    # Consumer Assumptions entailment checks.
    for ca in model.consumer_assumptions:
        ca_expr = ctx.lower(ca.ast, xb_env)
        assert isinstance(ca_expr, str)
        ca_smt = ctx.build_script(
            const_decls=[("x", ctx.x_sort), ("b", ctx.b_sort)],
            assertions=[
                *x_invs,
                *b_invs,
                *(e for _, e in domain_items),
                *(e for _, e in beh_items),
                f"(not {ca_expr})",
            ],
        )
        ca_res = session.check_smt(f"{prof_tag}_ca_{ca.id}", ca_smt)
        if ca_res.status == "unknown":
            inc_reasons.add(ca_res.reason or "solver_unknown")
        elif ca_res.status == "sat":
            cx = ctx.decode_z3_var(ca_res.model, "x", model.inputs, "root.x")
            cb = ctx.decode_z3_var(ca_res.model, "b", model.behavior, "root.b")
            cw = {
                "schema_version": WITNESS_SCHEMA_VERSION,
                "witness_id": next_wid(),
                "model_ast_digest": model.model_ast_digest,
                "reading_pin": dict(profile),
                "kind": "consumer_assumption_violation",
                "input": cx,
                "behavior": cb,
                "assumption_id": ca.id,
                "expected_verdict": "assumption_violated",
            }
            _assert_replay_ok(model, cw)
            witnesses.append(cw)
            findings.append(
                FindingGroup(
                    group_id=f"{prof_tag}_ca_{ca.id}",
                    kind="consumer_assumption_violated",
                    observer_id=None,
                    permitted=False,
                    permitted_by=(),
                    total_count=1,
                    count_is_exact=False,
                    blame_core=(),
                    witnesses=(cw,),
                    reading_profile=profile,
                )
            )

    return (
        ProfileVerdict(
            profile=profile,
            vacuity_ok=vacuity_ok,
            consistency="sat",
            totality=tot_status,
            totality_tier=tot_tier,
            divergence_by_observer=div_status,
            incomplete_reasons=tuple(sorted(inc_reasons)),
        ),
        findings,
        witnesses,
        sanity,
        warnings,
    )


def _check_totality(
    model: FormalModel,
    ctx: SmtContext,
    profile: dict[str, str],
    *,
    prof_tag: str,
    x_invs: list[str],
    b_invs: list[str],
    domain_items: list[tuple[BlameItem, str]],
    beh_items: list[tuple[BlameItem, str]],
    blame_lookup: dict[str, BlameItem],
    session: SolverSession,
    config: SolverConfig,
    next_wid: Any,
) -> tuple[str, str, list[FindingGroup], list[dict[str, Any]], set[str]]:
    """Three-tier totality check returning strict 3-valued status."""
    inc_reasons: set[str] = set()
    hole_witnesses: list[dict[str, Any]] = []
    hole_blame: tuple[BlameItem, ...] = ()

    # Tier 1: direct per-input enumeration when |D| <= TIER1_DOMAIN_CAP.
    d_inputs, exhausted = _enumerate_domain_inputs(
        model, ctx, x_invs, domain_items, session, prof_tag, cap=TIER1_DOMAIN_CAP
    )
    if exhausted is True and d_inputs is not None:
        total_holes = 0
        for idx, x_json in enumerate(d_inputs):
            x_lit = ctx.smt_eq_json_literal(x_json, ctx.x_type)
            q_smt = ctx.build_script(
                const_decls=[("x", ctx.x_sort), ("b", ctx.b_sort)],
                assertions=[*x_invs, *b_invs, f"(= x {x_lit})", *(e for _, e in beh_items)],
            )
            res = session.check_smt(f"{prof_tag}_tot1_{idx}", q_smt)
            if res.status == "unknown":
                inc_reasons.add(res.reason or "solver_unknown")
                return "unknown", "tier1", [], hole_witnesses, inc_reasons
            if res.status == "unsat":
                total_holes += 1
                if not hole_blame:
                    core_ids, mus_inc = session.minimal_unsat_core(
                        f"{prof_tag}_tot1_hole_{idx}",
                        build_script_fn=lambda exprs, xl=x_lit: ctx.build_script(
                            const_decls=[("x", ctx.x_sort), ("b", ctx.b_sort)],
                            assertions=[*x_invs, *b_invs, f"(= x {xl})", *exprs],
                        ),
                        items=[(b.id, e) for b, e in beh_items],
                    )
                    if mus_inc:
                        inc_reasons.add(mus_inc)
                    hole_blame = tuple(
                        blame_lookup[c] for c in (core_ids or []) if c in blame_lookup
                    )
                if len(hole_witnesses) < config.max_witnesses_per_group:
                    hw = {
                        "schema_version": WITNESS_SCHEMA_VERSION,
                        "witness_id": next_wid(),
                        "model_ast_digest": model.model_ast_digest,
                        "reading_pin": dict(profile),
                        "kind": "totality_hole",
                        "input": x_json,
                        "behavior": None,
                        "blame_core": [b.to_dict() for b in hole_blame],
                        "expected_verdict": "totality_hole",
                    }
                    _assert_replay_ok(model, hw)
                    hole_witnesses.append(hw)
        if total_holes > 0:
            fg = FindingGroup(
                group_id=f"{prof_tag}_totality_hole",
                kind="totality_hole",
                observer_id=None,
                permitted=False,
                permitted_by=(),
                total_count=total_holes,
                count_is_exact=True,
                blame_core=hole_blame,
                witnesses=tuple(hole_witnesses),
                reading_profile=profile,
            )
            return "hole_found", "tier1", [fg], hole_witnesses, inc_reasons
        return "total", "tier1", [], [], inc_reasons

    # Tier 2: grounded ∀b expansion when |B| <= TIER2_BEHAVIOR_CAP.
    b_vals = _enumerate_small_behaviors(
        model, ctx, b_invs, session, prof_tag, cap=TIER2_BEHAVIOR_CAP
    )
    if b_vals is not None:
        neg_parts: list[str] = []
        for b_json in b_vals:
            b_lit = ctx.smt_eq_json_literal(b_json, ctx.b_type)
            b_conj = " ".join(e for _, e in beh_items)
            neg_parts.append(f"(let ((b {b_lit})) (not (and {b_conj})))")
        t2_smt = ctx.build_script(
            const_decls=[("x", ctx.x_sort)],
            assertions=[*x_invs, *(e for _, e in domain_items), *neg_parts],
        )
        t2_res = session.check_smt(f"{prof_tag}_tot2", t2_smt)
        if t2_res.status == "unknown":
            inc_reasons.add(t2_res.reason or "solver_unknown")
            return "unknown", "tier2", [], [], inc_reasons
        if t2_res.status == "unsat":
            return "total", "tier2", [], [], inc_reasons
        hx = ctx.decode_z3_var(t2_res.model, "x", model.inputs, "root.x")
        x_lit = ctx.smt_eq_json_literal(hx, ctx.x_type)
        core_ids, mus_inc = session.minimal_unsat_core(
            f"{prof_tag}_tot2_hole",
            build_script_fn=lambda exprs, xl=x_lit: ctx.build_script(
                const_decls=[("x", ctx.x_sort), ("b", ctx.b_sort)],
                assertions=[*x_invs, *b_invs, f"(= x {xl})", *exprs],
            ),
            items=[(b.id, e) for b, e in beh_items],
        )
        if mus_inc:
            inc_reasons.add(mus_inc)
        hole_blame = tuple(blame_lookup[c] for c in (core_ids or []) if c in blame_lookup)
        hw = {
            "schema_version": WITNESS_SCHEMA_VERSION,
            "witness_id": next_wid(),
            "model_ast_digest": model.model_ast_digest,
            "reading_pin": dict(profile),
            "kind": "totality_hole",
            "input": hx,
            "behavior": None,
            "blame_core": [b.to_dict() for b in hole_blame],
            "expected_verdict": "totality_hole",
        }
        _assert_replay_ok(model, hw)
        fg = FindingGroup(
            group_id=f"{prof_tag}_totality_hole",
            kind="totality_hole",
            observer_id=None,
            permitted=False,
            permitted_by=(),
            total_count=1,
            count_is_exact=False,
            blame_core=hole_blame,
            witnesses=(hw,),
            reading_profile=profile,
        )
        return "hole_found", "tier2", [fg], [hw], inc_reasons

    # Tier 3: bounded SMT quantifier solving (∃x: D(x) ∧ ∀b: ¬S(x, b)).
    b_inv_conj = f"(and {' '.join(b_invs)})" if b_invs else "true"
    beh_conj = f"(and {' '.join(e for _, e in beh_items)})" if beh_items else "true"
    t3_smt = ctx.build_script(
        const_decls=[("x", ctx.x_sort)],
        assertions=[
            *x_invs,
            *(e for _, e in domain_items),
            f"(forall ((b {ctx.b_sort})) (=> {b_inv_conj} (not {beh_conj})))",
        ],
    )
    t3_res = session.check_smt(f"{prof_tag}_tot3", t3_smt)
    if t3_res.status == "unsat":
        return "total", "tier3", [], [], inc_reasons
    if t3_res.status == "unknown":
        inc_reasons.add(t3_res.reason or "solver_unknown")
        return "unknown", "tier3", [], [], inc_reasons

    hx = ctx.decode_z3_var(t3_res.model, "x", model.inputs, "root.x")
    x_lit = ctx.smt_eq_json_literal(hx, ctx.x_type)
    core_ids, mus_inc = session.minimal_unsat_core(
        f"{prof_tag}_tot3_hole",
        build_script_fn=lambda exprs, xl=x_lit: ctx.build_script(
            const_decls=[("x", ctx.x_sort), ("b", ctx.b_sort)],
            assertions=[*x_invs, *b_invs, f"(= x {xl})", *exprs],
        ),
        items=[(b.id, e) for b, e in beh_items],
    )
    if mus_inc:
        inc_reasons.add(mus_inc)
    hole_blame = tuple(blame_lookup[c] for c in (core_ids or []) if c in blame_lookup)
    hw = {
        "schema_version": WITNESS_SCHEMA_VERSION,
        "witness_id": next_wid(),
        "model_ast_digest": model.model_ast_digest,
        "reading_pin": dict(profile),
        "kind": "totality_hole",
        "input": hx,
        "behavior": None,
        "blame_core": [b.to_dict() for b in hole_blame],
        "expected_verdict": "totality_hole",
    }
    _assert_replay_ok(model, hw)
    fg = FindingGroup(
        group_id=f"{prof_tag}_totality_hole",
        kind="totality_hole",
        observer_id=None,
        permitted=False,
        permitted_by=(),
        total_count=1,
        count_is_exact=False,
        blame_core=hole_blame,
        witnesses=(hw,),
        reading_profile=profile,
    )
    return "hole_found", "tier3", [fg], [hw], inc_reasons


def _check_observer_divergence(
    model: FormalModel,
    ctx: SmtContext,
    obs: Observer,
    profile: dict[str, str],
    *,
    prof_tag: str,
    x_invs: list[str],
    b1_invs: list[str],
    b2_invs: list[str],
    domain_items: list[tuple[BlameItem, str]],
    beh1_items: list[tuple[BlameItem, str]],
    beh2_items: list[tuple[BlameItem, str]],
    xb1_env: dict[str, tuple[Any, TypeDef]],
    xb2_env: dict[str, tuple[Any, TypeDef]],
    admitted_x: dict[str, Any],
    admitted_b: dict[str, Any],
    session: SolverSession,
    config: SolverConfig,
    next_wid: Any,
) -> tuple[str, list[FindingGroup], list[dict[str, Any]], set[str], list[Diagnostic]]:
    from underspec.evaluate import eval_ast, value_to_json
    from underspec.smt import _ast_type_to_typedef

    inc_reasons: set[str] = set()
    warnings: list[Diagnostic] = []

    obs_t = _ast_type_to_typedef(obs.ast["type"])
    obs1 = ctx.lower(obs.ast, xb1_env)
    obs2 = ctx.lower(obs.ast, xb2_env)
    obs_eq = ctx._eq_terms(obs1, obs2, obs_t)

    base_assertions = [
        *x_invs,
        *b1_invs,
        *b2_invs,
        *(e for _, e in domain_items),
        *(e for _, e in beh1_items),
        *(e for _, e in beh2_items),
        f"(not {obs_eq})",
    ]

    blockers: list[str] = []
    unpermitted_ws: list[dict[str, Any]] = []
    permitted_groups: dict[tuple[str, ...], list[dict[str, Any]]] = {}
    all_ws: list[dict[str, Any]] = []
    exhausted = False
    found_any = False

    for step in range(config.max_witnesses_per_group):
        smt = ctx.build_script(
            const_decls=[("x", ctx.x_sort), ("b1", ctx.b_sort), ("b2", ctx.b_sort)],
            assertions=[*base_assertions, *blockers],
        )
        res = session.check_smt(f"{prof_tag}_div_{obs.id}_{step}", smt)
        if res.status == "unsat":
            exhausted = True
            break
        if res.status == "unknown":
            inc_reasons.add(res.reason or "solver_unknown")
            break
        found_any = True
        x_json = ctx.decode_z3_var(res.model, "x", model.inputs, "root.x")
        b1_json = ctx.decode_z3_var(res.model, "b1", model.behavior, "root.b")
        b2_json = ctx.decode_z3_var(res.model, "b2", model.behavior, "root.b")

        x_val = parse_var_record(x_json, model.inputs, "$.input", "root.x")
        b1_val = parse_var_record(b1_json, model.behavior, "$.behavior", "root.b")
        b2_val = parse_var_record(b2_json, model.behavior, "$.behavior", "root.b")

        o1_val = eval_ast(obs.ast, {"x": x_val, "b": b1_val})
        o2_val = eval_ast(obs.ast, {"x": x_val, "b": b2_val})
        pv_ids = tuple(sorted(matching_permitted_variations(model, x_val, b1_val, b2_val, obs.id)))

        w = {
            "schema_version": WITNESS_SCHEMA_VERSION,
            "witness_id": next_wid(),
            "model_ast_digest": model.model_ast_digest,
            "reading_pin": dict(profile),
            "kind": "divergence",
            "input": x_json,
            "behavior": b1_json,
            "behavior_alt": b2_json,
            "observer_id": obs.id,
            "observer_values": [value_to_json(o1_val), value_to_json(o2_val)],
            "permitted_by": list(pv_ids),
            "expected_verdict": "divergence",
        }
        _assert_replay_ok(model, w)
        all_ws.append(w)
        if pv_ids:
            permitted_groups.setdefault(pv_ids, []).append(w)
        else:
            unpermitted_ws.append(w)

        x_lit = ctx.smt_eq_json_literal(x_json, ctx.x_type)
        blockers.append(f"(not (= x {x_lit}))")

    # If we hit the witness cap without proving UNSAT, do one extra probe to determine exactness.
    if not exhausted and len(all_ws) == config.max_witnesses_per_group:
        probe_smt = ctx.build_script(
            const_decls=[("x", ctx.x_sort), ("b1", ctx.b_sort), ("b2", ctx.b_sort)],
            assertions=[*base_assertions, *blockers],
        )
        probe_res = session.check_smt(f"{prof_tag}_div_{obs.id}_cap_probe", probe_smt)
        if probe_res.status == "unsat":
            exhausted = True

    findings: list[FindingGroup] = []
    if unpermitted_ws:
        findings.append(
            FindingGroup(
                group_id=f"{prof_tag}_div_{obs.id}",
                kind="divergence",
                observer_id=obs.id,
                permitted=False,
                permitted_by=(),
                total_count=len(unpermitted_ws),
                count_is_exact=exhausted,
                blame_core=(),
                witnesses=tuple(unpermitted_ws),
                reading_profile=profile,
            )
        )
    for pv_ids, pws in sorted(permitted_groups.items()):
        findings.append(
            FindingGroup(
                group_id=f"{prof_tag}_div_{obs.id}_permitted_{'_'.join(pv_ids)}",
                kind="divergence",
                observer_id=obs.id,
                permitted=True,
                permitted_by=pv_ids,
                total_count=len(pws),
                count_is_exact=exhausted,
                blame_core=(),
                witnesses=tuple(pws),
                reading_profile=profile,
            )
        )

    # Primitive 1 sanity warning: constant observer across all admitted (x, b).
    if not found_any and exhausted:
        x_adm_val = parse_var_record(admitted_x, model.inputs, "$.input", "root.x")
        b_adm_val = parse_var_record(admitted_b, model.behavior, "$.behavior", "root.b")
        o_adm = eval_ast(obs.ast, {"x": x_adm_val, "b": b_adm_val})
        warnings.append(
            Diagnostic(
                "constant_observer",
                f"$.observers[{obs.id}]",
                (
                    f"observer {obs.id!r} evaluates constantly to "
                    f"{canonical_json(value_to_json(o_adm))} "
                    "across all admitted behaviors in this profile"
                ),
            )
        )

    if inc_reasons and not found_any:
        return "unknown", findings, all_ws, inc_reasons, warnings
    return ("found" if found_any else "none"), findings, all_ws, inc_reasons, warnings


def _check_competing_group(
    model: FormalModel,
    grp: CompetingGroup,
    pins: dict[str, str],
    session: SolverSession,
    next_wid: Any,
) -> tuple[list[FindingGroup], list[dict[str, Any]], set[str]]:
    findings: list[FindingGroup] = []
    witnesses: list[dict[str, Any]] = []
    inc_reasons: set[str] = set()

    try:
        ctx = SmtContext(model)
        x_env: dict[str, tuple[Any, TypeDef]] = {"x": ("x", ctx.x_type)}
        xb_env: dict[str, tuple[Any, TypeDef]] = {"x": ("x", ctx.x_type), "b": ("b", ctx.b_type)}
        x_invs = ctx.type_invariant("x", ctx.x_type)
        b_invs = ctx.type_invariant("b", ctx.b_type)
        domain_items = _domain_constraint_items(model, ctx, x_env)
        base_items = _behavior_constraint_items(model, ctx, xb_env, pins, skip_group_id=grp.id)
    except SmtLoweringError as exc:
        return [], [], {exc.reason}

    for i in range(len(grp.readings)):
        for j in range(i + 1, len(grp.readings)):
            ra = grp.readings[i]
            rb = grp.readings[j]
            ea = ctx.lower(ra.ast, xb_env)
            eb = ctx.lower(rb.ast, xb_env)
            assert isinstance(ea, str) and isinstance(eb, str)
            smt = ctx.build_script(
                const_decls=[("x", ctx.x_sort), ("b", ctx.b_sort)],
                assertions=[
                    *x_invs,
                    *b_invs,
                    *(e for _, e in domain_items),
                    *(e for _, e in base_items),
                    f"(not (= {ea} {eb}))",
                ],
            )
            res = session.check_smt(f"split_{grp.id}_{ra.id}_{rb.id}", smt)
            if res.status == "unknown":
                inc_reasons.add(res.reason or "solver_unknown")
                continue
            if res.status == "unsat":
                continue
            x_json = ctx.decode_z3_var(res.model, "x", model.inputs, "root.x")
            b_json = ctx.decode_z3_var(res.model, "b", model.behavior, "root.b")
            from underspec.evaluate import eval_ast

            xv = parse_var_record(x_json, model.inputs, "$.input", "root.x")
            bv = parse_var_record(b_json, model.behavior, "$.behavior", "root.b")
            a_ok = bool(eval_ast(ra.ast, {"x": xv, "b": bv}))
            b_ok = bool(eval_ast(rb.ast, {"x": xv, "b": bv}))
            acc = ra.id if a_ok else rb.id
            rej = rb.id if a_ok else ra.id
            assert a_ok != b_ok

            sw = {
                "schema_version": WITNESS_SCHEMA_VERSION,
                "witness_id": next_wid(),
                "model_ast_digest": model.model_ast_digest,
                "reading_pin": dict(pins),
                "kind": "reading_split",
                "input": x_json,
                "behavior": b_json,
                "competing_group_id": grp.id,
                "reading_a": ra.id,
                "reading_b": rb.id,
                "accepted_by": acc,
                "rejected_by": rej,
                "expected_verdict": "reading_split",
            }
            _assert_replay_ok(model, sw)
            witnesses.append(sw)
            findings.append(
                FindingGroup(
                    group_id=f"split_{grp.id}_{ra.id}_{rb.id}",
                    kind="reading_conflict",
                    observer_id=None,
                    permitted=False,
                    permitted_by=(),
                    total_count=1,
                    count_is_exact=False,
                    blame_core=(BlameItem(grp.id, "reading", grp.source_clauses),),
                    witnesses=(sw,),
                    reading_profile=dict(pins),
                )
            )
    return findings, witnesses, inc_reasons


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _domain_constraint_items(
    model: FormalModel, ctx: SmtContext, x_env: dict[str, tuple[Any, TypeDef]]
) -> list[tuple[BlameItem, str]]:
    items: list[tuple[BlameItem, str]] = []
    for d in sorted(model.domain_constraints, key=lambda c: c.id):
        expr = ctx.lower(d.ast, x_env)
        assert isinstance(expr, str)
        items.append((BlameItem(d.id, "domain_constraint", d.source_clauses), expr))
    return items


def _behavior_constraint_items(
    model: FormalModel,
    ctx: SmtContext,
    xb_env: dict[str, tuple[Any, TypeDef]],
    profile: dict[str, str],
    *,
    skip_group_id: str | None = None,
) -> list[tuple[BlameItem, str]]:
    items: list[tuple[BlameItem, str]] = []
    for a in sorted(model.assumptions, key=lambda c: c.id):
        expr = ctx.lower(a.ast, xb_env)
        assert isinstance(expr, str)
        items.append((BlameItem(a.id, "assumption", a.source_clauses), expr))
    for o in sorted(model.obligations, key=lambda c: c.id):
        expr = ctx.lower(o.ast, xb_env)
        assert isinstance(expr, str)
        items.append((BlameItem(o.id, "obligation", o.source_clauses), expr))
    for grp in sorted(model.competing_readings, key=lambda g: g.id):
        if grp.id == skip_group_id or grp.id not in profile:
            continue
        rid = profile[grp.id]
        reading = next(r for r in grp.readings if r.id == rid)
        expr = ctx.lower(reading.ast, xb_env)
        assert isinstance(expr, str)
        items.append((BlameItem(f"{grp.id}={rid}", "reading", grp.source_clauses), expr))
    return items


def _enumerate_domain_inputs(
    model: FormalModel,
    ctx: SmtContext,
    x_invs: list[str],
    domain_items: list[tuple[BlameItem, str]],
    session: SolverSession,
    prof_tag: str,
    *,
    cap: int,
) -> tuple[list[dict[str, Any]] | None, bool]:
    """Enumerate admissible inputs up to `cap`. Returns `(inputs, exhausted)`."""
    inputs: list[dict[str, Any]] = []
    blockers: list[str] = []
    base = [*x_invs, *(e for _, e in domain_items)]
    for idx in range(cap + 1):
        smt = ctx.build_script(const_decls=[("x", ctx.x_sort)], assertions=[*base, *blockers])
        res = session.check_smt(f"{prof_tag}_enum_d_{idx}", smt)
        if res.status == "unsat":
            return inputs, True
        if res.status == "unknown":
            return None, False
        if idx == cap:
            return None, False
        x_json = ctx.decode_z3_var(res.model, "x", model.inputs, "root.x")
        inputs.append(x_json)
        x_lit = ctx.smt_eq_json_literal(x_json, ctx.x_type)
        blockers.append(f"(not (= x {x_lit}))")
    return None, False


def _enumerate_small_behaviors(
    model: FormalModel,
    ctx: SmtContext,
    b_invs: list[str],
    session: SolverSession,
    prof_tag: str,
    *,
    cap: int,
) -> list[dict[str, Any]] | None:
    """Enumerate all inhabitants of B up to `cap` for Tier 2 grounded ∀b totality."""
    b_type = RecordType(tuple(sorted(model.behavior.items())), nominal_id="root.b")
    vals: list[dict[str, Any]] = []
    blockers: list[str] = []
    for idx in range(cap + 1):
        smt = ctx.build_script(const_decls=[("b", ctx.b_sort)], assertions=[*b_invs, *blockers])
        res = session.check_smt(f"{prof_tag}_enum_b_{idx}", smt)
        if res.status == "unsat":
            return vals
        if res.status == "unknown" or idx == cap:
            return None
        b_json = ctx.decode_z3_var(res.model, "b", model.behavior, "root.b")
        vals.append(b_json)
        b_lit = ctx.smt_eq_json_literal(b_json, b_type)
        blockers.append(f"(not (= b {b_lit}))")
    return None


def _assert_replay_ok(model: FormalModel, witness: dict[str, Any]) -> None:
    outcome = replay_witness(model, witness)
    if not outcome.ok:
        raise RuntimeError(
            f"internal replay gate failed for {witness['witness_id']}: {outcome.message}"
        )


# ---------------------------------------------------------------------------
# Primitive 6: Revision / narrowing verification (`recheck`)
# ---------------------------------------------------------------------------


def _types_structurally_match(a: TypeDef, b: TypeDef) -> bool:
    if isinstance(a, BoolType) and isinstance(b, BoolType):
        return True
    if isinstance(a, IntType) and isinstance(b, IntType):
        return a.values == b.values and a.min_val == b.min_val and a.max_val == b.max_val
    if isinstance(a, EnumType) and isinstance(b, EnumType):
        return a.values == b.values
    if isinstance(a, OptionalType) and isinstance(b, OptionalType):
        return _types_structurally_match(a.of, b.of)
    if isinstance(a, RecordType) and isinstance(b, RecordType):
        if [k for k, _ in a.fields] != [k for k, _ in b.fields]:
            return False
        return all(
            _types_structurally_match(va, vb)
            for (_, va), (_, vb) in zip(a.fields, b.fields, strict=True)
        )
    if isinstance(a, SetType) and isinstance(b, SetType):
        return a.max_len == b.max_len and _types_structurally_match(a.of, b.of)
    if isinstance(a, SeqType) and isinstance(b, SeqType):
        return a.max_len == b.max_len and _types_structurally_match(a.of, b.of)
    return False


def _validate_recheck_domains(baseline: FormalModel, revised: FormalModel) -> None:
    diags: list[Diagnostic] = []
    if set(baseline.inputs.keys()) != set(revised.inputs.keys()):
        diags.append(
            Diagnostic(
                "incompatible_domains",
                "$.inputs",
                f"baseline inputs {sorted(baseline.inputs)} != revised inputs "
                f"{sorted(revised.inputs)}",
            )
        )
    else:
        for k in sorted(baseline.inputs):
            if not _types_structurally_match(baseline.inputs[k], revised.inputs[k]):
                diags.append(
                    Diagnostic(
                        "incompatible_domains",
                        f"$.inputs.{k}",
                        f"input {k!r} type changed between baseline and revised model",
                    )
                )
    if set(baseline.behavior.keys()) != set(revised.behavior.keys()):
        diags.append(
            Diagnostic(
                "incompatible_domains",
                "$.behavior",
                f"baseline behavior {sorted(baseline.behavior)} != revised behavior "
                f"{sorted(revised.behavior)}",
            )
        )
    else:
        for k in sorted(baseline.behavior):
            if not _types_structurally_match(baseline.behavior[k], revised.behavior[k]):
                diags.append(
                    Diagnostic(
                        "incompatible_domains",
                        f"$.behavior.{k}",
                        f"behavior {k!r} type changed between baseline and revised model",
                    )
                )
    if diags:
        raise UnderspecError(diags)


def _validate_recheck_pins(
    baseline: FormalModel,
    revised: FormalModel,
    baseline_pins: dict[str, str],
    revised_pins: dict[str, str],
) -> None:
    validate_pins_against_model(baseline, baseline_pins)
    validate_pins_against_model(revised, revised_pins)
    base_groups = {g.id for g in baseline.competing_readings}
    rev_groups = {g.id for g in revised.competing_readings}
    diags: list[Diagnostic] = []

    for gid in sorted(base_groups & rev_groups):
        in_b = gid in baseline_pins
        in_r = gid in revised_pins
        if in_b != in_r:
            diags.append(
                Diagnostic(
                    "unpinned_comparison",
                    "--baseline-reading",
                    f"group {gid!r} must be pinned on both baseline and revised (or neither)",
                )
            )
        elif in_b and baseline_pins[gid] != revised_pins[gid]:
            diags.append(
                Diagnostic(
                    "mismatched_reading_pin",
                    "--reading",
                    f"mismatched pins for {gid!r}: baseline={baseline_pins[gid]!r} "
                    f"vs revised={revised_pins[gid]!r}",
                )
            )

    for gid in sorted(base_groups - rev_groups):
        if gid not in baseline_pins:
            diags.append(
                Diagnostic(
                    "unpinned_open_vs_resolved",
                    "--baseline-reading",
                    f"open baseline group {gid!r} was resolved in revised model; "
                    f"pass --baseline-reading {gid}=<reading>",
                )
            )

    for gid in sorted(rev_groups - base_groups):
        if gid not in revised_pins:
            diags.append(
                Diagnostic(
                    "unpinned_open_vs_resolved",
                    "--reading",
                    f"new competing group {gid!r} in revised model must be pinned via --reading",
                )
            )

    if diags:
        raise UnderspecError(diags)


def _rebase_nominal_ids(ast: Any, mapping: dict[str, str]) -> Any:
    """Map baseline nominal_ids onto revised model's nominal_ids for single-solver comparison."""
    if isinstance(ast, dict):
        out: dict[str, Any] = {}
        for k, v in ast.items():
            if k == "nominal_id" and isinstance(v, str) and v in mapping:
                out[k] = mapping[v]
            else:
                out[k] = _rebase_nominal_ids(v, mapping)
        return out
    if isinstance(ast, list):
        return [_rebase_nominal_ids(item, mapping) for item in ast]
    return ast


def _build_nominal_id_map(baseline: FormalModel, revised: FormalModel) -> dict[str, str]:
    mapping: dict[str, str] = {}

    def walk(bt: TypeDef, rt: TypeDef) -> None:
        if isinstance(bt, EnumType) and isinstance(rt, EnumType):
            mapping[bt.nominal_id] = rt.nominal_id
        elif isinstance(bt, RecordType) and isinstance(rt, RecordType):
            if bt.nominal_id is not None and rt.nominal_id is not None:
                mapping[bt.nominal_id] = rt.nominal_id
            for (_, bf), (_, rf) in zip(bt.fields, rt.fields, strict=True):
                walk(bf, rf)
        elif (isinstance(bt, OptionalType) and isinstance(rt, OptionalType)) or (
            isinstance(bt, (SetType, SeqType)) and isinstance(rt, (SetType, SeqType))
        ):
            walk(bt.of, rt.of)

    for k in baseline.inputs:
        walk(baseline.inputs[k], revised.inputs[k])
    for k in baseline.behavior:
        walk(baseline.behavior[k], revised.behavior[k])
    return mapping


def run_recheck(
    baseline: FormalModel,
    revised: FormalModel,
    *,
    config: SolverConfig,
    baseline_pins: dict[str, str] | None = None,
    revised_pins: dict[str, str] | None = None,
    decisions_ledger: DecisionsLedger | None = None,
    decisions_dir: Path | None = None,
    skip_source_check: bool = False,
    revised_dir: Path | None = None,
    out_dir: Path | None = None,
) -> CheckResult:
    """Run primitive 6 (`recheck`): domain preservation, narrowing check, revised check."""
    b_pins = dict(baseline_pins or {})
    r_pins = dict(decisions_ledger.pinned_readings if decisions_ledger else {})
    r_pins.update(revised_pins or {})

    _validate_recheck_domains(baseline, revised)
    _validate_recheck_pins(baseline, revised, b_pins, r_pins)

    # Run primitives 1-5 on revised model first (catches weak fixes, totality holes, drift).
    rev_check = run_check(
        revised,
        config=config,
        cli_pins=r_pins,
        decisions_ledger=decisions_ledger,
        skip_source_check=skip_source_check,
        model_dir=revised_dir,
        out_dir=out_dir,
    )

    smt_dir = (out_dir / "smt") if (out_dir is not None and config.keep_smt) else None
    session = SolverSession(config, smt_dir=smt_dir)
    nom_map = _build_nominal_id_map(baseline, revised)

    findings: list[FindingGroup] = list(rev_check.findings)
    witnesses: list[dict[str, Any]] = list(rev_check.witnesses)
    inc_reasons: set[str] = set(rev_check.incomplete_reasons)
    warnings: list[Diagnostic] = list(rev_check.warnings)
    w_counter = len(witnesses) + len(rev_check.sanity_witnesses)

    def next_wid() -> str:
        nonlocal w_counter
        w_counter += 1
        return f"w_{w_counter:03d}"

    try:
        ctx = SmtContext(revised)
        x_env: dict[str, tuple[Any, TypeDef]] = {"x": ("x", ctx.x_type)}
        xb_env: dict[str, tuple[Any, TypeDef]] = {"x": ("x", ctx.x_type), "b": ("b", ctx.b_type)}
        x_invs = ctx.type_invariant("x", ctx.x_type)
        b_invs = ctx.type_invariant("b", ctx.b_type)

        d_old_exprs = [
            _lower_str(ctx, _rebase_nominal_ids(c.ast, nom_map), x_env)
            for c in baseline.domain_constraints
        ]
        d_new_exprs = [_lower_str(ctx, c.ast, x_env) for c in revised.domain_constraints]

        s_old_exprs = [
            _lower_str(ctx, _rebase_nominal_ids(c.ast, nom_map), xb_env)
            for c in (*baseline.assumptions, *baseline.obligations)
        ]
        for grp in baseline.competing_readings:
            if grp.id in b_pins:
                rd = next(r for r in grp.readings if r.id == b_pins[grp.id])
                s_old_exprs.append(_lower_str(ctx, _rebase_nominal_ids(rd.ast, nom_map), xb_env))

        s_new_exprs = [
            _lower_str(ctx, c.ast, xb_env) for c in (*revised.assumptions, *revised.obligations)
        ]
        for grp in revised.competing_readings:
            if grp.id in r_pins:
                rd = next(r for r in grp.readings if r.id == r_pins[grp.id])
                s_new_exprs.append(_lower_str(ctx, rd.ast, xb_env))

        d_old_conj = _conj(d_old_exprs)
        d_new_conj = _conj(d_new_exprs)
        s_old_conj = _conj(s_old_exprs)
        s_new_conj = _conj(s_new_exprs)

        # Query A: Domain preservation (∃x: D_old(x) ∧ ¬D_new(x)).
        dom_smt = ctx.build_script(
            const_decls=[("x", ctx.x_sort)],
            assertions=[*x_invs, d_old_conj, f"(not {d_new_conj})"],
        )
        dom_res = session.check_smt("recheck_domain_preservation", dom_smt)
        if dom_res.status == "unknown":
            inc_reasons.add(dom_res.reason or "solver_unknown")
        elif dom_res.status == "sat":
            dx = ctx.decode_z3_var(dom_res.model, "x", revised.inputs, "root.x")
            dx_val = parse_var_record(dx, revised.inputs, "$.input", "root.x")
            assert not eval_domain_ok(baseline, dx_val)
            assert eval_domain_ok(revised, dx_val)
            rw = {
                "schema_version": WITNESS_SCHEMA_VERSION,
                "witness_id": next_wid(),
                "model_ast_digest": revised.model_ast_digest,
                "reading_pin": dict(r_pins),
                "kind": "regression",
                "input": dx,
                "behavior": None,
                "expected_verdict": "regression",
            }
            witnesses.append(rw)
            findings.append(
                FindingGroup(
                    group_id="recheck_domain_shrunk",
                    kind="regression",
                    observer_id=None,
                    permitted=False,
                    permitted_by=(),
                    total_count=1,
                    count_is_exact=False,
                    blame_core=(),
                    witnesses=(rw,),
                    reading_profile=dict(r_pins),
                )
            )

        # Query B: Introduced behaviors on the retained domain
        # (∃x, b: D_old(x) ∧ D_new(x) ∧ S_new(x, b) ∧ ¬S_old(x, b)).
        # Dropped inputs are reported separately by Query A (`recheck_domain_shrunk`).
        base_unpinned = any(g.id not in b_pins for g in baseline.competing_readings)
        rev_unpinned = any(g.id not in r_pins for g in revised.competing_readings)
        if not base_unpinned and not rev_unpinned:
            narrow_smt = ctx.build_script(
                const_decls=[("x", ctx.x_sort), ("b", ctx.b_sort)],
                assertions=[
                    *x_invs,
                    *b_invs,
                    d_old_conj,
                    d_new_conj,
                    s_new_conj,
                    f"(not {s_old_conj})",
                ],
            )
            narrow_res = session.check_smt("recheck_narrowing", narrow_smt)
            if narrow_res.status == "unknown":
                inc_reasons.add(narrow_res.reason or "solver_unknown")
            elif narrow_res.status == "sat":
                nx = ctx.decode_z3_var(narrow_res.model, "x", revised.inputs, "root.x")
                nb = ctx.decode_z3_var(narrow_res.model, "b", revised.behavior, "root.b")
                nx_val = parse_var_record(nx, revised.inputs, "$.input", "root.x")
                nb_val = parse_var_record(nb, revised.behavior, "$.behavior", "root.b")
                assert not eval_behavior_failures(revised, nx_val, nb_val, r_pins)
                assert eval_behavior_failures(baseline, nx_val, nb_val, b_pins)
                nw = {
                    "schema_version": WITNESS_SCHEMA_VERSION,
                    "witness_id": next_wid(),
                    "model_ast_digest": revised.model_ast_digest,
                    "reading_pin": dict(r_pins),
                    "kind": "regression",
                    "input": nx,
                    "behavior": nb,
                    "expected_verdict": "regression",
                }
                _assert_replay_ok(revised, nw)
                witnesses.append(nw)
                findings.append(
                    FindingGroup(
                        group_id="recheck_introduced_behavior",
                        kind="regression",
                        observer_id=None,
                        permitted=False,
                        permitted_by=(),
                        total_count=1,
                        count_is_exact=False,
                        blame_core=(),
                        witnesses=(nw,),
                        reading_profile=dict(r_pins),
                    )
                )
    except SmtLoweringError as exc:
        inc_reasons.add(exc.reason)

    # Query D: Replay curated regression_witnesses[] from decisions.json.
    if decisions_ledger is not None and decisions_ledger.regression_witnesses:
        root_dir = decisions_dir if decisions_dir is not None else Path.cwd()
        for ref in decisions_ledger.regression_witnesses:
            wpath = Path(ref.file)
            if not wpath.is_absolute():
                wpath = root_dir / wpath
            raw_w = load_witness_file(wpath)
            outcome = replay_witness(
                revised, raw_w, allow_digest_mismatch=True, source_file=str(wpath)
            )
            if not outcome.ok:
                findings.append(
                    FindingGroup(
                        group_id=f"regression_witness_{ref.witness_id}",
                        kind="regression",
                        observer_id=None,
                        permitted=False,
                        permitted_by=(),
                        total_count=1,
                        count_is_exact=True,
                        blame_core=(),
                        witnesses=(
                            {
                                "witness_id": ref.witness_id,
                                "file": str(wpath),
                                "message": outcome.message,
                                "digest_match": outcome.digest_match,
                            },
                        ),
                        reading_profile=dict(r_pins),
                    )
                )

    findings.sort(key=_finding_sort_key)

    return CheckResult(
        model=revised,
        reading_profile=r_pins,
        profiles_evaluated=rev_check.profiles_evaluated,
        total_profile_count=rev_check.total_profile_count,
        findings=tuple(findings),
        witnesses=tuple(witnesses),
        sanity_witnesses=rev_check.sanity_witnesses,
        warnings=tuple(warnings),
        incomplete_reasons=tuple(sorted(inc_reasons)),
        drift=rev_check.drift,
        skip_source_check=skip_source_check,
        z3_version=session.z3_version,
        cvc5_version=session.cvc5_version,
        solver_params=config.to_metadata(),
        command="recheck",
        decisions_freshness=rev_check.decisions_freshness,
    )


def _lower_str(ctx: SmtContext, ast: dict[str, Any], env: dict[str, tuple[Any, TypeDef]]) -> str:
    val = ctx.lower(ast, env)
    assert isinstance(val, str)
    return val


def _conj(exprs: list[str]) -> str:
    if not exprs:
        return "true"
    if len(exprs) == 1:
        return exprs[0]
    return f"(and {' '.join(exprs)})"
