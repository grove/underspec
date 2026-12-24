"""Baseline Z3 review for Case 01: POST /transfers Idempotency-Key Retry & Expiry."""

from z3 import (
    And,
    Bool,
    BoolVal,
    Const,
    Datatype,
    Implies,
    Int,
    IntVal,
    Not,
    Solver,
    unsat,
    sat,
)

# ---------------------------------------------------------------------------
# Sorts & finite domains
# ---------------------------------------------------------------------------
Status = Datatype("Status")
Status.declare("in_flight")
Status.declare("succeeded_200")
Status.declare("client_error_400")
Status.declare("server_error_500")
Status = Status.create()

STATUS_VALUES = [
    Status.in_flight,
    Status.succeeded_200,
    Status.client_error_400,
    Status.server_error_500,
]

Behavior = Datatype("Behavior")
Behavior.declare("EXEC_200")
Behavior.declare("REPLAY_200")
Behavior.declare("REPLAY_400")
Behavior.declare("CONFLICT_409")
Behavior.declare("MISMATCH_422")
Behavior = Behavior.create()

BEHAVIOR_VALUES = [
    Behavior.EXEC_200,
    Behavior.REPLAY_200,
    Behavior.REPLAY_400,
    Behavior.CONFLICT_409,
    Behavior.MISMATCH_422,
]

# Concrete behavior attributes (execute_transfer, http_status)
BEHAVIOR_META = {
    "EXEC_200": (True, 200),
    "REPLAY_200": (False, 200),
    "REPLAY_400": (False, 400),
    "CONFLICT_409": (False, 409),
    "MISMATCH_422": (False, 422),
}

NOW_VALUES = [9, 10, 11]
EXPIRES_AT = 10
PAYLOAD_VALUES = [False, True]


def obs(b):
    """Named observer O(x, b) = (b.execute_transfer, b.http_status)."""
    from z3 import If

    exec_transfer = b == Behavior.EXEC_200
    http_status = If(
        b == Behavior.EXEC_200,
        IntVal(200),
        If(
            b == Behavior.REPLAY_200,
            IntVal(200),
            If(
                b == Behavior.REPLAY_400,
                IntVal(400),
                If(b == Behavior.CONFLICT_409, IntVal(409), IntVal(422)),
            ),
        ),
    )
    return exec_transfer, http_status


def add_domain_constraints(s, status, payload_matches, now, expires_at):
    """Encode D(x)."""
    s.add(expires_at == EXPIRES_AT)
    s.add(now >= 9, now <= 11)
    # Datatype exhaustiveness covers Status; Bool covers payload_matches.


def build_clauses(
    status,
    payload_matches,
    now,
    expires_at,
    b,
    *,
    expired_ge=False,
    r5_strict=True,
    include_r5b=False,
):
    """Return list of (label, formula) for clauses R1-R6."""
    active = now < expires_at
    expired = (now >= expires_at) if expired_ge else (now > expires_at)

    clauses = [
        ("R1_expired_exec_200", Implies(expired, b == Behavior.EXEC_200)),
        (
            "R2_active_mismatch_422",
            Implies(And(active, Not(payload_matches)), b == Behavior.MISMATCH_422),
        ),
        (
            "R3_active_in_flight_409",
            Implies(
                And(active, payload_matches, status == Status.in_flight),
                b == Behavior.CONFLICT_409,
            ),
        ),
        (
            "R4_active_succeeded_200",
            Implies(
                And(active, payload_matches, status == Status.succeeded_200),
                b == Behavior.REPLAY_200,
            ),
        ),
        (
            "R6_no_fabricated_replay_200",
            Implies(b == Behavior.REPLAY_200, status == Status.succeeded_200),
        ),
        (
            "R6_no_fabricated_replay_400",
            Implies(b == Behavior.REPLAY_400, status == Status.client_error_400),
        ),
        (
            "R6_no_fabricated_conflict_409",
            Implies(b == Behavior.CONFLICT_409, status == Status.in_flight),
        ),
        (
            "R6_no_fabricated_mismatch_422",
            Implies(b == Behavior.MISMATCH_422, Not(payload_matches)),
        ),
    ]
    if r5_strict:
        clauses.insert(
            4,
            (
                "R5_active_server_error_exec_200",
                Implies(
                    And(active, payload_matches, status == Status.server_error_500),
                    b == Behavior.EXEC_200,
                ),
            ),
        )
    if include_r5b:
        clauses.append(
            (
                "R5b_active_client_error_replay_400",
                Implies(
                    And(active, payload_matches, status == Status.client_error_400),
                    b == Behavior.REPLAY_400,
                ),
            )
        )
    # Note: W1 (EXEC_200 has execute_transfer=True, http_status=200) is built into Behavior/obs.
    # W2 (atomic store read) justifies modeling stored_status as a single immutable input field.
    return clauses


def all_inputs():
    for st in STATUS_VALUES:
        for pm in PAYLOAD_VALUES:
            for now in NOW_VALUES:
                yield (st, pm, now, EXPIRES_AT)


def valid_behaviors_for(st, pm, now, exp, **reading):
    valid = []
    status = Const("status", Status)
    payload_matches = Bool("payload_matches")
    now_v = Int("now")
    exp_v = Int("expires_at")
    b = Const("b", Behavior)
    clauses = build_clauses(status, payload_matches, now_v, exp_v, b, **reading)
    for bv in BEHAVIOR_VALUES:
        s = Solver()
        s.add(status == st, payload_matches == BoolVal(pm), now_v == now, exp_v == exp)
        s.add(b == bv)
        for _, f in clauses:
            s.add(f)
        if s.check() == sat:
            valid.append(str(bv))
    return valid


def check_reading(name, **reading):
    print(f"=== {name} ===")
    inputs = list(all_inputs())
    print(f"|D| = {len(inputs)}")

    # 1. Global consistency: exists x, y. spec(x, y)
    s_cons = Solver()
    status = Const("status", Status)
    pm = Bool("payload_matches")
    now_v = Int("now")
    exp_v = Int("expires_at")
    b = Const("b", Behavior)
    add_domain_constraints(s_cons, status, pm, now_v, exp_v)
    for _, f in build_clauses(status, pm, now_v, exp_v, b, **reading):
        s_cons.add(f)
    consistent = s_cons.check() == sat
    print(f"consistent = {consistent}")

    # 2. Totality & 3. Observer-scoped divergence (symbolic cross-check + exact enumeration)
    holes = []
    diverging = []
    for x in inputs:
        st, p, n, e = x
        bs = valid_behaviors_for(st, p, n, e, **reading)
        if len(bs) == 0:
            holes.append(x)
        else:
            obs_set = {BEHAVIOR_META[bv] for bv in bs}
            if len(obs_set) > 1:
                diverging.append((x, bs))

    # Symbolic Z3 check for divergence witness existence
    s_div = Solver()
    status2 = Const("status2", Status)
    pm2 = Bool("payload_matches2")
    now2 = Int("now2")
    exp2 = Int("expires_at2")
    b1 = Const("b1", Behavior)
    b2 = Const("b2", Behavior)
    add_domain_constraints(s_div, status2, pm2, now2, exp2)
    for _, f in build_clauses(status2, pm2, now2, exp2, b1, **reading):
        s_div.add(f)
    for _, f in build_clauses(status2, pm2, now2, exp2, b2, **reading):
        s_div.add(f)
    e1, h1 = obs(b1)
    e2, h2 = obs(b2)
    s_div.add(Not(And(e1 == e2, h1 == h2)))
    sym_div = s_div.check() == sat

    # Minimal unsat core check for holes (if any)
    hole_cores = []
    for x in holes:
        st, p, n, e = x
        s_core = Solver()
        s_core.set(unsat_core=True)
        sc_st = Const("sc_st", Status)
        sc_pm = Bool("sc_pm")
        sc_now = Int("sc_now")
        sc_exp = Int("sc_exp")
        sc_b = Const("sc_b", Behavior)
        s_core.add(sc_st == st, sc_pm == BoolVal(p), sc_now == n, sc_exp == e)
        for label, f in build_clauses(sc_st, sc_pm, sc_now, sc_exp, sc_b, **reading):
            s_core.assert_and_track(f, label)
        assert s_core.check() == unsat
        hole_cores.append((x, [str(c) for c in s_core.unsat_core()]))

    print(f"totality_holes = {len(holes)}")
    for x, core in hole_cores:
        print(f"  HOLE x={x}, unsat_core={core}")

    print(f"symbolic_divergence_sat = {sym_div}")
    print(f"diverging_inputs = {len(diverging)}")
    for (st, p, n, e), bs in diverging:
        obs_pairs = [BEHAVIOR_META[bv] for bv in bs]
        print(
            f"  DIVERGE x=({st}, {p}, {n}, {e}): "
            f"allowed={bs}, O={obs_pairs}"
        )

    # Also verify non-diverging inputs at boundary now=10
    if not reading.get("expired_ge", False):
        non_div_10 = []
        for st, p, n, e in inputs:
            if n == 10:
                bs = valid_behaviors_for(st, p, n, e, **reading)
                if len({BEHAVIOR_META[bv] for bv in bs}) == 1:
                    non_div_10.append(((st, p, n, e), bs))
        print(f"non_diverging_at_now_10 = {len(non_div_10)}: {non_div_10}")
    print()


if __name__ == "__main__":
    check_reading("Primary reading (R1: expired iff now > expires_at; R5: strict EXEC_200)")
    check_reading(
        "Alternative 1 (R1: expired iff now >= expires_at; R5: strict EXEC_200)",
        expired_ge=True,
    )
    check_reading(
        "Alternative 2 (R1: expired iff now > expires_at; R5 omitted / permissive 'allow')",
        r5_strict=False,
    )
    check_reading(
        "Alternative 3 (R1: expired iff now >= expires_at; R5 omitted / permissive 'allow')",
        expired_ge=True,
        r5_strict=False,
    )
    check_reading(
        "Step 2 (Primary + R5b: active & matching & client_error_400 -> REPLAY_400)",
        include_r5b=True,
    )
    check_reading(
        "Step 2 Alt (R1: now >= expires_at + R5b)",
        expired_ge=True,
        include_r5b=True,
    )
