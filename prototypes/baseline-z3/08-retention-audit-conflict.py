"""Standalone Z3 specification review for Case 08:
Enterprise GDPR Erasure & Financial Audit Retention.
"""

from __future__ import annotations

import itertools
import z3

ACCOUNT_AGES = (30, 180)
DISPUTE_FLAGS = (False, True)
INVOICE_AGES = (1, 3, 6)
REQUEST_STATUSES = ("completed", "deferred", "rejected")

DOMAIN = [
    (acct_age, dispute, inv_age)
    for acct_age, dispute, inv_age in itertools.product(
        ACCOUNT_AGES, DISPUTE_FLAGS, INVOICE_AGES
    )
]


STATUS_SORT, STATUS_CONSTS = z3.EnumSort("RequestStatus", list(REQUEST_STATUSES))


def add_domain_constraints(solver: z3.Solver, acct_age, dispute, inv_age, tracked=False):
    acct_ok = z3.Or([acct_age == v for v in ACCOUNT_AGES])
    disp_ok = z3.Or([dispute == v for v in DISPUTE_FLAGS])
    inv_ok = z3.Or([inv_age == v for v in INVOICE_AGES])
    if tracked:
        solver.assert_and_track(acct_ok, "D_account_age_days")
        solver.assert_and_track(disp_ok, "D_has_open_dispute")
        solver.assert_and_track(inv_ok, "D_invoice_age_years")
    else:
        solver.add(acct_ok, disp_ok, inv_ok)


def build_clauses(
    acct_age,
    dispute,
    inv_age,
    status,
    pii_purged,
    inv_retained,
    inv_redacted,
    audit_log,
    status_consts,
    *,
    relax_r3_deferred: bool = False,
    drop_r5: bool = False,
    drop_r4: bool = False,
    drop_w2: bool = False,
    drop_r2: bool = False,
) -> list[tuple[str, z3.BoolRef]]:
    completed, deferred, _rejected = status_consts
    clauses: list[tuple[str, z3.BoolRef]] = []

    if not drop_w2:
        clauses.append(
            ("W2", z3.Implies(z3.And(inv_retained, z3.Not(inv_redacted)), z3.Not(pii_purged)))
        )

    clauses.append(("R1", audit_log == True))

    if not drop_r2:
        clauses.append(
            ("R2", z3.If(dispute, status == deferred, status == completed))
        )

    if relax_r3_deferred:
        clauses.append(("R3_completed_only", z3.Implies(status == completed, pii_purged == True)))
    else:
        clauses.append(
            (
                "R3",
                z3.Implies(
                    z3.Or(status == completed, status == deferred),
                    pii_purged == True,
                ),
            )
        )

    if not drop_r4:
        clauses.append(("R4", z3.Implies(inv_age < 7, inv_retained == True)))

    if not drop_r5:
        clauses.append(("R5", z3.Implies(inv_retained, inv_redacted == False)))

    clauses.append(("R6", z3.Implies(inv_redacted, inv_retained == True)))
    return clauses


def make_output_vars(StatusSort, prefix: str = ""):
    return (
        z3.Const(f"{prefix}request_status", StatusSort),
        z3.Bool(f"{prefix}pii_purged_by_day_30"),
        z3.Bool(f"{prefix}invoice_retained_7y"),
        z3.Bool(f"{prefix}invoice_redacted"),
        z3.Bool(f"{prefix}audit_log_entry"),
    )


def extract_observation(model: z3.ModelRef, out_vars):
    status, pii_purged, inv_retained, inv_redacted, _audit_log = out_vars
    return (
        str(model.eval(status, model_completion=True)),
        bool(z3.is_true(model.eval(pii_purged, model_completion=True))),
        bool(z3.is_true(model.eval(inv_retained, model_completion=True))),
        bool(z3.is_true(model.eval(inv_redacted, model_completion=True))),
    )


def extract_full_output(model: z3.ModelRef, out_vars):
    status, pii_purged, inv_retained, inv_redacted, audit_log = out_vars
    return {
        "request_status": str(model.eval(status, model_completion=True)),
        "pii_purged_by_day_30": bool(z3.is_true(model.eval(pii_purged, model_completion=True))),
        "invoice_retained_7y": bool(z3.is_true(model.eval(inv_retained, model_completion=True))),
        "invoice_redacted": bool(z3.is_true(model.eval(inv_redacted, model_completion=True))),
        "audit_log_entry": bool(z3.is_true(model.eval(audit_log, model_completion=True))),
    }


def minimize_core(clauses_by_name: dict[str, z3.BoolRef], seed_core: list[str]) -> list[str]:
    """Deletion-based minimal unsat core refinement over Z3's returned core."""
    current = list(seed_core)
    for name in list(current):
        trial = [c for c in current if c != name]
        s = z3.Solver()
        for c in trial:
            s.add(clauses_by_name[c])
        if s.check() == z3.unsat:
            current = trial
    return sorted(current)


def analyze(label: str, **flags) -> dict:
    StatusSort, status_consts = STATUS_SORT, STATUS_CONSTS

    # 1. Global consistency check: exists x in D, b in B. spec(x, b)
    acct_age = z3.Int("account_age_days")
    dispute = z3.Bool("has_open_dispute")
    inv_age = z3.Int("invoice_age_years")
    out = make_output_vars(StatusSort)

    gs = z3.Solver()
    gs.set("unsat_core", True)
    add_domain_constraints(gs, acct_age, dispute, inv_age, tracked=True)
    global_clauses = build_clauses(acct_age, dispute, inv_age, *out, status_consts, **flags)
    for name, expr in global_clauses:
        gs.assert_and_track(expr, name)

    global_result = gs.check()
    consistent = global_result == z3.sat
    global_core = []
    if global_result == z3.unsat:
        raw_core = [str(c) for c in gs.unsat_core()]
        all_named = {name: expr for name, expr in global_clauses}
        all_named["D_account_age_days"] = z3.Or([acct_age == v for v in ACCOUNT_AGES])
        all_named["D_has_open_dispute"] = z3.Or([dispute == v for v in DISPUTE_FLAGS])
        all_named["D_invoice_age_years"] = z3.Or([inv_age == v for v in INVOICE_AGES])
        global_core = minimize_core(all_named, raw_core)

    # 2. Per-input totality and observer-scoped divergence
    holes = []
    divergences = []
    for x in DOMAIN:
        xa, xd, xi = x
        # Totality check for input x
        ts = z3.Solver()
        ts.set("unsat_core", True)
        a_v, d_v, i_v = z3.Int("a"), z3.Bool("d"), z3.Int("i")
        b_v = make_output_vars(StatusSort)
        ts.assert_and_track(a_v == xa, "x_account_age_days")
        ts.assert_and_track(d_v == xd, "x_has_open_dispute")
        ts.assert_and_track(i_v == xi, "x_invoice_age_years")
        x_clauses = build_clauses(a_v, d_v, i_v, *b_v, status_consts, **flags)
        for name, expr in x_clauses:
            ts.assert_and_track(expr, name)

        if ts.check() == z3.unsat:
            raw_core = [str(c) for c in ts.unsat_core()]
            named = {name: expr for name, expr in x_clauses}
            named["x_account_age_days"] = a_v == xa
            named["x_has_open_dispute"] = d_v == xd
            named["x_invoice_age_years"] = i_v == xi
            min_core = minimize_core(named, raw_core)
            holes.append((x, min_core))
            continue

        # Divergence check for input x: exists y1, y2. spec(x, y1) & spec(x, y2) & O(x, y1) != O(x, y2)
        ds = z3.Solver()
        a_v, d_v, i_v = z3.Int("a"), z3.Bool("d"), z3.Int("i")
        b1 = make_output_vars(StatusSort, prefix="y1_")
        b2 = make_output_vars(StatusSort, prefix="y2_")
        ds.add(a_v == xa, d_v == xd, i_v == xi)
        for _, expr in build_clauses(a_v, d_v, i_v, *b1, status_consts, **flags):
            ds.add(expr)
        for _, expr in build_clauses(a_v, d_v, i_v, *b2, status_consts, **flags):
            ds.add(expr)
        ds.add(z3.Or([b1[k] != b2[k] for k in range(4)]))  # O excludes audit_log_entry

        if ds.check() == z3.sat:
            m = ds.model()
            divergences.append(
                (
                    x,
                    extract_full_output(m, b1),
                    extract_full_output(m, b2),
                    extract_observation(m, b1),
                    extract_observation(m, b2),
                )
            )

    print(f"=== {label} ===")
    print(f"|D| = {len(DOMAIN)}")
    print(f"consistent = {consistent}")
    if global_core:
        print(f"global_minimal_unsat_core = {global_core}")
    print(f"totality_holes = {len(holes)}")
    print(f"diverging_inputs = {len(divergences)}")
    if holes:
        print("hole examples:")
        for x, core in holes[:3]:
            print(f"  x={x}  minimal_core={core}")
    if divergences:
        print("divergence witnesses:")
        for x, y1, y2, o1, o2 in divergences[:3]:
            print(f"  x={x}")
            print(f"    y1={y1}  O(x,y1)={o1}")
            print(f"    y2={y2}  O(x,y2)={o2}")
    print()

    return {
        "label": label,
        "domain_size": len(DOMAIN),
        "consistent": consistent,
        "global_core": global_core,
        "holes": holes,
        "divergences": divergences,
    }


def main():
    analyze("Literal Specification (W2, R1-R6)")
    analyze("Alt 1: R3 applies only when request_status == 'completed'", relax_r3_deferred=True)
    analyze("Alt 2: Relax R5 (allow redacting retained invoices)", drop_r5=True)
    analyze("Alt 3: Drop R4 (do not mandate 7-year retention)", drop_r4=True)
    analyze("Alt 4: Drop W2 (ignore storage coherence)", drop_w2=True)
    analyze("Alt 5: Drop R2 (allow request_status == 'rejected')", drop_r2=True)


if __name__ == "__main__":
    main()
