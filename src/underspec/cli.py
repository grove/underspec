"""Underspec command-line interface (`validate` + `--version`)."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from underspec import MODEL_SCHEMA_VERSION, RESULT_SCHEMA_VERSION, __version__
from underspec.drift import check_prose_drift
from underspec.errors import Diagnostic, UnderspecError
from underspec.model import load_model_file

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
    return parser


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

    if args.command == "validate":
        try:
            return _cmd_validate(args)
        except UnderspecError as exc:
            _emit_json(
                _build_result(
                    command="validate",
                    status="input_error",
                    exit_code=EXIT_INPUT_ERROR,
                    errors=exc.diagnostics,
                )
            )
            return EXIT_INPUT_ERROR
        except Exception as exc:  # pragma: no cover - safety net for exit 1
            _emit_json(
                _build_result(
                    command="validate",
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
