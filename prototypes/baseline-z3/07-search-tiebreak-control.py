#!/usr/bin/env python3
"""Standalone Z3 analysis of Case 07: Threshold Alert Triage & Tie-Breaking Ranking."""

import z3

ALERT_IDS = (1, 2, 3)


def make_input(prefix: str = ""):
    s1 = z3.Int(f"{prefix}s1")
    s2 = z3.Int(f"{prefix}s2")
    s3 = z3.Int(f"{prefix}s3")
    threshold = z3.Int(f"{prefix}threshold")
    return (s1, s2, s3), threshold


def in_domain(scores, threshold):
    s1, s2, s3 = scores
    return z3.And(
        s1 >= 1, s1 <= 3,
        s2 >= 1, s2 <= 3,
        s3 >= 1, s3 <= 3,
        threshold >= 1, threshold <= 3,
    )


def make_output(prefix: str = ""):
    """Represent ordered tuple of length 0..3 over {1,2,3}; unused slots are 0."""
    length = z3.Int(f"{prefix}len")
    elems = (
        z3.Int(f"{prefix}e0"),
        z3.Int(f"{prefix}e1"),
        z3.Int(f"{prefix}e2"),
    )
    return length, elems


def in_behavior_space_raw(out):
    """W-level shape: length in 0..3, active slots in {1,2,3}, inactive slots 0."""
    length, elems = out
    constraints = [length >= 0, length <= 3]
    for pos, elem in enumerate(elems):
        constraints.append(z3.If(pos < length, z3.And(elem >= 1, elem <= 3), elem == 0))
    return z3.And(constraints)


def r2_no_duplicates(out):
    """R2: Each included alert ID appears in ranked_ids at most once (distinct active slots)."""
    length, (e0, e1, e2) = out
    pairs = []
    elems = (e0, e1, e2)
    for i in range(3):
        for j in range(i + 1, 3):
            pairs.append(z3.Implies(z3.And(i < length, j < length), elems[i] != elems[j]))
    return z3.And(pairs)


def in_behavior_space(out):
    """Full candidate space B: distinct IDs from {1,2,3}, lengths 0..3."""
    return z3.And(in_behavior_space_raw(out), r2_no_duplicates(out))


def contains(out, aid: int):
    length, elems = out
    return z3.Or([z3.And(pos < length, elems[pos] == aid) for pos in range(3)])


def score_of(scores, aid_expr):
    s1, s2, s3 = scores
    return z3.If(aid_expr == 1, s1, z3.If(aid_expr == 2, s2, s3))


def r1_threshold_inclusion(scores, threshold, out):
    """R1: ranked_ids contains alert i iff scores[i] >= threshold."""
    s1, s2, s3 = scores
    return z3.And(
        contains(out, 1) == (s1 >= threshold),
        contains(out, 2) == (s2 >= threshold),
        contains(out, 3) == (s3 >= threshold),
    )


def r3_primary_sort_order(scores, out, strict: bool = False):
    """R3: adjacent pairs (a, c) satisfy scores[a] >= scores[c] (or > if strict)."""
    length, elems = out
    constraints = []
    for pos in range(2):
        lhs = score_of(scores, elems[pos])
        rhs = score_of(scores, elems[pos + 1])
        cmp = (lhs > rhs) if strict else (lhs >= rhs)
        constraints.append(z3.Implies(pos + 1 < length, cmp))
    return z3.And(constraints)


def r4_tie_breaking_freedom():
    """R4: Intentional tie-breaking freedom (imposes no constraint beyond R1-R3)."""
    return z3.BoolVal(True)


def w1_static_snapshot():
    """W1: Static alert snapshot (scores do not change during query evaluation)."""
    return z3.BoolVal(True)


def spec_formula(scores, threshold, out, strict_r3: bool = False):
    return z3.And(
        w1_static_snapshot(),
        in_behavior_space_raw(out),
        r1_threshold_inclusion(scores, threshold, out),
        r2_no_duplicates(out),
        r3_primary_sort_order(scores, out, strict=strict_r3),
        r4_tie_breaking_freedom(),
    )


def obs_set(out):
    """Named observer O(x, b) = set(b), encoded as membership triple."""
    return tuple(contains(out, aid) for aid in ALERT_IDS)


def eval_input(model, scores, threshold):
    return (
        tuple(model.evaluate(s, model_completion=True).as_long() for s in scores),
        model.evaluate(threshold, model_completion=True).as_long(),
    )


def eval_output(model, out):
    length, elems = out
    n = model.evaluate(length, model_completion=True).as_long()
    return tuple(model.evaluate(elems[i], model_completion=True).as_long() for i in range(n))


def block_input_clause(scores, threshold, x_val):
    s_vals, t_val = x_val
    return z3.Or(
        scores[0] != s_vals[0],
        scores[1] != s_vals[1],
        scores[2] != s_vals[2],
        threshold != t_val,
    )


def enumerate_domain():
    scores, threshold = make_input("d_")
    s = z3.Solver()
    s.add(in_domain(scores, threshold))
    xs = []
    while s.check() == z3.sat:
        x_val = eval_input(s.model(), scores, threshold)
        xs.append(x_val)
        s.add(block_input_clause(scores, threshold, x_val))
    return xs


def enumerate_behavior_space():
    out = make_output("b_")
    s = z3.Solver()
    s.add(in_behavior_space(out))
    bs = []
    while s.check() == z3.sat:
        m = s.model()
        length, elems = out
        n = m.evaluate(length, model_completion=True).as_long()
        tup = tuple(m.evaluate(elems[i], model_completion=True).as_long() for i in range(n))
        bs.append(tup)
        s.add(
            z3.Or(
                length != n,
                *[elems[i] != m.evaluate(elems[i], model_completion=True).as_long() for i in range(3)],
            )
        )
    return bs


def check_totality(domain_xs, strict_r3: bool = False):
    holes = []
    first_core = None
    for x_val in domain_xs:
        s_vals, t_val = x_val
        scores, threshold = make_input("tot_")
        out = make_output("tot_out_")
        s = z3.Solver()
        s.set(unsat_core=True)
        s.assert_and_track(
            z3.And(scores[0] == s_vals[0], scores[1] == s_vals[1], scores[2] == s_vals[2], threshold == t_val),
            "x_fixed",
        )
        s.assert_and_track(w1_static_snapshot(), "W1_static_snapshot")
        s.assert_and_track(in_behavior_space_raw(out), "B_raw_shape")
        s.assert_and_track(r1_threshold_inclusion(scores, threshold, out), "R1_threshold_inclusion")
        s.assert_and_track(r2_no_duplicates(out), "R2_no_duplicates")
        s.assert_and_track(
            r3_primary_sort_order(scores, out, strict=strict_r3),
            "R3_strict_sort" if strict_r3 else "R3_primary_sort_order",
        )
        s.assert_and_track(r4_tie_breaking_freedom(), "R4_tie_breaking_freedom")
        if s.check() == z3.unsat:
            holes.append(x_val)
            if first_core is None:
                first_core = [str(c) for c in s.unsat_core()]
    return holes, first_core


def count_diverging_inputs(observer_fn, strict_r3: bool = False, max_witnesses: int = 5):
    scores, threshold = make_input("div_")
    out1 = make_output("y1_")
    out2 = make_output("y2_")

    s = z3.Solver()
    s.add(in_domain(scores, threshold))
    s.add(spec_formula(scores, threshold, out1, strict_r3=strict_r3))
    s.add(spec_formula(scores, threshold, out2, strict_r3=strict_r3))
    s.add(observer_fn(out1, out2))

    count = 0
    witnesses = []
    while s.check() == z3.sat:
        m = s.model()
        x_val = eval_input(m, scores, threshold)
        y1_val = eval_output(m, out1)
        y2_val = eval_output(m, out2)
        count += 1
        if len(witnesses) < max_witnesses:
            witnesses.append((x_val, y1_val, y2_val))
        s.add(block_input_clause(scores, threshold, x_val))
    return count, witnesses


def obs_set_diff(out1, out2):
    o1 = obs_set(out1)
    o2 = obs_set(out2)
    return z3.Or([o1[i] != o2[i] for i in range(3)])


def obs_identity_diff(out1, out2):
    len1, e1 = out1
    len2, e2 = out2
    return z3.Or(len1 != len2, *[e1[i] != e2[i] for i in range(3)])


def main():
    domain_xs = enumerate_domain()
    behaviors = enumerate_behavior_space()

    print(f"|D| = {len(domain_xs)}")
    print(f"|B| = {len(behaviors)}")

    # Global consistency
    scores, threshold = make_input("c_")
    out = make_output("c_out_")
    cs = z3.Solver()
    cs.add(in_domain(scores, threshold))
    cs.add(spec_formula(scores, threshold, out))
    consistent = cs.check() == z3.sat
    print(f"consistent = {consistent}")
    if consistent:
        m = cs.model()
        print(f"  consistency witness: x={eval_input(m, scores, threshold)}, b={eval_output(m, out)}")

    # Totality
    holes, first_core = check_totality(domain_xs, strict_r3=False)
    print(f"totality_holes = {len(holes)}")
    if holes:
        print(f"  sample holes: {holes[:5]}")
        print(f"  unsat core (first hole): {first_core}")

    # Named observer-scoped divergence: O(x, b) = set(b)
    div_count, div_witnesses = count_diverging_inputs(obs_set_diff, strict_r3=False)
    print(f"diverging_inputs (O = set(b)) = {div_count}")
    for w in div_witnesses:
        x_val, y1, y2 = w
        print(f"  witness: x={x_val}, y1={y1}, y2={y2}, O(y1)={sorted(set(y1))}, O(y2)={sorted(set(y2))}")

    # Comparison: identity observer O_id(x, b) = b (sensitive to tie-break order)
    id_div_count, id_witnesses = count_diverging_inputs(obs_identity_diff, strict_r3=False)
    print(f"raw_nondeterminism (O_id = b) = {id_div_count}")
    for w in id_witnesses[:3]:
        x_val, y1, y2 = w
        print(f"  order witness: x={x_val}, y1={y1}, y2={y2}, O(y1)==O(y2)={set(y1) == set(y2)}")

    # Alternative reading: strict inequality in R3 (scores[a] > scores[c])
    alt_holes, alt_core = check_totality(domain_xs, strict_r3=True)
    alt_div_count, _ = count_diverging_inputs(obs_set_diff, strict_r3=True)
    print(f"alt_reading (strict R3: scores[a] > scores[c]): totality_holes = {len(alt_holes)}, diverging_inputs = {alt_div_count}")
    if alt_holes:
        print(f"  sample strict-R3 hole: {alt_holes[0]}")
        print(f"  unsat core (strict R3): {alt_core}")


if __name__ == "__main__":
    main()
