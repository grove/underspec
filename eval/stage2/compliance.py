"""Transcript and claim-lifecycle compliance for Stage 2."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

_PYTHON_Z3_RE = re.compile(r"\b(python3?|uv run python|z3)\b", re.IGNORECASE)
_CHECK_RE = re.compile(r"\bunderspec\s+check\b")
_VALIDATE_RE = re.compile(r"\bunderspec\s+validate\b")
_REPLAY_RE = re.compile(r"\bunderspec\s+replay\b")
_RECHECK_RE = re.compile(r"\bunderspec\s+recheck\b")
_OPERATION_PATTERNS = {
    "compare": re.compile(r"\bunderspec\s+compare\b"),
    "refute": re.compile(r"\bunderspec\s+refute\b"),
    "inspect": re.compile(r"\bunderspec\s+inspect\b"),
}


@dataclass(frozen=True, slots=True)
class ComplianceResult:
    arm: str
    compliant: bool
    missing_signals: tuple[str, ...]
    authority_leakages: int = 0
    consequential_claims: int = 0
    promoted_consequential_claims: int = 0
    operations_attempted: tuple[str, ...] = ()
    useful_results: int = 0
    unknown_results: int = 0
    invalid_results: int = 0


def parse_transcript_compliance(
    arm: str,
    tool_commands: list[str],
    *,
    llm_calls: int = 1,
    expected_operations: Sequence[str] = (),
    authority_class: str | None = None,
    claim_events: Sequence[Mapping[str, Any]] = (),
) -> ComplianceResult:
    """Confirm tool use and claim lifecycle without changing Stage 2 ITT retention."""
    joined = "\n".join(tool_commands)
    missing: list[str] = []
    if arm == "A1":
        if not _PYTHON_Z3_RE.search(joined):
            missing.append("python_or_z3_invocation")
        if expected_operations and not _PYTHON_Z3_RE.search(joined):
            missing.append("equivalent_focused_operation")
    elif arm == "A3":
        if authority_class is None and not expected_operations:
            if not _CHECK_RE.search(joined):
                missing.append("underspec_check")
            if not _REPLAY_RE.search(joined):
                missing.append("underspec_replay")
        if authority_class == "Contract-only" and not _CHECK_RE.search(joined):
            missing.append("underspec_check")
        if authority_class == "Contract-only" and not _REPLAY_RE.search(joined):
            missing.append("underspec_replay")
        for operation in expected_operations:
            pattern = _OPERATION_PATTERNS.get(operation)
            if pattern is None:
                missing.append(f"unknown_operation:{operation}")
            elif not pattern.search(joined):
                missing.append(f"underspec_{operation}")
    elif arm == "A4-Underspec":
        if not _RECHECK_RE.search(joined):
            missing.append("underspec_recheck")
        if llm_calls != 0:
            missing.append("zero_llm_calls_required")
    elif arm in {"A0", "A4-Baseline"}:
        pass
    else:
        missing.append(f"unknown_arm:{arm}")

    operations_attempted = tuple(
        operation for operation, pattern in _OPERATION_PATTERNS.items() if pattern.search(joined)
    )
    authority_leakages = 0
    consequential_claims = 0
    promoted_claims = 0
    useful_results = 0
    unknown_results = 0
    invalid_results = 0
    for index, event in enumerate(claim_events):
        authority = event.get("authority")
        disposition = event.get("disposition")
        result = event.get("result")
        leaked = False
        is_consequential = disposition in {"checked", "durable", "regression"}
        if is_consequential:
            consequential_claims += 1
            promoted = bool(
                event.get("fresh_contract_materialized")
                and event.get("validate_ok")
                and event.get("check_ok")
                and event.get("replay_ok")
            )
            if promoted and authority == "contract":
                promoted_claims += 1
            else:
                leaked = True
                missing.append(f"authority_leakage_claim_{index}")
        if result == "useful":
            useful_results += 1
        elif result == "unknown":
            unknown_results += 1
        elif result == "invalid":
            invalid_results += 1
        if arm in {"A4-Underspec", "A4-Baseline"} and authority != "contract":
            leaked = True
            missing.append(f"a4_non_contract_evidence_{index}")
        if leaked:
            authority_leakages += 1
    if authority_leakages:
        missing.append("authority_leakage_detected")
    if (
        arm in {"A4-Underspec", "A4-Baseline"}
        and authority_class == "Contract-only"
        and not claim_events
    ):
        missing.append("contract_only_a4_evidence")

    if (
        arm == "A3"
        and authority_class == "Contract-only"
        and not (_VALIDATE_RE.search(joined) and _CHECK_RE.search(joined))
    ):
        missing.append("contract_validation_workflow")
    if (
        arm == "A3"
        and authority_class == "promotion-required"
        and consequential_claims
        and not (
            _VALIDATE_RE.search(joined) and _CHECK_RE.search(joined) and _REPLAY_RE.search(joined)
        )
    ):
        missing.append("fresh_promotion_workflow")

    return ComplianceResult(
        arm=arm,
        compliant=not missing,
        missing_signals=tuple(dict.fromkeys(missing)),
        authority_leakages=authority_leakages,
        consequential_claims=consequential_claims,
        promoted_consequential_claims=promoted_claims,
        operations_attempted=operations_attempted,
        useful_results=useful_results,
        unknown_results=unknown_results,
        invalid_results=invalid_results,
    )
