#!/usr/bin/env python3
"""Z3 specification review for 06-order-lifecycle.md (Case 06: Order Fulfillment Mini-Lifecycle)."""

from itertools import product
import z3

# --- Finite Domains ---
Cmd, (PAY, SHIP, CANCEL, REFUND) = z3.EnumSort("Cmd", ["pay", "ship", "cancel", "refund"])
Out, (OK, REJECTED) = z3.EnumSort("Out", ["ok", "rejected"])
Status, (CREATED, PAID, SHIPPED, CANCELLED, REFUNDED) = z3.EnumSort(
    "Status", ["Created", "Paid", "Shipped", "Cancelled", "Refunded"]
)

CMDS = [PAY, SHIP, CANCEL, REFUND]
CMD_NAMES = {str(PAY): "pay", str(SHIP): "ship", str(CANCEL): "cancel", str(REFUND): "refund"}


def state_domain(st, inv, net):
    """Domain bounds for state_i = (status_i, inv_delta_i, net_charged_i)."""
    return z3.And(
        z3.Or(inv == -1, inv == 0),
        z3.Or(net == 0, net == 100),
    )


def step_clauses(cmd, prev_st, prev_inv, prev_net, out, next_st, next_inv, next_net, prefix):
    """Return dict of named clauses (W1, R1..R7) for one transition step."""
    clauses = {}

    # B: candidate state domain
    clauses[f"{prefix}_B_state"] = state_domain(next_st, next_inv, next_net)

    # W1: Rejected commands are side-effect-free
    clauses[f"{prefix}_W1_reject_noop"] = z3.Implies(
        out == REJECTED,
        z3.And(next_st == prev_st, next_inv == prev_inv, next_net == prev_net),
    )

    # R1 (pay): accepted iff current status is Created;
    # transitions to Paid, inv_delta = -1, net_charged = 100.
    clauses[f"{prefix}_R1_pay"] = z3.Implies(
        cmd == PAY,
        z3.And(
            (out == OK) == (prev_st == CREATED),
            z3.Implies(
                out == OK,
                z3.And(next_st == PAID, next_inv == -1, next_net == 100),
            ),
        ),
    )

    # R2 (ship): accepted iff current status is Paid;
    # transitions to Shipped, keeping inv_delta = -1 and net_charged = 100.
    clauses[f"{prefix}_R2_ship"] = z3.Implies(
        cmd == SHIP,
        z3.And(
            (out == OK) == (prev_st == PAID),
            z3.Implies(
                out == OK,
                z3.And(next_st == SHIPPED, next_inv == -1, next_net == 100),
            ),
        ),
    )

    # R3 (cancel from Created): accepted, status = Cancelled, inv_delta = 0, net_charged = 0.
    clauses[f"{prefix}_R3_cancel_created"] = z3.Implies(
        z3.And(cmd == CANCEL, prev_st == CREATED),
        z3.And(out == OK, next_st == CANCELLED, next_inv == 0, next_net == 0),
    )

    # R4 (cancel from Paid) [REVISED Step 2]: accepted, status = Cancelled, inv_delta = 0, net_charged = 0.
    clauses[f"{prefix}_R4_cancel_paid"] = z3.Implies(
        z3.And(cmd == CANCEL, prev_st == PAID),
        z3.And(out == OK, next_st == CANCELLED, next_inv == 0, next_net == 0),
    )

    # R5 (cancel forbidden once shipped or terminal): rejected when Shipped, Cancelled, or Refunded.
    clauses[f"{prefix}_R5_cancel_forbidden"] = z3.Implies(
        z3.And(cmd == CANCEL, z3.Or(prev_st == SHIPPED, prev_st == CANCELLED, prev_st == REFUNDED)),
        out == REJECTED,
    )

    # R6 (refund): accepted from Paid or Shipped -> status = Refunded, net_charged = 0.
    # Rejected from Created or Refunded.
    # NOTE: Cancelled is NOT mentioned by R6; inv_delta from Paid is NOT mentioned by R6.
    clauses[f"{prefix}_R6_refund"] = z3.Implies(
        cmd == REFUND,
        z3.And(
            z3.Implies(
                z3.Or(prev_st == PAID, prev_st == SHIPPED),
                z3.And(out == OK, next_st == REFUNDED, next_net == 0),
            ),
            z3.Implies(
                z3.Or(prev_st == CREATED, prev_st == REFUNDED),
                out == REJECTED,
            ),
        ),
    )

    # R7 (refund from Shipped): inv_delta remains -1.
    clauses[f"{prefix}_R7_refund_shipped_inv"] = z3.Implies(
        z3.And(cmd == REFUND, prev_st == SHIPPED, out == OK),
        next_inv == -1,
    )

    return clauses


def make_trace_vars(tag):
    return {
        "out1": z3.Const(f"{tag}_out1", Out),
        "st1": z3.Const(f"{tag}_st1", Status),
        "inv1": z3.Int(f"{tag}_inv1"),
        "net1": z3.Int(f"{tag}_net1"),
        "out2": z3.Const(f"{tag}_out2", Out),
        "st2": z3.Const(f"{tag}_st2", Status),
        "inv2": z3.Int(f"{tag}_inv2"),
        "net2": z3.Int(f"{tag}_net2"),
    }


def spec_clauses(cmd1, cmd2, tv):
    """All named clauses for a 2-step execution starting from s0 = (Created, 0, 0)."""
    clauses = {}
    clauses.update(
        step_clauses(cmd1, CREATED, z3.IntVal(0), z3.IntVal(0), tv["out1"], tv["st1"], tv["inv1"], tv["net1"], "s1")
    )
    clauses.update(
        step_clauses(cmd2, tv["st1"], tv["inv1"], tv["net1"], tv["out2"], tv["st2"], tv["inv2"], tv["net2"], "s2")
    )
    return clauses


def fmt_trace(m, tv):
    return (
        f"(out1={m.eval(tv['out1'])}, "
        f"state1=({m.eval(tv['st1'])}, {m.eval(tv['inv1'])}, {m.eval(tv['net1'])}), "
        f"out2={m.eval(tv['out2'])}, "
        f"state2=({m.eval(tv['st2'])}, {m.eval(tv['inv2'])}, {m.eval(tv['net2'])}))"
    )


def fmt_obs(m, tv):
    return f"({m.eval(tv['st2'])}, {m.eval(tv['inv2'])}, {m.eval(tv['net2'])})"


def obs_equal(tv1, tv2):
    return z3.And(tv1["st2"] == tv2["st2"], tv1["inv2"] == tv2["inv2"], tv1["net2"] == tv2["net2"])


def run_analysis(label, extra_constraint_fn=None):
    print(f"=== {label} ===")
    all_inputs = list(product(CMDS, CMDS))
    print(f"|D| = {len(all_inputs)}")

    # 1. Global consistency: exists x, y. spec(x, y)
    s_cons = z3.Solver()
    c1, c2 = z3.Const("c1", Cmd), z3.Const("c2", Cmd)
    tv = make_trace_vars("g")
    for name, f in spec_clauses(c1, c2, tv).items():
        s_cons.add(f)
    if extra_constraint_fn:
        s_cons.add(extra_constraint_fn(c1, c2, tv))
    consistent = s_cons.check() == z3.sat
    print(f"consistent = {consistent}")

    # 2. Totality: for all x in D, exists y. spec(x, y)
    holes = []
    for x1, x2 in all_inputs:
        s = z3.Solver()
        s.set("unsat_core", True)
        tv = make_trace_vars("t")
        for name, f in spec_clauses(x1, x2, tv).items():
            s.assert_and_track(f, name)
        if extra_constraint_fn:
            s.assert_and_track(extra_constraint_fn(x1, x2, tv), "extra")
        if s.check() == z3.unsat:
            holes.append(((str(x1), str(x2)), sorted(str(u) for u in s.unsat_core())))
    print(f"totality_holes = {len(holes)}")
    for inp, core in holes:
        print(f"  HOLE {inp}: unsat_core={core}")

    # 3. Observer-scoped divergence: exists x in D, y1, y2. spec(x, y1) & spec(x, y2) & O(x, y1) != O(x, y2)
    diverging = []
    for x1, x2 in all_inputs:
        s = z3.Solver()
        tv1 = make_trace_vars("y1")
        tv2 = make_trace_vars("y2")
        for f in spec_clauses(x1, x2, tv1).values():
            s.add(f)
        for f in spec_clauses(x1, x2, tv2).values():
            s.add(f)
        if extra_constraint_fn:
            s.add(extra_constraint_fn(x1, x2, tv1))
            s.add(extra_constraint_fn(x1, x2, tv2))
        s.add(z3.Not(obs_equal(tv1, tv2)))
        if s.check() == z3.sat:
            m = s.model()
            witness = (fmt_trace(m, tv1), fmt_trace(m, tv2), fmt_obs(m, tv1), fmt_obs(m, tv2))
            # Enumerate distinct reachable observations O(x, b)
            s_obs = z3.Solver()
            tvo = make_trace_vars("o")
            for f in spec_clauses(x1, x2, tvo).values():
                s_obs.add(f)
            if extra_constraint_fn:
                s_obs.add(extra_constraint_fn(x1, x2, tvo))
            distinct_obs = []
            while s_obs.check() == z3.sat:
                mo = s_obs.model()
                st_v, inv_v, net_v = mo.eval(tvo["st2"]), mo.eval(tvo["inv2"]), mo.eval(tvo["net2"])
                distinct_obs.append((str(st_v), int(inv_v.as_long()), int(net_v.as_long())))
                s_obs.add(z3.Not(z3.And(tvo["st2"] == st_v, tvo["inv2"] == inv_v, tvo["net2"] == net_v)))
            diverging.append(((str(x1), str(x2)), witness, sorted(distinct_obs)))

    print(f"diverging_inputs = {len(diverging)}")
    for inp, (y1, y2, o1, o2), obs_list in diverging:
        print(f"  DIV {inp}: {len(obs_list)} distinct observations: {obs_list}")
        print(f"    y1 = {y1}  => O = {o1}")
        print(f"    y2 = {y2}  => O = {o2}")
    print()


def main():
    # Primary literal reading of W1, W2, R1..R7
    run_analysis("Primary reading (literal R1-R7 + W1-W2)")

    # Alternative reading A: unspecified refund from Cancelled is implicitly rejected
    def alt_reject_unspecified_refund(cmd1, cmd2, tv):
        return z3.And(
            z3.Implies(z3.And(cmd1 == CANCEL, cmd2 == REFUND, tv["st1"] == CANCELLED), tv["out2"] == REJECTED),
        )

    run_analysis("Alternative A (assume refund from Cancelled is implicitly rejected)", alt_reject_unspecified_refund)

    # Alternative reading B: if refund from Cancelled is accepted, it still sets status=Refunded, net_charged=0
    def alt_refund_cancelled_post(cmd1, cmd2, tv):
        return z3.Implies(
            z3.And(cmd2 == REFUND, tv["st1"] == CANCELLED, tv["out2"] == OK),
            z3.And(tv["st2"] == REFUNDED, tv["net2"] == 0),
        )

    run_analysis(
        "Alternative B (if refund from Cancelled is accepted, status=Refunded & net_charged=0)",
        alt_refund_cancelled_post,
    )

    # Coverage check: which statuses can be entered before cmd2?
    print("=== Reachability before cmd2 ===")
    s = z3.Solver()
    c1, c2 = z3.Const("c1", Cmd), z3.Const("c2", Cmd)
    tv = make_trace_vars("r")
    for f in spec_clauses(c1, c2, tv).values():
        s.add(f)
    reachable_s1 = set()
    while s.check() == z3.sat:
        m = s.model()
        st1 = m.eval(tv["st1"])
        reachable_s1.add(str(st1))
        s.add(tv["st1"] != st1)
    print(f"Reachable status_1 values: {sorted(reachable_s1)}")
    print("Note: R7 (refund from Shipped) and R5's Shipped/Refunded branches are vacuous on 2-step traces.")


if __name__ == "__main__":
    main()
