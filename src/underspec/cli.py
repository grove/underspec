"""Underspec command-line interface (`validate` + `--version`)."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from underspec import MODEL_SCHEMA_VERSION, RESULT_SCHEMA_VERSION, __version__
from underspec.analysis import parse_reading_flags, run_check, run_recheck
from underspec.decisions import load_decisions_file
from underspec.drift import check_prose_drift
from underspec.errors import Diagnostic, UnderspecError
from underspec.evaluate import load_witness_file, replay_witness
from underspec.evidence import build_check_summary, write_evidence_bundle
from underspec.model import load_model_file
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
    model = load_model_file(Path(args.model))
    outcomes = []
    for witness_arg in args.witnesses:
        wpath = Path(witness_arg)
        raw = load_witness_file(wpath)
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
        model_id=model.id,
        model_ast_digest=model.model_ast_digest,
        source_clauses_digest=model.source_clauses_digest,
        full_spec_clean_eligible=False,
        clean_scope=None,
        coverage_summary=model.coverage_summary,
    )
    result["digest_match"] = all_digest_match
    result["findings"] = findings
    result["replayed_witnesses"] = [o.to_dict() for o in outcomes]
    _emit_json(result)
    return exit_code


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

    if args.command in {"validate", "replay", "check", "recheck"}:
        handlers = {
            "validate": _cmd_validate,
            "replay": _cmd_replay,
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
