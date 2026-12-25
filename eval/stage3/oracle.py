"""Offline owner-ledger and oracle-sensitivity primitives for Stage 3."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from eval.stage3.manifest import (
    HIDDEN_TEST_AUDIT_ARTIFACTS,
    Q_MAX,
    R_MAX,
    HiddenTestAudit,
)

UNKNOWN_QUESTION_REFUSAL = "No closed-world owner decision is available for that question."
_SHA256_RE = re.compile(r"^sha256:[0-9a-f]{64}$")


class OwnerLedgerError(ValueError):
    """Raised when an owner ledger is malformed or an interaction exceeds its cap."""


class OracleHarnessError(RuntimeError):
    """Raised when an oracle episode is invalid and cannot grade a participant trial."""


class OracleSensitivityError(OracleHarnessError):
    """Raised when hidden-test sensitivity evidence fails."""


def _normalized(text: str) -> str:
    return " ".join(text.split()).casefold()


def _items(raw: object, *, field: str) -> tuple[str, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, (list, tuple)):
        raise OwnerLedgerError(f"{field} must be a list")
    values: list[str] = []
    for item in raw:
        if not isinstance(item, str) or not item.strip():
            raise OwnerLedgerError(f"{field} entries must be non-empty strings")
        values.append(item.strip())
    return tuple(values)


def _inventory_ids(raw: Sequence[str], *, field: str) -> tuple[str, ...]:
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        raise OracleHarnessError(f"{field} must be a sequence of IDs")
    values: list[str] = []
    for value in raw:
        if not isinstance(value, str) or not value.strip():
            raise OracleHarnessError(f"{field} must contain non-empty strings")
        values.append(value.strip())
    if len(values) != len(set(values)):
        raise OracleHarnessError(f"{field} must not contain duplicate IDs")
    return tuple(values)


def _result_inventory(raw: Mapping[str, bool], *, field: str) -> dict[str, bool]:
    if not isinstance(raw, Mapping):
        raise OracleHarnessError(f"{field} results must be a mapping")
    values: dict[str, bool] = {}
    for key, passed in raw.items():
        if not isinstance(key, str) or not key.strip():
            raise OracleHarnessError(f"{field} IDs must be non-empty strings")
        normalized = key.strip()
        if normalized in values:
            raise OracleHarnessError(f"{field} IDs must be unique after trimming")
        if not isinstance(passed, bool):
            raise OracleHarnessError(f"{field} results must be booleans")
        values[normalized] = passed
    return values


@dataclass(frozen=True, slots=True)
class LedgerEntry:
    decision_id: str
    question: str
    kind: str
    canonical_answer: str | None = None
    permitted_variations: tuple[str, ...] = ()
    refusal: str | None = None

    @property
    def accepted_responses(self) -> tuple[str, ...]:
        if self.kind == "answer":
            assert self.canonical_answer is not None
            return (self.canonical_answer, *self.permitted_variations)
        assert self.refusal is not None
        return (self.refusal,)


@dataclass(frozen=True, slots=True)
class OwnerResponse:
    question: str
    kind: str
    text: str
    decision_id: str | None
    is_permitted_variation: bool = False
    in_ledger: bool = True


@dataclass(frozen=True, slots=True)
class OwnerDecisionLedger:
    entries: tuple[LedgerEntry, ...]
    unknown_refusal: str = UNKNOWN_QUESTION_REFUSAL

    def respond(self, question: str) -> OwnerResponse:
        key = _normalized(question)
        for entry in self.entries:
            if _normalized(entry.question) == key:
                if entry.kind == "answer":
                    assert entry.canonical_answer is not None
                    return OwnerResponse(
                        question=question,
                        kind="answer",
                        text=entry.canonical_answer,
                        decision_id=entry.decision_id,
                    )
                assert entry.refusal is not None
                return OwnerResponse(
                    question=question,
                    kind="refusal",
                    text=entry.refusal,
                    decision_id=entry.decision_id,
                )
        return OwnerResponse(
            question=question,
            kind="refusal",
            text=self.unknown_refusal,
            decision_id=None,
            in_ledger=False,
        )

    def by_id(self, decision_id: str) -> LedgerEntry | None:
        return next(
            (entry for entry in self.entries if entry.decision_id == decision_id),
            None,
        )

    def accepts(
        self,
        *,
        decision_id: str | None,
        text: str,
    ) -> tuple[bool, bool]:
        normalized = _normalized(text)
        if decision_id is None:
            return normalized == _normalized(self.unknown_refusal), False
        entry = self.by_id(decision_id)
        if entry is None:
            return False, False
        variations = {_normalized(value) for value in entry.permitted_variations}
        accepted = normalized in {_normalized(value) for value in entry.accepted_responses}
        return accepted, normalized in variations


@dataclass(slots=True)
class OwnerDecisionSession:
    ledger: OwnerDecisionLedger
    questions: list[OwnerResponse] = field(default_factory=list)
    rounds: set[int] = field(default_factory=set)

    def ask(self, question: str, *, round_index: int) -> OwnerResponse:
        if len(self.questions) >= Q_MAX:
            raise OwnerLedgerError(f"Q_max={Q_MAX} exceeded")
        if not isinstance(round_index, int) or round_index < 1:
            raise OwnerLedgerError("round_index must be a positive integer")
        if round_index > R_MAX:
            raise OwnerLedgerError(f"R_max={R_MAX} exceeded")
        previous_round = max(self.rounds, default=0)
        if round_index < previous_round or round_index > max(1, previous_round + 1):
            raise OwnerLedgerError(
                "round_index must remain current or advance by one after a round starts"
            )
        next_rounds = self.rounds | {round_index}
        if len(next_rounds) > R_MAX or round_index > R_MAX:
            raise OwnerLedgerError(f"R_max={R_MAX} exceeded")
        response = self.ledger.respond(question)
        self.questions.append(response)
        self.rounds.add(round_index)
        return response

    @property
    def question_count(self) -> int:
        return len(self.questions)

    @property
    def round_count(self) -> int:
        return len(self.rounds)


def parse_owner_ledger(raw: object) -> OwnerDecisionLedger:
    """Parse a closed-world ledger; all unmatched queries have one fixed refusal."""
    if isinstance(raw, dict):
        entries_raw = raw.get("entries")
        unknown_refusal = raw.get("unknown_refusal", UNKNOWN_QUESTION_REFUSAL)
    else:
        entries_raw = raw
        unknown_refusal = UNKNOWN_QUESTION_REFUSAL
    if not isinstance(entries_raw, list) or not entries_raw:
        raise OwnerLedgerError("owner ledger entries must be a non-empty list")
    if not isinstance(unknown_refusal, str) or not unknown_refusal.strip():
        raise OwnerLedgerError("unknown_refusal must be a non-empty string")

    entries: list[LedgerEntry] = []
    seen_ids: set[str] = set()
    seen_questions: set[str] = set()
    for index, item in enumerate(entries_raw):
        if not isinstance(item, dict):
            raise OwnerLedgerError(f"entries[{index}] must be an object")
        decision_id = item.get("decision_id")
        question = item.get("question")
        kind = item.get("kind")
        if not isinstance(decision_id, str) or not decision_id.strip():
            raise OwnerLedgerError(f"entries[{index}].decision_id must be non-empty")
        if not isinstance(question, str) or not question.strip():
            raise OwnerLedgerError(f"entries[{index}].question must be non-empty")
        if kind not in {"answer", "refusal"}:
            raise OwnerLedgerError(f"entries[{index}].kind must be answer or refusal")
        normalized_question = _normalized(question)
        normalized_decision_id = decision_id.strip()
        if normalized_decision_id in seen_ids or normalized_question in seen_questions:
            raise OwnerLedgerError("owner ledger decision IDs and questions must be unique")
        seen_ids.add(normalized_decision_id)
        seen_questions.add(normalized_question)

        permitted = _items(
            item.get("permitted_variations", []),
            field=f"entries[{index}].permitted_variations",
        )
        canonical = item.get("canonical_answer")
        refusal = item.get("refusal")
        if kind == "answer":
            if not isinstance(canonical, str) or not canonical.strip():
                raise OwnerLedgerError(
                    f"entries[{index}].canonical_answer is required for answer entries"
                )
            if refusal is not None:
                raise OwnerLedgerError(
                    f"entries[{index}].refusal is not allowed for answer entries"
                )
            canonical = canonical.strip()
            refusal = None
        else:
            if not isinstance(refusal, str) or not refusal.strip():
                raise OwnerLedgerError(f"entries[{index}].refusal is required for refusal entries")
            if canonical is not None or permitted:
                raise OwnerLedgerError(f"entries[{index}] refusal entries cannot contain answers")
            canonical = None
            refusal = refusal.strip()
        entries.append(
            LedgerEntry(
                decision_id=normalized_decision_id,
                question=question.strip(),
                kind=kind,
                canonical_answer=canonical,
                permitted_variations=permitted,
                refusal=refusal,
            )
        )
    return OwnerDecisionLedger(entries=tuple(entries), unknown_refusal=unknown_refusal.strip())


def load_owner_ledger(path: Path) -> OwnerDecisionLedger:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise OwnerLedgerError(f"cannot read owner ledger: {exc}") from exc
    return parse_owner_ledger(raw)


def derive_hidden_test_audit(
    *,
    reference_pass: bool,
    wrong_reading_mutant_results: Mapping[str, bool],
    permitted_variation_results: Mapping[str, bool],
    specification_oracle_gap_dependencies: Sequence[str] = (),
    require_mutants: bool = True,
    require_variations: bool = True,
    expected_mutant_ids: Sequence[str],
    expected_permitted_variation_ids: Sequence[str],
    artifact_hashes: Mapping[str, str],
) -> HiddenTestAudit:
    """Derive independent sensitivity fields from grader-only execution evidence."""
    if not isinstance(reference_pass, bool):
        raise OracleHarnessError("reference_pass must be boolean")
    mutant_items = _result_inventory(
        wrong_reading_mutant_results,
        field="wrong-reading mutant",
    )
    variation_items = _result_inventory(
        permitted_variation_results,
        field="permitted-variation",
    )
    gap_values = tuple(specification_oracle_gap_dependencies)
    if not all(isinstance(value, str) and value.strip() for value in gap_values):
        raise OracleHarnessError("Specification-Oracle Gap dependencies must be non-empty strings")
    dependencies = tuple(dict.fromkeys(value.strip() for value in gap_values))
    expected_mutants = _inventory_ids(expected_mutant_ids, field="expected mutant inventory")
    expected_variations = _inventory_ids(
        expected_permitted_variation_ids,
        field="expected permitted-variation inventory",
    )
    if set(mutant_items) != set(expected_mutants):
        raise OracleHarnessError("wrong-reading mutant inventory is incomplete")
    if set(variation_items) != set(expected_variations):
        raise OracleHarnessError("permitted-variation inventory is incomplete")
    if not isinstance(artifact_hashes, Mapping):
        raise OracleHarnessError("exact hidden-test artifact hashes are required")
    hashes = dict(artifact_hashes)
    if set(hashes) != HIDDEN_TEST_AUDIT_ARTIFACTS or any(
        not isinstance(value, str) or not _SHA256_RE.fullmatch(value) for value in hashes.values()
    ):
        raise OracleHarnessError("exact hidden-test artifact hashes are required")
    return HiddenTestAudit(
        reference_pass=reference_pass,
        every_wrong_reading_mutant_fail=(
            (bool(mutant_items) or not require_mutants)
            and all(not passed for passed in mutant_items.values())
        ),
        wrong_reading_mutant_ids=expected_mutants,
        permitted_variations_pass=(
            (bool(variation_items) or not require_variations)
            and all(passed for passed in variation_items.values())
        ),
        specification_oracle_gap_dependencies=dependencies,
        permitted_variation_ids=expected_variations,
        artifact_hashes=hashes,
    )


def oracle_audit_failures(audit: HiddenTestAudit) -> tuple[str, ...]:
    failures: list[str] = []
    if not audit.reference_pass:
        failures.append("reference implementation does not pass")
    if not audit.every_wrong_reading_mutant_fail:
        failures.append("at least one wrong-reading mutant passes")
    if not audit.permitted_variations_pass:
        failures.append("at least one permitted variation fails")
    if audit.specification_oracle_gap_dependencies:
        failures.append("oracle has Specification-Oracle Gap dependencies")
    for label, values in (
        ("wrong-reading mutant", audit.wrong_reading_mutant_ids),
        ("permitted-variation", audit.permitted_variation_ids),
    ):
        if not isinstance(values, tuple):
            failures.append(f"{label} inventory must be a tuple")
            continue
        if any(
            not isinstance(value, str) or not value or value != value.strip() for value in values
        ):
            failures.append(f"{label} inventory contains invalid IDs")
        valid_values = tuple(value for value in values if isinstance(value, str))
        if len(valid_values) != len(set(valid_values)):
            failures.append(f"{label} inventory contains duplicate IDs")
    if not audit.permitted_variation_ids:
        failures.append("permitted-variation inventory is empty")
    if (
        not isinstance(audit.artifact_hashes, Mapping)
        or set(audit.artifact_hashes) != HIDDEN_TEST_AUDIT_ARTIFACTS
        or any(
            not isinstance(value, str) or not _SHA256_RE.fullmatch(value)
            for value in audit.artifact_hashes.values()
        )
    ):
        failures.append("hidden-test artifact hashes are incomplete or invalid")
    return tuple(failures)


def assert_oracle_sensitivity(audit: HiddenTestAudit) -> None:
    """Reject an invalid oracle as a harness failure, never as a trial failure."""
    failures = oracle_audit_failures(audit)
    if failures:
        raise OracleSensitivityError("; ".join(failures))


@dataclass(frozen=True, slots=True)
class OracleEpisode:
    task_id: str
    arm: str
    revision: str
    audit: HiddenTestAudit
    candidate_hidden_tests_pass: bool


@dataclass(frozen=True, slots=True)
class TrialOracleResult:
    task_id: str
    arm: str
    revision: str
    passed: bool


def grade_oracle_episode(episode: OracleEpisode) -> TrialOracleResult:
    """Grade a participant only after the independent oracle sensitivity gate passes."""
    assert_oracle_sensitivity(episode.audit)
    if not isinstance(episode.candidate_hidden_tests_pass, bool):
        raise OracleHarnessError("candidate_hidden_tests_pass must be boolean")
    return TrialOracleResult(
        task_id=episode.task_id,
        arm=episode.arm,
        revision=episode.revision,
        passed=episode.candidate_hidden_tests_pass,
    )


def audit_ledger_response(
    ledger: OwnerDecisionLedger,
    response: OwnerResponse,
) -> bool:
    """Return whether a response is exactly canonical, permitted, or canonical refusal."""
    accepted, _ = ledger.accepts(
        decision_id=response.decision_id,
        text=response.text,
    )
    return accepted
