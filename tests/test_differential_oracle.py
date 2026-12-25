"""Differential tests cross-checking Z3 SMT-LIB 2 against the test-only exhaustive oracle."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from hypothesis import given, settings
from hypothesis import strategies as st

from oracle.corpus_models import (
    case_01_idempotency,
    case_02_cursor_pagination,
    case_03_promo_pricing,
    case_04_quota_hole,
    case_05_rbac_policy,
    case_06_order_lifecycle_unmodeled,
    case_07_tiebreak_control,
    case_08_retention_conflict,
)
from oracle.enumerator import (
    oracle_check_profile,
    oracle_competing_splits,
    oracle_recheck,
    verify_mus_minimal,
)
from underspec.analysis import run_check, run_recheck
from underspec.evaluate import parse_var_record, replay_witness
from underspec.model import validate_model
from underspec.solver import SolverConfig

FAST_CONFIG = SolverConfig(max_witnesses_per_group=100)


# ---------------------------------------------------------------------------
# Isolation invariant: src/underspec/ must never import tests/oracle
# ---------------------------------------------------------------------------


def test_src_never_imports_oracle() -> None:
    src_root = Path(__file__).resolve().parent.parent / "src" / "underspec"
    for py_file in sorted(src_root.glob("*.py")):
        text = py_file.read_text(encoding="utf-8")
        assert "tests.oracle" not in text, py_file
        assert "from oracle" not in text, py_file
        assert "import oracle" not in text, py_file
        assert "enumerator" not in text, py_file


# ---------------------------------------------------------------------------
# Corpus-shaped regression suite (01-05, 07, 08 + 06 unmodeled_unsupported)
# ---------------------------------------------------------------------------


def test_corpus_01_through_08_match_oracle() -> None:
    # 01: idempotency retry (|D|=24, 8 divergences)
    m1 = validate_model(case_01_idempotency())
    r1 = run_check(m1, config=FAST_CONFIG)
    o1 = oracle_check_profile(m1, {})
    assert o1.domain_size == 24
    assert r1.profiles_evaluated[0].consistency == o1.consistency == "sat"
    assert r1.profiles_evaluated[0].totality == o1.totality == "total"
    f1 = next(f for f in r1.findings if f.kind == "divergence")
    assert f1.total_count == o1.div_unpermitted_by_obs["worker"] == 8
    assert f1.count_is_exact is True
    for w in r1.witnesses:
        assert replay_witness(m1, w).ok

    # 02: cursor pagination (|D|=128, 51 divergences — hits tier 2/3, verify >0 & exactness)
    m2 = validate_model(case_02_cursor_pagination())
    r2 = run_check(m2, config=SolverConfig(max_witnesses_per_group=60))
    f2 = next(f for f in r2.findings if f.kind == "divergence")
    assert f2.observer_id == "sync_worker"
    assert f2.total_count == 51
    assert f2.count_is_exact is True
    for w in r2.witnesses:
        assert replay_witness(m2, w).ok

    # 03: promo pricing competing readings (never silently pinned!)
    m3 = validate_model(case_03_promo_pricing())
    r3 = run_check(m3, config=FAST_CONFIG)
    assert r3.full_spec_clean_eligible is False
    splits = [f for f in r3.findings if f.kind == "reading_conflict"]
    assert len(splits) == 1
    assert replay_witness(m3, splits[0].witnesses[0]).ok

    # 04: quota rate limiter partial totality hole (consistent=sat, 0 div, 3 holes, minimal MUS)
    m4 = validate_model(case_04_quota_hole())
    r4 = run_check(m4, config=FAST_CONFIG)
    o4 = oracle_check_profile(m4, {})
    assert r4.profiles_evaluated[0].consistency == o4.consistency == "sat"
    assert r4.profiles_evaluated[0].totality == o4.totality == "hole_found"
    h4 = next(f for f in r4.findings if f.kind == "totality_hole")
    assert h4.total_count == o4.hole_count == 3
    assert h4.count_is_exact is True
    hole_x = parse_var_record(h4.witnesses[0]["input"], m4.inputs, "$.input", "root.x")
    assert verify_mus_minimal(m4, [b.id for b in h4.blame_core], {}, fixed_input=hole_x)
    assert {b.id for b in h4.blame_core} == {
        "R3_bill_no_rej",
        "R4_cap_no_allow",
        "R6_bill_no_queue",
    }

    # 05: RBAC policy (|D|=96, 27 divergences)
    m5 = validate_model(case_05_rbac_policy())
    r5 = run_check(m5, config=FAST_CONFIG)
    f5 = next(f for f in r5.findings if f.kind == "divergence")
    assert f5.total_count == 27
    assert f5.count_is_exact is True
    for w in r5.witnesses:
        assert replay_witness(m5, w).ok

    # 06: stateful lifecycle explicitly marked unmodeled_unsupported
    m6 = validate_model(case_06_order_lifecycle_unmodeled())
    r6 = run_check(m6, config=FAST_CONFIG)
    assert m6.coverage_ledger["R2"] == "unmodeled_unsupported"
    assert r6.full_spec_clean_eligible is False
    assert r6.clean_scope == "model_only"

    # 07: search tie-break negative control (permitted variations kept visible)
    m7 = validate_model(case_07_tiebreak_control())
    r7 = run_check(m7, config=FAST_CONFIG)
    assert r7.exit_code == 0
    assert r7.status == "clean"
    assert all(f.permitted for f in r7.findings)

    # 08: retention audit global conflict (exact minimal 3-clause MUS)
    m8 = validate_model(case_08_retention_conflict())
    r8 = run_check(m8, config=FAST_CONFIG)
    o8 = oracle_check_profile(m8, {})
    assert r8.profiles_evaluated[0].consistency == o8.consistency == "unsat"
    inc8 = next(f for f in r8.findings if f.kind == "inconsistent")
    core8 = [b.id for b in inc8.blame_core]
    assert set(core8) == {"R3_purge", "R4_retain", "R5_mutex"}
    assert verify_mus_minimal(m8, core8, {})


# ---------------------------------------------------------------------------
# All 3 Totality tiers agree with the oracle
# ---------------------------------------------------------------------------


def test_totality_tier2_and_tier3_match_oracle() -> None:
    # Tier 2: |D| = 80 (> 64), |B| = 4 (<= 32)
    t2_raw = {
        "schema_version": "underspec.model/v1",
        "id": "tot-tier2",
        "title": "Tier 2 totality",
        "clauses": [{"id": "R1", "text": "a != 79 implies b >= 0; a == 79 has no behavior."}],
        "inputs": {"a": {"type": "int", "min": 0, "max": 79}},
        "behavior": {"b": {"type": "int", "min": 0, "max": 3}},
        "obligations": [{"id": "R1_hole", "source_clauses": ["R1"], "expr": "x.a != 79"}],
    }
    m_t2 = validate_model(t2_raw)
    r_t2 = run_check(m_t2, config=FAST_CONFIG)
    assert r_t2.profiles_evaluated[0].totality_tier == "tier2"
    assert r_t2.profiles_evaluated[0].totality == "hole_found"
    h_t2 = next(f for f in r_t2.findings if f.kind == "totality_hole")
    assert h_t2.witnesses[0]["input"]["a"] == 79
    assert replay_witness(m_t2, h_t2.witnesses[0]).ok

    # Tier 3: |D| = 100 (> 64), |B| = 50 (> 32)
    t3_raw = {
        "schema_version": "underspec.model/v1",
        "id": "tot-tier3",
        "title": "Tier 3 totality (total)",
        "clauses": [{"id": "R1", "text": "b == div(x.a, 2)"}],
        "inputs": {"a": {"type": "int", "min": 0, "max": 99}},
        "behavior": {"b": {"type": "int", "min": 0, "max": 49}},
        "obligations": [{"id": "R1_tot", "source_clauses": ["R1"], "expr": "b.b == div(x.a, 2)"}],
    }
    m_t3 = validate_model(t3_raw)
    r_t3 = run_check(m_t3, config=FAST_CONFIG)
    assert r_t3.profiles_evaluated[0].totality_tier == "tier3"
    assert r_t3.profiles_evaluated[0].totality == "total"
    assert r_t3.exit_code == 0


# ---------------------------------------------------------------------------
# Seeded Hypothesis differential tests across all MVP types and operators
# ---------------------------------------------------------------------------


@st.composite
def _small_model_strategy(draw: st.DrawFn) -> dict[str, Any]:
    k_lo = draw(st.integers(min_value=-2, max_value=0))
    k_hi = k_lo + 1
    div_k = draw(st.sampled_from([2, 3]))
    mode = draw(st.sampled_from(["arith", "enum_opt", "set_seq", "competing"]))
    perm_on = draw(st.booleans())
    add_conflict = draw(st.booleans())
    add_domain = draw(st.booleans())

    clauses = [
        {"id": "R1", "text": "Primary rule."},
        {"id": "R2", "text": "Secondary rule."},
        {"id": "R3", "text": "Optional variation."},
    ]
    obligations: list[dict[str, Any]] = []
    domain_constraints: list[dict[str, Any]] = []
    competing: list[dict[str, Any]] = []
    permitted: list[dict[str, Any]] = []
    consumer_assumptions: list[dict[str, Any]] = []

    named_types: dict[str, Any] = {}
    if mode == "arith":
        inputs: dict[str, Any] = {
            "a": {"type": "int", "min": k_lo, "max": k_hi},
            "d": {"type": "int", "min": -1, "max": 1},
        }
        behavior: dict[str, Any] = {
            "y": {"type": "int", "min": k_lo - 1, "max": k_hi + 1},
            "flag": {"type": "bool"},
        }
        obligations.append(
            {
                "id": "R1_arith",
                "source_clauses": ["R1"],
                "expr": (
                    f"b.y >= div(x.a, {div_k}) and "
                    f"mod(x.a, {div_k}) >= 0 and "
                    "div_or(x.a, x.d, 0) + mod_or(x.a, x.d, 0) >= -5"
                ),
            }
        )
        obligations.append(
            {
                "id": "R2_bound",
                "source_clauses": ["R2"],
                "expr": "b.y <= max(x.a, abs(x.d)) + 1 and (b.flag implies b.y >= min(x.a, 0))",
            }
        )
        if add_conflict:
            obligations.append(
                {
                    "id": "R3_conflict",
                    "source_clauses": ["R3"],
                    "expr": "b.y > 10",
                }
            )
        if add_domain:
            domain_constraints.append(
                {"id": "D_a", "source_clauses": ["R1"], "expr": f"x.a >= {k_lo}"}
            )
        if perm_on:
            permitted.append(
                {
                    "id": "PV_flag",
                    "source_clauses": ["R3"],
                    "scope": {"kind": "fields", "fields": ["flag"]},
                }
            )
        consumer_assumptions.append(
            {
                "id": "CA_y_pos",
                "consumer": "Caller",
                "expr": "b.y >= 0",
            }
        )
        obs = [{"id": "o_main", "consumer": "Main", "expr": "(b.y, b.flag)"}]
    elif mode == "enum_opt":
        named_types = {"S": {"type": "enum", "values": ["p", "q"]}}
        inputs = {
            "s": {"type": "ref", "name": "S"},
            "opt": {"type": "optional", "of": {"type": "int", "values": [0, 1]}},
        }
        behavior = {
            "out_s": {"type": "ref", "name": "S"},
            "v": {"type": "int", "values": [0, 1]},
        }
        obligations.append(
            {
                "id": "R1_opt",
                "source_clauses": ["R1"],
                "expr": (
                    "let z = coalesce(x.opt, 0) in "
                    "(is_some(x.opt) implies b.v >= z) and "
                    '(b.out_s == x.s or (x.s == "p" and b.out_s == "q"))'
                ),
            }
        )
        if add_conflict:
            obligations.append(
                {
                    "id": "R2_bad",
                    "source_clauses": ["R2"],
                    "expr": 'b.out_s != "p" and b.out_s != "q"',
                }
            )
        obs = [{"id": "o_main", "consumer": "Main", "expr": "(b.out_s, b.v)"}]
    elif mode == "set_seq":
        inputs = {
            "s": {"type": "set", "of": {"type": "int", "values": [1, 2]}, "max_len": 2},
            "q": {"type": "seq", "of": {"type": "int", "values": [1, 2]}, "max_len": 2},
        }
        behavior = {
            "out_s": {"type": "set", "of": {"type": "int", "values": [1, 2]}, "max_len": 2},
        }
        obligations.append(
            {
                "id": "R1_col",
                "source_clauses": ["R1"],
                "expr": (
                    "subset(x.s, b.out_s) and "
                    "len(union(b.out_s, {1})) >= len(inter(x.s, b.out_s)) and "
                    "len(diff(x.s, b.out_s)) == 0 and "
                    "(distinct(x.q) implies subset(to_set(x.q), b.out_s) or len(x.q) <= 2)"
                ),
            }
        )
        obligations.append(
            {
                "id": "R2_fold",
                "source_clauses": ["R2"],
                "expr": ("(sum v in b.out_s: v) >= (count i in range(0, 2): i == 0) - 1"),
            }
        )
        if add_conflict:
            obligations.append(
                {"id": "R3_empty", "source_clauses": ["R3"], "expr": "len(b.out_s) > 2"}
            )
        obs = [{"id": "o_set", "consumer": "Set consumer", "expr": "b.out_s"}]
    else:  # competing
        inputs = {"a": {"type": "int", "values": [0, 1]}}
        behavior = {"y": {"type": "int", "values": [0, 1]}}
        obligations.append({"id": "R1_base", "source_clauses": ["R1"], "expr": "b.y >= 0"})
        competing.append(
            {
                "id": "CR_mode",
                "source_clauses": ["R2"],
                "readings": [
                    {"id": "eq", "expr": "b.y == x.a"},
                    {"id": "ge", "expr": "b.y >= x.a"},
                ],
            }
        )
        obs = [{"id": "o_main", "consumer": "Main", "expr": "b.y"}]

    raw: dict[str, Any] = {
        "schema_version": "underspec.model/v1",
        "id": f"hyp-{mode}",
        "title": f"Hypothesis {mode}",
        "clauses": clauses,
        "types": named_types,
        "inputs": inputs,
        "behavior": behavior,
        "domain_constraints": domain_constraints,
        "obligations": obligations,
        "competing_readings": competing,
        "permitted_variations": permitted,
        "observers": obs,
        "consumer_assumptions": consumer_assumptions,
    }
    if not any(o["source_clauses"] == ["R3"] for o in obligations) and not any(
        pv["source_clauses"] == ["R3"] for pv in permitted
    ):
        raw["coverage"] = [{"clause_id": "R3", "status": "non_normative", "reason": "Unused."}]
    if not any(o["source_clauses"] == ["R2"] for o in obligations) and not any(
        g["source_clauses"] == ["R2"] for g in competing
    ):
        raw.setdefault("coverage", []).append(
            {"clause_id": "R2", "status": "non_normative", "reason": "Unused."}
        )
    return raw


@settings(max_examples=40, derandomize=True, deadline=None)
@given(raw=_small_model_strategy())
def test_hypothesis_differential_z3_vs_oracle(raw: dict[str, Any]) -> None:
    model = validate_model(raw)
    result = run_check(model, config=FAST_CONFIG)

    # Every emitted SAT witness must pass standalone O(1) replay!
    for w in (*result.sanity_witnesses, *result.witnesses):
        assert replay_witness(model, w).ok, w

    # Competing-reading splitting witnesses must match oracle exactly.
    expected_splits = oracle_competing_splits(model, {})
    actual_splits = {
        (
            f.witnesses[0]["competing_group_id"],
            f.witnesses[0]["reading_a"],
            f.witnesses[0]["reading_b"],
        )
        for f in result.findings
        if f.kind == "reading_conflict"
    }
    assert actual_splits == expected_splits

    # Every evaluated profile must agree with the exhaustive oracle on all primitives.
    for pv in result.profiles_evaluated:
        expected = oracle_check_profile(model, pv.profile)
        assert pv.vacuity_ok == expected.vacuity_ok
        assert pv.consistency == expected.consistency
        if expected.consistency == "unsat" and expected.vacuity_ok:
            inc = next(
                f
                for f in result.findings
                if f.kind == "inconsistent" and f.reading_profile == pv.profile
            )
            assert verify_mus_minimal(model, [b.id for b in inc.blame_core], pv.profile)
        if expected.consistency == "sat":
            assert pv.totality == expected.totality
            if expected.totality == "hole_found":
                hf = next(
                    f
                    for f in result.findings
                    if f.kind == "totality_hole" and f.reading_profile == pv.profile
                )
                assert hf.total_count == expected.hole_count
                assert hf.count_is_exact is True
                hx = parse_var_record(hf.witnesses[0]["input"], model.inputs, "$.input", "root.x")
                assert verify_mus_minimal(
                    model, [b.id for b in hf.blame_core], pv.profile, fixed_input=hx
                )
            for obs in model.observers:
                unperm = [
                    f
                    for f in result.findings
                    if f.kind == "divergence"
                    and f.observer_id == obs.id
                    and not f.permitted
                    and f.reading_profile == pv.profile
                ]
                actual_unperm_cnt = sum(f.total_count for f in unperm)
                assert actual_unperm_cnt == expected.div_unpermitted_by_obs[obs.id]
            actual_ca = {
                f.witnesses[0]["assumption_id"]
                for f in result.findings
                if f.kind == "consumer_assumption_violated" and f.reading_profile == pv.profile
            }
            assert actual_ca == expected.ca_violated_ids


def test_differential_recheck_matches_oracle() -> None:
    base_raw = {
        "schema_version": "underspec.model/v1",
        "id": "diff-base",
        "title": "Diff base",
        "clauses": [{"id": "R1", "text": "a >= 0 and b >= a."}],
        "inputs": {"a": {"type": "int", "min": 0, "max": 2}},
        "behavior": {"b": {"type": "int", "min": 0, "max": 2}},
        "domain_constraints": [{"id": "D1", "source_clauses": ["R1"], "expr": "x.a >= 1"}],
        "obligations": [{"id": "R1_ge", "source_clauses": ["R1"], "expr": "b.b >= x.a"}],
    }
    rev_raw = {
        "schema_version": "underspec.model/v1",
        "id": "diff-rev",
        "title": "Diff rev",
        "clauses": [{"id": "R1", "text": "a >= 2 and b >= 0."}],
        "inputs": {"a": {"type": "int", "min": 0, "max": 2}},
        "behavior": {"b": {"type": "int", "min": 0, "max": 2}},
        "domain_constraints": [{"id": "D1", "source_clauses": ["R1"], "expr": "x.a >= 2"}],
        "obligations": [{"id": "R1_ge0", "source_clauses": ["R1"], "expr": "b.b >= 0"}],
    }
    mb = validate_model(base_raw)
    mr = validate_model(rev_raw)
    exp_shrunk, exp_intro = oracle_recheck(mb, mr, {}, {})
    res = run_recheck(mb, mr, config=FAST_CONFIG)
    got_shrunk = any(f.group_id == "recheck_domain_shrunk" for f in res.findings)
    got_intro = any(f.group_id == "recheck_introduced_behavior" for f in res.findings)
    assert (got_shrunk, got_intro) == (exp_shrunk, exp_intro) == (True, True)
