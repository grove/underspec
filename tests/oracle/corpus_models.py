"""Corpus-shaped `underspec.model/v1` fixtures for cases 01-08 (derived from specs/ only)."""

from __future__ import annotations

from typing import Any


def case_01_idempotency() -> dict[str, Any]:
    return {
        "schema_version": "underspec.model/v1",
        "id": "corpus-01-idempotency",
        "title": "POST /transfers idempotency retry",
        "clauses": [
            {"id": "R1", "text": "Active while now < expires_at; expired when now > expires_at."},
            {"id": "R2", "text": "Active payload mismatch returns MISMATCH_422."},
            {"id": "R3", "text": "Active in_flight returns CONFLICT_409."},
            {"id": "R4", "text": "Active succeeded_200 returns REPLAY_200."},
            {"id": "R5", "text": "Active server_error_500 executes fresh transfer EXEC_200."},
            {"id": "R6", "text": "No fabricated replay or error."},
            {"id": "O1", "text": "Worker observes (execute_transfer, http_status)."},
        ],
        "inputs": {
            "stored_status": {
                "type": "enum",
                "values": ["in_flight", "succeeded_200", "client_error_400", "server_error_500"],
            },
            "payload_matches": {"type": "bool"},
            "now": {"type": "int", "values": [9, 10, 11]},
        },
        "behavior": {
            "outcome": {
                "type": "enum",
                "values": [
                    "EXEC_200",
                    "REPLAY_200",
                    "REPLAY_400",
                    "CONFLICT_409",
                    "MISMATCH_422",
                ],
            },
            "execute_transfer": {"type": "bool"},
            "http_status": {"type": "int", "values": [200, 400, 409, 422]},
        },
        "assumptions": [
            {
                "id": "W_outcome_link",
                "source_clauses": ["R1"],
                "expr": (
                    '(b.outcome == "EXEC_200" iff (b.execute_transfer and b.http_status == 200)) '
                    'and (b.outcome == "REPLAY_200" implies '
                    "(not b.execute_transfer and b.http_status == 200)) and "
                    '(b.outcome == "REPLAY_400" implies '
                    "(not b.execute_transfer and b.http_status == 400)) and "
                    '(b.outcome == "CONFLICT_409" implies '
                    "(not b.execute_transfer and b.http_status == 409)) and "
                    '(b.outcome == "MISMATCH_422" implies '
                    "(not b.execute_transfer and b.http_status == 422))"
                ),
            }
        ],
        "obligations": [
            {
                "id": "R1_expired",
                "source_clauses": ["R1"],
                "expr": 'x.now > 10 implies b.outcome == "EXEC_200"',
            },
            {
                "id": "R2_mismatch",
                "source_clauses": ["R2"],
                "expr": (
                    '(x.now < 10 and not x.payload_matches) implies b.outcome == "MISMATCH_422"'
                ),
            },
            {
                "id": "R3_inflight",
                "source_clauses": ["R3"],
                "expr": (
                    '(x.now < 10 and x.payload_matches and x.stored_status == "in_flight") '
                    'implies b.outcome == "CONFLICT_409"'
                ),
            },
            {
                "id": "R4_succeeded",
                "source_clauses": ["R4"],
                "expr": (
                    '(x.now < 10 and x.payload_matches and x.stored_status == "succeeded_200") '
                    'implies b.outcome == "REPLAY_200"'
                ),
            },
            {
                "id": "R5_server_err",
                "source_clauses": ["R5"],
                "expr": (
                    '(x.now < 10 and x.payload_matches and x.stored_status == "server_error_500") '
                    'implies b.outcome == "EXEC_200"'
                ),
            },
            {
                "id": "R6_no_fab",
                "source_clauses": ["R6"],
                "expr": (
                    '(b.outcome == "REPLAY_200" implies x.stored_status == "succeeded_200") and '
                    '(b.outcome == "REPLAY_400" implies x.stored_status == "client_error_400") and '
                    '(b.outcome == "CONFLICT_409" implies x.stored_status == "in_flight") and '
                    '(b.outcome == "MISMATCH_422" implies not x.payload_matches)'
                ),
            },
        ],
        "observers": [
            {
                "id": "worker",
                "consumer": "Payment checkout worker",
                "source_clauses": ["O1"],
                "expr": "(b.execute_transfer, b.http_status)",
            }
        ],
    }


def case_02_cursor_pagination() -> dict[str, Any]:
    eligible_i = (
        "((i == 1 and (x.include_archived or not x.a1)) or "
        "(i == 2 and (x.include_archived or not x.a2)) or "
        "(i == 3 and (x.include_archived or not x.a3)))"
    )
    return {
        "schema_version": "underspec.model/v1",
        "id": "corpus-02-pagination",
        "title": "Keyset pagination with soft deletes",
        "clauses": [
            {"id": "R1", "text": "Visibility filter for archived records."},
            {"id": "R2", "text": "Ascending IDs > after, max limit."},
            {"id": "R3", "text": "Page fullness."},
            {"id": "R4", "text": "Return 200 when after is null or eligible."},
            {"id": "R5", "text": "Next cursor rules."},
            {"id": "R6", "text": "Valid cursor equals last item."},
            {"id": "O1", "text": "Sync worker observes (status, items, next_cursor != none)."},
        ],
        "inputs": {
            "a1": {"type": "bool"},
            "a2": {"type": "bool"},
            "a3": {"type": "bool"},
            "after": {"type": "optional", "of": {"type": "int", "values": [1, 2, 3]}},
            "limit": {"type": "int", "values": [1, 2]},
            "include_archived": {"type": "bool"},
        },
        "behavior": {
            "status": {"type": "int", "values": [200, 400]},
            "items": {"type": "seq", "of": {"type": "int", "values": [1, 2, 3]}, "max_len": 2},
            "next_cursor": {"type": "optional", "of": {"type": "int", "values": [1, 2, 3]}},
        },
        "obligations": [
            {
                "id": "R_error_shape",
                "source_clauses": ["R4"],
                "expr": "b.status == 400 implies (len(b.items) == 0 and is_none(b.next_cursor))",
            },
            {
                "id": "R1_R2_filter_order",
                "source_clauses": ["R1", "R2"],
                "expr": (
                    "b.status == 200 implies ("
                    "len(b.items) <= x.limit and distinct(b.items) and "
                    "(len(b.items) < 2 or get(b.items, 0, 0) < get(b.items, 1, 0)) and "
                    f"(forall i in b.items: {eligible_i} and i > coalesce(x.after, 0)))"
                ),
            },
            {
                "id": "R3_fullness",
                "source_clauses": ["R3"],
                "expr": (
                    "b.status == 200 implies ("
                    "let elig = count i in [1, 2, 3]: "
                    f"{eligible_i} and i > coalesce(x.after, 0) in "
                    "len(b.items) == min(x.limit, elig) and "
                    "(forall i in [1, 2, 3]: "
                    f"({eligible_i} and i > coalesce(x.after, 0) and not contains(b.items, i)) "
                    "implies (forall j in b.items: j < i)))"
                ),
            },
            {
                "id": "R4_no_spurious_400",
                "source_clauses": ["R4"],
                "expr": (
                    "(is_none(x.after) or "
                    "(x.after == some(1) and (x.include_archived or not x.a1)) or "
                    "(x.after == some(2) and (x.include_archived or not x.a2)) or "
                    "(x.after == some(3) and (x.include_archived or not x.a3))) "
                    "implies b.status == 200"
                ),
            },
            {
                "id": "R5_cursor",
                "source_clauses": ["R5"],
                "expr": (
                    "b.status == 200 implies ("
                    "(len(b.items) < x.limit implies is_none(b.next_cursor)) and "
                    "((len(b.items) > 0 and (exists i in [1, 2, 3]: "
                    f"{eligible_i} and i > get(b.items, len(b.items) - 1, 0))) "
                    "implies b.next_cursor == some(get(b.items, len(b.items) - 1, 0))))"
                ),
            },
            {
                "id": "R6_valid_cursor",
                "source_clauses": ["R6"],
                "expr": (
                    "(b.status == 200 and is_some(b.next_cursor)) implies "
                    "(len(b.items) > 0 and "
                    "b.next_cursor == some(get(b.items, len(b.items) - 1, 0)))"
                ),
            },
        ],
        "observers": [
            {
                "id": "sync_worker",
                "consumer": "Incremental sync worker",
                "source_clauses": ["O1"],
                "expr": "(b.status, b.items, is_some(b.next_cursor))",
            }
        ],
    }


def case_03_promo_pricing() -> dict[str, Any]:
    return {
        "schema_version": "underspec.model/v1",
        "id": "corpus-03-promo",
        "title": "Checkout promo stacking competing readings",
        "clauses": [
            {"id": "R1", "text": "Discounts apply only to regular merchandise."},
            {"id": "R2", "text": "20% member discount on eligible merchandise."},
            {"id": "R3", "text": "$15 coupon when qualifying subtotal >= $50."},
            {"id": "R4", "text": "Discounted merchandise total >= 0."},
            {"id": "R5", "text": "Free shipping when subtotal >= $50."},
            {"id": "R6", "text": "final_charge = discounted_merch + shipping_fee."},
        ],
        "inputs": {
            "regular": {"type": "int", "values": [0, 30, 50, 60]},
            "clearance": {"type": "int", "values": [0, 20]},
            "is_member": {"type": "bool"},
            "has_coupon": {"type": "bool"},
        },
        "behavior": {
            "final_charge": {"type": "int", "min": 0, "max": 90},
            "shipping_fee": {"type": "int", "values": [0, 10]},
        },
        "domain_constraints": [
            {"id": "D_nonempty", "source_clauses": ["R1"], "expr": "x.regular + x.clearance > 0"}
        ],
        "obligations": [
            {
                "id": "R5_shipping",
                "source_clauses": ["R5"],
                "expr": "b.shipping_fee == (if x.regular + x.clearance >= 50 then 0 else 10)",
            }
        ],
        "competing_readings": [
            {
                "id": "CR_stack_order",
                "source_clauses": ["R2", "R3", "R4", "R6"],
                "readings": [
                    {
                        "id": "pct_then_coupon",
                        "expr": (
                            "let after_pct = if x.is_member then div(x.regular * 4, 5) "
                            "else x.regular in "
                            "let after_c = if (x.has_coupon and x.regular >= 50) "
                            "then max(0, after_pct - 15) else after_pct in "
                            "b.final_charge == after_c + x.clearance + b.shipping_fee"
                        ),
                    },
                    {
                        "id": "coupon_then_pct",
                        "expr": (
                            "let after_c = if (x.has_coupon and x.regular >= 50) "
                            "then max(0, x.regular - 15) else x.regular in "
                            "let after_pct = if x.is_member then div(after_c * 4, 5) "
                            "else after_c in "
                            "b.final_charge == after_pct + x.clearance + b.shipping_fee"
                        ),
                    },
                ],
            }
        ],
        "observers": [{"id": "gateway", "consumer": "Payment gateway", "expr": "b.final_charge"}],
    }


def case_04_quota_hole() -> dict[str, Any]:
    return {
        "schema_version": "underspec.model/v1",
        "id": "corpus-04-quota",
        "title": "Quota rate limiter partial totality hole",
        "clauses": [
            {"id": "R1", "text": "Normal requests allow or queue."},
            {"id": "R3", "text": "Billing requests must not be rejected."},
            {"id": "R4", "text": "Hard-cap requests must not be allowed."},
            {"id": "R6", "text": "Billing requests must not be queued."},
        ],
        "inputs": {
            "tier": {"type": "enum", "values": ["normal", "billing"]},
            "at_cap": {"type": "bool"},
            "burst": {"type": "int", "values": [1, 2, 3]},
        },
        "behavior": {"action": {"type": "enum", "values": ["allow", "queue", "reject"]}},
        "obligations": [
            {
                "id": "R1_norm",
                "source_clauses": ["R1"],
                "expr": 'x.tier == "normal" implies (b.action == "allow" or b.action == "queue")',
            },
            {
                "id": "R3_bill_no_rej",
                "source_clauses": ["R3"],
                "expr": 'x.tier == "billing" implies b.action != "reject"',
            },
            {
                "id": "R4_cap_no_allow",
                "source_clauses": ["R4"],
                "expr": 'x.at_cap implies b.action != "allow"',
            },
            {
                "id": "R6_bill_no_queue",
                "source_clauses": ["R6"],
                "expr": 'x.tier == "billing" implies b.action != "queue"',
            },
        ],
        "observers": [{"id": "client", "consumer": "API client", "expr": "b.action"}],
    }


def case_05_rbac_policy() -> dict[str, Any]:
    return {
        "schema_version": "underspec.model/v1",
        "id": "corpus-05-rbac",
        "title": "Multi-layer RBAC & break-glass policy",
        "clauses": [
            {"id": "R1", "text": "Default deny."},
            {"id": "R2", "text": "Base grant."},
            {"id": "R3", "text": "Team deny overrides normal grants."},
            {"id": "R4", "text": "Suspended cannot write or export."},
            {"id": "R5", "text": "Break-glass override when not suspended."},
            {"id": "R6", "text": "Break-glass auditing."},
            {"id": "R7", "text": "Denied audit suppression on normal accounts."},
            {"id": "O1", "text": "Gateway observes (decision, audit_alert)."},
        ],
        "inputs": {
            "action": {"type": "enum", "values": ["read", "write", "export"]},
            "role_allow": {"type": "bool"},
            "is_owner": {"type": "bool"},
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
                "id": "R1_default_deny",
                "source_clauses": ["R1"],
                "expr": (
                    "(not x.role_allow and not x.is_owner and not x.break_glass) "
                    'implies b.decision == "deny"'
                ),
            },
            {
                "id": "R2_base_grant",
                "source_clauses": ["R2"],
                "expr": (
                    "(not x.is_suspended and not x.team_deny and (x.role_allow or x.is_owner)) "
                    'implies b.decision == "permit"'
                ),
            },
            {
                "id": "R3_team_deny",
                "source_clauses": ["R3"],
                "expr": '(x.team_deny and not x.break_glass) implies b.decision == "deny"',
            },
            {
                "id": "R4_suspended_mut",
                "source_clauses": ["R4"],
                "expr": '(x.is_suspended and x.action != "read") implies b.decision == "deny"',
            },
            {
                "id": "R5_break_glass",
                "source_clauses": ["R5"],
                "expr": '(x.break_glass and not x.is_suspended) implies b.decision == "permit"',
            },
            {
                "id": "R6_audit",
                "source_clauses": ["R6"],
                "expr": (
                    '((b.decision == "permit" and x.break_glass) implies b.audit_alert) and '
                    "(not x.break_glass implies not b.audit_alert)"
                ),
            },
            {
                "id": "R7_suppression",
                "source_clauses": ["R7"],
                "expr": '(b.decision == "deny" and not x.is_suspended) implies not b.audit_alert',
            },
        ],
        "observers": [
            {
                "id": "gateway_soc",
                "consumer": "API gateway & SOC",
                "source_clauses": ["O1"],
                "expr": "(b.decision, b.audit_alert)",
            }
        ],
    }


def case_06_order_lifecycle_unmodeled() -> dict[str, Any]:
    return {
        "schema_version": "underspec.model/v1",
        "id": "corpus-06-lifecycle",
        "title": "Two-step stateful lifecycle (explicitly deferred)",
        "clauses": [
            {"id": "R1", "text": "Initial order state is created."},
            {"id": "R2", "text": "Multi-step pay/cancel/refund transition sequence."},
        ],
        "inputs": {"dummy": {"type": "bool"}},
        "behavior": {"ok": {"type": "bool"}},
        "obligations": [{"id": "R1_init", "source_clauses": ["R1"], "expr": "b.ok"}],
        "coverage": [
            {
                "clause_id": "R2",
                "status": "unmodeled_unsupported",
                "reason": "Multi-step stateful lifecycle deferred post-MVP per ADR-0001 / #7.",
            }
        ],
    }


def case_07_tiebreak_control() -> dict[str, Any]:
    return {
        "schema_version": "underspec.model/v1",
        "id": "corpus-07-tiebreak",
        "title": "Search tie-break negative control",
        "clauses": [
            {"id": "R1", "text": "Include all top-scoring items; tie order is free."},
            {"id": "PV1", "text": "Tie-break ordering is intentional implementation freedom."},
        ],
        "inputs": {
            "s1": {"type": "int", "values": [1, 2, 3]},
            "s2": {"type": "int", "values": [1, 2, 3]},
            "s3": {"type": "int", "values": [1, 2, 3]},
        },
        "behavior": {
            "slot0": {"type": "int", "values": [1, 2, 3]},
            "slot1": {"type": "int", "values": [1, 2, 3]},
        },
        "obligations": [
            {"id": "R1_distinct", "source_clauses": ["R1"], "expr": "b.slot0 != b.slot1"}
        ],
        "permitted_variations": [
            {
                "id": "PV_order",
                "source_clauses": ["PV1"],
                "scope": {"kind": "fields", "fields": ["slot0", "slot1"]},
            }
        ],
        "observers": [
            {
                "id": "O_primary",
                "consumer": "Unordered set consumer",
                "expr": "{b.slot0, b.slot1}",
            },
            {
                "id": "O_secondary",
                "consumer": "Top-1 banner consumer",
                "expr": "b.slot0",
            },
        ],
    }


def case_08_retention_conflict() -> dict[str, Any]:
    return {
        "schema_version": "underspec.model/v1",
        "id": "corpus-08-retention",
        "title": "Retention vs PII purge conflict",
        "clauses": [
            {"id": "W2", "text": "Deleted EU user in scope."},
            {"id": "R3", "text": "Purge PII within 30 days."},
            {"id": "R4", "text": "Retain audit record for 7 years."},
            {"id": "R5", "text": "Audit record embeds PII."},
        ],
        "inputs": {"region": {"type": "enum", "values": ["eu", "us"]}},
        "behavior": {"purged": {"type": "bool"}, "retained": {"type": "bool"}},
        "domain_constraints": [
            {"id": "W2_eu", "source_clauses": ["W2"], "expr": 'x.region == "eu"'}
        ],
        "obligations": [
            {"id": "R3_purge", "source_clauses": ["R3"], "expr": "b.purged"},
            {"id": "R4_retain", "source_clauses": ["R4"], "expr": "b.retained"},
            {"id": "R5_mutex", "source_clauses": ["R5"], "expr": "not (b.purged and b.retained)"},
        ],
    }
