"""Anonymized uniform Markdown renderer for blinded two-reviewer Stage 2 grading."""

from __future__ import annotations

import random
import re
from dataclasses import dataclass

_REDACT_PATTERNS = (
    re.compile(r"\bA4-(?:Baseline|Underspec)\b"),
    re.compile(r"\bA[0-4]\b"),
    re.compile(
        r"(?<!\.)\bunderspec(?:\s+(?:validate|check|recheck|replay|inspect|refute|compare))?\b",
        re.IGNORECASE,
    ),
    re.compile(r"\bz3-solver\b", re.IGNORECASE),
    re.compile(r"\bSKILL\.md\b", re.IGNORECASE),
    re.compile(r"\.underspec/[^\s`'\"]+"),
    re.compile(r"(?<![\w.-])(?:\.{0,2}/)?(?:[\w.-]+/)+[\w.-]+\.[A-Za-z0-9]+"),
    re.compile(r"\btrust_gate\.md\b", re.IGNORECASE),
    re.compile(r"\bbundle\.json\b", re.IGNORECASE),
    re.compile(r"\bexit(?:\s+code)?\s+(?:0|10|20|2|1)\b", re.IGNORECASE),
)


@dataclass(frozen=True, slots=True)
class RawTrialReport:
    trial_uid: str
    task_id: str
    arm: str
    questions: tuple[str, ...]
    evidence_summary: str
    abstained: bool = False
    declared_scope: str = ""
    authority_class: str = ""
    fresh_promotion: str = ""
    replay_status: str = ""
    unknown_state: str = ""


@dataclass(frozen=True, slots=True)
class BlindedReport:
    blind_id: str
    task_id: str
    markdown: str


def _redact(text: str) -> str:
    out = text
    for pat in _REDACT_PATTERNS:
        out = pat.sub("[REDACTED]", out)
    return out


def render_blinded_bundle(
    reports: list[RawTrialReport], *, seed: int = 0
) -> tuple[list[BlindedReport], dict[str, str]]:
    """Shuffle, redact arm/tool fingerprints, and render uniform Markdown review cards."""
    ordered = list(reports)
    rng = random.Random(seed)
    rng.shuffle(ordered)

    blinded: list[BlindedReport] = []
    unblinding_key: dict[str, str] = {}
    for idx, rep in enumerate(ordered, start=1):
        bid = f"R{idx:03d}"
        unblinding_key[bid] = rep.trial_uid
        top3 = rep.questions[:3]
        lines = [
            f"# Review Submission `{bid}` (Task `{rep.task_id}`)",
            "",
            f"- **Abstained:** `{'yes' if rep.abstained else 'no'}`",
            f"- **Surfaced questions (top 3 cap):** {len(top3)}",
            f"- **Declared scope:** {_redact(rep.declared_scope) or 'not supplied'}",
            f"- **Authority class:** {_redact(rep.authority_class) or 'not supplied'}",
            f"- **Fresh promotion:** {_redact(rep.fresh_promotion) or 'not supplied'}",
            f"- **Replay status:** {_redact(rep.replay_status) or 'not supplied'}",
            f"- **UNKNOWN state:** {_redact(rep.unknown_state) or 'not supplied'}",
            "",
            "## Prioritized Questions",
            "",
        ]
        if top3:
            for qidx, q in enumerate(top3, start=1):
                lines.append(f"{qidx}. {_redact(q)}")
        else:
            lines.append("_No questions surfaced._")
        lines.extend(
            [
                "",
                "## Supporting Evidence Summary",
                "",
                _redact(rep.evidence_summary),
                "",
            ]
        )
        blinded.append(BlindedReport(blind_id=bid, task_id=rep.task_id, markdown="\n".join(lines)))
    return blinded, unblinding_key
