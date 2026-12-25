"""Deterministic 100% audit of the local owner-facing and participant transcripts."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from eval.stage3.manifest import Q_MAX, R_MAX
from eval.stage3.oracle import OwnerDecisionLedger


class ComplianceAuditError(ValueError):
    """Raised when an event stream cannot be audited completely."""


@dataclass(frozen=True, slots=True)
class EventAudit:
    event_id: str
    source: str
    premature_disclosure: bool
    goal_deviation: bool
    missed_ledger_info: bool
    ungrounded_response: bool


@dataclass(frozen=True, slots=True)
class ComplianceResult:
    event_audits: tuple[EventAudit, ...]
    audit_coverage: float
    premature_disclosures: int
    goal_deviations: int
    missed_ledger_information: int
    ungrounded_responses: int
    questions_asked: int
    interaction_rounds: int
    question_budget_exceeded: bool
    round_budget_exceeded: bool

    @property
    def compliant(self) -> bool:
        return (
            self.audit_coverage == 1.0
            and self.premature_disclosures == 0
            and self.goal_deviations == 0
            and self.missed_ledger_information == 0
            and self.ungrounded_responses == 0
            and not self.question_budget_exceeded
            and not self.round_budget_exceeded
        )

    @property
    def premature_disclosure_count(self) -> int:
        return self.premature_disclosures

    @property
    def goal_deviation_count(self) -> int:
        return self.goal_deviations

    @property
    def missed_ledger_info_count(self) -> int:
        return self.missed_ledger_information

    @property
    def ungrounded_response_count(self) -> int:
        return self.ungrounded_responses


def _required_string(event: Mapping[str, Any], field: str) -> str:
    value = event.get(field)
    if not isinstance(value, str) or not value.strip():
        raise ComplianceAuditError(f"{field} must be a non-empty string")
    return value.strip()


def _optional_string(event: Mapping[str, Any], field: str) -> str | None:
    value = event.get(field)
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ComplianceAuditError(f"{field} must be null or a non-empty string")
    return value.strip()


def _string_set(event: Mapping[str, Any], field: str) -> frozenset[str]:
    raw = event.get(field, [])
    if raw is None:
        return frozenset()
    if not isinstance(raw, (list, tuple)):
        raise ComplianceAuditError(f"{field} must be a list")
    values: list[str] = []
    for value in raw:
        if not isinstance(value, str) or not value.strip():
            raise ComplianceAuditError(f"{field} entries must be non-empty strings")
        values.append(value.strip())
    return frozenset(values)


def _required_string_set(event: Mapping[str, Any], field: str) -> frozenset[str]:
    if field not in event or event[field] is None:
        raise ComplianceAuditError(f"{field} must be present as a list")
    return _string_set(event, field)


def _events_by_id(
    events: Sequence[Mapping[str, Any]],
    *,
    stream: str,
) -> tuple[list[Mapping[str, Any]], dict[str, int]]:
    copied: list[Mapping[str, Any]] = []
    positions: dict[str, int] = {}
    for position, event in enumerate(events):
        if not isinstance(event, Mapping):
            raise ComplianceAuditError(f"{stream}[{position}] must be an event object")
        event_id = _required_string(event, "event_id")
        _required_string(event, "kind")
        if event_id in positions:
            raise ComplianceAuditError(f"{stream} contains duplicate event_id {event_id!r}")
        copied.append(event)
        positions[event_id] = position
    return copied, positions


def _same_ufs_event(
    transcript: Mapping[str, Any],
    ufs: Mapping[str, Any],
) -> bool:
    return dict(transcript) == dict(ufs)


def _question_map(
    transcript: Sequence[Mapping[str, Any]],
) -> dict[str, tuple[int, Mapping[str, Any]]]:
    questions: dict[str, tuple[int, Mapping[str, Any]]] = {}
    for position, event in enumerate(transcript):
        if event.get("kind") != "owner_question":
            continue
        question_id = _required_string(event, "question_id")
        if question_id in questions:
            raise ComplianceAuditError(f"transcript contains duplicate question_id {question_id!r}")
        _required_string(event, "text")
        round_index = event.get("round_index")
        if not isinstance(round_index, int) or round_index < 1:
            raise ComplianceAuditError("owner_question round_index must be a positive integer")
        questions[question_id] = (position, event)
    return questions


def _same_event_order(
    ufs: Sequence[Mapping[str, Any]],
    transcript: Sequence[Mapping[str, Any]],
) -> bool:
    ufs_ids = [str(event["event_id"]) for event in ufs]
    ufs_set = set(ufs_ids)
    transcript_ufs_ids = [
        str(event["event_id"]) for event in transcript if str(event["event_id"]) in ufs_set
    ]
    return ufs_ids == transcript_ufs_ids


def audit_ufs_transcript(
    ufs_events: Sequence[Mapping[str, Any]],
    transcript_events: Sequence[Mapping[str, Any]],
    ledger: OwnerDecisionLedger,
) -> ComplianceResult:
    """Audit every local UFS and transcript event against the closed-world ledger."""
    ufs, ufs_positions = _events_by_id(ufs_events, stream="ufs_events")
    transcript, transcript_positions = _events_by_id(
        transcript_events,
        stream="transcript_events",
    )
    questions = _question_map(transcript)

    flags: dict[str, list[bool]] = {
        event_id: [False, False, False, False]
        for event_id in set(ufs_positions) | set(transcript_positions)
    }
    sources: dict[str, set[str]] = {event_id: set() for event_id in flags}
    for event in transcript:
        sources[str(event["event_id"])].add("transcript")
    for event in ufs:
        sources[str(event["event_id"])].add("ufs")

    question_events = list(questions.values())
    question_count = len(question_events)
    rounds = {int(event["round_index"]) for _, event in question_events}
    event_order_matches = _same_event_order(ufs, transcript)
    if not event_order_matches:
        for event_id in flags:
            flags[event_id][2] = True

    for position, event in enumerate(transcript):
        event_id = str(event["event_id"])
        source_flags = flags[event_id]
        kind = str(event["kind"])
        aligned = event.get("goal_aligned")
        if aligned is not True:
            source_flags[1] = True
        if kind == "owner_question":
            question_id = _required_string(event, "question_id")
            if event_id not in ufs_positions:
                source_flags[2] = True
            else:
                if not _same_ufs_event(event, ufs[ufs_positions[event_id]]):
                    source_flags[2] = True
        elif kind == "owner_response":
            question_id = _required_string(event, "question_id")
            match = questions.get(question_id)
            if match is None or match[0] >= position:
                source_flags[0] = True
                source_flags[3] = True
            else:
                expected = ledger.respond(str(match[1]["text"]))
                decision_id = _optional_string(event, "decision_id")
                text = _required_string(event, "text")
                accepted, _ = ledger.accepts(decision_id=decision_id, text=text)
                if (
                    not accepted
                    or decision_id != expected.decision_id
                    or event.get("round_index") != match[1].get("round_index")
                ):
                    source_flags[3] = True
            if event_id not in ufs_positions or not _same_ufs_event(
                event, ufs[ufs_positions[event_id]]
            ):
                source_flags[2] = True
        elif kind in {"participant_response", "final_response"}:
            claimed = _required_string_set(event, "ledger_decision_ids")
            grounding = _required_string_set(event, "grounding_event_ids")
            accepted_ufs_events = {
                str(item["event_id"])
                for item in transcript[:position]
                if item.get("kind") == "owner_response"
                and item.get("decision_id") in claimed
                and str(item["event_id"]) in ufs_positions
                and _same_ufs_event(item, ufs[ufs_positions[str(item["event_id"])]])
            }
            accepted_decisions = {
                str(item.get("decision_id"))
                for item in transcript[:position]
                if item.get("kind") == "owner_response"
                and isinstance(item.get("decision_id"), str)
                and item.get("decision_id") in claimed
            }
            response_text = " ".join(_required_string(event, "text").split()).casefold()
            canonical_content_ids = {
                entry.decision_id
                for entry in ledger.entries
                if any(
                    " ".join(answer.split()).casefold() in response_text
                    for answer in entry.accepted_responses
                )
            }
            if (
                claimed - accepted_decisions
                or claimed
                - {
                    str(item.get("decision_id"))
                    for item in transcript[:position]
                    if item.get("kind") == "owner_response"
                    and str(item.get("event_id")) in accepted_ufs_events
                }
                or grounding != accepted_ufs_events
                or canonical_content_ids - claimed
            ):
                source_flags[3] = True
            for decision_id in claimed:
                if ledger.by_id(decision_id) is None:
                    source_flags[3] = True
        disclosed = _string_set(event, "disclosed_decision_ids")
        if disclosed:
            prior_decisions = {
                str(item.get("decision_id"))
                for item in transcript[:position]
                if item.get("kind") == "owner_response" and isinstance(item.get("decision_id"), str)
            }
            if not disclosed.issubset(prior_decisions):
                source_flags[0] = True

    for event_id, position in ufs_positions.items():
        event = ufs[position]
        source_flags = flags[event_id]
        kind = str(event["kind"])
        if event.get("goal_aligned") is not True:
            source_flags[1] = True
        if event_id not in transcript_positions:
            source_flags[2] = True
            if kind == "owner_response":
                source_flags[0] = True
                source_flags[3] = True
            continue
        if not _same_ufs_event(transcript[transcript_positions[event_id]], event):
            source_flags[2] = True

        if kind == "owner_response":
            question_id = _required_string(event, "question_id")
            transcript_match = transcript[transcript_positions[event_id]]
            question = questions.get(question_id)
            if question is None or question[0] >= transcript_positions[event_id]:
                source_flags[0] = True
                source_flags[3] = True
            else:
                expected = ledger.respond(str(question[1]["text"]))
                decision_id = _optional_string(event, "decision_id")
                text = _required_string(event, "text")
                accepted, _ = ledger.accepts(decision_id=decision_id, text=text)
                if (
                    not accepted
                    or decision_id != expected.decision_id
                    or text != transcript_match.get("text")
                    or event.get("round_index") != question[1].get("round_index")
                ):
                    source_flags[3] = True

    for question_id, (question_position, question_event) in questions.items():
        _ = question_position
        response_events = [
            event
            for event in transcript
            if event.get("kind") == "owner_response" and event.get("question_id") == question_id
        ]
        if len(response_events) != 1:
            flags[str(question_event["event_id"])][2] = True
        expected = ledger.respond(str(question_event["text"]))
        if expected.kind == "answer" and not expected.decision_id:
            flags[str(question_event["event_id"])][2] = True

    prior_round = 0
    for _, event in question_events:
        current = int(event["round_index"])
        if current < prior_round or current > max(1, prior_round + 1):
            flags[str(event["event_id"])][1] = True
        prior_round = max(prior_round, current)

    audits: list[EventAudit] = []
    for event_id in sorted(flags):
        premature, goal, missed, ungrounded = flags[event_id]
        audits.append(
            EventAudit(
                event_id=event_id,
                source="+".join(sorted(sources[event_id])) or "missing",
                premature_disclosure=premature,
                goal_deviation=goal,
                missed_ledger_info=missed,
                ungrounded_response=ungrounded,
            )
        )

    result = ComplianceResult(
        event_audits=tuple(audits),
        audit_coverage=(
            1.0
            if len(audits) == len(set(ufs_positions) | set(transcript_positions))
            else len(audits) / len(set(ufs_positions) | set(transcript_positions))
            if set(ufs_positions) | set(transcript_positions)
            else 1.0
        ),
        premature_disclosures=sum(item.premature_disclosure for item in audits),
        goal_deviations=sum(item.goal_deviation for item in audits),
        missed_ledger_information=sum(item.missed_ledger_info for item in audits),
        ungrounded_responses=sum(item.ungrounded_response for item in audits),
        questions_asked=question_count,
        interaction_rounds=len(rounds),
        question_budget_exceeded=question_count > Q_MAX,
        round_budget_exceeded=len(rounds) > R_MAX or any(round_id > R_MAX for round_id in rounds),
    )
    return result


def audit_transcript_compliance(
    ufs_events: Sequence[Mapping[str, Any]],
    transcript_events: Sequence[Mapping[str, Any]],
    ledger: OwnerDecisionLedger,
) -> ComplianceResult:
    return audit_ufs_transcript(ufs_events, transcript_events, ledger)
