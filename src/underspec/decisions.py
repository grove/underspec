"""`underspec.decisions/v1` governance ledger validation and drift invalidation (ADR-0007)."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from underspec import DECISIONS_SCHEMA_VERSION
from underspec.drift import DriftReport, normalized_prose_sha256
from underspec.errors import Diagnostic, UnderspecError
from underspec.model import FormalModel

_TOP_KEYS = frozenset(
    {
        "schema_version",
        "model_id",
        "trust_gate",
        "pinned_readings",
        "dispositions",
        "regression_witnesses",
    }
)
_TRUST_GATE_STATUSES = frozenset({"approved", "pending", "stale"})
_TARGET_KINDS = frozenset({"finding", "splitting_witness", "assumption", "coverage_clause"})
_ACTIONS = frozenset(
    {
        "clarify_prose",
        "pin_reading",
        "declare_permitted_variation",
        "accept_assumption",
        "reject_assumption",
        "mark_out_of_scope",
    }
)
_ORIGINS = frozenset(
    {
        "trust_gate_sanity",
        "resolved_finding",
        "splitting_witness",
        "permitted_variation",
        "negative_control",
    }
)


@dataclass(frozen=True, slots=True)
class TrustGateRecord:
    status: str  # "approved" | "pending" | "stale"
    approved_by: str | None
    approved_at: str | None
    model_ast_digest: str | None
    source_clauses_digest: str | None
    source_file_sha256: str | None
    reviewed_clauses: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True, slots=True)
class DispositionRecord:
    id: str
    target_kind: str
    target_id: str
    action: str
    source_clauses: tuple[str, ...]
    clause_digests: dict[str, str]
    owner: str | None
    decided_at: str | None
    rationale: str
    witness_refs: tuple[str, ...]
    model_ref: str | None = None


@dataclass(frozen=True, slots=True)
class RegressionWitnessRef:
    witness_id: str
    file: str
    origin: str
    expected_verdict: str
    linked_disposition_id: str | None = None


@dataclass(frozen=True, slots=True)
class DecisionsLedger:
    schema_version: str
    model_id: str
    trust_gate: TrustGateRecord | None
    pinned_readings: dict[str, str]
    dispositions: tuple[DispositionRecord, ...]
    regression_witnesses: tuple[RegressionWitnessRef, ...]


@dataclass(frozen=True, slots=True)
class DecisionsFreshness:
    """Computed invalidation state combining model AST digest and offline prose drift."""

    effective_trust_gate_status: str  # "approved" | "pending" | "stale"
    trust_gate_stale_reasons: tuple[str, ...] = field(default_factory=tuple)
    invalidated_disposition_ids: tuple[str, ...] = field(default_factory=tuple)
    intact_disposition_ids: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "effective_trust_gate_status": self.effective_trust_gate_status,
            "trust_gate_stale_reasons": list(self.trust_gate_stale_reasons),
            "invalidated_disposition_ids": list(self.invalidated_disposition_ids),
            "intact_disposition_ids": list(self.intact_disposition_ids),
        }


def load_decisions_file(path: Path, model: FormalModel | None = None) -> DecisionsLedger:
    try:
        raw_text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise UnderspecError(
            [Diagnostic("decisions_error", "--decisions", f"cannot read decisions file: {exc}")]
        ) from exc
    try:
        raw = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise UnderspecError(
            [Diagnostic("decisions_error", "--decisions", f"invalid decisions JSON: {exc.msg}")]
        ) from exc
    return validate_decisions(raw, model=model)


def validate_decisions(raw: Any, *, model: FormalModel | None = None) -> DecisionsLedger:
    diags: list[Diagnostic] = []
    if not isinstance(raw, dict):
        raise UnderspecError(
            [Diagnostic("decisions_error", "$", "decisions ledger must be a JSON object")]
        )
    for key in sorted(raw):
        if key not in _TOP_KEYS:
            diags.append(Diagnostic("unknown_field", f"$.{key}", f"unexpected field {key!r}"))

    if raw.get("schema_version") != DECISIONS_SCHEMA_VERSION:
        diags.append(
            Diagnostic(
                "unsupported_schema_version",
                "$.schema_version",
                f"expected {DECISIONS_SCHEMA_VERSION!r}, got {raw.get('schema_version')!r}",
            )
        )

    model_id = raw.get("model_id")
    if not isinstance(model_id, str) or not model_id.strip():
        diags.append(Diagnostic("invalid_id", "$.model_id", "model_id must be a non-empty string"))
        model_id = ""
    elif model is not None and model_id != model.id:
        diags.append(
            Diagnostic(
                "model_id_mismatch",
                "$.model_id",
                f"decisions model_id {model_id!r} does not match model {model.id!r}",
            )
        )

    trust_gate = _parse_trust_gate(raw.get("trust_gate"), diags)
    pinned = _parse_pinned_readings(raw.get("pinned_readings"), model, diags)
    dispositions = _parse_dispositions(raw.get("dispositions"), diags)
    reg_witnesses = _parse_regression_witnesses(raw.get("regression_witnesses"), diags)

    if diags:
        raise UnderspecError(diags)

    return DecisionsLedger(
        schema_version=DECISIONS_SCHEMA_VERSION,
        model_id=model_id,
        trust_gate=trust_gate,
        pinned_readings=pinned,
        dispositions=tuple(dispositions),
        regression_witnesses=tuple(reg_witnesses),
    )


def evaluate_decisions_freshness(
    model: FormalModel,
    ledger: DecisionsLedger,
    drift: DriftReport,
) -> DecisionsFreshness:
    """Apply ADR-0007 invalidation rules (line_shifted stays valid; drift/AST change stales)."""
    stale_clause_ids = drift.stale_clause_ids
    model_clause_shas = {c.id: normalized_prose_sha256(c.text) for c in model.clauses}

    tg = ledger.trust_gate
    tg_reasons: list[str] = []
    if tg is None:
        eff_status = "pending"
    elif tg.status == "approved":
        if tg.model_ast_digest and tg.model_ast_digest != model.model_ast_digest:
            tg_reasons.append("model_ast_digest_changed")
        if stale_clause_ids:
            tg_reasons.append("source_prose_drifted")
        if drift.unindexed_file_change:
            tg_reasons.append("unindexed_file_change")
        for cid, rev_sha in tg.reviewed_clauses:
            norm_rev = rev_sha if rev_sha.startswith("sha256:") else f"sha256:{rev_sha}"
            if (cid not in model_clause_shas or model_clause_shas[cid] != norm_rev) and (
                "clause_digest_changed" not in tg_reasons
            ):
                tg_reasons.append("clause_digest_changed")
        eff_status = "stale" if tg_reasons else "approved"
    else:
        eff_status = tg.status

    invalidated: list[str] = []
    intact: list[str] = []
    for disp in ledger.dispositions:
        is_stale = False
        for cid in disp.source_clauses:
            if cid in stale_clause_ids:
                is_stale = True
                break
            if cid in disp.clause_digests:
                raw_sha = disp.clause_digests[cid]
                norm_sha = raw_sha if raw_sha.startswith("sha256:") else f"sha256:{raw_sha}"
                if cid not in model_clause_shas or model_clause_shas[cid] != norm_sha:
                    is_stale = True
                    break
        if is_stale:
            invalidated.append(disp.id)
        else:
            intact.append(disp.id)

    return DecisionsFreshness(
        effective_trust_gate_status=eff_status,
        trust_gate_stale_reasons=tuple(tg_reasons),
        invalidated_disposition_ids=tuple(invalidated),
        intact_disposition_ids=tuple(intact),
    )


def _parse_trust_gate(raw: Any, diags: list[Diagnostic]) -> TrustGateRecord | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        diags.append(Diagnostic("invalid_field", "$.trust_gate", "trust_gate must be an object"))
        return None
    allowed = {
        "status",
        "approved_by",
        "approved_at",
        "model_ast_digest",
        "source_clauses_digest",
        "source_file_sha256",
        "reviewed_clauses",
    }
    for key in sorted(raw):
        if key not in allowed:
            diags.append(
                Diagnostic("unknown_field", f"$.trust_gate.{key}", f"unexpected field {key!r}")
            )
    status = raw.get("status")
    if status not in _TRUST_GATE_STATUSES:
        diags.append(
            Diagnostic(
                "invalid_trust_gate",
                "$.trust_gate.status",
                f"status must be one of {sorted(_TRUST_GATE_STATUSES)}, got {status!r}",
            )
        )
        return None
    rev_raw = raw.get("reviewed_clauses", [])
    reviewed: list[tuple[str, str]] = []
    if not isinstance(rev_raw, list):
        diags.append(
            Diagnostic(
                "invalid_field",
                "$.trust_gate.reviewed_clauses",
                "reviewed_clauses must be a list",
            )
        )
    else:
        for idx, entry in enumerate(rev_raw):
            if (
                not isinstance(entry, dict)
                or not isinstance(entry.get("clause_id"), str)
                or not isinstance(entry.get("sha256"), str)
            ):
                diags.append(
                    Diagnostic(
                        "invalid_field",
                        f"$.trust_gate.reviewed_clauses[{idx}]",
                        "each reviewed_clauses item requires string clause_id and sha256",
                    )
                )
            else:
                reviewed.append((entry["clause_id"], entry["sha256"]))
    return TrustGateRecord(
        status=status,
        approved_by=raw.get("approved_by") if isinstance(raw.get("approved_by"), str) else None,
        approved_at=raw.get("approved_at") if isinstance(raw.get("approved_at"), str) else None,
        model_ast_digest=(
            raw.get("model_ast_digest") if isinstance(raw.get("model_ast_digest"), str) else None
        ),
        source_clauses_digest=(
            raw.get("source_clauses_digest")
            if isinstance(raw.get("source_clauses_digest"), str)
            else None
        ),
        source_file_sha256=(
            raw.get("source_file_sha256")
            if isinstance(raw.get("source_file_sha256"), str)
            else None
        ),
        reviewed_clauses=tuple(reviewed),
    )


def _parse_pinned_readings(
    raw: Any, model: FormalModel | None, diags: list[Diagnostic]
) -> dict[str, str]:
    if raw is None:
        return {}
    if not isinstance(raw, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in raw.items()
    ):
        diags.append(
            Diagnostic(
                "invalid_reading_pin",
                "$.pinned_readings",
                "pinned_readings must map group_id -> reading_id",
            )
        )
        return {}
    if model is not None:
        group_map = {g.id: {r.id for r in g.readings} for g in model.competing_readings}
        for gid, rid in sorted(raw.items()):
            if gid not in group_map:
                diags.append(
                    Diagnostic(
                        "invalid_reading_pin",
                        "$.pinned_readings",
                        f"unknown competing group {gid!r}",
                    )
                )
            elif rid not in group_map[gid]:
                diags.append(
                    Diagnostic(
                        "invalid_reading_pin",
                        "$.pinned_readings",
                        f"unknown reading {rid!r} in group {gid!r}",
                    )
                )
    return dict(raw)


def _parse_dispositions(raw: Any, diags: list[Diagnostic]) -> list[DispositionRecord]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        diags.append(Diagnostic("invalid_field", "$.dispositions", "dispositions must be a list"))
        return []
    items: list[DispositionRecord] = []
    seen: set[str] = set()
    for idx, entry in enumerate(raw):
        dpath = f"$.dispositions[{idx}]"
        if not isinstance(entry, dict):
            diags.append(Diagnostic("invalid_field", dpath, "disposition must be an object"))
            continue
        did = entry.get("id")
        if not isinstance(did, str) or not did.strip() or did in seen:
            diags.append(Diagnostic("invalid_id", f"{dpath}.id", "unique non-empty id required"))
            continue
        seen.add(did)
        tkind = entry.get("target_kind")
        if tkind not in _TARGET_KINDS:
            diags.append(
                Diagnostic(
                    "invalid_field", f"{dpath}.target_kind", f"invalid target_kind {tkind!r}"
                )
            )
            continue
        action = entry.get("action")
        if action not in _ACTIONS:
            diags.append(
                Diagnostic("invalid_field", f"{dpath}.action", f"invalid action {action!r}")
            )
            continue
        tid = entry.get("target_id")
        rationale = entry.get("rationale")
        if not isinstance(tid, str) or not isinstance(rationale, str) or not rationale.strip():
            diags.append(
                Diagnostic("invalid_field", dpath, "target_id and non-empty rationale required")
            )
            continue
        sc = entry.get("source_clauses", [])
        if not isinstance(sc, list) or not all(isinstance(c, str) for c in sc):
            diags.append(
                Diagnostic("invalid_field", f"{dpath}.source_clauses", "must be list of strings")
            )
            continue
        cd = entry.get("clause_digests", {})
        if not isinstance(cd, dict) or not all(
            isinstance(k, str) and isinstance(v, str) for k, v in cd.items()
        ):
            diags.append(
                Diagnostic("invalid_field", f"{dpath}.clause_digests", "must map clause->sha256")
            )
            continue
        wrefs = entry.get("witness_refs", [])
        if not isinstance(wrefs, list) or not all(isinstance(w, str) for w in wrefs):
            diags.append(
                Diagnostic("invalid_field", f"{dpath}.witness_refs", "must be list of strings")
            )
            continue
        items.append(
            DispositionRecord(
                id=did,
                target_kind=tkind,
                target_id=tid,
                action=action,
                source_clauses=tuple(sc),
                clause_digests=dict(cd),
                owner=entry.get("owner") if isinstance(entry.get("owner"), str) else None,
                decided_at=(
                    entry.get("decided_at") if isinstance(entry.get("decided_at"), str) else None
                ),
                rationale=rationale,
                witness_refs=tuple(wrefs),
                model_ref=(
                    entry.get("model_ref") if isinstance(entry.get("model_ref"), str) else None
                ),
            )
        )
    return items


def _parse_regression_witnesses(raw: Any, diags: list[Diagnostic]) -> list[RegressionWitnessRef]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        diags.append(
            Diagnostic(
                "invalid_field", "$.regression_witnesses", "regression_witnesses must be a list"
            )
        )
        return []
    items: list[RegressionWitnessRef] = []
    for idx, entry in enumerate(raw):
        wpath = f"$.regression_witnesses[{idx}]"
        if not isinstance(entry, dict):
            diags.append(Diagnostic("invalid_field", wpath, "entry must be an object"))
            continue
        wid = entry.get("witness_id")
        wfile = entry.get("file")
        origin = entry.get("origin")
        ev = entry.get("expected_verdict")
        if (
            not isinstance(wid, str)
            or not isinstance(wfile, str)
            or origin not in _ORIGINS
            or not isinstance(ev, str)
        ):
            diags.append(
                Diagnostic(
                    "invalid_field",
                    wpath,
                    "requires witness_id, file, valid origin, and expected_verdict",
                )
            )
            continue
        items.append(
            RegressionWitnessRef(
                witness_id=wid,
                file=wfile,
                origin=origin,
                expected_verdict=ev,
                linked_disposition_id=(
                    entry.get("linked_disposition_id")
                    if isinstance(entry.get("linked_disposition_id"), str)
                    else None
                ),
            )
        )
    return items
