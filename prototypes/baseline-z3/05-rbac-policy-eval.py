#!/usr/bin/env python3
"""Baseline raw-Z3 specification review for Case 05: RBAC, Ownership, Team Deny & Break-Glass Policy."""

from __future__ import annotations

import itertools
import z3


ACTIONS = ("read", "write", "export")
DECISIONS = ("permit", "deny")


def make_spec(x: dict[str, z3.ExprRef], b: dict[str, z3.ExprRef]) -> dict[str, z3.BoolRef]:
    """Return named clause assertions R1..R7 for input x and candidate behavior b."""
    action = x["action"]
    role_allow = x["role_allow"]
    is_owner = x["is_owner"]
    team_deny = x["team_deny"]
    break_glass = x["break_glass"]
    is_suspended = x["is_suspended"]

    decision = b["decision"]
    audit_alert = b["audit_alert"]

    is_read = action == z3.StringVal("read")
    is_write = action == z3.StringVal("write")
    is_export = action == z3.StringVal("export")
    is_permit = decision == z3.StringVal("permit")
    is_deny = decision == z3.StringVal("deny")

    # Domain typing / well-formedness constraints (kept separate from R)
    _ = is_read  # action domain enforced by caller

    return {
        # R1 (Default deny): If neither role_allow nor is_owner nor break_glass is true, decision MUST be deny.
        "R1": z3.Implies(
            z3.And(z3.Not(role_allow), z3.Not(is_owner), z3.Not(break_glass)),
            is_deny,
        ),
        # R2 (Base grant): If is_suspended is false, team_deny is false, and (role_allow or is_owner is true), decision MUST be permit.
        "R2": z3.Implies(
            z3.And(z3.Not(is_suspended), z3.Not(team_deny), z3.Or(role_allow, is_owner)),
            is_permit,
        ),
        # R3 (Explicit team deny overrides normal grants): If team_deny is true and break_glass is false, decision MUST be deny.
        "R3": z3.Implies(
            z3.And(team_deny, z3.Not(break_glass)),
            is_deny,
        ),
        # R4 (Suspended accounts cannot mutate or exfiltrate): If is_suspended is true and action in {"write", "export"}, decision MUST be deny.
        "R4": z3.Implies(
            z3.And(is_suspended, z3.Or(is_write, is_export)),
            is_deny,
        ),
        # R5 (Break-glass override): If break_glass is true and is_suspended is false, decision MUST be permit.
        "R5": z3.Implies(
            z3.And(break_glass, z3.Not(is_suspended)),
            is_permit,
        ),
        # R6 (Break-glass auditing):
        #   Whenever decision == "permit" and break_glass is true, audit_alert MUST be true.
        #   Whenever break_glass is false, audit_alert MUST be false.
        "R6": z3.And(
            z3.Implies(z3.And(is_permit, break_glass), audit_alert),
            z3.Implies(z3.Not(break_glass), z3.Not(audit_alert)),
        ),
        # R7 (Denied audit suppression on normal accounts):
        #   Whenever decision == "deny" and is_suspended is false, audit_alert MUST be false.
        "R7": z3.Implies(
            z3.And(is_deny, z3.Not(is_suspended)),
            z3.Not(audit_alert),
        ),
    }


def make_symbolic_input(prefix: str = "x") -> dict[str, z3.ExprRef]:
    return {
        "action": z3.String(f"{prefix}_action"),
        "role_allow": z3.Bool(f"{prefix}_role_allow"),
        "is_owner": z3.Bool(f"{prefix}_is_owner"),
        "team_deny": z3.Bool(f"{prefix}_team_deny"),
        "break_glass": z3.Bool(f"{prefix}_break_glass"),
        "is_suspended": z3.Bool(f"{prefix}_is_suspended"),
    }


def make_symbolic_behavior(prefix: str = "b") -> dict[str, z3.ExprRef]:
    return {
        "decision": z3.String(f"{prefix}_decision"),
        "audit_alert": z3.Bool(f"{prefix}_audit_alert"),
    }


def domain_constraints(x: dict[str, z3.ExprRef]) -> z3.BoolRef:
    return z3.Or(*(x["action"] == z3.StringVal(a) for a in ACTIONS))


def behavior_constraints(b: dict[str, z3.ExprRef]) -> z3.BoolRef:
    return z3.Or(*(b["decision"] == z3.StringVal(d) for d in DECISIONS))


def obs_equal(b1: dict[str, z3.ExprRef], b2: dict[str, z3.ExprRef]) -> z3.BoolRef:
    """Observer O(x, b) = (b.decision, b.audit_alert)."""
    return z3.And(
        b1["decision"] == b2["decision"],
        b1["audit_alert"] == b2["audit_alert"],
    )


def enumerate_domain() -> list[dict[str, object]]:
    rows = []
    for action, role_allow, is_owner, team_deny, break_glass, is_suspended in itertools.product(
        ACTIONS,
        (False, True),
        (False, True),
        (False, True),
        (False, True),
        (False, True),
    ):
        rows.append(
            {
                "action": action,
                "role_allow": role_allow,
                "is_owner": is_owner,
                "team_deny": team_deny,
                "break_glass": break_glass,
                "is_suspended": is_suspended,
            }
        )
    return rows


def concrete_input_eq(x_sym: dict[str, z3.ExprRef], x_val: dict[str, object]) -> list[z3.BoolRef]:
    return [
        x_sym["action"] == z3.StringVal(str(x_val["action"])),
        x_sym["role_allow"] == z3.BoolVal(bool(x_val["role_allow"])),
        x_sym["is_owner"] == z3.BoolVal(bool(x_val["is_owner"])),
        x_sym["team_deny"] == z3.BoolVal(bool(x_val["team_deny"])),
        x_sym["break_glass"] == z3.BoolVal(bool(x_val["break_glass"])),
        x_sym["is_suspended"] == z3.BoolVal(bool(x_val["is_suspended"])),
    ]


def eval_behavior(model: z3.ModelRef, b: dict[str, z3.ExprRef]) -> tuple[str, bool]:
    dec = model.eval(b["decision"], model_completion=True).as_string()
    alert = z3.is_true(model.eval(b["audit_alert"], model_completion=True))
    return (dec, alert)


def fmt_input(x: dict[str, object]) -> str:
    return (
        f"(action={x['action']}, role_allow={x['role_allow']}, is_owner={x['is_owner']}, "
        f"team_deny={x['team_deny']}, break_glass={x['break_glass']}, is_suspended={x['is_suspended']})"
    )


def check_spec(
    label: str,
    spec_fn,
    domain: list[dict[str, object]],
) -> dict[str, object]:
    print(f"=== {label} ===")
    print(f"|D| = {len(domain)}")

    # 1. Global consistency: exists x in D, b in B. spec(x, b)
    s_cons = z3.Solver()
    x_sym = make_symbolic_input("x")
    b_sym = make_symbolic_behavior("b")
    s_cons.add(domain_constraints(x_sym), behavior_constraints(b_sym))
    clauses = spec_fn(x_sym, b_sym)
    for c in clauses.values():
        s_cons.add(c)
    consistent = s_cons.check() == z3.sat
    print(f"consistent = {consistent}")

    # 2. Totality & 3. Observer-scoped divergence across every x in D
    holes: list[tuple[dict[str, object], list[str]]] = []
    diverging: list[tuple[dict[str, object], list[tuple[str, bool]]]] = []

    for x_val in domain:
        # Check all valid behaviors for this input x_val
        s_tot = z3.Solver()
        b_t = make_symbolic_behavior("bt")
        s_tot.add(behavior_constraints(b_t))
        x_const = {
            "action": z3.StringVal(str(x_val["action"])),
            "role_allow": z3.BoolVal(bool(x_val["role_allow"])),
            "is_owner": z3.BoolVal(bool(x_val["is_owner"])),
            "team_deny": z3.BoolVal(bool(x_val["team_deny"])),
            "break_glass": z3.BoolVal(bool(x_val["break_glass"])),
            "is_suspended": z3.BoolVal(bool(x_val["is_suspended"])),
        }
        named = spec_fn(x_const, b_t)
        for name, expr in named.items():
            s_tot.assert_and_track(expr, name)

        if s_tot.check() == z3.unsat:
            core = sorted(str(k) for k in s_tot.unsat_core())
            holes.append((x_val, core))
            continue

        # Check observer-scoped divergence directly with two behavior variables b1, b2
        s_div = z3.Solver()
        b1 = make_symbolic_behavior("b1")
        b2 = make_symbolic_behavior("b2")
        s_div.add(behavior_constraints(b1), behavior_constraints(b2))
        for expr in spec_fn(x_const, b1).values():
            s_div.add(expr)
        for expr in spec_fn(x_const, b2).values():
            s_div.add(expr)
        s_div.add(z3.Not(obs_equal(b1, b2)))

        if s_div.check() == z3.sat:
            # Enumerate all valid (decision, audit_alert) pairs for complete witness info
            valid_outputs: list[tuple[str, bool]] = []
            for dec in DECISIONS:
                for alert in (False, True):
                    s_enum = z3.Solver()
                    b_e = {
                        "decision": z3.StringVal(dec),
                        "audit_alert": z3.BoolVal(alert),
                    }
                    for expr in spec_fn(x_const, b_e).values():
                        s_enum.add(expr)
                    if s_enum.check() == z3.sat:
                        valid_outputs.append((dec, alert))
            diverging.append((x_val, valid_outputs))

    print(f"totality_holes = {len(holes)}")
    print(f"diverging_inputs = {len(diverging)}")

    if holes:
        print("\nHole examples:")
        for x_val, core in holes[:10]:
            print(f"  {fmt_input(x_val)}  unsat_core={core}")

    if diverging:
        # Categorize diverging inputs
        both_div = []
        decision_only_div = []
        alert_only_div = []
        for x_val, outs in diverging:
            decs = {d for d, _ in outs}
            alerts = {a for _, a in outs}
            if len(decs) > 1 and len(alerts) > 1:
                both_div.append((x_val, outs))
            elif len(decs) > 1:
                decision_only_div.append((x_val, outs))
            else:
                alert_only_div.append((x_val, outs))

        print(f"\nDivergence breakdown:")
        print(f"  decision only: {len(decision_only_div)}")
        print(f"  audit_alert only: {len(alert_only_div)}")
        print(f"  both decision and audit_alert: {len(both_div)}")

        print("\nAll diverging inputs:")
        for x_val, outs in diverging:
            print(f"  {fmt_input(x_val)}  valid_outputs={outs}")

    print()
    return {
        "consistent": consistent,
        "totality_holes": len(holes),
        "diverging_inputs": len(diverging),
        "holes": holes,
        "diverging": diverging,
    }


def make_alt_r6_always_alert_break_glass(x: dict[str, z3.ExprRef], b: dict[str, z3.ExprRef]) -> dict[str, z3.BoolRef]:
    """Alternative reading A: if R6 were read as requiring audit_alert == break_glass unconditionally."""
    clauses = make_spec(x, b)
    clauses["R6_alt"] = b["audit_alert"] == x["break_glass"]
    del clauses["R6"]
    return clauses


def make_alt_r4_all_suspended_deny(x: dict[str, z3.ExprRef], b: dict[str, z3.ExprRef]) -> dict[str, z3.BoolRef]:
    """Alternative reading B: if R4 denied ALL actions (including read) for suspended accounts."""
    clauses = make_spec(x, b)
    clauses["R4_alt"] = z3.Implies(x["is_suspended"], b["decision"] == z3.StringVal("deny"))
    del clauses["R4"]
    return clauses


def make_alt_both_closed(x: dict[str, z3.ExprRef], b: dict[str, z3.ExprRef]) -> dict[str, z3.BoolRef]:
    """Alternative reading C: both R4 denies all suspended actions AND audit_alert == break_glass."""
    clauses = make_spec(x, b)
    clauses["R4_alt"] = z3.Implies(x["is_suspended"], b["decision"] == z3.StringVal("deny"))
    clauses["R6_alt"] = b["audit_alert"] == x["break_glass"]
    del clauses["R4"]
    del clauses["R6"]
    return clauses


def main() -> None:
    domain = enumerate_domain()

    # Check exact formalization of the literal spec
    check_spec("Literal Spec (R1..R7)", make_spec, domain)

    # Check sensitivity to alternative readings
    check_spec("Alt A: R6 interpreted as audit_alert == break_glass", make_alt_r6_always_alert_break_glass, domain)
    check_spec("Alt B: R4 interpreted as denying ALL actions when suspended", make_alt_r4_all_suspended_deny, domain)
    check_spec("Alt C: Both Alt A and Alt B", make_alt_both_closed, domain)


if __name__ == "__main__":
    main()
