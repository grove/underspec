"""Baseline Z3 specification review for Case 04: API Tier Quota, Burst Credits & Priority-Bypass Rate Limiter."""

from itertools import product
import z3


TIERS = ("free", "pro", "enterprise")
USAGE_STATES = ("under_soft", "in_soft_warning", "at_hard_cap")
ENDPOINT_KINDS = ("standard", "billing")
ACTIONS = ("allow", "reject_429")


def make_sorts():
    TierSort, tier_vals = z3.EnumSort("Tier", list(TIERS))
    UsageSort, usage_vals = z3.EnumSort("UsageState", list(USAGE_STATES))
    EndpointSort, endpoint_vals = z3.EnumSort("EndpointKind", list(ENDPOINT_KINDS))
    ActionSort, action_vals = z3.EnumSort("Action", list(ACTIONS))
    return (
        TierSort, dict(zip(TIERS, tier_vals)),
        UsageSort, dict(zip(USAGE_STATES, usage_vals)),
        EndpointSort, dict(zip(ENDPOINT_KINDS, endpoint_vals)),
        ActionSort, dict(zip(ACTIONS, action_vals)),
    )


def build_input_vars(TierSort, UsageSort, EndpointSort, prefix=""):
    return {
        "tier": z3.Const(f"{prefix}tier", TierSort),
        "usage_state": z3.Const(f"{prefix}usage_state", UsageSort),
        "burst_available": z3.Bool(f"{prefix}burst_available"),
        "endpoint_kind": z3.Const(f"{prefix}endpoint_kind", EndpointSort),
    }


def build_output_vars(ActionSort, prefix=""):
    return {
        "action": z3.Const(f"{prefix}action", ActionSort),
        "warning_header": z3.Bool(f"{prefix}warning_header"),
        "consume_burst": z3.Bool(f"{prefix}consume_burst"),
    }


def domain_constraint(x, tier_map):
    # Plan invariant: free tier never has burst credits.
    return z3.Implies(x["tier"] == tier_map["free"], z3.Not(x["burst_available"]))


def clause_constraints(x, b, usage_map, endpoint_map, action_map, billing_overrides_r4=False):
    under_soft = x["usage_state"] == usage_map["under_soft"]
    in_soft = x["usage_state"] == usage_map["in_soft_warning"]
    at_hard = x["usage_state"] == usage_map["at_hard_cap"]
    is_billing = x["endpoint_kind"] == endpoint_map["billing"]
    allow = b["action"] == action_map["allow"]
    reject = b["action"] == action_map["reject_429"]

    r4_cond = z3.And(at_hard, z3.Not(b["consume_burst"]))
    if billing_overrides_r4:
        r4_cond = z3.And(r4_cond, z3.Not(is_billing))

    return {
        "R1": z3.Implies(
            under_soft,
            z3.And(allow, z3.Not(b["warning_header"]), z3.Not(b["consume_burst"])),
        ),
        "R2": z3.Implies(
            in_soft,
            z3.And(allow, b["warning_header"], z3.Not(b["consume_burst"])),
        ),
        "R3": z3.Implies(
            b["consume_burst"],
            z3.And(x["burst_available"], allow),
        ),
        "R4": z3.Implies(
            r4_cond,
            z3.And(reject, z3.Not(b["warning_header"])),
        ),
        "R5": z3.Implies(
            z3.And(at_hard, x["burst_available"]),
            z3.And(allow, b["consume_burst"], b["warning_header"]),
        ),
        "R6": z3.Implies(is_billing, z3.Not(reject)),
        "R7": z3.Implies(reject, z3.Not(b["warning_header"])),
    }


def fix_input(x, tup, tier_map, usage_map, endpoint_map):
    tier, usage, burst, endpoint = tup
    return [
        x["tier"] == tier_map[tier],
        x["usage_state"] == usage_map[usage],
        x["burst_available"] == z3.BoolVal(burst),
        x["endpoint_kind"] == endpoint_map[endpoint],
    ]


def eval_output(model, b):
    return (
        str(model.eval(b["action"], model_completion=True)),
        z3.is_true(model.eval(b["warning_header"], model_completion=True)),
        z3.is_true(model.eval(b["consume_burst"], model_completion=True)),
    )


def enumerate_domain():
    inputs = []
    for tier, usage, burst, endpoint in product(TIERS, USAGE_STATES, (False, True), ENDPOINT_KINDS):
        if tier == "free" and burst:
            continue
        inputs.append((tier, usage, burst, endpoint))
    return inputs


def minimal_unsat_core(core_names, tup, sorts, billing_overrides_r4=False):
    """Shrink Z3's returned unsat core to a minimal unsat subset (MUS) via deletion."""
    TierSort, tier_map, UsageSort, usage_map, EndpointSort, endpoint_map, ActionSort, action_map = sorts
    core = list(core_names)
    for name in list(core):
        candidate = [c for c in core if c != name]
        s = z3.Solver()
        x = build_input_vars(TierSort, UsageSort, EndpointSort)
        b = build_output_vars(ActionSort)
        for c in fix_input(x, tup, tier_map, usage_map, endpoint_map):
            s.add(c)
        s.add(domain_constraint(x, tier_map))
        clauses = clause_constraints(x, b, usage_map, endpoint_map, action_map, billing_overrides_r4)
        for c_name in candidate:
            s.add(clauses[c_name])
        if s.check() == z3.unsat:
            core = candidate
    return sorted(core)


def analyze(title, sorts, domain, billing_overrides_r4=False):
    TierSort, tier_map, UsageSort, usage_map, EndpointSort, endpoint_map, ActionSort, action_map = sorts

    print(f"\n=== {title} ===")
    print(f"|D| = {len(domain)}")

    # 1. Global consistency: exists x in D, b in B. spec(x, b)
    s_glob = z3.Solver()
    x = build_input_vars(TierSort, UsageSort, EndpointSort)
    b = build_output_vars(ActionSort)
    s_glob.add(domain_constraint(x, tier_map))
    for phi in clause_constraints(x, b, usage_map, endpoint_map, action_map, billing_overrides_r4).values():
        s_glob.add(phi)
    glob_res = s_glob.check()
    consistent = glob_res == z3.sat
    print(f"consistent = {consistent} ({glob_res})")

    # 2. Totality & 3. Observer-scoped divergence across every x in D
    # Observer O(x, b) = (b.action, b.warning_header, b.consume_burst)
    holes = []
    divergences = []
    for tup in domain:
        s_tot = z3.Solver()
        s_tot.set("unsat_core", True)
        xt = build_input_vars(TierSort, UsageSort, EndpointSort)
        bt = build_output_vars(ActionSort)
        for c in fix_input(xt, tup, tier_map, usage_map, endpoint_map):
            s_tot.add(c)
        s_tot.add(domain_constraint(xt, tier_map))
        clauses = clause_constraints(xt, bt, usage_map, endpoint_map, action_map, billing_overrides_r4)
        for name, phi in clauses.items():
            s_tot.assert_and_track(phi, name)
        if s_tot.check() == z3.unsat:
            raw_core = [str(c) for c in s_tot.unsat_core()]
            mus = minimal_unsat_core(raw_core, tup, sorts, billing_overrides_r4)
            holes.append((tup, raw_core, mus))
            continue

        # Check divergence: exists b1, b2. spec(x, b1) /\ spec(x, b2) /\ O(x, b1) != O(x, b2)
        s_div = z3.Solver()
        xd = build_input_vars(TierSort, UsageSort, EndpointSort)
        b1 = build_output_vars(ActionSort, prefix="b1_")
        b2 = build_output_vars(ActionSort, prefix="b2_")
        for c in fix_input(xd, tup, tier_map, usage_map, endpoint_map):
            s_div.add(c)
        s_div.add(domain_constraint(xd, tier_map))
        for phi in clause_constraints(xd, b1, usage_map, endpoint_map, action_map, billing_overrides_r4).values():
            s_div.add(phi)
        for phi in clause_constraints(xd, b2, usage_map, endpoint_map, action_map, billing_overrides_r4).values():
            s_div.add(phi)
        s_div.add(
            z3.Or(
                b1["action"] != b2["action"],
                b1["warning_header"] != b2["warning_header"],
                b1["consume_burst"] != b2["consume_burst"],
            )
        )
        if s_div.check() == z3.sat:
            m = s_div.model()
            divergences.append((tup, eval_output(m, b1), eval_output(m, b2)))

    print(f"totality_holes = {len(holes)}")
    for tup, raw_core, mus in holes:
        print(f"  HOLE x={tup} | raw_core={sorted(raw_core)} | minimal_unsat_core={mus}")

    print(f"diverging_inputs = {len(divergences)}")
    for tup, y1, y2 in divergences:
        print(f"  DIV  x={tup} | b1={y1} | b2={y2}")


def main():
    sorts = make_sorts()
    domain = enumerate_domain()
    # Sanity check domain size via Z3 AllSat? Just verify directly.
    assert len(domain) == 30, f"expected 30 domain elements, got {len(domain)}"

    analyze("Original Spec (R1-R7 as written)", sorts, domain, billing_overrides_r4=False)
    analyze("Step 2 Revision (R4 guarded by endpoint_kind != 'billing')", sorts, domain, billing_overrides_r4=True)


if __name__ == "__main__":
    main()
