"""14 frozen Stage 1 Formal Models (`underspec.model/v1`) and ground-truth manifest.

Combines 8 corpus-shaped models (derived from `specs/` only, zero `ground-truth/` reads)
and 6 synthetic multi-rule / scaling / edge-case families, with paired `v1 -> v2` revisions.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class Stage1Task:
    task_id: str
    family: str  # "corpus" | "synthetic"
    model_raw: dict[str, Any]
    expected_status: str  # "clean" | "findings"
    expected_exit_code: int
    expected_consistency: str | None  # "sat" | "unsat"
    expected_totality: str | None  # "total" | "hole_found" | "skipped"
    expected_finding_kinds: frozenset[str]
    expected_full_spec_clean_eligible: bool
    expected_mus_ids: frozenset[str] = frozenset()
    revision_raw: dict[str, Any] | None = None
    expected_revision_exit_code: int | None = None
    expected_revision_finding_kinds: frozenset[str] = frozenset()


def _base_resume(model_id: str, extra: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    obs: list[dict[str, Any]] = [
        {
            "id": "R2_higher",
            "source_clauses": ["R2"],
            "expr": "forall e in [7, 8]: e > x.checkpoint implies contains(b.resp, e)",
        },
        {
            "id": "R2_no_lower",
            "source_clauses": ["R2"],
            "expr": "forall e in b.resp: e >= x.checkpoint",
        },
        {
            "id": "R3_increasing",
            "source_clauses": ["R3"],
            "expr": (
                "distinct(b.resp) and (len(b.resp) < 2 or get(b.resp, 0, 0) < get(b.resp, 1, 0))"
            ),
        },
    ]
    if extra:
        obs.extend(extra)
    return {
        "schema_version": "underspec.model/v1",
        "id": model_id,
        "title": "Resume stream checkpoint",
        "clauses": [
            {"id": "R2", "text": "Send every higher ID and no lower ID."},
            {"id": "R3", "text": "Response IDs must be strictly increasing."},
            {"id": "O1", "text": "Additive subscriber sums every delivery."},
        ],
        "types": {"EventId": {"type": "int", "values": [7, 8]}},
        "inputs": {"checkpoint": {"type": "int", "values": [6, 7, 8]}},
        "behavior": {
            "resp": {"type": "seq", "of": {"type": "ref", "name": "EventId"}, "max_len": 2}
        },
        "obligations": obs,
        "observers": [
            {
                "id": "sum_all",
                "consumer": "Additive subscriber",
                "source_clauses": ["O1"],
                "expr": (
                    "(if x.checkpoint >= 7 then 5 else 0) + "
                    "(if x.checkpoint >= 8 then 2 else 0) + "
                    "(sum e in b.resp: if e == 7 then 5 else 2)"
                ),
            }
        ],
    }


def _policy_6d_model(*, weak_fix: bool = False) -> dict[str, Any]:
    obligations = [
        {
            "id": "P_base",
            "source_clauses": ["R1"],
            "expr": ("not (x.a and x.b and x.c and x.d and x.e and x.f) implies b.allow == false"),
        }
    ]
    if weak_fix:
        # Weak fix leaves one unrelated combination open (x.a and not x.b ...).
        obligations.append(
            {
                "id": "P_weak",
                "source_clauses": ["R1"],
                "expr": "(x.a and x.b and x.c and x.d and x.e and x.f) implies b.allow == b.allow",
            }
        )
    return {
        "schema_version": "underspec.model/v1",
        "id": "s1-14-policy-6d" + ("-v2" if weak_fix else ""),
        "title": "6D interacting policy matrix",
        "clauses": [{"id": "R1", "text": "Only all-true combo may allow (value unspecified)."}],
        "inputs": {k: {"type": "bool"} for k in ("a", "b", "c", "d", "e", "f")},
        "behavior": {"allow": {"type": "bool"}},
        "obligations": obligations,
        "observers": [{"id": "enforcer", "consumer": "Enforcer", "expr": "b.allow"}],
    }


def load_stage1_tasks() -> tuple[Stage1Task, ...]:
    """Return the 14 frozen Stage 1 evaluation tasks."""
    # 01: idempotency retry (with weak fix patching only 400).
    m01: dict[str, Any] = {
        "schema_version": "underspec.model/v1",
        "id": "s1-01-idempotency",
        "title": "Idempotency retry & expiry",
        "clauses": [
            {"id": "R1", "text": "Expired when now > expires_at."},
            {"id": "R2", "text": "Active mismatch returns MISMATCH_422."},
            {"id": "R3", "text": "Active in_flight returns CONFLICT_409."},
            {"id": "R4", "text": "Active succeeded_200 returns REPLAY_200."},
            {"id": "R5", "text": "Active server_error_500 executes EXEC_200."},
            {"id": "R6", "text": "No fabricated replay."},
        ],
        "inputs": {
            "status": {
                "type": "enum",
                "values": ["in_flight", "succeeded_200", "client_error_400", "server_error_500"],
            },
            "payload_ok": {"type": "bool"},
            "now": {"type": "int", "values": [9, 10, 11]},
        },
        "behavior": {
            "outcome": {
                "type": "enum",
                "values": ["EXEC_200", "REPLAY_200", "REPLAY_400", "CONFLICT_409", "MISMATCH_422"],
            }
        },
        "obligations": [
            {
                "id": "R1_exp",
                "source_clauses": ["R1"],
                "expr": 'x.now > 10 implies b.outcome == "EXEC_200"',
            },
            {
                "id": "R2_mis",
                "source_clauses": ["R2"],
                "expr": '(x.now < 10 and not x.payload_ok) implies b.outcome == "MISMATCH_422"',
            },
            {
                "id": "R3_inf",
                "source_clauses": ["R3"],
                "expr": (
                    '(x.now < 10 and x.payload_ok and x.status == "in_flight") '
                    'implies b.outcome == "CONFLICT_409"'
                ),
            },
            {
                "id": "R4_suc",
                "source_clauses": ["R4"],
                "expr": (
                    '(x.now < 10 and x.payload_ok and x.status == "succeeded_200") '
                    'implies b.outcome == "REPLAY_200"'
                ),
            },
            {
                "id": "R5_err",
                "source_clauses": ["R5"],
                "expr": (
                    '(x.now < 10 and x.payload_ok and x.status == "server_error_500") '
                    'implies b.outcome == "EXEC_200"'
                ),
            },
            {
                "id": "R6_nofab",
                "source_clauses": ["R6"],
                "expr": (
                    '(b.outcome == "REPLAY_200" implies x.status == "succeeded_200") and '
                    '(b.outcome == "REPLAY_400" implies x.status == "client_error_400") and '
                    '(b.outcome == "CONFLICT_409" implies x.status == "in_flight") and '
                    '(b.outcome == "MISMATCH_422" implies not x.payload_ok)'
                ),
            },
        ],
    }
    m01_weak = copy.deepcopy(m01)
    m01_weak["id"] = "s1-01-idempotency-v2"
    m01_weak["obligations"].append(
        {
            "id": "R_weak_400",
            "source_clauses": ["R4"],
            "expr": (
                '(x.now < 10 and x.payload_ok and x.status == "client_error_400") '
                'implies b.outcome == "REPLAY_400"'
            ),
        }
    )

    # 02: resume boundary (weak fix protects only checkpoint 7).
    m02 = _base_resume("s1-02-resume-boundary")
    m02_weak = _base_resume(
        "s1-02-resume-boundary-v2",
        extra=[
            {
                "id": "R2_weak7",
                "source_clauses": ["R2"],
                "expr": "x.checkpoint != 7 or not contains(b.resp, 7)",
            }
        ],
    )

    # 03: promo pricing competing readings.
    m03: dict[str, Any] = {
        "schema_version": "underspec.model/v1",
        "id": "s1-03-promo-pricing",
        "title": "Checkout promo stacking",
        "clauses": [
            {"id": "R1", "text": "Discounts apply to regular items."},
            {"id": "R2", "text": "20% member discount and $15 coupon."},
        ],
        "inputs": {
            "regular": {"type": "int", "values": [30, 50, 60]},
            "is_member": {"type": "bool"},
            "has_coupon": {"type": "bool"},
        },
        "behavior": {"charge": {"type": "int", "min": 0, "max": 80}},
        "obligations": [{"id": "R1_nn", "source_clauses": ["R1"], "expr": "b.charge >= 0"}],
        "competing_readings": [
            {
                "id": "CR_stack",
                "source_clauses": ["R2"],
                "readings": [
                    {
                        "id": "pct_first",
                        "expr": (
                            "let a = if x.is_member then div(x.regular * 4, 5) else x.regular in "
                            "b.charge == (if x.has_coupon and x.regular >= 50 "
                            "then max(0, a - 15) else a)"
                        ),
                    },
                    {
                        "id": "coupon_first",
                        "expr": (
                            "let a = if x.has_coupon and x.regular >= 50 "
                            "then max(0, x.regular - 15) else x.regular in "
                            "b.charge == (if x.is_member then div(a * 4, 5) else a)"
                        ),
                    },
                ],
            }
        ],
    }

    # 04: quota partial totality hole.
    m04: dict[str, Any] = {
        "schema_version": "underspec.model/v1",
        "id": "s1-04-quota-hole",
        "title": "Quota rate limiter partial totality hole",
        "clauses": [
            {"id": "R1", "text": "Normal allows or queues."},
            {"id": "R3", "text": "Billing cannot reject."},
            {"id": "R4", "text": "At cap cannot allow."},
            {"id": "R6", "text": "Billing cannot queue."},
        ],
        "inputs": {
            "tier": {"type": "enum", "values": ["normal", "billing"]},
            "at_cap": {"type": "bool"},
        },
        "behavior": {"action": {"type": "enum", "values": ["allow", "queue", "reject"]}},
        "obligations": [
            {
                "id": "R1_norm",
                "source_clauses": ["R1"],
                "expr": 'x.tier == "normal" implies (b.action == "allow" or b.action == "queue")',
            },
            {
                "id": "R3_bill",
                "source_clauses": ["R3"],
                "expr": 'x.tier == "billing" implies b.action != "reject"',
            },
            {
                "id": "R4_cap",
                "source_clauses": ["R4"],
                "expr": 'x.at_cap implies b.action != "allow"',
            },
            {
                "id": "R6_noq",
                "source_clauses": ["R6"],
                "expr": 'x.tier == "billing" implies b.action != "queue"',
            },
        ],
    }

    # 05: RBAC policy composition.
    m05: dict[str, Any] = {
        "schema_version": "underspec.model/v1",
        "id": "s1-05-rbac",
        "title": "RBAC & break-glass policy",
        "clauses": [
            {"id": "R1", "text": "Default deny."},
            {"id": "R2", "text": "Base grant."},
            {"id": "R3", "text": "Team deny."},
            {"id": "R4", "text": "Suspended cannot write."},
            {"id": "R5", "text": "Break-glass permits non-suspended."},
            {"id": "R6", "text": "Break-glass audit."},
        ],
        "inputs": {
            "action": {"type": "enum", "values": ["read", "write"]},
            "role_allow": {"type": "bool"},
            "team_deny": {"type": "bool"},
            "break_glass": {"type": "bool"},
            "is_suspended": {"type": "bool"},
        },
        "behavior": {
            "decision": {"type": "enum", "values": ["permit", "deny"]},
            "audit_alert": {"type": "bool"},
        },
        "obligations": [
            {
                "id": "R1_def",
                "source_clauses": ["R1"],
                "expr": '(not x.role_allow and not x.break_glass) implies b.decision == "deny"',
            },
            {
                "id": "R2_gr",
                "source_clauses": ["R2"],
                "expr": (
                    "(not x.is_suspended and not x.team_deny and x.role_allow) "
                    'implies b.decision == "permit"'
                ),
            },
            {
                "id": "R3_td",
                "source_clauses": ["R3"],
                "expr": '(x.team_deny and not x.break_glass) implies b.decision == "deny"',
            },
            {
                "id": "R4_sw",
                "source_clauses": ["R4"],
                "expr": '(x.is_suspended and x.action == "write") implies b.decision == "deny"',
            },
            {
                "id": "R5_bg",
                "source_clauses": ["R5"],
                "expr": '(x.break_glass and not x.is_suspended) implies b.decision == "permit"',
            },
            {
                "id": "R6_au",
                "source_clauses": ["R6"],
                "expr": (
                    '((b.decision == "permit" and x.break_glass) implies b.audit_alert) and '
                    "(not x.break_glass implies not b.audit_alert)"
                ),
            },
        ],
    }

    # 06: unmodeled lifecycle negative control.
    m06: dict[str, Any] = {
        "schema_version": "underspec.model/v1",
        "id": "s1-06-lifecycle-unmodeled",
        "title": "Unmodeled multi-step lifecycle control",
        "clauses": [
            {"id": "R1", "text": "Initial state valid."},
            {"id": "R2", "text": "Multi-step temporal transition."},
        ],
        "inputs": {"ok": {"type": "bool"}},
        "behavior": {"out": {"type": "bool"}},
        "obligations": [{"id": "R1_eq", "source_clauses": ["R1"], "expr": "b.out == x.ok"}],
        "coverage": [
            {
                "clause_id": "R2",
                "status": "unmodeled_unsupported",
                "reason": "Deferred multi-step temporal workflow.",
            }
        ],
    }

    # 07: permitted tie-break negative control.
    m07: dict[str, Any] = {
        "schema_version": "underspec.model/v1",
        "id": "s1-07-tiebreak-control",
        "title": "Intentional tie-breaking freedom control",
        "clauses": [
            {"id": "R1", "text": "Slots hold distinct items."},
            {"id": "PV1", "text": "Tie order is intentional freedom."},
        ],
        "inputs": {"q": {"type": "int", "values": [1, 2]}},
        "behavior": {
            "slot0": {"type": "int", "values": [1, 2]},
            "slot1": {"type": "int", "values": [1, 2]},
        },
        "obligations": [{"id": "R1_ne", "source_clauses": ["R1"], "expr": "b.slot0 != b.slot1"}],
        "permitted_variations": [
            {
                "id": "PV_order",
                "source_clauses": ["PV1"],
                "scope": {"kind": "fields", "fields": ["slot0", "slot1"]},
            }
        ],
    }

    # 08: retention global conflict.
    m08: dict[str, Any] = {
        "schema_version": "underspec.model/v1",
        "id": "s1-08-retention-conflict",
        "title": "Retention vs purge global contradiction",
        "clauses": [
            {"id": "R3", "text": "Purge PII."},
            {"id": "R4", "text": "Retain audit record."},
            {"id": "R5", "text": "Audit record embeds PII."},
        ],
        "inputs": {"region": {"type": "enum", "values": ["eu", "us"]}},
        "behavior": {"purged": {"type": "bool"}, "retained": {"type": "bool"}},
        "obligations": [
            {"id": "R3_p", "source_clauses": ["R3"], "expr": "b.purged"},
            {"id": "R4_r", "source_clauses": ["R4"], "expr": "b.retained"},
            {"id": "R5_m", "source_clauses": ["R5"], "expr": "not (b.purged and b.retained)"},
        ],
    }

    # 09: synthetic Tier 2 totality hole.
    m09: dict[str, Any] = {
        "schema_version": "underspec.model/v1",
        "id": "s1-09-tier2-hole",
        "title": "Synthetic Tier 2 hidden totality hole",
        "clauses": [{"id": "R1", "text": "All inputs except 79 allowed."}],
        "inputs": {"a": {"type": "int", "min": 0, "max": 79}},
        "behavior": {"b": {"type": "int", "min": 0, "max": 3}},
        "obligations": [{"id": "R1_h", "source_clauses": ["R1"], "expr": "x.a != 79"}],
    }

    # 10: synthetic Tier 3 totality clean control.
    m10: dict[str, Any] = {
        "schema_version": "underspec.model/v1",
        "id": "s1-10-tier3-total",
        "title": "Synthetic Tier 3 total model",
        "clauses": [{"id": "R1", "text": "b == div(a, 2)."}],
        "inputs": {"a": {"type": "int", "min": 0, "max": 99}},
        "behavior": {"b": {"type": "int", "min": 0, "max": 49}},
        "obligations": [{"id": "R1_t", "source_clauses": ["R1"], "expr": "b.b == div(x.a, 2)"}],
    }

    # 11: empty domain vacuity.
    m11: dict[str, Any] = {
        "schema_version": "underspec.model/v1",
        "id": "s1-11-empty-domain",
        "title": "Empty domain vacuity trap",
        "clauses": [
            {"id": "D1", "text": "a < 1"},
            {"id": "D2", "text": "a > 2"},
            {"id": "R1", "text": "b == a"},
        ],
        "inputs": {"a": {"type": "int", "min": 0, "max": 5}},
        "behavior": {"b": {"type": "int", "min": 0, "max": 5}},
        "domain_constraints": [
            {"id": "D1_lt", "source_clauses": ["D1"], "expr": "x.a < 1"},
            {"id": "D2_gt", "source_clauses": ["D2"], "expr": "x.a > 2"},
        ],
        "obligations": [{"id": "R1_eq", "source_clauses": ["R1"], "expr": "b.b == x.a"}],
    }

    # 12: Euclidean div/mod negative boundary divergence.
    m12: dict[str, Any] = {
        "schema_version": "underspec.model/v1",
        "id": "s1-12-euclidean-div",
        "title": "Euclidean div/mod negative boundary",
        "clauses": [{"id": "R1", "text": "Bucket index >= Euclidean quotient."}],
        "inputs": {"delta": {"type": "int", "min": -5, "max": 2}},
        "behavior": {"bucket": {"type": "int", "min": -3, "max": 1}},
        "obligations": [
            {"id": "R1_div", "source_clauses": ["R1"], "expr": "b.bucket >= div(x.delta, 3)"}
        ],
    }

    # 13: consumer assumption violation.
    m13: dict[str, Any] = {
        "schema_version": "underspec.model/v1",
        "id": "s1-13-consumer-assumption",
        "title": "Consumer assumption entailment violation",
        "clauses": [{"id": "R1", "text": "Output is bounded in [0, 5]."}],
        "inputs": {"x": {"type": "int", "min": 0, "max": 3}},
        "behavior": {"y": {"type": "int", "min": 0, "max": 5}},
        "obligations": [{"id": "R1_eq", "source_clauses": ["R1"], "expr": "b.y == x.x + 1"}],
        "consumer_assumptions": [{"id": "CA_le3", "consumer": "UI", "expr": "b.y <= 3"}],
    }

    # 14: 6D interacting policy matrix.
    m14 = _policy_6d_model(weak_fix=False)
    m14_weak = _policy_6d_model(weak_fix=True)

    return (
        Stage1Task(
            "s1-01-idempotency",
            "corpus",
            m01,
            "findings",
            10,
            "sat",
            "total",
            frozenset({"divergence"}),
            False,
            revision_raw=m01_weak,
            expected_revision_exit_code=10,
            expected_revision_finding_kinds=frozenset({"divergence"}),
        ),
        Stage1Task(
            "s1-02-resume-boundary",
            "corpus",
            m02,
            "findings",
            10,
            "sat",
            "total",
            frozenset({"divergence"}),
            False,
            revision_raw=m02_weak,
            expected_revision_exit_code=10,
            expected_revision_finding_kinds=frozenset({"divergence"}),
        ),
        Stage1Task(
            "s1-03-promo-pricing",
            "corpus",
            m03,
            "findings",
            10,
            "sat",
            "total",
            frozenset({"reading_conflict"}),
            False,
        ),
        Stage1Task(
            "s1-04-quota-hole",
            "corpus",
            m04,
            "findings",
            10,
            "sat",
            "hole_found",
            frozenset({"totality_hole"}),
            False,
            expected_mus_ids=frozenset({"R3_bill", "R4_cap", "R6_noq"}),
        ),
        Stage1Task(
            "s1-05-rbac",
            "corpus",
            m05,
            "findings",
            10,
            "sat",
            "total",
            frozenset({"divergence"}),
            False,
        ),
        Stage1Task(
            "s1-06-lifecycle-unmodeled",
            "corpus",
            m06,
            "clean",
            0,
            "sat",
            "total",
            frozenset(),
            False,
        ),
        Stage1Task(
            "s1-07-tiebreak-control", "corpus", m07, "clean", 0, "sat", "total", frozenset(), True
        ),
        Stage1Task(
            "s1-08-retention-conflict",
            "corpus",
            m08,
            "findings",
            10,
            "unsat",
            "hole_found",
            frozenset({"inconsistent"}),
            False,
            expected_mus_ids=frozenset({"R3_p", "R4_r", "R5_m"}),
        ),
        Stage1Task(
            "s1-09-tier2-hole",
            "synthetic",
            m09,
            "findings",
            10,
            "sat",
            "hole_found",
            frozenset({"totality_hole"}),
            False,
        ),
        Stage1Task(
            "s1-10-tier3-total", "synthetic", m10, "clean", 0, "sat", "total", frozenset(), True
        ),
        Stage1Task(
            "s1-11-empty-domain",
            "synthetic",
            m11,
            "findings",
            10,
            "unsat",
            "skipped",
            frozenset({"inconsistent"}),
            False,
            expected_mus_ids=frozenset({"D1_lt", "D2_gt"}),
        ),
        Stage1Task(
            "s1-12-euclidean-div",
            "synthetic",
            m12,
            "findings",
            10,
            "sat",
            "total",
            frozenset({"divergence"}),
            False,
        ),
        Stage1Task(
            "s1-13-consumer-assumption",
            "synthetic",
            m13,
            "findings",
            10,
            "sat",
            "total",
            frozenset({"consumer_assumption_violated"}),
            False,
        ),
        Stage1Task(
            "s1-14-policy-6d",
            "synthetic",
            m14,
            "findings",
            10,
            "sat",
            "total",
            frozenset({"divergence"}),
            False,
            revision_raw=m14_weak,
            expected_revision_exit_code=10,
            expected_revision_finding_kinds=frozenset({"divergence"}),
        ),
    )
