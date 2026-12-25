"""Transcript compliance parser for ITT vs per-protocol reporting (ADR-0006)."""

from __future__ import annotations

import re
from dataclasses import dataclass

_PYTHON_Z3_RE = re.compile(r"\b(python3?|uv run python|z3)\b", re.IGNORECASE)
_CHECK_RE = re.compile(r"\bunderspec\s+check\b")
_REPLAY_RE = re.compile(r"\bunderspec\s+replay\b")
_RECHECK_RE = re.compile(r"\bunderspec\s+recheck\b")


@dataclass(frozen=True, slots=True)
class ComplianceResult:
    arm: str
    compliant: bool
    missing_signals: tuple[str, ...]


def parse_transcript_compliance(
    arm: str,
    tool_commands: list[str],
    *,
    llm_calls: int = 1,
) -> ComplianceResult:
    """Confirm each trial actually invoked its arm's required tools."""
    joined = "\n".join(tool_commands)
    missing: list[str] = []
    if arm == "A1":
        if not _PYTHON_Z3_RE.search(joined):
            missing.append("python_or_z3_invocation")
    elif arm == "A3":
        if not _CHECK_RE.search(joined):
            missing.append("underspec_check")
        if not _REPLAY_RE.search(joined):
            missing.append("underspec_replay")
    elif arm == "A4-Underspec":
        if not _RECHECK_RE.search(joined):
            missing.append("underspec_recheck")
        if llm_calls != 0:
            missing.append("zero_llm_calls_required")
    elif arm in {"A0", "A4-Baseline"}:
        pass
    else:
        missing.append(f"unknown_arm:{arm}")
    return ComplianceResult(arm=arm, compliant=not missing, missing_signals=tuple(missing))
