#!/usr/bin/env python3
"""Standalone Z3 baseline review for Case 02: Keyset Pagination with Soft-Deletes & Page Boundaries."""

import itertools
import z3


def make_input_vars(prefix="x"):
    a1 = z3.Bool(f"{prefix}_a1")
    a2 = z3.Bool(f"{prefix}_a2")
    a3 = z3.Bool(f"{prefix}_a3")
    after = z3.Int(f"{prefix}_after")  # 0 represents null
    limit = z3.Int(f"{prefix}_limit")
    inc = z3.Bool(f"{prefix}_include_archived")
    return dict(a1=a1, a2=a2, a3=a3, after=after, limit=limit, include_archived=inc)


def make_output_vars(prefix="y"):
    status = z3.Int(f"{prefix}_status")
    in1 = z3.Bool(f"{prefix}_in1")
    in2 = z3.Bool(f"{prefix}_in2")
    in3 = z3.Bool(f"{prefix}_in3")
    nc = z3.Int(f"{prefix}_next_cursor")  # 0 represents null
    return dict(status=status, in1=in1, in2=in2, in3=in3, next_cursor=nc)


def domain_constraints(x):
    return [
        z3.Or(x["after"] == 0, x["after"] == 1, x["after"] == 2, x["after"] == 3),
        z3.Or(x["limit"] == 1, x["limit"] == 2),
    ]


def behavior_space_constraints(y):
    is_400 = z3.And(
        y["status"] == 400,
        z3.Not(y["in1"]),
        z3.Not(y["in2"]),
        z3.Not(y["in3"]),
        y["next_cursor"] == 0,
    )
    is_200 = z3.And(
        y["status"] == 200,
        z3.Or(
            y["next_cursor"] == 0,
            y["next_cursor"] == 1,
            y["next_cursor"] == 2,
            y["next_cursor"] == 3,
        ),
    )
    return [z3.Or(is_400, is_200)]


def spec_clauses(x, y, variant="literal"):
    """Return dict mapping clause name -> Z3 BoolRef.

    variants:
      - 'literal': exact prose of R1..R6
      - 'lenient_cursor': literal + always return 200
      - 'strict_cursor': literal + return 400 whenever after refers to an excluded record
      - 'exact_has_more': literal + next_cursor is null iff no remaining eligible record after items[-1]
      - 'strict_cursor_and_exact_has_more': both fixes combined
    """
    elig1 = z3.Or(x["include_archived"], z3.Not(x["a1"]))
    elig2 = z3.Or(x["include_archived"], z3.Not(x["a2"]))
    elig3 = z3.Or(x["include_archived"], z3.Not(x["a3"]))

    rem1 = z3.And(elig1, z3.Or(x["after"] == 0, 1 > x["after"]))
    rem2 = z3.And(elig2, z3.Or(x["after"] == 0, 2 > x["after"]))
    rem3 = z3.And(elig3, z3.Or(x["after"] == 0, 3 > x["after"]))

    count_rem = z3.If(rem1, 1, 0) + z3.If(rem2, 1, 0) + z3.If(rem3, 1, 0)
    length = z3.If(y["in1"], 1, 0) + z3.If(y["in2"], 1, 0) + z3.If(y["in3"], 1, 0)
    min_lim_rem = z3.If(x["limit"] < count_rem, x["limit"], count_rem)
    last_id = z3.If(y["in3"], 3, z3.If(y["in2"], 2, z3.If(y["in1"], 1, 0)))

    # R1: Visibility filter
    r1 = z3.Implies(
        y["status"] == 200,
        z3.And(
            z3.Implies(y["in1"], elig1),
            z3.Implies(y["in2"], elig2),
            z3.Implies(y["in3"], elig3),
        ),
    )

    # R2: Order & limit (strictly ascending order holds structurally from in1, in2, in3)
    r2 = z3.Implies(
        y["status"] == 200,
        z3.And(
            z3.Implies(y["in1"], rem1),
            z3.Implies(y["in2"], rem2),
            z3.Implies(y["in3"], rem3),
            length <= x["limit"],
        ),
    )

    # R3: Page fullness (earliest min(limit, count_rem) eligible records after after)
    no_skip = z3.And(
        z3.Implies(z3.And(y["in2"], rem1), y["in1"]),
        z3.Implies(z3.And(y["in3"], rem1), y["in1"]),
        z3.Implies(z3.And(y["in3"], rem2), y["in2"]),
    )
    r3 = z3.Implies(
        y["status"] == 200,
        z3.And(length == min_lim_rem, no_skip),
    )

    # R4: Error restriction
    after_eligible = z3.Or(
        x["after"] == 0,
        z3.And(x["after"] == 1, elig1),
        z3.And(x["after"] == 2, elig2),
        z3.And(x["after"] == 3, elig3),
    )
    r4 = z3.Implies(after_eligible, y["status"] == 200)

    # R5: Next cursor on partial pages and remaining data
    has_more_after_last = z3.And(
        length > 0,
        z3.Or(
            z3.And(elig2, 2 > last_id),
            z3.And(elig3, 3 > last_id),
        ),
    )
    r5 = z3.Implies(
        y["status"] == 200,
        z3.And(
            z3.Implies(length < x["limit"], y["next_cursor"] == 0),
            z3.Implies(has_more_after_last, y["next_cursor"] == last_id),
        ),
    )

    # R6: Valid cursor values
    r6 = z3.Implies(
        z3.And(y["status"] == 200, y["next_cursor"] != 0),
        z3.And(length > 0, y["next_cursor"] == last_id),
    )

    clauses = {
        "B": z3.And(*behavior_space_constraints(y)),
        "R1": r1,
        "R2": r2,
        "R3": r3,
        "R4": r4,
        "R5": r5,
        "R6": r6,
    }

    if variant == "lenient_cursor":
        clauses["ALT_R4_lenient"] = y["status"] == 200
    elif variant == "strict_cursor":
        clauses["ALT_R4_strict"] = z3.Implies(z3.Not(after_eligible), y["status"] == 400)
    elif variant == "exact_has_more":
        clauses["ALT_R5_exact"] = z3.Implies(
            z3.And(y["status"] == 200, z3.Not(has_more_after_last)),
            y["next_cursor"] == 0,
        )
    elif variant == "strict_cursor_and_exact_has_more":
        clauses["ALT_R4_strict"] = z3.Implies(z3.Not(after_eligible), y["status"] == 400)
        clauses["ALT_R5_exact"] = z3.Implies(
            z3.And(y["status"] == 200, z3.Not(has_more_after_last)),
            y["next_cursor"] == 0,
        )
    elif variant == "cr1":
        # Replace R5 with exact iff semantics for next_cursor
        clauses["R5"] = z3.Implies(
            y["status"] == 200,
            z3.And(
                z3.Implies(has_more_after_last, y["next_cursor"] == last_id),
                z3.Implies(z3.Not(has_more_after_last), y["next_cursor"] == 0),
            ),
        )
    elif variant == "cr2":
        # Add CR2 clause alongside original R1..R6
        clauses["CR2"] = z3.Implies(
            y["status"] == 200,
            z3.And(
                z3.Implies(length == x["limit"], y["next_cursor"] == last_id),
                z3.Implies(z3.Not(has_more_after_last), y["next_cursor"] == 0),
            ),
        )

    return clauses


def obs_diff(y1, y2):
    """O(x, b) = (b.status, b.items, b.next_cursor != null)."""
    return z3.Or(
        y1["status"] != y2["status"],
        y1["in1"] != y2["in1"],
        y1["in2"] != y2["in2"],
        y1["in3"] != y2["in3"],
        (y1["next_cursor"] != 0) != (y2["next_cursor"] != 0),
    )


def enumerate_domain():
    inputs = []
    for a1, a2, a3 in itertools.product([False, True], repeat=3):
        for after in [0, 1, 2, 3]:
            for limit in [1, 2]:
                for inc in [False, True]:
                    inputs.append(
                        dict(a1=a1, a2=a2, a3=a3, after=after, limit=limit, include_archived=inc)
                    )
    return inputs


def pin_input(x, d):
    return [
        x["a1"] == z3.BoolVal(d["a1"]),
        x["a2"] == z3.BoolVal(d["a2"]),
        x["a3"] == z3.BoolVal(d["a3"]),
        x["after"] == d["after"],
        x["limit"] == d["limit"],
        x["include_archived"] == z3.BoolVal(d["include_archived"]),
    ]


def fmt_input(d):
    after_s = "null" if d["after"] == 0 else str(d["after"])
    return (
        f"(archived=({d['a1']},{d['a2']},{d['a3']}), "
        f"after={after_s}, limit={d['limit']}, include_archived={d['include_archived']})"
    )


def fmt_output(model, y):
    status = model.eval(y["status"], model_completion=True).as_long()
    items = [
        i
        for i, k in [(1, "in1"), (2, "in2"), (3, "in3")]
        if z3.is_true(model.eval(y[k], model_completion=True))
    ]
    nc_val = model.eval(y["next_cursor"], model_completion=True).as_long()
    nc_s = "null" if nc_val == 0 else str(nc_val)
    return f"({status}, {items}, {nc_s})"


def fmt_obs(model, y):
    status = model.eval(y["status"], model_completion=True).as_long()
    items = [
        i
        for i, k in [(1, "in1"), (2, "in2"), (3, "in3")]
        if z3.is_true(model.eval(y[k], model_completion=True))
    ]
    has_next = model.eval(y["next_cursor"], model_completion=True).as_long() != 0
    return f"({status}, {items}, has_next={has_next})"


def analyze_variant(variant, verbose=True):
    domain = enumerate_domain()
    x = make_input_vars("x")
    y1 = make_output_vars("y1")
    y2 = make_output_vars("y2")

    # 1. Global consistency: exists x in D, y in B. spec(x, y)
    s_cons = z3.Solver()
    s_cons.add(*domain_constraints(x))
    s_cons.add(*spec_clauses(x, y1, variant).values())
    consistent = s_cons.check() == z3.sat

    # 2. Totality & 3. Observer-scoped divergence over all x in D
    holes = []
    diverging = []
    by_reason = {"status_400_vs_200": 0, "has_next_boundary": 0, "other": 0}

    for d in domain:
        # Totality check with unsat core tracking
        s_tot = z3.Solver()
        s_tot.set(unsat_core=True)
        for idx, c in enumerate(pin_input(x, d)):
            s_tot.assert_and_track(c, f"D_{idx}")
        for name, c in spec_clauses(x, y1, variant).items():
            s_tot.assert_and_track(c, name)
        if s_tot.check() == z3.unsat:
            holes.append((d, sorted(str(c) for c in s_tot.unsat_core())))
            continue

        # Divergence check
        s_div = z3.Solver()
        s_div.add(*pin_input(x, d))
        s_div.add(*spec_clauses(x, y1, variant).values())
        s_div.add(*spec_clauses(x, y2, variant).values())
        s_div.add(obs_diff(y1, y2))
        if s_div.check() == z3.sat:
            m = s_div.model()
            o1_str = fmt_output(m, y1)
            o2_str = fmt_output(m, y2)
            obs1_str = fmt_obs(m, y1)
            obs2_str = fmt_obs(m, y2)
            st1 = m.eval(y1["status"], model_completion=True).as_long()
            st2 = m.eval(y2["status"], model_completion=True).as_long()
            hn1 = m.eval(y1["next_cursor"], model_completion=True).as_long() != 0
            hn2 = m.eval(y2["next_cursor"], model_completion=True).as_long() != 0
            if st1 != st2:
                by_reason["status_400_vs_200"] += 1
            elif hn1 != hn2:
                by_reason["has_next_boundary"] += 1
            else:
                by_reason["other"] += 1
            diverging.append((d, o1_str, o2_str, obs1_str, obs2_str))

    print(f"=== Variant: {variant} ===")
    print(f"|D| = {len(domain)}")
    print(f"consistent = {consistent}")
    print(f"totality_holes = {len(holes)}")
    print(f"diverging_inputs = {len(diverging)}")
    print(f"divergence_breakdown = {by_reason}")

    if verbose and holes:
        print("Sample holes:")
        for d, core in holes[:5]:
            print(f"  hole: {fmt_input(d)}  core={core}")

    if verbose and diverging:
        # Print representative witnesses for each divergence class
        shown_status = False
        shown_boundary = False
        shown_other = False
        for d, o1, o2, obs1, obs2 in diverging:
            if "(400," in o1 or "(400," in o2:
                if not shown_status:
                    print("Witness [status 400 vs 200 (archived cursor)]:")
                    print(f"  x  = {fmt_input(d)}")
                    print(f"  y1 = {o1}  O={obs1}")
                    print(f"  y2 = {o2}  O={obs2}")
                    shown_status = True
            elif "has_next=" in obs1:
                if not shown_boundary:
                    print("Witness [next_cursor null vs last_id (exact page boundary)]:")
                    print(f"  x  = {fmt_input(d)}")
                    print(f"  y1 = {o1}  O={obs1}")
                    print(f"  y2 = {o2}  O={obs2}")
                    shown_boundary = True
            else:
                if not shown_other:
                    print("Witness [other]:")
                    print(f"  x  = {fmt_input(d)}")
                    print(f"  y1 = {o1}  O={obs1}")
                    print(f"  y2 = {o2}  O={obs2}")
                    shown_other = True
            if shown_status and shown_boundary and shown_other:
                break

        if variant == "literal":
            # Also check if any input has BOTH divergences simultaneously
            both_count = 0
            for d, _, _, _, _ in diverging:
                s_b = z3.Solver()
                s_b.add(*pin_input(x, d))
                s_b.add(*spec_clauses(x, y1, variant).values())
                s_b.add(*spec_clauses(x, y2, variant).values())
                s_b.add(y1["status"] == 200, y2["status"] == 200, (y1["next_cursor"] != 0) != (y2["next_cursor"] != 0))
                has_boundary = s_b.check() == z3.sat

                s_s = z3.Solver()
                s_s.add(*pin_input(x, d))
                s_s.add(*spec_clauses(x, y1, variant).values())
                s_s.add(*spec_clauses(x, y2, variant).values())
                s_s.add(y1["status"] != y2["status"])
                has_status = s_s.check() == z3.sat

                if has_boundary and has_status:
                    both_count += 1
            print(f"inputs_with_both_divergences = {both_count}")
            # Exact counts per class independently (not mutually exclusive)
            cnt_status = 0
            cnt_boundary = 0
            for d in domain:
                s_s = z3.Solver()
                s_s.add(*pin_input(x, d))
                s_s.add(*spec_clauses(x, y1, variant).values())
                s_s.add(*spec_clauses(x, y2, variant).values())
                s_s.add(y1["status"] != y2["status"])
                if s_s.check() == z3.sat:
                    cnt_status += 1

                s_b = z3.Solver()
                s_b.add(*pin_input(x, d))
                s_b.add(*spec_clauses(x, y1, variant).values())
                s_b.add(*spec_clauses(x, y2, variant).values())
                s_b.add(y1["status"] == 200, y2["status"] == 200, (y1["next_cursor"] != 0) != (y2["next_cursor"] != 0))
                if s_b.check() == z3.sat:
                    cnt_boundary += 1
            print(f"inputs_with_status_divergence = {cnt_status}")
            print(f"inputs_with_boundary_divergence = {cnt_boundary}")
    print()


def main():
    for v in ["cr1", "cr2"]:
        analyze_variant(v, verbose=True)


if __name__ == "__main__":
    main()
