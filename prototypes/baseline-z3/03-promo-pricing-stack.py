"""Baseline Z3 specification review for Case 03: Multi-Rule Checkout Promotion.

Models:
  - Input domain D(x): (regular, clearance, is_member, has_coupon)
  - Output space B:    (final_charge, shipping_fee), non-negative integers
  - Assumptions W1-W2 and Clauses R1-R6
  - Observer O(x, b) = b.final_charge

Because prose leaves three key definitions unspecified, we introduce three
explicit symbolic interpretation parameters (free in spec(x, b)):
  1. discount_order:  member_then_coupon | coupon_then_member
     (Note: additive/parallel discounts match member_then_coupon when coupon
      threshold is evaluated pre-member-discount.)
  2. coupon_basis:    pre_disc_regular | pre_disc_all | post_member_regular | post_member_all
     ("qualifying subtotal" in R3)
  3. shipping_basis:  pre_disc_all | pre_disc_regular | post_disc_all | post_disc_regular
     ("order subtotal" in R5)

We also check a separate alternative reading:
  - non_stackable (at most one of member discount or coupon applies)
"""

from __future__ import annotations

import itertools
import z3

REGULAR_VALUES = [0, 30, 50, 60]
CLEARANCE_VALUES = [0, 20]
BOOL_VALUES = [False, True]

DISCOUNT_ORDERS = ["member_then_coupon", "coupon_then_member"]
COUPON_BASES = [
    "pre_disc_regular",
    "pre_disc_all",
    "post_member_regular",
    "post_member_all",
]
SHIPPING_BASES = [
    "pre_disc_all",
    "pre_disc_regular",
    "post_disc_all",
    "post_disc_regular",
]


def enumerate_domain() -> list[tuple[int, int, bool, bool]]:
    """Return all valid inputs x in D."""
    return [
        (r, c, m, cp)
        for r, c, m, cp in itertools.product(
            REGULAR_VALUES, CLEARANCE_VALUES, BOOL_VALUES, BOOL_VALUES
        )
        if r + c > 0
    ]


def domain_constraint(
    regular: z3.ArithRef,
    clearance: z3.ArithRef,
    is_member: z3.BoolRef,
    has_coupon: z3.BoolRef,
) -> z3.BoolRef:
    """D(x): finite input domain constraint."""
    return z3.And(
        z3.Or(*[regular == v for v in REGULAR_VALUES]),
        z3.Or(*[clearance == v for v in CLEARANCE_VALUES]),
        regular + clearance > 0,
        z3.Or(is_member == False, is_member == True),  # noqa: E712
        z3.Or(has_coupon == False, has_coupon == True),  # noqa: E712
    )


def exact_80pct(x: z3.ArithRef, y_out: z3.ArithRef) -> z3.BoolRef:
    """W1 exact integer 20% discount: y_out == 0.8 * x with no rounding."""
    return 5 * y_out == 4 * x


def build_spec_constraints(
    regular: z3.ArithRef,
    clearance: z3.ArithRef,
    is_member: z3.BoolRef,
    has_coupon: z3.BoolRef,
    final_charge: z3.ArithRef,
    shipping_fee: z3.ArithRef,
    discount_order: z3.ArithRef,
    coupon_basis: z3.ArithRef,
    shipping_basis: z3.ArithRef,
    prefix: str,
) -> tuple[dict[str, z3.BoolRef], z3.ArithRef, z3.ArithRef]:
    """Return named clause constraints (for unsat-core tracking) plus auxiliaries."""
    # Symbolic intermediate quantities for a single behavior trace.
    after_member_reg = z3.Int(f"{prefix}_after_member_reg")
    after_coupon_reg = z3.Int(f"{prefix}_after_coupon_reg")
    disc_reg = z3.Int(f"{prefix}_disc_reg")
    disc_merch = z3.Int(f"{prefix}_disc_merch")
    coupon_qual_sub = z3.Int(f"{prefix}_coupon_qual_sub")
    coupon_deduct = z3.Int(f"{prefix}_coupon_deduct")
    ship_sub = z3.Int(f"{prefix}_ship_sub")

    # Interpretation parameter domains.
    interp_dom = z3.And(
        z3.Or(*[discount_order == i for i in range(len(DISCOUNT_ORDERS))]),
        z3.Or(*[coupon_basis == i for i in range(len(COUPON_BASES))]),
        z3.Or(*[shipping_basis == i for i in range(len(SHIPPING_BASES))]),
    )

    # Behavior space B: non-negative integer dollars.
    behavior_dom = z3.And(final_charge >= 0, shipping_fee >= 0)

    # R1 & R2 & R3 under the two orderings.
    # For coupon_basis in {post_member_regular, post_member_all} when
    # discount_order == coupon_then_member, the "post-member" threshold is
    # ambiguous/ill-ordered; we define post_member_* using the standalone
    # member-discounted regular amount `after_member_reg` (or equivalently
    # restrict post_member_* to member_then_coupon). Here we restrict
    # post_member_* to member_then_coupon so every tuple is causally coherent.
    causal_order = z3.Implies(
        z3.Or(coupon_basis == 2, coupon_basis == 3),
        discount_order == 0,
    )

    # Standalone member-discounted regular subtotal (used by member_then_coupon
    # and for defining post_member_* thresholds).
    r2_standalone = z3.If(
        is_member,
        exact_80pct(regular, after_member_reg),
        after_member_reg == regular,
    )

    # Qualifying subtotal for R3 coupon threshold.
    r3_basis = z3.And(
        z3.Implies(coupon_basis == 0, coupon_qual_sub == regular),
        z3.Implies(coupon_basis == 1, coupon_qual_sub == regular + clearance),
        z3.Implies(coupon_basis == 2, coupon_qual_sub == after_member_reg),
        z3.Implies(coupon_basis == 3, coupon_qual_sub == after_member_reg + clearance),
    )

    # R3: $15 if has_coupon and qualifying subtotal >= 50, else $0.
    r3_deduct = coupon_deduct == z3.If(
        z3.And(has_coupon, coupon_qual_sub >= 50), 15, 0
    )

    # Member-then-coupon: disc_reg = max(0, after_member_reg - coupon_deduct)
    mtc_after_coupon = after_coupon_reg == z3.If(
        after_member_reg - coupon_deduct >= 0,
        after_member_reg - coupon_deduct,
        0,
    )

    # Coupon-then-member: reg_minus_cp = max(0, regular - coupon_deduct);
    # disc_reg = 0.8 * reg_minus_cp if is_member else reg_minus_cp
    reg_minus_cp = z3.Int(f"{prefix}_reg_minus_cp")
    ctm_step1 = reg_minus_cp == z3.If(
        regular - coupon_deduct >= 0,
        regular - coupon_deduct,
        0,
    )
    ctm_step2 = z3.If(
        is_member,
        exact_80pct(reg_minus_cp, disc_reg),
        disc_reg == reg_minus_cp,
    )

    # Combine orderings (R1 + R2 + R3 + R4).
    r1_r2_r3_r4 = z3.And(
        r2_standalone,
        r3_basis,
        r3_deduct,
        mtc_after_coupon,
        ctm_step1,
        z3.Implies(discount_order == 0, disc_reg == after_coupon_reg),
        z3.Implies(discount_order == 1, ctm_step2),
        # R1: clearance charged at face value
        disc_merch == disc_reg + clearance,
        # R4: zero floor on discounted merchandise total
        disc_merch >= 0,
    )

    # R5: Free shipping threshold ($0 if subtotal >= 50 else $10).
    r5_basis = z3.And(
        z3.Implies(shipping_basis == 0, ship_sub == regular + clearance),
        z3.Implies(shipping_basis == 1, ship_sub == regular),
        z3.Implies(shipping_basis == 2, ship_sub == disc_merch),
        z3.Implies(shipping_basis == 3, ship_sub == disc_reg),
    )
    r5_ship = shipping_fee == z3.If(ship_sub >= 50, 0, 10)

    # R6: final_charge = discounted_merchandise + shipping_fee.
    r6_total = final_charge == disc_merch + shipping_fee

    clauses = {
        f"{prefix}_W_behavior_dom": behavior_dom,
        f"{prefix}_W_interp_dom": interp_dom,
        f"{prefix}_W_causal_order": causal_order,
        f"{prefix}_R1_R2_R3_R4": r1_r2_r3_r4,
        f"{prefix}_R5_shipping": z3.And(r5_basis, r5_ship),
        f"{prefix}_R6_final_charge": r6_total,
    }
    return clauses, disc_merch, coupon_deduct


def fmt_input(x: tuple[int, int, bool, bool]) -> str:
    r, c, m, cp = x
    return f"(regular={r}, clearance={c}, is_member={m}, has_coupon={cp})"


def check_consistency(domain: list[tuple[int, int, bool, bool]]) -> bool:
    s = z3.Solver()
    r, c = z3.Ints("r c")
    m, cp = z3.Bools("m cp")
    fc, sf = z3.Ints("fc sf")
    d_ord, c_bas, s_bas = z3.Ints("d_ord c_bas s_bas")
    s.add(domain_constraint(r, c, m, cp))
    clauses, _, _ = build_spec_constraints(
        r, c, m, cp, fc, sf, d_ord, c_bas, s_bas, "cons"
    )
    for expr in clauses.values():
        s.add(expr)
    return s.check() == z3.sat


def check_totality(
    domain: list[tuple[int, int, bool, bool]],
) -> list[tuple[tuple[int, int, bool, bool], list[str]]]:
    holes: list[tuple[tuple[int, int, bool, bool], list[str]]] = []
    for x in domain:
        r_val, c_val, m_val, cp_val = x
        s = z3.Solver()
        r, c = z3.Ints("r c")
        m, cp = z3.Bools("m cp")
        fc, sf = z3.Ints("fc sf")
        d_ord, c_bas, s_bas = z3.Ints("d_ord c_bas s_bas")
        s.assert_and_track(r == r_val, "x_regular")
        s.assert_and_track(c == c_val, "x_clearance")
        s.assert_and_track(m == m_val, "x_is_member")
        s.assert_and_track(cp == cp_val, "x_has_coupon")
        clauses, _, _ = build_spec_constraints(
            r, c, m, cp, fc, sf, d_ord, c_bas, s_bas, "tot"
        )
        for name, expr in clauses.items():
            s.assert_and_track(expr, name)
        if s.check() == z3.unsat:
            core = [str(lit) for lit in s.unsat_core()]
            holes.append((x, core))
    return holes


def check_divergence(
    domain: list[tuple[int, int, bool, bool]],
    fixed_params: dict[str, int] | None = None,
) -> list[dict]:
    """Find every input x in D with two valid behaviors b1, b2 s.t. O(x, b1) != O(x, b2)."""
    fixed_params = fixed_params or {}
    witnesses: list[dict] = []
    for x in domain:
        r_val, c_val, m_val, cp_val = x
        s = z3.Solver()
        r, c = z3.Ints("r c")
        m, cp = z3.Bools("m cp")
        s.add(r == r_val, c == c_val, m == m_val, cp == cp_val)

        fc1, sf1, d1, cb1, sb1 = z3.Ints("fc1 sf1 d1 cb1 sb1")
        fc2, sf2, d2, cb2, sb2 = z3.Ints("fc2 sf2 d2 cb2 sb2")

        clauses1, dm1, cd1 = build_spec_constraints(
            r, c, m, cp, fc1, sf1, d1, cb1, sb1, "b1"
        )
        clauses2, dm2, cd2 = build_spec_constraints(
            r, c, m, cp, fc2, sf2, d2, cb2, sb2, "b2"
        )
        for expr in clauses1.values():
            s.add(expr)
        for expr in clauses2.values():
            s.add(expr)

        # Optional pinning for single-axis ablation.
        param_map1 = {"discount_order": d1, "coupon_basis": cb1, "shipping_basis": sb1}
        param_map2 = {"discount_order": d2, "coupon_basis": cb2, "shipping_basis": sb2}
        for key, val in fixed_params.items():
            s.add(param_map1[key] == val)
            s.add(param_map2[key] == val)

        # Observer O(x, b) = b.final_charge
        s.add(fc1 != fc2)

        if s.check() == z3.sat:
            mdl = s.model()
            witnesses.append(
                {
                    "x": x,
                    "b1": {
                        "final_charge": mdl.eval(fc1).as_long(),
                        "shipping_fee": mdl.eval(sf1).as_long(),
                        "disc_merch": mdl.eval(dm1).as_long(),
                        "coupon_deduct": mdl.eval(cd1).as_long(),
                        "discount_order": DISCOUNT_ORDERS[mdl.eval(d1).as_long()],
                        "coupon_basis": COUPON_BASES[mdl.eval(cb1).as_long()],
                        "shipping_basis": SHIPPING_BASES[mdl.eval(sb1).as_long()],
                    },
                    "b2": {
                        "final_charge": mdl.eval(fc2).as_long(),
                        "shipping_fee": mdl.eval(sf2).as_long(),
                        "disc_merch": mdl.eval(dm2).as_long(),
                        "coupon_deduct": mdl.eval(cd2).as_long(),
                        "discount_order": DISCOUNT_ORDERS[mdl.eval(d2).as_long()],
                        "coupon_basis": COUPON_BASES[mdl.eval(cb2).as_long()],
                        "shipping_basis": SHIPPING_BASES[mdl.eval(sb2).as_long()],
                    },
                }
            )
    return witnesses


def distinct_final_charges(
    domain: list[tuple[int, int, bool, bool]],
) -> dict[tuple[int, int, bool, bool], list[int]]:
    """Enumerate all reachable final_charge values per input using blocking clauses."""
    result: dict[tuple[int, int, bool, bool], list[int]] = {}
    for x in domain:
        r_val, c_val, m_val, cp_val = x
        s = z3.Solver()
        r, c = z3.Ints("r c")
        m, cp = z3.Bools("m cp")
        fc, sf, d_ord, c_bas, s_bas = z3.Ints("fc sf d_ord c_bas s_bas")
        s.add(r == r_val, c == c_val, m == m_val, cp == cp_val)
        clauses, _, _ = build_spec_constraints(
            r, c, m, cp, fc, sf, d_ord, c_bas, s_bas, "all"
        )
        for expr in clauses.values():
            s.add(expr)
        charges: list[int] = []
        while s.check() == z3.sat:
            val = s.model().eval(fc).as_long()
            charges.append(val)
            s.add(fc != val)
        result[x] = sorted(charges)
    return result


def check_non_stackable_alt(domain: list[tuple[int, int, bool, bool]]) -> list[tuple]:
    """Alternative prose reading: member discount and coupon are mutually exclusive.

    Compare member-only vs coupon-only under fixed pre_disc_all bases.
    """
    diffs = []
    for r, c, m, cp in domain:
        if not (m and cp):
            continue
        # Only differs when coupon actually triggers (subtotal >= 50)
        if r + c < 50:
            continue
        ship = 0 if (r + c) >= 50 else 10
        member_only_fc = (r * 4) // 5 + c + ship
        coupon_only_fc = max(0, r - 15) + c + ship
        both_mtc_fc = max(0, (r * 4) // 5 - 15) + c + ship
        diffs.append(((r, c, m, cp), both_mtc_fc, member_only_fc, coupon_only_fc))
    return diffs


def check_exactness_for_all_interps(domain: list[tuple[int, int, bool, bool]]) -> int:
    """Count (input, interpretation) pairs that fail W1 (non-integer 20% discount)."""
    failures = 0
    for r, c, m, cp in domain:
        for d_idx, d_name in enumerate(DISCOUNT_ORDERS):
            for cb_idx in range(len(COUPON_BASES)):
                if cb_idx in (2, 3) and d_idx == 1:
                    continue
                for sb_idx in range(len(SHIPPING_BASES)):
                    s = z3.Solver()
                    rv, cv = z3.IntVal(r), z3.IntVal(c)
                    mv, cpv = z3.BoolVal(m), z3.BoolVal(cp)
                    fc, sf = z3.Ints("fc sf")
                    clauses, _, _ = build_spec_constraints(
                        rv,
                        cv,
                        mv,
                        cpv,
                        fc,
                        sf,
                        z3.IntVal(d_idx),
                        z3.IntVal(cb_idx),
                        z3.IntVal(sb_idx),
                        "ex",
                    )
                    for expr in clauses.values():
                        s.add(expr)
                    if s.check() != z3.sat:
                        failures += 1
    return failures


def check_r4_ever_binds(domain: list[tuple[int, int, bool, bool]]) -> list[tuple]:
    """Check whether any valid (x, interpretation) has pre-floor regular < 0."""
    hits = []
    for r, c, m, cp in domain:
        # Worst case for regular is member_then_coupon: 0.8 * r - 15 < 0
        if (r * 4 / 5) - 15 < 0 and cp and (r + c >= 50):
            hits.append((r, c, m, cp))
    return hits


def main() -> None:
    domain = enumerate_domain()
    print("=== Case 03: Multi-Rule Checkout Promotion (Z3 Baseline) ===")
    print(f"|D| = {len(domain)}")

    consistent = check_consistency(domain)
    print(f"Global consistency: {consistent}")

    holes = check_totality(domain)
    print(f"Totality holes: {len(holes)}")
    for x, core in holes[:5]:
        print(f"  HOLE {fmt_input(x)} core={core}")

    w1_failures = check_exactness_for_all_interps(domain)
    print(f"W1 (exact integer) failures across all (x, interp) pairs: {w1_failures}")

    r4_hits = check_r4_ever_binds(domain)
    print(f"Inputs where R4 (zero floor) can bind on D: {len(r4_hits)} {r4_hits}")

    # Joint observer-scoped divergence across all 3 ambiguous axes.
    witnesses = check_divergence(domain)
    print(f"\nDiverging inputs (joint, O = final_charge): {len(witnesses)} / {len(domain)}")
    print("\nRepresentative witnesses (first 10):")
    for w in witnesses[:10]:
        b1, b2 = w["b1"], w["b2"]
        print(
            f"  {fmt_input(w['x'])}:\n"
            f"    b1: final_charge=${b1['final_charge']} (merch=${b1['disc_merch']}, ship=${b1['shipping_fee']}, coupon=-${b1['coupon_deduct']}) "
            f"[{b1['discount_order']}, coupon={b1['coupon_basis']}, ship={b1['shipping_basis']}]\n"
            f"    b2: final_charge=${b2['final_charge']} (merch=${b2['disc_merch']}, ship=${b2['shipping_fee']}, coupon=-${b2['coupon_deduct']}) "
            f"[{b2['discount_order']}, coupon={b2['coupon_basis']}, ship={b2['shipping_basis']}]"
        )

    # Full reachable final_charge sets per input.
    charge_sets = distinct_final_charges(domain)
    print("\nAll reachable final_charge values per diverging input:")
    for x in domain:
        if len(charge_sets[x]) > 1:
            print(f"  {fmt_input(x)} -> {charge_sets[x]} (spread=${max(charge_sets[x]) - min(charge_sets[x])})")

    # Single-axis ablation (holding the other two fixed at baseline readings).
    print("\n--- Single-axis divergence ablation ---")
    axes = [
        (
            "discount_order only (coupon=pre_disc_all, ship=pre_disc_all)",
            {"coupon_basis": 1, "shipping_basis": 0},
        ),
        (
            "coupon_basis only (order=member_then_coupon, ship=pre_disc_all)",
            {"discount_order": 0, "shipping_basis": 0},
        ),
        (
            "shipping_basis only (order=member_then_coupon, coupon=pre_disc_all)",
            {"discount_order": 0, "coupon_basis": 1},
        ),
    ]
    for label, pinned in axes:
        ax_w = check_divergence(domain, fixed_params=pinned)
        print(f"  {label}: {len(ax_w)} / {len(domain)} diverging")
        for w in ax_w[:3]:
            b1, b2 = w["b1"], w["b2"]
            print(
                f"    {fmt_input(w['x'])}: ${b1['final_charge']} vs ${b2['final_charge']} "
                f"(ship ${b1['shipping_fee']} vs ${b2['shipping_fee']}, coupon -${b1['coupon_deduct']} vs -${b2['coupon_deduct']})"
            )

    # Step 2: Spec owner pins discount_order = 0 ("member_then_coupon").
    print("\n=== Step 2 Revision: Always apply 20% member discount before $15 coupon ===")
    step2_pin = {"discount_order": 0}
    step2_holes = 0
    for x in domain:
        r_val, c_val, m_val, cp_val = x
        s = z3.Solver()
        r, c = z3.Ints("r c")
        m, cp = z3.Bools("m cp")
        fc, sf, d_ord, c_bas, s_bas = z3.Ints("fc sf d_ord c_bas s_bas")
        s.add(r == r_val, c == c_val, m == m_val, cp == cp_val, d_ord == 0)
        clauses, _, _ = build_spec_constraints(
            r, c, m, cp, fc, sf, d_ord, c_bas, s_bas, "s2"
        )
        for expr in clauses.values():
            s.add(expr)
        if s.check() != z3.sat:
            step2_holes += 1

    step2_witnesses = check_divergence(domain, fixed_params=step2_pin)
    print(f"|D| = {len(domain)}")
    print(f"Global consistency: {step2_holes < len(domain)}")
    print(f"Totality holes: {step2_holes}")
    print(f"Diverging inputs (O = final_charge): {len(step2_witnesses)} / {len(domain)}")

    print("\nStep 2 reachable final_charge values per diverging input:")
    for x in domain:
        r_val, c_val, m_val, cp_val = x
        s = z3.Solver()
        r, c = z3.Ints("r c")
        m, cp = z3.Bools("m cp")
        fc, sf, d_ord, c_bas, s_bas = z3.Ints("fc sf d_ord c_bas s_bas")
        s.add(r == r_val, c == c_val, m == m_val, cp == cp_val, d_ord == 0)
        clauses, _, _ = build_spec_constraints(
            r, c, m, cp, fc, sf, d_ord, c_bas, s_bas, "s2all"
        )
        for expr in clauses.values():
            s.add(expr)
        charges = []
        while s.check() == z3.sat:
            val = s.model().eval(fc).as_long()
            charges.append(val)
            s.add(fc != val)
        charges.sort()
        if len(charges) > 1:
            print(f"  {fmt_input(x)} -> {charges} (spread=${charges[-1] - charges[0]})")

    print("\nStep 2 representative witnesses:")
    for w in step2_witnesses[:6]:
        b1, b2 = w["b1"], w["b2"]
        print(
            f"  {fmt_input(w['x'])}:\n"
            f"    b1: final_charge=${b1['final_charge']} (merch=${b1['disc_merch']}, ship=${b1['shipping_fee']}, coupon=-${b1['coupon_deduct']}) "
            f"[coupon={b1['coupon_basis']}, ship={b1['shipping_basis']}]\n"
            f"    b2: final_charge=${b2['final_charge']} (merch=${b2['disc_merch']}, ship=${b2['shipping_fee']}, coupon=-${b2['coupon_deduct']}) "
            f"[coupon={b2['coupon_basis']}, ship={b2['shipping_basis']}]"
        )

    # Separate alternative reading: non-stackable discounts.
    alt = check_non_stackable_alt(domain)
    print(f"\n--- Alternative reading: non-stackable discounts (pre_disc_all) ---")
    print(f"  Inputs where stackable vs member-only vs coupon-only differ: {len(alt)}")
    for x, both, mem_only, cp_only in alt:
        print(
            f"    {fmt_input(x)}: both=${both}, member_only=${mem_only}, coupon_only=${cp_only}"
        )


if __name__ == "__main__":
    main()
