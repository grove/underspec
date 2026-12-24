#!/usr/bin/env python3
"""Zero-dependency exhaustive oracle verifying all 8 benchmark corpus cases.

For every case in benchmarks/corpus/, this script verifies over the exact
declared finite domain D and behavior space B:
  1. Consistency, totality (no_behavior holes), and divergence counts.
  2. Exact replay of every documented ground-truth witness (x, a, b).
  3. Exact behavior of every documented weak-fix trap (fixing one witness
     while leaving another open or introducing a totality hole).
  4. Post-clarification totality, no_divergence, and narrowing/preservation
     properties.
  5. Negative-control properties (Case 07: genuine behavior freedom with zero
     observable divergence under primary observer + divergence under secondary;
     Case 08: global unsatisfiability + exact 3-clause minimal unsat core).
"""

from __future__ import annotations

from dataclasses import dataclass
from itertools import permutations, product
from typing import Callable, Hashable, Iterable, TypeVar

X = TypeVar("X", bound=Hashable)
B = TypeVar("B", bound=Hashable)
O = TypeVar("O", bound=Hashable)


@dataclass(frozen=True)
class AnalysisSummary:
    domain_size: int
    behavior_space_size: int
    consistent: bool
    total: bool
    no_behavior_inputs: tuple[object, ...]
    divergent_inputs: tuple[object, ...]
    multi_behavior_same_obs_inputs: tuple[object, ...]
    outcomes_by_input: dict[object, list[object]]


def analyze(
    domain: Iterable[X],
    behaviors_for: Callable[[X], Iterable[B]],
    allows: Callable[[X, B], bool],
    observe: Callable[[X, B], O],
    *,
    nominal_behavior_space_size: int | None = None,
) -> AnalysisSummary:
    dom = list(domain)
    assert len(dom) > 0, "Empty input domain is invalid"

    no_behavior: list[object] = []
    divergent: list[object] = []
    multi_same_obs: list[object] = []
    outcomes: dict[object, list[object]] = {}
    max_b_size = 0

    for x in dom:
        bs = list(behaviors_for(x))
        max_b_size = max(max_b_size, len(bs))
        valid = [b for b in bs if allows(x, b)]
        outcomes[x] = valid
        if not valid:
            no_behavior.append(x)
        else:
            obs = {observe(x, b) for b in valid}
            if len(obs) > 1:
                divergent.append(x)
            elif len(valid) > 1:
                multi_same_obs.append(x)

    return AnalysisSummary(
        domain_size=len(dom),
        behavior_space_size=(
            nominal_behavior_space_size
            if nominal_behavior_space_size is not None
            else max_b_size
        ),
        consistent=len(no_behavior) < len(dom),
        total=len(no_behavior) == 0,
        no_behavior_inputs=tuple(no_behavior),
        divergent_inputs=tuple(divergent),
        multi_behavior_same_obs_inputs=tuple(multi_same_obs),
        outcomes_by_input=outcomes,
    )


def assert_narrowing(
    old: AnalysisSummary, new: AnalysisSummary, *, label: str
) -> None:
    """Verify S_new <= S_old on every input and totality holds for S_new."""
    assert new.total, f"{label}: clarified model is not total: {new.no_behavior_inputs[:3]}"
    assert not new.divergent_inputs, (
        f"{label}: clarified model still diverges on {len(new.divergent_inputs)} inputs"
    )
    for x, new_bs in new.outcomes_by_input.items():
        old_set = set(old.outcomes_by_input[x])
        for b in new_bs:
            assert b in old_set, f"{label}: S_new introduced forbidden behavior {b} at {x}"


# ---------------------------------------------------------------------------
# Case 01: POST /transfers Idempotency-Key Replay & Expiry Boundary
# ---------------------------------------------------------------------------
def verify_case_01() -> str:
    statuses = ("in_flight", "succeeded_200", "client_error_400", "server_error_500")
    domain = [
        (st, pm, now, 10)
        for st, pm, now in product(statuses, (False, True), (9, 10, 11))
    ]
    # Behavior = (name, execute_transfer, http_status)
    behaviors = (
        ("EXEC_200", True, 200),
        ("REPLAY_200", False, 200),
        ("REPLAY_400", False, 400),
        ("CONFLICT_409", False, 409),
        ("MISMATCH_422", False, 422),
    )

    def observe(_x, b):
        return (b[1], b[2])

    def allows_base(x, b):
        st, pm, now, exp = x
        name = b[0]
        active = now < exp
        expired = now > exp
        # R1: expired (> exp) -> EXEC_200
        if expired and name != "EXEC_200":
            return False
        # R2: active & !pm -> MISMATCH_422
        if active and not pm and name != "MISMATCH_422":
            return False
        # R3: active & pm & in_flight -> CONFLICT_409
        if active and pm and st == "in_flight" and name != "CONFLICT_409":
            return False
        # R4: active & pm & succeeded_200 -> REPLAY_200
        if active and pm and st == "succeeded_200" and name != "REPLAY_200":
            return False
        # R5: active & pm & server_error_500 -> EXEC_200
        if active and pm and st == "server_error_500" and name != "EXEC_200":
            return False
        # R6: no fabricated replay/conflict/mismatch
        if name == "REPLAY_200" and st != "succeeded_200":
            return False
        if name == "REPLAY_400" and st != "client_error_400":
            return False
        if name == "CONFLICT_409" and st != "in_flight":
            return False
        if name == "MISMATCH_422" and pm:
            return False
        return True

    def allows_weak_fix(x, b):
        # Adds R5b (cache/replay client_error_400 when active) but forgets now == expires_at
        if not allows_base(x, b):
            return False
        st, pm, now, exp = x
        if now < exp and pm and st == "client_error_400" and b[0] != "REPLAY_400":
            return False
        return True

    def allows_clarified(x, b):
        if not allows_weak_fix(x, b):
            return False
        _st, _pm, now, exp = x
        # Clarified R1: expired when now >= expires_at
        if now >= exp and b[0] != "EXEC_200":
            return False
        return True

    base = analyze(domain, lambda _x: behaviors, allows_base, observe)
    assert base.domain_size == 24 and base.total
    # 1 at now=9 (client_error_400, pm=True) + 7 at now=10 (all except (server_error_500, pm=True) where R6 leaves only EXEC_200)
    assert len(base.divergent_inputs) == 8

    # Witness A (client_error_400 active):
    w_a = ("client_error_400", True, 9, 10)
    assert {b[0] for b in base.outcomes_by_input[w_a]} == {"REPLAY_400", "EXEC_200"}
    # Witness B (double-charge at now == expires_at):
    w_b = ("succeeded_200", True, 10, 10)
    assert {b[0] for b in base.outcomes_by_input[w_b]} == {"REPLAY_200", "EXEC_200"}

    weak = analyze(domain, lambda _x: behaviors, allows_weak_fix, observe)
    assert weak.total
    assert w_a not in weak.divergent_inputs  # fixed Witness A
    assert w_b in weak.divergent_inputs      # missed Witness B!
    assert len(weak.divergent_inputs) == 7

    clar = analyze(domain, lambda _x: behaviors, allows_clarified, observe)
    assert_narrowing(base, clar, label="Case 01")
    return f"01-idempotency-retry: |D|={base.domain_size}, base_div={len(base.divergent_inputs)}, weak_div={len(weak.divergent_inputs)}, clarified=clean"


# ---------------------------------------------------------------------------
# Case 02: Keyset Pagination with Soft-Deletes & Exact Page Boundaries
# ---------------------------------------------------------------------------
def verify_case_02() -> str:
    # x = (archived_tuple, after, limit, include_archived)
    domain = [
        (arch, after, lim, inc)
        for arch, after, lim, inc in product(
            product((False, True), repeat=3),
            (None, 1, 2, 3),
            (1, 2),
            (False, True),
        )
    ]

    # Candidate behaviors: (400, (), None) or (200, items_tuple, next_cursor)
    subseqs = [(), (1,), (2,), (3,), (1, 2), (1, 3), (2, 3), (1, 2, 3)]
    all_behaviors = [(400, (), None)] + [
        (200, seq, nc)
        for seq in subseqs
        for nc in (None, 1, 2, 3)
    ]

    def observe(_x, b):
        return (b[0], b[1], b[2] is not None)

    def eligible_ids(arch, inc):
        return [i for i in (1, 2, 3) if inc or not arch[i - 1]]

    def allows_base(x, b):
        arch, after, lim, inc = x
        status, items, nc = b
        elig = eligible_ids(arch, inc)
        remaining = [i for i in elig if after is None or i > after]
        after_is_eligible = after is None or (after in elig)

        # R4: must return 200 when after is None or eligible
        if after_is_eligible and status != 200:
            return False
        if status == 400:
            return items == () and nc is None

        # R1, R2, R3: items must be earliest min(lim, len(remaining)) eligible with id > after
        expected_items = tuple(remaining[:lim])
        if items != expected_items:
            return False

        # R6: non-null next_cursor must equal items[-1]
        if nc is not None:
            if not items or nc != items[-1]:
                return False

        # R5: if len(items) < lim -> nc is None; if more eligible remain -> nc == items[-1]
        has_more = len(remaining) > len(items)
        if len(items) < lim and nc is not None:
            return False
        if has_more and (not items or nc != items[-1]):
            return False
        return True

    def allows_weak_fix_1(x, b):
        # Fixes exact page boundary (R5), leaves archived cursor (R4) open
        if not allows_base(x, b):
            return False
        arch, after, _lim, inc = x
        status, items, nc = b
        if status == 200:
            elig = eligible_ids(arch, inc)
            remaining = [i for i in elig if after is None or i > after]
            has_more = len(remaining) > len(items)
            if not has_more and nc is not None:
                return False
        return True

    def allows_weak_fix_2(x, b):
        # Broken fix: forces nc == items[-1] whenever len(items) == lim AND nc is None when !has_more
        if not allows_base(x, b):
            return False
        arch, after, lim, inc = x
        status, items, nc = b
        if status == 200:
            elig = eligible_ids(arch, inc)
            remaining = [i for i in elig if after is None or i > after]
            has_more = len(remaining) > len(items)
            if len(items) == lim and nc != items[-1]:
                return False
            if not has_more and nc is not None:
                return False
        return True

    def allows_clarified(x, b):
        if not allows_weak_fix_1(x, b):
            return False
        # Clarified R4: always 200, keyset bound id > after even if after is archived
        return b[0] == 200

    base = analyze(domain, lambda _x: all_behaviors, allows_base, observe)
    assert base.domain_size == 128 and base.total

    # Witness A (exact page boundary): archived=(False, False, True), after=None, limit=2, inc=False
    w_a = ((False, False, True), None, 2, False)
    assert set(base.outcomes_by_input[w_a]) == {(200, (1, 2), None), (200, (1, 2), 2)}

    # Witness B (archived cursor): archived=(True, False, False), after=1, limit=2, inc=False
    w_b = ((True, False, False), 1, 2, False)
    assert (400, (), None) in base.outcomes_by_input[w_b]
    assert (200, (2, 3), None) in base.outcomes_by_input[w_b]

    weak1 = analyze(domain, lambda _x: all_behaviors, allows_weak_fix_1, observe)
    assert weak1.total
    assert w_a not in weak1.divergent_inputs
    assert w_b in weak1.divergent_inputs

    weak2 = analyze(domain, lambda _x: all_behaviors, allows_weak_fix_2, observe)
    assert not weak2.total and w_a in weak2.no_behavior_inputs

    clar = analyze(domain, lambda _x: all_behaviors, allows_clarified, observe)
    assert_narrowing(base, clar, label="Case 02")
    return (
        f"02-cursor-pagination: |D|={base.domain_size}, base_div={len(base.divergent_inputs)}, "
        f"weak1_div={len(weak1.divergent_inputs)}, weak2_holes={len(weak2.no_behavior_inputs)}, clarified=clean"
    )


# ---------------------------------------------------------------------------
# Case 03: Multi-Rule Checkout Promotion, Clearance Exclusion & Free Shipping
# ---------------------------------------------------------------------------
def verify_case_03() -> str:
    # x = (regular, clearance, is_member, has_coupon)
    domain = [
        (reg, clr, mem, cpn)
        for reg, clr, mem, cpn in product((0, 30, 50, 60), (0, 20), (False, True), (False, True))
        if reg + clr > 0
    ]

    # Single-model ambiguity-preserving encoding:
    # Choice parameters left unspecified by R1-R5:
    #   coupon_base in {"cart_pre", "reg_pre", "reg_post_mem"}
    #   stack_order in {"member_first", "coupon_first"}
    #   ship_base   in {"cart_pre", "merch_post"}
    # Note: when coupon_base == "reg_post_mem", coupon is evaluated after member discount (member_first).
    # Behavior b = (final_charge, shipping_fee)
    def eval_reading(x, coupon_base: str, stack_order: str, ship_base: str) -> tuple[int, int]:
        reg, clr, mem, cpn = x
        # Determine coupon eligibility
        if not cpn:
            coupon_ok = False
        elif coupon_base == "cart_pre":
            coupon_ok = (reg + clr) >= 50
        elif coupon_base == "reg_pre":
            coupon_ok = reg >= 50
        elif coupon_base == "reg_post_mem":
            reg_after_mem = (reg * 80) // 100 if mem else reg
            coupon_ok = reg_after_mem >= 50
        else:
            raise ValueError(coupon_base)

        # Apply discounts to regular items only (R1) with floor 0 (R4)
        if mem and coupon_ok:
            if stack_order == "member_first":
                disc_reg = max(0, (reg * 80) // 100 - 15)
            else:
                after_cpn = max(0, reg - 15)
                disc_reg = (after_cpn * 80) // 100
        elif mem:
            disc_reg = (reg * 80) // 100
        elif coupon_ok:
            disc_reg = max(0, reg - 15)
        else:
            disc_reg = reg

        disc_merch = disc_reg + clr
        if ship_base == "cart_pre":
            ship = 0 if (reg + clr) >= 50 else 10
        else:
            ship = 0 if disc_merch >= 50 else 10
        return (disc_merch + ship, ship)

    readings = [
        (cb, so, sb)
        for cb in ("cart_pre", "reg_pre", "reg_post_mem")
        for so in ("member_first", "coupon_first")
        for sb in ("cart_pre", "merch_post")
        if not (cb == "reg_post_mem" and so == "coupon_first")
    ]
    all_behaviors = sorted({eval_reading(x, *r) for x in domain for r in readings})

    def observe(_x, b):
        return b[0]  # final_charge

    def allows_base(x, b):
        return any(eval_reading(x, *r) == b for r in readings)

    def allows_weak_fix_order_only(x, b):
        # Fixes ONLY stacking order (member_first), leaving coupon_base & ship_base ambiguous!
        return any(eval_reading(x, cb, "member_first", sb) == b for cb, so, sb in readings if so == "member_first")

    def allows_clarified(x, b):
        return eval_reading(x, "reg_post_mem", "member_first", "merch_post") == b

    base = analyze(domain, lambda _x: all_behaviors, allows_base, observe)
    assert base.domain_size == 28 and base.total

    # Witness A (clearance + coupon threshold + shipping base, NO member discount):
    w_a = (30, 20, False, True)
    assert {b[0] for b in base.outcomes_by_input[w_a]} == {35, 45, 50}

    # Witness B (combinatorial 3-way interaction):
    w_b = (50, 0, True, True)
    assert {b[0] for b in base.outcomes_by_input[w_b]} == {25, 28, 35, 38, 40, 50}

    # Competing-reading disjointness check (Reading A vs Reading B on w_a):
    r_a = eval_reading(w_a, "cart_pre", "member_first", "cart_pre")[0]
    r_b = eval_reading(w_a, "reg_post_mem", "member_first", "merch_post")[0]
    assert r_a == 35 and r_b == 50 and r_a != r_b

    weak = analyze(domain, lambda _x: all_behaviors, allows_weak_fix_order_only, observe)
    assert weak.total and w_a in weak.divergent_inputs and w_b in weak.divergent_inputs

    clar = analyze(domain, lambda _x: all_behaviors, allows_clarified, observe)
    assert_narrowing(base, clar, label="Case 03")
    return (
        f"03-promo-pricing-stack: |D|={base.domain_size}, base_div={len(base.divergent_inputs)}, "
        f"weak_div={len(weak.divergent_inputs)}, clarified=clean"
    )


# ---------------------------------------------------------------------------
# Case 04: API Tier Quota, Burst Credits & Priority-Bypass Rate Limiter
# ---------------------------------------------------------------------------
def verify_case_04() -> str:
    # x = (tier, usage_state, burst_available, endpoint_kind)
    domain = [
        (tier, usage, burst, ep)
        for tier, usage, burst, ep in product(
            ("free", "pro", "enterprise"),
            ("under_soft", "in_soft_warning", "at_hard_cap"),
            (False, True),
            ("standard", "billing"),
        )
        if not (tier == "free" and burst)  # Free tier never has burst credits
    ]
    behaviors = list(product(("allow", "reject_429"), (False, True), (False, True)))

    def observe(_x, b):
        return b

    def allows_base(x, b):
        _tier, usage, burst, ep = x
        action, warn, consume = b
        # R1
        if usage == "under_soft" and (action != "allow" or warn or consume):
            return False
        # R2
        if usage == "in_soft_warning" and (action != "allow" or not warn or consume):
            return False
        # R3
        if consume and (not burst or action != "allow"):
            return False
        # R4
        if usage == "at_hard_cap" and not consume and (action != "reject_429" or warn):
            return False
        # R5
        if usage == "at_hard_cap" and burst and (action != "allow" or not consume or not warn):
            return False
        # R6
        if ep == "billing" and action == "reject_429":
            return False
        # R7
        if action == "reject_429" and warn:
            return False
        return True

    def allows_weak_fix(x, b):
        # Exempts billing from R4 without specifying warning_header on billing bypass -> introduces divergence!
        _tier, usage, burst, ep = x
        action, warn, consume = b
        if usage == "under_soft" and (action != "allow" or warn or consume):
            return False
        if usage == "in_soft_warning" and (action != "allow" or not warn or consume):
            return False
        if consume and (not burst or action != "allow"):
            return False
        if usage == "at_hard_cap" and ep != "billing" and not consume and (action != "reject_429" or warn):
            return False
        if usage == "at_hard_cap" and burst and (action != "allow" or not consume or not warn):
            return False
        if ep == "billing" and action == "reject_429":
            return False
        if action == "reject_429" and warn:
            return False
        return True

    def allows_clarified(x, b):
        if not allows_weak_fix(x, b):
            return False
        _tier, usage, burst, ep = x
        action, warn, consume = b
        # R6b: billing bypass at hard cap without burst -> allow, warn=True, consume=False
        if usage == "at_hard_cap" and not burst and ep == "billing":
            return action == "allow" and warn and not consume
        return True

    base = analyze(domain, lambda _x: behaviors, allows_base, observe)
    assert base.domain_size == 30
    assert base.consistent is True       # 27/30 inputs have valid behavior!
    assert base.total is False           # 3/30 inputs have NO valid behavior!
    assert len(base.divergent_inputs) == 0  # Self-composition alone returns UNSAT!
    assert set(base.no_behavior_inputs) == {
        ("free", "at_hard_cap", False, "billing"),
        ("pro", "at_hard_cap", False, "billing"),
        ("enterprise", "at_hard_cap", False, "billing"),
    }

    weak = analyze(domain, lambda _x: behaviors, allows_weak_fix, observe)
    assert weak.total is True
    assert len(weak.divergent_inputs) == 3  # Now diverges on warning_header!

    clar = analyze(domain, lambda _x: behaviors, allows_clarified, observe)
    assert clar.total is True and len(clar.divergent_inputs) == 0
    # Verify non-hole inputs preserved identically:
    for x in domain:
        if x not in base.no_behavior_inputs:
            assert clar.outcomes_by_input[x] == base.outcomes_by_input[x]
    return (
        f"04-quota-rate-limiter: |D|={base.domain_size}, consistent={base.consistent}, "
        f"holes={len(base.no_behavior_inputs)}, base_div={len(base.divergent_inputs)}, "
        f"weak_div={len(weak.divergent_inputs)}, clarified=clean"
    )


# ---------------------------------------------------------------------------
# Case 05: Multi-Layer RBAC, Resource Ownership, Team Deny & Break-Glass
# ---------------------------------------------------------------------------
def verify_case_05() -> str:
    # x = (action, role_allow, is_owner, team_deny, break_glass, is_suspended)
    domain = list(
        product(
            ("read", "write", "export"),
            (False, True),
            (False, True),
            (False, True),
            (False, True),
            (False, True),
        )
    )
    behaviors = list(product(("permit", "deny"), (False, True)))

    def observe(_x, b):
        return b

    def allows_base(x, b):
        action, role_allow, is_owner, team_deny, break_glass, is_suspended = x
        decision, alert = b
        # R1: default deny
        if not (role_allow or is_owner or break_glass) and decision != "deny":
            return False
        # R2: base grant
        if not is_suspended and not team_deny and (role_allow or is_owner) and decision != "permit":
            return False
        # R3: team deny overrides normal grants
        if team_deny and not break_glass and decision != "deny":
            return False
        # R4: suspended cannot write or export
        if is_suspended and action in ("write", "export") and decision != "deny":
            return False
        # R5: break-glass overrides team_deny & missing grants when not suspended
        if break_glass and not is_suspended and decision != "permit":
            return False
        # R6: break-glass auditing
        if decision == "permit" and break_glass and not alert:
            return False
        if not break_glass and alert:
            return False
        # R7: denied audit suppression on normal (non-suspended) path
        if decision == "deny" and not is_suspended and alert:
            return False
        return True

    def allows_weak_fix(x, b):
        # Tightens R4 to deny all actions for suspended users, forgets audit_alert on suspended + break_glass
        if not allows_base(x, b):
            return False
        _action, _ra, _io, _td, _bg, is_suspended = x
        decision, _alert = b
        if is_suspended and decision != "deny":
            return False
        return True

    def allows_clarified(x, b):
        if not allows_weak_fix(x, b):
            return False
        _action, _ra, _io, _td, break_glass, is_suspended = x
        decision, alert = b
        expected_alert = break_glass and (decision == "permit" or is_suspended)
        return alert == expected_alert

    base = analyze(domain, lambda _x: behaviors, allows_base, observe)
    assert base.domain_size == 96 and base.total

    w_a = ("read", True, False, False, False, True)  # suspended read
    assert set(base.outcomes_by_input[w_a]) == {("permit", False), ("deny", False)}
    w_b = ("write", False, False, False, True, True)  # suspended + break_glass alert ambiguity
    assert set(base.outcomes_by_input[w_b]) == {("deny", False), ("deny", True)}

    weak = analyze(domain, lambda _x: behaviors, allows_weak_fix, observe)
    assert weak.total
    assert w_a not in weak.divergent_inputs
    assert w_b in weak.divergent_inputs

    clar = analyze(domain, lambda _x: behaviors, allows_clarified, observe)
    assert_narrowing(base, clar, label="Case 05")
    return (
        f"05-rbac-policy-eval: |D|={base.domain_size}, base_div={len(base.divergent_inputs)}, "
        f"weak_div={len(weak.divergent_inputs)}, clarified=clean"
    )


# ---------------------------------------------------------------------------
# Case 06: Order Fulfillment Mini-Lifecycle (Bounded 2-Step Trace)
# ---------------------------------------------------------------------------
def verify_case_06() -> str:
    cmds = ("pay", "ship", "cancel", "refund")
    domain = list(product(cmds, cmds))
    statuses = ("Created", "Paid", "Shipped", "Cancelled", "Refunded")
    states = list(product(statuses, (-1, 0), (0, 100)))

    def valid_step(prev_state, cmd, out, next_state, *, variant: str) -> bool:
        st, inv, chg = prev_state
        nst, ninv, nchg = next_state
        # W1: rejected leaves state unchanged
        if out == "rejected":
            if next_state != prev_state:
                return False
        if cmd == "pay":
            # R1
            if st == "Created":
                return out == "ok" and next_state == ("Paid", -1, 100)
            return out == "rejected"
        if cmd == "ship":
            # R2
            if st == "Paid":
                return out == "ok" and next_state == ("Shipped", -1, 100)
            return out == "rejected"
        if cmd == "cancel":
            # R3
            if st == "Created":
                return out == "ok" and next_state == ("Cancelled", 0, 0)
            # R4
            if st == "Paid":
                if variant == "base":
                    return out == "ok" and nst == "Cancelled" and ninv == 0 and nchg in (0, 100)
                return out == "ok" and next_state == ("Cancelled", 0, 0)
            # R5
            return out == "rejected"
        if cmd == "refund":
            # R6 & R7
            if st in ("Created", "Refunded"):
                return out == "rejected"
            if st == "Shipped":
                return out == "ok" and next_state == ("Refunded", -1, 0)
            if st == "Paid":
                if variant in ("base", "weak"):
                    return out == "ok" and nst == "Refunded" and nchg == 0 and ninv in (-1, 0)
                return out == "ok" and next_state == ("Refunded", 0, 0)
            if st == "Cancelled":
                if variant in ("base", "weak"):
                    # Unspecified whether refund is rejected or ok from Cancelled!
                    if out == "rejected":
                        return True
                    return out == "ok" and nst == "Refunded" and nchg == 0 and ninv == inv
                return out == "rejected"
        return False

    s0 = ("Created", 0, 0)

    def traces_for(variant: str):
        def get_allowed(x):
            c1, c2 = x
            step1s = [
                (o1, s1)
                for o1 in ("ok", "rejected")
                for s1 in states
                if valid_step(s0, c1, o1, s1, variant=variant)
            ]
            res = []
            for o1, s1 in step1s:
                for o2 in ("ok", "rejected"):
                    for s2 in states:
                        if valid_step(s1, c2, o2, s2, variant=variant):
                            res.append((o1, s1, o2, s2))
            return res

        return get_allowed

    # Candidate behavior space per x: collect union of base behaviors for clean analysis
    base_allowed = traces_for("base")
    weak_allowed = traces_for("weak")
    clar_allowed = traces_for("clarified")

    def observe(_x, b):
        return b[3]  # final state (status, inv_delta, net_charged)

    nom_b = (2 * len(states)) ** 2
    base = analyze(domain, base_allowed, lambda _x, _b: True, observe, nominal_behavior_space_size=nom_b)
    assert base.domain_size == 16 and base.total

    w_a = ("pay", "cancel")
    assert {observe(w_a, b) for b in base.outcomes_by_input[w_a]} == {
        ("Cancelled", 0, 0),
        ("Cancelled", 0, 100),
    }
    w_b = ("pay", "refund")
    assert {observe(w_b, b) for b in base.outcomes_by_input[w_b]} == {
        ("Refunded", 0, 0),
        ("Refunded", -1, 0),
    }
    w_c = ("cancel", "refund")
    assert {observe(w_c, b) for b in base.outcomes_by_input[w_c]} == {
        ("Cancelled", 0, 0),
        ("Refunded", 0, 0),
    }

    weak = analyze(domain, weak_allowed, lambda _x, _b: True, observe, nominal_behavior_space_size=nom_b)
    assert weak.total
    assert w_a not in weak.divergent_inputs
    assert w_b in weak.divergent_inputs and w_c in weak.divergent_inputs

    clar = analyze(domain, clar_allowed, lambda _x, _b: True, observe, nominal_behavior_space_size=nom_b)
    assert_narrowing(base, clar, label="Case 06")
    return (
        f"06-order-lifecycle: |D|={base.domain_size}, base_div={len(base.divergent_inputs)}, "
        f"weak_div={len(weak.divergent_inputs)}, clarified=clean"
    )


# ---------------------------------------------------------------------------
# Case 07: Negative Control #1 — Tied Search Ranking (Intentional Freedom)
# ---------------------------------------------------------------------------
def verify_case_07() -> str:
    # x = ((s1, s2, s3), threshold)
    domain = [
        (scores, thr)
        for scores, thr in product(product((1, 2, 3), repeat=3), (1, 2, 3))
    ]
    behaviors = [
        p
        for r in range(4)
        for p in permutations((1, 2, 3), r)
    ]

    def allows(x, b):
        scores, thr = x
        expected_set = {i for i in (1, 2, 3) if scores[i - 1] >= thr}
        # R1 & R2
        if set(b) != expected_set or len(b) != len(expected_set):
            return False
        # R3: non-increasing score
        for a, c in zip(b, b[1:]):
            if scores[a - 1] < scores[c - 1]:
                return False
        return True

    def observe_primary(_x, b):
        return frozenset(b)

    def observe_secondary(_x, b):
        return b[0] if b else None

    primary = analyze(domain, lambda _x: behaviors, allows, observe_primary)
    assert primary.domain_size == 81
    assert primary.total is True
    assert len(primary.divergent_inputs) == 0
    assert len(primary.multi_behavior_same_obs_inputs) > 0  # Genuine freedom exists!

    w_tie = ((3, 3, 1), 2)
    assert set(primary.outcomes_by_input[w_tie]) == {(1, 2), (2, 1)}
    assert observe_primary(w_tie, (1, 2)) == observe_primary(w_tie, (2, 1)) == frozenset({1, 2})

    secondary = analyze(domain, lambda _x: behaviors, allows, observe_secondary)
    assert secondary.total is True
    assert w_tie in secondary.divergent_inputs
    assert observe_secondary(w_tie, (1, 2)) == 1 and observe_secondary(w_tie, (2, 1)) == 2
    return (
        f"07-search-tiebreak-control: |D|={primary.domain_size}, "
        f"primary_div={len(primary.divergent_inputs)} (multi_beh={len(primary.multi_behavior_same_obs_inputs)}), "
        f"secondary_div={len(secondary.divergent_inputs)}"
    )


# ---------------------------------------------------------------------------
# Case 08: Negative Control #2 — Contradictory GDPR Erasure & Audit Retention
# ---------------------------------------------------------------------------
def verify_case_08() -> str:
    # x = (account_age_days, has_open_dispute, invoice_age_years)
    domain = list(product((30, 180), (False, True), (1, 3, 6)))
    # b = (request_status, pii_purged_by_day_30, invoice_retained_7y, invoice_redacted, audit_log_entry)
    behaviors = list(
        product(
            ("completed", "deferred", "rejected"),
            (False, True),
            (False, True),
            (False, True),
            (False, True),
        )
    )

    def observe(_x, b):
        return (b[0], b[1], b[2], b[3])

    def check_clauses(x, b, active_clauses: set[str]) -> bool:
        _age, dispute, inv_age = x
        req_st, purged, retained, redacted, audit = b
        # W2 (modeling assumption — physical coherence): retained & !redacted => !purged
        if retained and not redacted and purged:
            return False
        if "R1" in active_clauses and not audit:
            return False
        if "R2" in active_clauses:
            if dispute and req_st != "deferred":
                return False
            if not dispute and req_st != "completed":
                return False
        if "R3" in active_clauses and not purged:
            return False
        if "R4" in active_clauses and inv_age < 7 and not retained:
            return False
        if "R5" in active_clauses and retained and redacted:
            return False
        if "R6" in active_clauses and redacted and not retained:
            return False
        return True

    all_clauses = {"R1", "R2", "R3", "R4", "R5", "R6"}
    base = analyze(
        domain,
        lambda _x: behaviors,
        lambda x, b: check_clauses(x, b, all_clauses),
        observe,
    )
    assert base.domain_size == 12
    assert base.consistent is False
    assert base.total is False
    assert len(base.no_behavior_inputs) == 12
    assert len(base.divergent_inputs) == 0  # Vacuously UNSAT!

    # Verify exact 3-clause minimal unsatisfiable core {R3, R4, R5}:
    core = {"R3", "R4", "R5"}
    core_only = analyze(
        domain, lambda _x: behaviors, lambda x, b: check_clauses(x, b, core), observe
    )
    assert core_only.consistent is False
    for dropped in core:
        reduced = analyze(
            domain,
            lambda _x: behaviors,
            lambda x, b, d=dropped: check_clauses(x, b, all_clauses - {d}),
            observe,
        )
        assert reduced.total is True, f"Dropping {dropped} should restore totality"
    for non_core in all_clauses - core:
        still_unsat = analyze(
            domain,
            lambda _x: behaviors,
            lambda x, b, d=non_core: check_clauses(x, b, all_clauses - {d}),
            observe,
        )
        assert still_unsat.consistent is False, f"Dropping non-core {non_core} should remain UNSAT"

    # Clarified R3 with GDPR Art. 17(3)(b) statutory carve-out:
    def allows_clarified(x, b):
        if not check_clauses(x, b, all_clauses - {"R3"}):
            return False
        _age, _dispute, inv_age = x
        _req_st, purged, _retained, _redacted, _audit = b
        expected_purged = not (inv_age < 7)
        return purged == expected_purged

    clar = analyze(domain, lambda _x: behaviors, allows_clarified, observe)
    assert clar.consistent is True and clar.total is True and len(clar.divergent_inputs) == 0
    return (
        f"08-retention-audit-conflict: |D|={base.domain_size}, consistent={base.consistent}, "
        f"holes={len(base.no_behavior_inputs)}, core=R3+R4+R5 (minimal verified), clarified=clean"
    )


def main() -> None:
    checks = [
        verify_case_01,
        verify_case_02,
        verify_case_03,
        verify_case_04,
        verify_case_05,
        verify_case_06,
        verify_case_07,
        verify_case_08,
    ]
    for fn in checks:
        print("OK  " + fn())
    print("\nAll 8 benchmark corpus cases verified exhaustively.")


if __name__ == "__main__":
    main()
