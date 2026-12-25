"""Underspec command-line interface (`validate` + `--version`)."""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Sequence
from copy import deepcopy
from pathlib import Path
from typing import Any

from underspec import (
    MODEL_SCHEMA_VERSION,
    PROBE_SCHEMA_VERSION,
    RESULT_SCHEMA_VERSION,
    __version__,
)
from underspec.adapter import load_adapter_result_file
from underspec.analysis import (
    parse_reading_flags,
    run_check,
    run_recheck,
    validate_pins_against_model,
)
from underspec.compare import (
    build_compare_summary,
    build_semantic_compare_summary,
    compare_contracts,
    compare_subjects,
    replay_comparison_witness,
    write_compare_evidence_bundle,
    write_semantic_compare_evidence_bundle,
)
from underspec.decisions import evaluate_decisions_freshness, load_decisions_file
from underspec.drift import check_prose_drift
from underspec.errors import Diagnostic, UnderspecError
from underspec.evaluate import load_witness_file, replay_witness
from underspec.evidence import build_check_summary, write_evidence_bundle
from underspec.fixture import export_fixture_file, load_fixture_file
from underspec.index import lookup_index
from underspec.inspection import build_mus_inspect_summary, inspect_mus, write_mus_evidence_bundle
from underspec.model import FormalModel, load_model_file
from underspec.probe import (
    Probe,
    build_probe_inspect_summary,
    inspect_probe_totality,
    load_probe_file,
    write_probe_evidence_bundle,
)
from underspec.refutation import (
    build_refute_summary,
    refute_probe_assertion,
    write_refute_evidence_bundle,
)
from underspec.solver import SolverConfig

EXIT_OK = 0
EXIT_INTERNAL_ERROR = 1
EXIT_INPUT_ERROR = 2
EXIT_FINDINGS = 10
EXIT_INCOMPLETE = 20


def _z3_version_string() -> str:
    import z3

    return str(z3.get_version_string())


def _build_result(
    *,
    command: str,
    status: str,
    exit_code: int,
    model_id: str | None = None,
    model_ast_digest: str | None = None,
    source_clauses_digest: str | None = None,
    full_spec_clean_eligible: bool = False,
    clean_scope: str | None = None,
    coverage_summary: dict[str, int] | None = None,
    incomplete_reasons: list[str] | None = None,
    errors: list[Diagnostic] | None = None,
    warnings: list[Diagnostic] | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "schema_version": RESULT_SCHEMA_VERSION,
        "tool_version": __version__,
        "command": command,
        "status": status,
        "exit_code": exit_code,
        "model_id": model_id,
        "model_ast_digest": model_ast_digest,
        "source_clauses_digest": source_clauses_digest,
        "full_spec_clean_eligible": full_spec_clean_eligible,
        "clean_scope": clean_scope,
        "reading_profile": {},
        "coverage_summary": coverage_summary
        if coverage_summary is not None
        else {
            "modeled": 0,
            "competing_readings": 0,
            "abstracted": 0,
            "unmodeled_unsupported": 0,
            "non_normative": 0,
        },
        "incomplete_reasons": incomplete_reasons if incomplete_reasons is not None else [],
        "findings": [],
        "errors": [d.to_dict() for d in (errors or [])],
        "bundle_path": None,
    }
    if warnings:
        payload["warnings"] = [w.to_dict() for w in warnings]
    return payload


def _emit_json(payload: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(payload, indent=2) + "\n")


def _cmd_validate(args: argparse.Namespace) -> int:
    model_path = Path(args.model)
    model = load_model_file(model_path)

    if args.skip_source_check:
        result = _build_result(
            command="validate",
            status="valid",
            exit_code=EXIT_OK,
            model_id=model.id,
            model_ast_digest=model.model_ast_digest,
            source_clauses_digest=model.source_clauses_digest,
            full_spec_clean_eligible=False,
            clean_scope="model_only",
            coverage_summary=model.coverage_summary,
        )
        _emit_json(result)
        return EXIT_OK

    drift = check_prose_drift(model, base_dir=model_path.parent)
    if drift.substantive:
        drift_errors = [
            Diagnostic(
                d.kind,
                f"$.clauses[{d.clause_id}]",
                d.message,
                (d.clause_id,),
            )
            for d in drift.clause_drifts
            if d.kind in {"text_changed", "clause_missing"}
        ]
        if drift.unindexed_file_change:
            drift_errors.append(
                Diagnostic(
                    "unindexed_file_change",
                    "$.source_file",
                    "source_file changed outside indexed clause spans",
                )
            )
        result = _build_result(
            command="validate",
            status="incomplete",
            exit_code=EXIT_INCOMPLETE,
            model_id=model.id,
            model_ast_digest=model.model_ast_digest,
            source_clauses_digest=model.source_clauses_digest,
            full_spec_clean_eligible=False,
            clean_scope=None,
            coverage_summary=model.coverage_summary,
            incomplete_reasons=drift.incomplete_reasons,
            errors=drift_errors,
            warnings=list(drift.warnings),
        )
        _emit_json(result)
        return EXIT_INCOMPLETE

    eligible = model.full_spec_clean_eligible
    result = _build_result(
        command="validate",
        status="valid",
        exit_code=EXIT_OK,
        model_id=model.id,
        model_ast_digest=model.model_ast_digest,
        source_clauses_digest=model.source_clauses_digest,
        full_spec_clean_eligible=eligible,
        clean_scope="full_spec" if eligible else "model_only",
        coverage_summary=model.coverage_summary,
        warnings=list(drift.warnings),
    )
    _emit_json(result)
    return EXIT_OK


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="underspec",
        description="Agent-native specification verification tool.",
    )
    parser.add_argument(
        "--version",
        action="store_true",
        help="Print CLI, schema, and Z3 versions and exit.",
    )
    subparsers = parser.add_subparsers(dest="command")

    validate_p = subparsers.add_parser(
        "validate",
        help="Validate a Formal Model, expressions, provenance, coverage, and prose drift.",
    )
    validate_p.add_argument("model", help="Path to underspec.model/v1 JSON file.")
    validate_p.add_argument(
        "--skip-source-check",
        action="store_true",
        help="Skip offline source_file prose-drift check (forces clean_scope: model_only).",
    )

    replay_p = subparsers.add_parser(
        "replay",
        help="Independently replay standalone witness JSON records outside Z3.",
    )
    replay_p.add_argument("model", help="Path to underspec.model/v1 JSON file.")
    replay_p.add_argument(
        "witnesses",
        nargs="+",
        help="One or more underspec.witness/v1 JSON files.",
    )
    replay_p.add_argument(
        "--allow-digest-mismatch",
        action="store_true",
        help="Replay witnesses even if model_ast_digest differs (emits digest_match: false).",
    )
    replay_p.add_argument(
        "--right",
        help="Right-hand subject for comparison Witness replay.",
    )

    inspect_p = subparsers.add_parser(
        "inspect",
        help="Run one focused inspection on an Exploratory Probe.",
    )
    inspect_p.add_argument("target", help="Path to an underspec.probe/v1 JSON file.")
    inspect_p.add_argument(
        "query",
        choices=["totality", "mus"],
        help="Focused inspection primitive to run.",
    )
    inspect_p.add_argument(
        "--decisions",
        help="Optional underspec.decisions/v1 JSON file for a Formal Model target.",
    )
    inspect_p.add_argument(
        "--reading",
        action="append",
        default=[],
        help="Pin a competing reading as <group>=<reading> (repeatable).",
    )
    inspect_p.add_argument("--out", help="Directory to write evidence bundle artifacts.")
    inspect_p.add_argument(
        "--timeout-ms", type=int, default=10_000, help="Per-query solver timeout (ms)."
    )
    inspect_p.add_argument(
        "--max-seconds", type=float, default=60.0, help="Per-command wall-clock cap (s)."
    )
    inspect_p.add_argument(
        "--max-witnesses",
        type=int,
        default=50,
        help="Max enumerated totality-hole witnesses.",
    )
    inspect_p.add_argument(
        "--cross-check",
        choices=["cvc5"],
        help="Optional secondary UNSAT cross-check solver binary.",
    )
    inspect_p.add_argument("--cvc5-bin", help="Explicit path to external cvc5 binary.")
    inspect_p.add_argument(
        "--keep-smt", action="store_true", help="Write emitted .smt2 files under <out>/smt/."
    )

    lookup_p = subparsers.add_parser(
        "lookup",
        help="Query the disposable pointer-only Knowledge Index.",
    )
    lookup_p.add_argument("--model-id", help="Filter by Formal Model or Probe ID.")
    lookup_p.add_argument("--kind", help="Filter by record kind.")
    lookup_p.add_argument("--source-clause", help="Filter by source clause ID.")
    lookup_p.add_argument("--subject-digest", help="Filter by exact subject digest.")
    lookup_p.add_argument("--source-class", choices=["audit", "cache"])
    lookup_p.add_argument("--mode", choices=["contract", "probe", "mixed"])
    lookup_p.add_argument("--authority")
    lookup_p.add_argument(
        "--freshness",
        choices=["fresh", "stale", "missing", "unverifiable"],
    )
    lookup_p.add_argument(
        "--include-stale",
        action="store_true",
        help="Include stale, missing, and unverifiable diagnostic records.",
    )

    fixture_p = subparsers.add_parser(
        "fixture",
        help="Export or validate portable data-only Witness Fixtures.",
    )
    fixture_sub = fixture_p.add_subparsers(dest="fixture_command")
    fixture_export_p = fixture_sub.add_parser(
        "export",
        help="Export replay-verified fixtures from a Witness or evidence bundle.",
    )
    fixture_export_p.add_argument(
        "source",
        help="Path to a Witness, result bundle, summary, or bundle.json.",
    )
    fixture_export_p.add_argument("--out", required=True, help="Fixture file or directory.")
    fixture_validate_p = fixture_sub.add_parser(
        "validate",
        help="Validate and replay an underspec.fixture/v1 file.",
    )
    fixture_validate_p.add_argument("fixture", help="Path to an underspec.fixture/v1 JSON file.")
    fixture_adapter_p = fixture_sub.add_parser(
        "validate-adapter",
        help="Validate an external adapter result against one Fixture.",
    )
    fixture_adapter_p.add_argument("fixture", help="Path to an underspec.fixture/v1 JSON file.")
    fixture_adapter_p.add_argument(
        "adapter_result", help="Path to an underspec.adapter-result/v1 JSON file."
    )

    refute_p = subparsers.add_parser(
        "refute",
        help="Refute one named assertion in an Exploratory Probe.",
    )
    refute_p.add_argument("target", help="Path to an underspec.probe/v1 JSON file.")
    refute_p.add_argument(
        "--assertion",
        required=True,
        help="ID of the named Probe assertion to refute.",
    )
    refute_p.add_argument("--out", help="Directory to write evidence bundle artifacts.")
    refute_p.add_argument(
        "--timeout-ms", type=int, default=10_000, help="Per-query solver timeout (ms)."
    )
    refute_p.add_argument(
        "--max-seconds", type=float, default=60.0, help="Per-command wall-clock cap (s)."
    )
    refute_p.add_argument(
        "--cross-check",
        choices=["cvc5"],
        help="Optional secondary UNSAT cross-check solver binary.",
    )
    refute_p.add_argument("--cvc5-bin", help="Explicit path to external cvc5 binary.")
    refute_p.add_argument(
        "--keep-smt", action="store_true", help="Write emitted .smt2 files under <out>/smt/."
    )

    compare_p = subparsers.add_parser(
        "compare",
        help="Compare two explicitly pinned Ratified Contracts.",
    )
    compare_p.add_argument("left", help="Path to the left underspec.model/v1 JSON file.")
    compare_p.add_argument("right", help="Path to the right underspec.model/v1 JSON file.")
    compare_p.add_argument(
        "--left-decisions",
        help="Left underspec.decisions/v1 authority file (required for Contract targets).",
    )
    compare_p.add_argument(
        "--right-decisions",
        help="Right underspec.decisions/v1 authority file (required for Contract targets).",
    )
    compare_p.add_argument(
        "--left-reading",
        action="append",
        default=[],
        help="Pin a left reading as <group>=<reading> (repeatable).",
    )
    compare_p.add_argument(
        "--right-reading",
        action="append",
        default=[],
        help="Pin a right reading as <group>=<reading> (repeatable).",
    )
    compare_p.add_argument("--left-observer", help="Explicit left Observer ID.")
    compare_p.add_argument("--right-observer", help="Explicit right Observer ID.")
    compare_p.add_argument("--out", help="Directory to write evidence bundle artifacts.")
    compare_p.add_argument(
        "--timeout-ms", type=int, default=10_000, help="Per-query solver timeout (ms)."
    )
    compare_p.add_argument(
        "--max-seconds", type=float, default=60.0, help="Per-command wall-clock cap (s)."
    )
    compare_p.add_argument(
        "--cross-check",
        choices=["cvc5"],
        help="Optional secondary UNSAT cross-check solver binary.",
    )
    compare_p.add_argument("--cvc5-bin", help="Explicit path to external cvc5 binary.")
    compare_p.add_argument(
        "--keep-smt", action="store_true", help="Write emitted .smt2 files under <out>/smt/."
    )

    check_p = subparsers.add_parser(
        "check",
        help="Run verification primitives 1-5 on a Formal Model via Z3/SMT-LIB 2.",
    )
    check_p.add_argument("model", help="Path to underspec.model/v1 JSON file.")
    check_p.add_argument(
        "--decisions",
        help="Optional underspec.decisions/v1 JSON file (applies pinned_readings).",
    )
    check_p.add_argument(
        "--reading",
        action="append",
        default=[],
        help="Pin a competing reading as <group>=<reading> (repeatable).",
    )
    check_p.add_argument("--out", help="Directory to write evidence bundle artifacts.")
    check_p.add_argument(
        "--timeout-ms", type=int, default=10_000, help="Per-query solver timeout (ms)."
    )
    check_p.add_argument(
        "--max-seconds", type=float, default=60.0, help="Per-command wall-clock cap (s)."
    )
    check_p.add_argument(
        "--max-profiles", type=int, default=16, help="Max unpinned competing-reading profiles."
    )
    check_p.add_argument(
        "--max-witnesses",
        type=int,
        default=50,
        help="Max enumerated witnesses per finding group.",
    )
    check_p.add_argument(
        "--cross-check",
        choices=["cvc5"],
        help="Optional secondary UNSAT cross-check solver binary.",
    )
    check_p.add_argument("--cvc5-bin", help="Explicit path to external cvc5 binary.")
    check_p.add_argument(
        "--keep-smt", action="store_true", help="Write emitted .smt2 files under <out>/smt/."
    )
    check_p.add_argument(
        "--skip-source-check",
        action="store_true",
        help="Skip offline source_file prose-drift check (forces clean_scope: model_only).",
    )

    recheck_p = subparsers.add_parser(
        "recheck",
        help="Verify a revised Formal Model against a baseline model (primitive 6).",
    )
    recheck_p.add_argument("baseline", help="Path to baseline underspec.model/v1 JSON file.")
    recheck_p.add_argument("revised", help="Path to revised underspec.model/v1 JSON file.")
    recheck_p.add_argument(
        "--baseline-reading",
        action="append",
        default=[],
        help="Pin a competing reading on baseline as <group>=<reading> (repeatable).",
    )
    recheck_p.add_argument(
        "--reading",
        action="append",
        default=[],
        help="Pin a competing reading on revised as <group>=<reading> (repeatable).",
    )
    recheck_p.add_argument(
        "--decisions",
        help="Optional underspec.decisions/v1 JSON file (pins + regression witnesses).",
    )
    recheck_p.add_argument("--out", help="Directory to write evidence bundle artifacts.")
    recheck_p.add_argument(
        "--timeout-ms", type=int, default=10_000, help="Per-query solver timeout (ms)."
    )
    recheck_p.add_argument(
        "--max-seconds", type=float, default=60.0, help="Per-command wall-clock cap (s)."
    )
    recheck_p.add_argument(
        "--max-profiles", type=int, default=16, help="Max unpinned competing-reading profiles."
    )
    recheck_p.add_argument(
        "--max-witnesses",
        type=int,
        default=50,
        help="Max enumerated witnesses per finding group.",
    )
    recheck_p.add_argument(
        "--cross-check",
        choices=["cvc5"],
        help="Optional secondary UNSAT cross-check solver binary.",
    )
    recheck_p.add_argument("--cvc5-bin", help="Explicit path to external cvc5 binary.")
    recheck_p.add_argument(
        "--keep-smt", action="store_true", help="Write emitted .smt2 files under <out>/smt/."
    )
    recheck_p.add_argument(
        "--skip-source-check",
        action="store_true",
        help="Skip offline source_file prose-drift check (forces clean_scope: model_only).",
    )
    return parser


def _cmd_replay(args: argparse.Namespace) -> int:
    subject = _load_replay_subject(Path(args.model))
    right_subject = _load_replay_subject(Path(args.right)) if args.right else None
    if isinstance(subject, Probe):
        model = subject.to_semantic_model()
        subject_id = subject.id
        subject_digest = subject.probe_digest
        source_digest = None
        coverage_summary = model.coverage_summary
    else:
        model = subject
        subject_id = subject.id
        subject_digest = subject.model_ast_digest
        source_digest = subject.source_clauses_digest
        coverage_summary = model.coverage_summary
    outcomes = []
    for witness_arg in args.witnesses:
        wpath = Path(witness_arg)
        raw = load_witness_file(wpath)
        if raw.get("kind", "").startswith("comparison_"):
            if right_subject is None:
                raise UnderspecError(
                    [
                        Diagnostic(
                            "missing_right_subject",
                            "--right",
                            "comparison Witness replay requires --right <model.json>",
                        )
                    ]
                )
            right_model = (
                right_subject.to_semantic_model()
                if isinstance(right_subject, Probe)
                else right_subject
            )
            outcomes.append(
                replay_comparison_witness(
                    model,
                    right_model,
                    raw,
                    allow_digest_mismatch=args.allow_digest_mismatch,
                    source_file=str(wpath),
                )
            )
        else:
            if right_subject is not None:
                raise UnderspecError(
                    [
                        Diagnostic(
                            "invalid_witness_subjects",
                            "--right",
                            "single-subject Witness replay cannot use --right",
                        )
                    ]
                )
            outcomes.append(
                replay_witness(
                    model,
                    raw,
                    allow_digest_mismatch=args.allow_digest_mismatch,
                    source_file=str(wpath),
                )
            )

    all_digest_match = all(o.digest_match for o in outcomes)
    failures = [o for o in outcomes if not o.ok]
    findings = [
        {
            "group_id": o.witness_id,
            "kind": "replay_failed",
            "observer_id": None,
            "permitted": False,
            "permitted_by": [],
            "total_count": 1,
            "count_is_exact": True,
            "blame_core": [],
            "sample_witnesses": [
                {"witness_id": o.witness_id, "file": o.source_file, "message": o.message}
            ],
        }
        for o in failures
    ]

    if failures:
        status = "findings"
        exit_code = EXIT_FINDINGS
    else:
        status = "replay_ok"
        exit_code = EXIT_OK

    result = _build_result(
        command="replay",
        status=status,
        exit_code=exit_code,
        model_id=subject_id,
        model_ast_digest=subject_digest,
        source_clauses_digest=source_digest,
        full_spec_clean_eligible=False,
        clean_scope=None,
        coverage_summary=coverage_summary,
    )
    result["digest_match"] = all_digest_match
    result["findings"] = findings
    result["replayed_witnesses"] = [o.to_dict() for o in outcomes]
    if right_subject is not None:
        result["subjects"] = [
            {
                "role": "left",
                "schema_version": subject.schema_version,
                "id": subject.id,
                "mode": "probe" if isinstance(subject, Probe) else "contract",
                "authority": "agent_authored" if isinstance(subject, Probe) else "model_only",
                "digest": subject.model_ast_digest,
            },
            {
                "role": "right",
                "schema_version": right_subject.schema_version,
                "id": right_subject.id,
                "mode": "probe" if isinstance(right_subject, Probe) else "contract",
                "authority": (
                    "agent_authored" if isinstance(right_subject, Probe) else "model_only"
                ),
                "digest": right_subject.model_ast_digest,
            },
        ]
    elif isinstance(subject, Probe):
        result["subjects"] = [
            {
                "schema_version": PROBE_SCHEMA_VERSION,
                "id": subject.id,
                "mode": "probe",
                "authority": "agent_authored",
                "digest": subject.probe_digest,
                "declared_scope": list(subject.declared_scope),
            }
        ]
    _emit_json(result)
    return exit_code


def _cmd_inspect(args: argparse.Namespace) -> int:
    subject_path = Path(args.target)
    subject = _load_replay_subject(subject_path)
    out_dir = Path(args.out) if args.out else None
    config = SolverConfig(
        timeout_ms=args.timeout_ms,
        max_seconds=args.max_seconds,
        max_witnesses_per_group=args.max_witnesses,
        cross_check=args.cross_check,
        cvc5_bin=args.cvc5_bin,
        keep_smt=args.keep_smt,
    )
    if args.query == "totality":
        if not isinstance(subject, Probe):
            raise UnderspecError(
                [
                    Diagnostic(
                        "invalid_subject_mode",
                        "TARGET",
                        "inspect totality currently requires an underspec.probe/v1 target",
                    )
                ]
            )
        if args.decisions or args.reading:
            raise UnderspecError(
                [
                    Diagnostic(
                        "invalid_subject_mode",
                        "TARGET",
                        "--decisions and --reading are valid only for Formal Model targets",
                    )
                ]
            )
        probe_result = inspect_probe_totality(subject, config, out_dir=out_dir)
        if out_dir is not None:
            summary = write_probe_evidence_bundle(probe_result, out_dir)
        else:
            summary = build_probe_inspect_summary(probe_result)
        _emit_json(summary)
        return probe_result.exit_code
    else:
        authority = "agent_authored" if isinstance(subject, Probe) else "model_only"
        freshness = None
        reading_profile: dict[str, str] = {}
        if isinstance(subject, Probe):
            if args.decisions or args.reading:
                raise UnderspecError(
                    [
                        Diagnostic(
                            "invalid_subject_mode",
                            "TARGET",
                            "--decisions and --reading are not valid for Probe targets",
                        )
                    ]
                )
        else:
            decisions_path = Path(args.decisions) if args.decisions else None
            ledger = (
                load_decisions_file(decisions_path, model=subject)
                if decisions_path is not None
                else None
            )
            cli_pins = parse_reading_flags(args.reading)
            owner_pins = dict(ledger.pinned_readings if ledger else {})
            reading_profile = dict(owner_pins)
            if ledger is not None and cli_pins and cli_pins != owner_pins:
                raise UnderspecError(
                    [
                        Diagnostic(
                            "owner_pin_override",
                            "--reading",
                            "a Ratified Contract operation cannot override owner-pinned readings",
                        )
                    ]
                )
            reading_profile.update(cli_pins)
            validate_pins_against_model(subject, reading_profile)
            unpinned = [
                group.id for group in subject.competing_readings if group.id not in reading_profile
            ]
            if unpinned:
                ids = ", ".join(sorted(unpinned))
                raise UnderspecError(
                    [
                        Diagnostic(
                            "unpinned_reading",
                            "--reading",
                            f"inspect requires explicit readings for: {ids}",
                            tuple(sorted(unpinned)),
                        )
                    ]
                )
            if ledger is not None:
                drift = check_prose_drift(
                    subject,
                    base_dir=subject_path.parent,
                    expected_source_file_sha256=(
                        ledger.trust_gate.source_file_sha256 if ledger.trust_gate else None
                    ),
                )
                freshness = evaluate_decisions_freshness(subject, ledger, drift)
                if freshness.effective_trust_gate_status == "approved":
                    authority = "ratified"
        mus_result = inspect_mus(
            subject,
            config,
            reading_profile=reading_profile,
            authority=authority,
            decisions_freshness=freshness,
            out_dir=out_dir,
        )
        if out_dir is not None:
            summary = write_mus_evidence_bundle(mus_result, out_dir)
        else:
            summary = build_mus_inspect_summary(mus_result)
        _emit_json(summary)
        return mus_result.exit_code


def _load_replay_subject(path: Path) -> Probe | FormalModel:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise UnderspecError(
            [Diagnostic("file_error", "$", f"cannot read subject file: {exc}")]
        ) from exc
    except json.JSONDecodeError as exc:
        raise UnderspecError(
            [Diagnostic("json_error", "$", f"invalid JSON: {exc.msg} (line {exc.lineno})")]
        ) from exc
    schema_version = raw.get("schema_version") if isinstance(raw, dict) else None
    if schema_version == PROBE_SCHEMA_VERSION:
        return load_probe_file(path)
    if schema_version == MODEL_SCHEMA_VERSION:
        return load_model_file(path)
    raise UnderspecError(
        [
            Diagnostic(
                "unsupported_schema_version",
                "$.schema_version",
                f"expected {MODEL_SCHEMA_VERSION!r} or {PROBE_SCHEMA_VERSION!r}, "
                f"got {schema_version!r}",
            )
        ]
    )


def _cmd_lookup(args: argparse.Namespace) -> int:
    filters = {
        key: value
        for key, value in {
            "model_id": args.model_id,
            "record_kind": args.kind,
            "source_clause": args.source_clause,
            "subject_digest": args.subject_digest,
            "source_class": args.source_class,
            "mode": args.mode,
            "authority": args.authority,
            "freshness": args.freshness,
        }.items()
        if value is not None
    }
    _emit_json(lookup_index(Path.cwd(), filters, include_stale=args.include_stale))
    return EXIT_OK


def _cmd_refute(args: argparse.Namespace) -> int:
    subject = _load_replay_subject(Path(args.target))
    if not isinstance(subject, Probe):
        raise UnderspecError(
            [
                Diagnostic(
                    "invalid_subject_mode",
                    "TARGET",
                    "refute requires an underspec.probe/v1 target",
                )
            ]
        )
    out_dir = Path(args.out) if args.out else None
    config = SolverConfig(
        timeout_ms=args.timeout_ms,
        max_seconds=args.max_seconds,
        cross_check=args.cross_check,
        cvc5_bin=args.cvc5_bin,
        keep_smt=args.keep_smt,
    )
    result = refute_probe_assertion(subject, args.assertion, config, out_dir=out_dir)
    if out_dir is not None:
        summary = write_refute_evidence_bundle(result, out_dir)
    else:
        summary = build_refute_summary(result)
    _emit_json(summary)
    return result.exit_code


def _cmd_compare(args: argparse.Namespace) -> int:
    left_path = Path(args.left)
    right_path = Path(args.right)
    left = _load_replay_subject(left_path)
    right = _load_replay_subject(right_path)
    left_cli_pins = parse_reading_flags(args.left_reading)
    right_cli_pins = parse_reading_flags(args.right_reading)
    left_pins = _comparison_pins(
        left,
        left_path,
        args.left_decisions,
        side="left",
        cli_pins=left_cli_pins,
    )
    right_pins = _comparison_pins(
        right,
        right_path,
        args.right_decisions,
        side="right",
        cli_pins=right_cli_pins,
    )
    left_pins.update(left_cli_pins)
    right_pins.update(right_cli_pins)
    out_dir = Path(args.out) if args.out else None
    config = SolverConfig(
        timeout_ms=args.timeout_ms,
        max_seconds=args.max_seconds,
        cross_check=args.cross_check,
        cvc5_bin=args.cvc5_bin,
        keep_smt=args.keep_smt,
    )
    if isinstance(left, FormalModel) and isinstance(right, FormalModel):
        result = compare_contracts(
            left,
            right,
            config,
            left_reading_pin=left_pins,
            right_reading_pin=right_pins,
            left_observer_id=args.left_observer,
            right_observer_id=args.right_observer,
            out_dir=out_dir,
        )
        if out_dir is not None:
            summary = write_compare_evidence_bundle(result, out_dir)
        else:
            summary = build_compare_summary(result)
    else:
        semantic_result = compare_subjects(
            left,
            right,
            config,
            left_reading_pin=left_pins,
            right_reading_pin=right_pins,
            left_observer_id=args.left_observer,
            right_observer_id=args.right_observer,
            out_dir=out_dir,
        )
        if out_dir is not None:
            summary = write_semantic_compare_evidence_bundle(semantic_result, out_dir)
        else:
            summary = build_semantic_compare_summary(semantic_result)
        result = semantic_result.comparison
    _emit_json(summary)
    return result.exit_code


def _comparison_pins(
    subject: Probe | FormalModel,
    subject_path: Path,
    decisions_arg: str | None,
    *,
    side: str,
    cli_pins: dict[str, str],
) -> dict[str, str]:
    if isinstance(subject, Probe):
        if decisions_arg is not None:
            raise UnderspecError(
                [
                    Diagnostic(
                        "invalid_authority_input",
                        f"--{side}-decisions",
                        "an Exploratory Probe cannot use a Ratified Contract decisions file",
                    )
                ]
            )
        return {}
    if decisions_arg is None:
        raise UnderspecError(
            [
                Diagnostic(
                    "missing_decisions",
                    f"--{side}-decisions",
                    f"{side} Contract requires an approved underspec.decisions/v1 file",
                )
            ]
        )
    ledger = load_decisions_file(Path(decisions_arg), model=subject)
    drift = check_prose_drift(
        subject,
        base_dir=subject_path.parent,
        expected_source_file_sha256=(
            ledger.trust_gate.source_file_sha256 if ledger.trust_gate else None
        ),
    )
    freshness = evaluate_decisions_freshness(subject, ledger, drift)
    if freshness.effective_trust_gate_status != "approved":
        raise UnderspecError(
            [
                Diagnostic(
                    "contract_not_ratified",
                    f"--{side}-decisions",
                    f"{side} Contract is {freshness.effective_trust_gate_status}, not approved",
                )
            ]
        )
    owner_pins = dict(ledger.pinned_readings)
    if cli_pins and cli_pins != owner_pins:
        raise UnderspecError(
            [
                Diagnostic(
                    "owner_pin_override",
                    f"--{side}-reading",
                    f"{side} Ratified Contract comparison cannot override owner-pinned readings",
                )
            ]
        )
    return owner_pins


def _cmd_fixture(args: argparse.Namespace) -> int:
    if args.fixture_command == "export":
        paths = _export_fixtures_from_source(Path(args.source), Path(args.out))
        result = _build_result(
            command="fixture export",
            status="fixture_exported",
            exit_code=EXIT_OK,
        )
        result["fixture_count"] = len(paths)
        result["fixture_paths"] = [str(path) for path in paths]
        result["operation"] = {
            "name": "fixture_export",
            "source": str(Path(args.source)),
            "source_class": "cache",
        }
        _emit_json(result)
        return EXIT_OK
    if args.fixture_command == "validate":
        fixture_path = Path(args.fixture)
        fixture = load_fixture_file(fixture_path, base_dir=_fixture_validation_base(fixture_path))
        result = _build_result(
            command="fixture validate",
            status="valid",
            exit_code=EXIT_OK,
        )
        result["fixture_id"] = fixture["fixture_id"]
        result["fixture_schema_version"] = fixture["schema_version"]
        result["operation"] = {"name": "fixture_validate", "source_class": "cache"}
        _emit_json(result)
        return EXIT_OK
    if args.fixture_command == "validate-adapter":
        fixture_path = Path(args.fixture)
        fixture = load_fixture_file(fixture_path, base_dir=_fixture_validation_base(fixture_path))
        adapter_result = load_adapter_result_file(Path(args.adapter_result), fixture=fixture)
        result = _build_result(
            command="fixture validate-adapter",
            status="valid",
            exit_code=EXIT_OK,
        )
        result["fixture_id"] = fixture["fixture_id"]
        result["adapter_result_schema_version"] = adapter_result["schema_version"]
        result["claim_result_count"] = len(adapter_result["claim_results"])
        result["operation"] = {
            "name": "fixture_validate_adapter",
            "source_class": "cache",
        }
        _emit_json(result)
        return EXIT_OK
    raise UnderspecError(
        [Diagnostic("missing_subcommand", "fixture", "expected fixture export or validate")]
    )


def _export_fixtures_from_source(source: Path, out: Path) -> list[Path]:
    try:
        raw = json.loads(source.read_text(encoding="utf-8"))
    except OSError as exc:
        raise UnderspecError(
            [Diagnostic("file_error", "$", f"cannot read fixture source: {exc}")]
        ) from exc
    except json.JSONDecodeError as exc:
        raise UnderspecError(
            [
                Diagnostic(
                    "json_error",
                    "$",
                    f"invalid source JSON: {exc.msg} (line {exc.lineno})",
                )
            ]
        ) from exc
    if not isinstance(raw, dict):
        raise UnderspecError([Diagnostic("invalid_schema", "$", "source must be a JSON object")])

    schema_version = raw.get("schema_version")
    if schema_version == "underspec.witness/v1":
        bundle_path = _find_bundle_for_witness(source)
        bundle = _load_bundle_json(bundle_path)
        witness_paths = [(source, raw)]
    elif schema_version == "underspec.bundle/v1":
        bundle_path = source
        bundle = raw
        witness_paths = _bundle_witnesses(source.parent, bundle)
    elif schema_version == RESULT_SCHEMA_VERSION:
        bundle_path_raw = raw.get("bundle_path")
        if not isinstance(bundle_path_raw, str) or not bundle_path_raw:
            raise UnderspecError(
                [
                    Diagnostic(
                        "missing_bundle",
                        "$.bundle_path",
                        "fixture export from a result requires an evidence bundle",
                    )
                ]
            )
        bundle_path = Path(bundle_path_raw) / "bundle.json"
        bundle = _load_bundle_json(bundle_path)
        witness_paths = _bundle_witnesses(bundle_path.parent, bundle)
    else:
        raise UnderspecError(
            [
                Diagnostic(
                    "invalid_fixture_source",
                    "$.schema_version",
                    "expected a Witness, bundle, or underspec.result/v1 result",
                )
            ]
        )

    subjects, subject_lineage = _load_bundle_subjects(bundle_path, bundle)
    project_root = _fixture_project_root(bundle_path, subject_lineage)
    operation_raw = bundle.get("operation")
    operation = operation_raw if isinstance(operation_raw, dict) else {}
    solver_params = bundle.get("solver_params") or bundle.get("solver_policy") or {}

    lineage: dict[str, Any] = {
        "source_locator": "",
        "operation": {
            "id": operation.get("name") or bundle.get("command", "check"),
            "assertion_id": operation.get("assertion_id"),
        },
        "mode": operation.get("mode") or _bundle_mode(subjects),
        "authority": operation.get("authority") or _bundle_authority(subjects),
        "tool_version": str(bundle.get("tool_version", __version__)),
        "solver": {
            "z3_version": str(bundle.get("z3_version", "")),
            "cvc5_version": bundle.get("cvc5_version"),
            "bounds": dict(solver_params),
        },
    }
    if len(subjects) == 1:
        lineage["model_locator"] = subject_lineage[0]["locator"]
    else:
        lineage["subjects"] = subject_lineage
    if not lineage["solver"]["z3_version"] or not lineage["solver"]["bounds"]:
        raise UnderspecError(
            [
                Diagnostic(
                    "missing_lineage",
                    "$.bundle",
                    "evidence bundle lacks tool or solver lineage required for fixture export",
                )
            ]
        )
    outputs: list[Path] = []
    for witness_path, witness in witness_paths:
        export_lineage = deepcopy(lineage)
        export_lineage["source_locator"] = _relative_locator(witness_path, project_root)
        if "model_locator" in export_lineage:
            export_lineage["model_locator"] = _relative_locator(
                Path(str(export_lineage["model_locator"])), project_root
            )
        if "subjects" in export_lineage:
            export_lineage["subjects"] = [
                {
                    **item,
                    "locator": _relative_locator(Path(str(item["locator"])), project_root),
                }
                for item in export_lineage["subjects"]
            ]
        target = out if len(witness_paths) == 1 else out / f"{witness['witness_id']}.fixture.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        export_fixture_file(
            subjects if len(subjects) > 1 else subjects[0],
            witness,
            lineage=export_lineage,
            out=target,
        )
        outputs.append(target)
    return outputs


def _find_bundle_for_witness(path: Path) -> Path:
    candidates = [path.parent / "bundle.json", path.parent.parent / "bundle.json"]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    raise UnderspecError(
        [
            Diagnostic(
                "missing_lineage",
                "$",
                "Witness source is not linked to an evidence bundle with solver lineage",
            )
        ]
    )


def _load_bundle_json(path: Path) -> dict[str, Any]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise UnderspecError(
            [Diagnostic("file_error", "$", f"cannot read evidence bundle: {exc}")]
        ) from exc
    except json.JSONDecodeError as exc:
        raise UnderspecError(
            [Diagnostic("json_error", "$", f"invalid bundle JSON: {exc.msg}")]
        ) from exc
    if not isinstance(raw, dict) or raw.get("schema_version") != "underspec.bundle/v1":
        raise UnderspecError(
            [Diagnostic("invalid_bundle", "$.schema_version", "invalid evidence bundle")]
        )
    return raw


def _bundle_witnesses(
    bundle_dir: Path, bundle: dict[str, Any]
) -> list[tuple[Path, dict[str, Any]]]:
    files = bundle.get("witness_files")
    if not isinstance(files, dict) or not files:
        raise UnderspecError(
            [Diagnostic("witnessless_result", "$.witness_files", "bundle has no Witnesses")]
        )
    witnesses: list[tuple[Path, dict[str, Any]]] = []
    for relative in files.values():
        if not isinstance(relative, str):
            raise UnderspecError(
                [Diagnostic("invalid_bundle", "$.witness_files", "invalid Witness path")]
            )
        path = bundle_dir / relative
        witnesses.append((path, load_witness_file(path)))
    return witnesses


def _bundle_model_path(bundle_path: Path, bundle: dict[str, Any]) -> Path:
    model_id = bundle.get("model_id")
    if not isinstance(model_id, str) or not model_id:
        raise UnderspecError(
            [Diagnostic("invalid_bundle", "$.model_id", "bundle model_id is required")]
        )
    current = bundle_path.parent
    for parent in (current, *current.parents):
        if parent.name == ".underspec":
            candidate = parent / model_id / "model.json"
            if candidate.is_file():
                return candidate
    for parent in (current, *current.parents):
        candidate = parent / "model.json"
        if candidate.is_file():
            return candidate
    raise UnderspecError(
        [
            Diagnostic(
                "model_not_found",
                "$.model_id",
                "canonical model.json could not be located from the bundle",
            )
        ]
    )


def _load_bundle_subjects(
    bundle_path: Path, bundle: dict[str, Any]
) -> tuple[list[Probe | FormalModel], list[dict[str, Any]]]:
    raw_subjects = bundle.get("subjects")
    if isinstance(raw_subjects, list) and raw_subjects:
        loaded: list[Probe | FormalModel] = []
        lineage: list[dict[str, Any]] = []
        for index, raw in enumerate(raw_subjects):
            if not isinstance(raw, dict):
                raise UnderspecError(
                    [Diagnostic("invalid_bundle", "$.subjects", "subject must be an object")]
                )
            schema = raw.get("schema_version")
            digest = raw.get("digest") or raw.get("model_ast_digest")
            subject_id = raw.get("id")
            if not isinstance(schema, str) or not isinstance(digest, str):
                raise UnderspecError(
                    [
                        Diagnostic(
                            "invalid_bundle",
                            "$.subjects",
                            "subject schema_version and digest are required",
                        )
                    ]
                )
            path, subject = _locate_exact_subject(
                bundle_path.parent, schema, str(subject_id or ""), digest
            )
            loaded.append(subject)
            lineage.append(
                {
                    "role": raw.get("role", "left" if index == 0 else "right"),
                    "locator": str(path.resolve()),
                }
            )
        return loaded, lineage

    model_path = _bundle_model_path(bundle_path, bundle)
    model = load_model_file(model_path)
    if model.id != bundle.get("model_id") or model.model_ast_digest != bundle.get(
        "model_ast_digest"
    ):
        raise UnderspecError(
            [
                Diagnostic(
                    "stale_dependency",
                    "$.bundle.model_ast_digest",
                    "bundle does not match the canonical Formal Model",
                )
            ]
        )
    return [model], [
        {
            "role": "subject",
            "locator": str(model_path.resolve()),
            "mode": "contract",
            "authority": "ratified",
        }
    ]


def _fixture_project_root(bundle_path: Path, subject_lineage: list[dict[str, Any]]) -> Path:
    for parent in (bundle_path.parent, *bundle_path.parents):
        if (parent / ".git").exists() or (parent / ".underspec").is_dir():
            return parent
    paths = [Path(str(item["locator"])).resolve().parent for item in subject_lineage]
    if paths:
        return Path(os.path.commonpath([str(path) for path in paths]))
    return bundle_path.parent


def _relative_locator(path: Path, root: Path) -> str:
    if path.is_absolute():
        return Path(os.path.relpath(path.resolve(), root.resolve())).as_posix()
    return path.as_posix()


def _fixture_validation_base(fixture_path: Path) -> Path:
    try:
        raw = json.loads(fixture_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return fixture_path.parent
    locators: list[str] = []
    origin = raw.get("origin") if isinstance(raw, dict) else None
    if isinstance(origin, dict):
        subjects = origin.get("subjects")
        if isinstance(subjects, list):
            locators.extend(
                item["locator"]
                for item in subjects
                if isinstance(item, dict) and isinstance(item.get("locator"), str)
            )
    for parent in (fixture_path.parent, *fixture_path.parents):
        if all(Path(locator).is_absolute() or (parent / locator).exists() for locator in locators):
            return parent
    return fixture_path.parent


def _locate_exact_subject(
    start: Path, schema: str, subject_id: str, digest: str
) -> tuple[Path, Probe | FormalModel]:
    candidates: list[Path] = []
    for parent in (start, *start.parents):
        candidates.extend(parent.glob("*.json"))
        if parent.name == ".underspec":
            candidates.extend(parent.glob("*/model.json"))
            candidates.extend(parent.glob("*/probes/*.json"))
            candidates.extend(parent.glob("*/probes/**/*.json"))
            break
    seen: set[Path] = set()
    for path in candidates:
        resolved = path.resolve()
        if resolved in seen or not path.is_file():
            continue
        seen.add(resolved)
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(raw, dict) or raw.get("schema_version") != schema:
            continue
        try:
            subject = (
                load_probe_file(path) if schema == PROBE_SCHEMA_VERSION else load_model_file(path)
            )
        except UnderspecError:
            continue
        if subject.id == subject_id and subject.model_ast_digest == digest:
            return path, subject
    raise UnderspecError(
        [
            Diagnostic(
                "subject_not_found",
                "$.bundle.subjects",
                f"cannot locate exact {schema} subject {subject_id!r} with digest {digest!r}",
            )
        ]
    )


def _bundle_mode(subjects: list[Probe | FormalModel]) -> str:
    modes = {"probe" if isinstance(subject, Probe) else "contract" for subject in subjects}
    return modes.pop() if len(modes) == 1 else "mixed"


def _bundle_authority(subjects: list[Probe | FormalModel]) -> str:
    authorities = {
        "agent_authored" if isinstance(subject, Probe) else "derived" for subject in subjects
    }
    if len(authorities) == 1:
        return authorities.pop()
    return "mixed"


def _cmd_check(args: argparse.Namespace) -> int:
    model_path = Path(args.model)
    model = load_model_file(model_path)
    decisions_ledger = (
        load_decisions_file(Path(args.decisions), model=model) if args.decisions else None
    )
    cli_pins = parse_reading_flags(args.reading)
    out_dir = Path(args.out) if args.out else None
    config = SolverConfig(
        timeout_ms=args.timeout_ms,
        max_seconds=args.max_seconds,
        max_profiles=args.max_profiles,
        max_witnesses_per_group=args.max_witnesses,
        cross_check=args.cross_check,
        cvc5_bin=args.cvc5_bin,
        keep_smt=args.keep_smt,
    )
    result = run_check(
        model,
        config=config,
        cli_pins=cli_pins,
        decisions_ledger=decisions_ledger,
        skip_source_check=args.skip_source_check,
        model_dir=model_path.parent,
        out_dir=out_dir,
    )
    if out_dir is not None:
        summary = write_evidence_bundle(result, out_dir)
    else:
        summary = build_check_summary(result)
    _emit_json(summary)
    return result.exit_code


def _cmd_recheck(args: argparse.Namespace) -> int:
    baseline = load_model_file(Path(args.baseline))
    revised_path = Path(args.revised)
    revised = load_model_file(revised_path)
    decisions_path = Path(args.decisions) if args.decisions else None
    decisions_ledger = (
        load_decisions_file(decisions_path, model=revised) if decisions_path else None
    )
    b_pins = parse_reading_flags(args.baseline_reading)
    r_pins = parse_reading_flags(args.reading)
    out_dir = Path(args.out) if args.out else None
    config = SolverConfig(
        timeout_ms=args.timeout_ms,
        max_seconds=args.max_seconds,
        max_profiles=args.max_profiles,
        max_witnesses_per_group=args.max_witnesses,
        cross_check=args.cross_check,
        cvc5_bin=args.cvc5_bin,
        keep_smt=args.keep_smt,
    )
    result = run_recheck(
        baseline,
        revised,
        config=config,
        baseline_pins=b_pins,
        revised_pins=r_pins,
        decisions_ledger=decisions_ledger,
        decisions_dir=decisions_path.parent if decisions_path else None,
        skip_source_check=args.skip_source_check,
        revised_dir=revised_path.parent,
        out_dir=out_dir,
    )
    if out_dir is not None:
        summary = write_evidence_bundle(result, out_dir)
    else:
        summary = build_check_summary(result)
    _emit_json(summary)
    return result.exit_code


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        code = exc.code
        if code == 0:
            return EXIT_OK
        return EXIT_INPUT_ERROR

    if args.version:
        sys.stdout.write(
            f"underspec {__version__} "
            f"(model={MODEL_SCHEMA_VERSION}, result={RESULT_SCHEMA_VERSION}, "
            f"z3={_z3_version_string()})\n"
        )
        return EXIT_OK

    if args.command in {
        "validate",
        "replay",
        "inspect",
        "lookup",
        "fixture",
        "refute",
        "compare",
        "check",
        "recheck",
    }:
        handlers = {
            "validate": _cmd_validate,
            "replay": _cmd_replay,
            "inspect": _cmd_inspect,
            "lookup": _cmd_lookup,
            "fixture": _cmd_fixture,
            "refute": _cmd_refute,
            "compare": _cmd_compare,
            "check": _cmd_check,
            "recheck": _cmd_recheck,
        }
        handler = handlers[args.command]
        try:
            return handler(args)
        except UnderspecError as exc:
            _emit_json(
                _build_result(
                    command=args.command,
                    status="input_error",
                    exit_code=EXIT_INPUT_ERROR,
                    errors=exc.diagnostics,
                )
            )
            return EXIT_INPUT_ERROR
        except Exception as exc:  # pragma: no cover - safety net for exit 1
            _emit_json(
                _build_result(
                    command=args.command,
                    status="internal_error",
                    exit_code=EXIT_INTERNAL_ERROR,
                    errors=[Diagnostic("internal_error", "$", str(exc))],
                )
            )
            return EXIT_INTERNAL_ERROR

    parser.print_help(sys.stderr)
    return EXIT_INPUT_ERROR


if __name__ == "__main__":
    raise SystemExit(main())
