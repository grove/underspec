"""Small-domain exhaustive enumerator oracle over the canonical typed JSON AST.

Strictly test-only (ADR-0002): never imported from `src/underspec/`.
"""

from __future__ import annotations

import itertools
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from underspec.evaluate import (
    RecordValue,
    RuntimeValue,
    SomeValue,
    eval_ast,
    eval_behavior_failures,
    eval_domain_ok,
    matching_permitted_variations,
    values_equal,
)
from underspec.model import FormalModel
from underspec.typesys import (
    BoolType,
    EnumType,
    IntType,
    OptionalType,
    RecordType,
    SeqType,
    SetType,
    TypeDef,
)


def iter_type_values(typ: TypeDef) -> Iterator[RuntimeValue]:
    """Yield every canonical RuntimeValue inhabiting a small finite TypeDef."""
    if isinstance(typ, BoolType):
        yield False
        yield True
        return
    if isinstance(typ, IntType):
        if typ.values is not None:
            yield from typ.values
            return
        assert typ.min_val is not None and typ.max_val is not None
        yield from range(typ.min_val, typ.max_val + 1)
        return
    if isinstance(typ, EnumType):
        yield from typ.values
        return
    if isinstance(typ, OptionalType):
        yield None
        for v in iter_type_values(typ.of):
            yield SomeValue(v)
        return
    if isinstance(typ, RecordType):
        field_names = [k for k, _ in typ.fields]
        field_iters = [list(iter_type_values(ft)) for _, ft in typ.fields]
        for combo in itertools.product(*field_iters):
            yield RecordValue(tuple(zip(field_names, combo, strict=True)))
        return
    if isinstance(typ, SeqType):
        elems = list(iter_type_values(typ.of))
        for length in range(typ.max_len + 1):
            for combo in itertools.product(elems, repeat=length):
                yield tuple(combo)
        return
    if isinstance(typ, SetType):
        elems = list(iter_type_values(typ.of))
        for length in range(min(typ.max_len, len(elems)) + 1):
            for combo in itertools.combinations(elems, length):
                yield frozenset(combo)
        return
    raise TypeError(f"unsupported type for oracle enumeration: {type(typ).__name__}")


def iter_var_records(var_map: dict[str, TypeDef]) -> list[RecordValue]:
    rec_type = RecordType(tuple(sorted(var_map.items())), nominal_id="oracle.rec")
    vals = list(iter_type_values(rec_type))
    assert all(isinstance(v, RecordValue) for v in vals)
    return vals  # type: ignore[return-value]


@dataclass(frozen=True, slots=True)
class OracleProfileResult:
    vacuity_ok: bool
    consistency: str  # "sat" | "unsat"
    totality: str  # "total" | "hole_found" | "skipped"
    hole_count: int
    domain_size: int
    div_unpermitted_by_obs: dict[str, int]
    div_permitted_by_obs: dict[str, int]
    ca_violated_ids: frozenset[str]


def oracle_check_profile(model: FormalModel, profile: dict[str, str]) -> OracleProfileResult:
    xs = iter_var_records(model.inputs)
    bs = iter_var_records(model.behavior)
    admissible_xs = [x for x in xs if not eval_domain_ok(model, x)]

    if not admissible_xs:
        return OracleProfileResult(
            vacuity_ok=False,
            consistency="unsat",
            totality="skipped",
            hole_count=0,
            domain_size=0,
            div_unpermitted_by_obs={o.id: 0 for o in model.observers},
            div_permitted_by_obs={o.id: 0 for o in model.observers},
            ca_violated_ids=frozenset(),
        )

    allowed_by_x: list[tuple[RecordValue, list[RecordValue]]] = []
    any_allowed = False
    holes = 0
    for x in admissible_xs:
        allowed_bs = [b for b in bs if not eval_behavior_failures(model, x, b, profile)]
        if allowed_bs:
            any_allowed = True
        else:
            holes += 1
        allowed_by_x.append((x, allowed_bs))

    if not any_allowed:
        return OracleProfileResult(
            vacuity_ok=True,
            consistency="unsat",
            totality="hole_found",
            hole_count=holes,
            domain_size=len(admissible_xs),
            div_unpermitted_by_obs={o.id: 0 for o in model.observers},
            div_permitted_by_obs={o.id: 0 for o in model.observers},
            ca_violated_ids=frozenset(),
        )

    div_unperm: dict[str, int] = {}
    div_perm: dict[str, int] = {}
    for obs in model.observers:
        u_cnt = 0
        p_cnt = 0
        for x, allowed_bs in allowed_by_x:
            if len(allowed_bs) < 2:
                continue
            has_unperm = False
            has_perm = False
            obs_vals = [eval_ast(obs.ast, {"x": x, "b": b}) for b in allowed_bs]
            for i in range(len(allowed_bs)):
                for j in range(i + 1, len(allowed_bs)):
                    if values_equal(obs_vals[i], obs_vals[j]):
                        continue
                    pvs = matching_permitted_variations(
                        model, x, allowed_bs[i], allowed_bs[j], obs.id
                    )
                    if pvs:
                        has_perm = True
                    else:
                        has_unperm = True
            if has_unperm:
                u_cnt += 1
            if has_perm:
                p_cnt += 1
        div_unperm[obs.id] = u_cnt
        div_perm[obs.id] = p_cnt

    ca_violated: set[str] = set()
    for ca in model.consumer_assumptions:
        violated = False
        for x, allowed_bs in allowed_by_x:
            for b in allowed_bs:
                if not eval_ast(ca.ast, {"x": x, "b": b}):
                    violated = True
                    break
            if violated:
                break
        if violated:
            ca_violated.add(ca.id)

    return OracleProfileResult(
        vacuity_ok=True,
        consistency="sat",
        totality="hole_found" if holes > 0 else "total",
        hole_count=holes,
        domain_size=len(admissible_xs),
        div_unpermitted_by_obs=div_unperm,
        div_permitted_by_obs=div_perm,
        ca_violated_ids=frozenset(ca_violated),
    )


def oracle_competing_splits(model: FormalModel, pins: dict[str, str]) -> set[tuple[str, str, str]]:
    """Return set of (group_id, reading_a, reading_b) pairs that admit a splitting witness."""
    xs = [x for x in iter_var_records(model.inputs) if not eval_domain_ok(model, x)]
    bs = iter_var_records(model.behavior)
    splits: set[tuple[str, str, str]] = set()
    for grp in model.competing_readings:
        if grp.id in pins:
            continue
        for i in range(len(grp.readings)):
            for j in range(i + 1, len(grp.readings)):
                ra = grp.readings[i]
                rb = grp.readings[j]
                found = False
                for x in xs:
                    for b in bs:
                        if eval_behavior_failures(model, x, b, pins, skip_group_id=grp.id):
                            continue
                        env: dict[str, Any] = {"x": x, "b": b}
                        if bool(eval_ast(ra.ast, env)) != bool(eval_ast(rb.ast, env)):
                            found = True
                            break
                    if found:
                        break
                if found:
                    splits.add((grp.id, ra.id, rb.id))
    return splits


def verify_mus_minimal(
    model: FormalModel,
    core_ids: list[str],
    profile: dict[str, str],
    *,
    fixed_input: RecordValue | None = None,
    domain_only: bool = False,
) -> bool:
    """Verify `core_ids` is genuinely UNSAT and strictly minimal under exhaustive enumeration."""
    constraints: dict[str, tuple[str, dict[str, Any]]] = {}
    for c in model.domain_constraints:
        constraints[c.id] = ("x", c.ast)
    if not domain_only:
        for c in model.assumptions:
            constraints[c.id] = ("xb", c.ast)
        for c in model.obligations:
            constraints[c.id] = ("xb", c.ast)
        for grp in model.competing_readings:
            if grp.id in profile:
                rd = next(r for r in grp.readings if r.id == profile[grp.id])
                constraints[f"{grp.id}={rd.id}"] = ("xb", rd.ast)

    xs = [fixed_input] if fixed_input is not None else iter_var_records(model.inputs)
    bs = [RecordValue(())] if domain_only else iter_var_records(model.behavior)

    def is_sat(active: list[str]) -> bool:
        for x in xs:
            for b in bs:
                ok = True
                for cid in active:
                    scope, ast = constraints[cid]
                    env: dict[str, RuntimeValue] = {"x": x} if scope == "x" else {"x": x, "b": b}
                    if not eval_ast(ast, env):
                        ok = False
                        break
                if ok:
                    return True
        return False

    if is_sat(core_ids):
        return False
    for i in range(len(core_ids)):
        reduced = core_ids[:i] + core_ids[i + 1 :]
        if not is_sat(reduced):
            return False
    return True


def oracle_recheck(
    baseline: FormalModel,
    revised: FormalModel,
    b_pins: dict[str, str],
    r_pins: dict[str, str],
) -> tuple[bool, bool]:
    """Return `(domain_shrunk, introduced_behavior)` over exhaustive domain enumeration."""
    xs = iter_var_records(revised.inputs)
    bs = iter_var_records(revised.behavior)
    domain_shrunk = False
    introduced = False
    for x in xs:
        if eval_domain_ok(baseline, x):
            continue
        if eval_domain_ok(revised, x):
            domain_shrunk = True
            continue
        for b in bs:
            if not eval_behavior_failures(revised, x, b, r_pins) and eval_behavior_failures(
                baseline, x, b, b_pins
            ):
                introduced = True
    return domain_shrunk, introduced
