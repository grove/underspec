"""Evidence bundle writer, stdout summary builder, and deterministic `trust_gate.md` renderer."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from underspec import RESULT_SCHEMA_VERSION, __version__
from underspec.analysis import CheckResult
from underspec.typesys import canonical_json

# ---------------------------------------------------------------------------
# Deterministic template-English rendering of canonical typed AST (ADR-0004)
# ---------------------------------------------------------------------------


def render_ast_english(ast: dict[str, Any]) -> str:
    """Render a canonical typed AST into deterministic, zero-solver-syntax English."""
    op = ast["op"]
    if op == "const":
        val = ast["value"]
        if val is None:
            return "none"
        if isinstance(val, bool):
            return "true" if val else "false"
        if isinstance(val, str):
            return f'"{val}"'
        return str(val)
    if op == "var":
        name = ast["name"]
        if name == "x":
            return "input"
        if name == "b":
            return "output"
        return str(name)
    if op == "field":
        return f"{render_ast_english(ast['target'])}.{ast['field']}"
    if op == "record":
        parts = [f"{k}={render_ast_english(v)}" for k, v in ast["fields"].items()]
        return f"({', '.join(parts)})"
    if op == "seq_lit":
        return f"sequence [{', '.join(render_ast_english(i) for i in ast['items'])}]"
    if op == "set_lit":
        return f"set {{{', '.join(render_ast_english(i) for i in ast['items'])}}}"
    if op == "if":
        return (
            f"if {render_ast_english(ast['cond'])} "
            f"then {render_ast_english(ast['then'])} "
            f"otherwise {render_ast_english(ast['else'])}"
        )
    if op == "let":
        return (
            f"let {ast['name']} be {render_ast_english(ast['value'])}, "
            f"then {render_ast_english(ast['body'])}"
        )
    if op == "quant":
        q = ast["quant"]
        b = ast["binder"]
        dom = ast["domain"]
        if dom["kind"] == "range":
            dom_text = (
                f"range [{render_ast_english(dom['start'])}, {render_ast_english(dom['end'])})"
            )
        else:
            dom_text = render_ast_english(dom["expr"])
        body_text = render_ast_english(ast["body"])
        if q == "forall":
            return f"for every {b} in {dom_text}, {body_text}"
        if q == "exists":
            return f"there exists {b} in {dom_text} such that {body_text}"
        if q == "sum":
            return f"sum of {body_text} over {b} in {dom_text}"
        if q == "count":
            return f"count of {b} in {dom_text} where {body_text}"
        return f"{q} {b} in {dom_text}: {body_text}"
    if op == "call":
        return _render_call_english(ast["name"], ast["args"])
    return str(op)


def _render_call_english(name: str, args: list[dict[str, Any]]) -> str:
    r = [render_ast_english(a) for a in args]
    if name == "not":
        return f"not ({r[0]})"
    if name == "neg":
        return f"-({r[0]})"
    if name == "and":
        return f"({r[0]} AND {r[1]})"
    if name == "or":
        return f"({r[0]} OR {r[1]})"
    if name == "implies":
        return f"if {r[0]} then {r[1]}"
    if name == "iff":
        return f"({r[0]}) if and only if ({r[1]})"
    cmp_words = {
        "==": "equals",
        "!=": "does not equal",
        "<": "is strictly less than",
        "<=": "is at most",
        ">": "is strictly greater than",
        ">=": "is at least",
    }
    if name in cmp_words:
        return f"{r[0]} {cmp_words[name]} {r[1]}"
    if name in {"+", "-", "*"}:
        return f"({r[0]} {name} {r[1]})"
    if name == "div":
        return f"Euclidean quotient of {r[0]} divided by {r[1]}"
    if name == "mod":
        return f"Euclidean remainder of {r[0]} divided by {r[1]}"
    if name == "div_or":
        return f"Euclidean quotient of {r[0]} divided by {r[1]} (or {r[2]} if divisor is 0)"
    if name == "mod_or":
        return f"Euclidean remainder of {r[0]} divided by {r[1]} (or {r[2]} if divisor is 0)"
    if name == "some":
        return f"present({r[0]})"
    if name == "is_none":
        return f"{r[0]} is absent"
    if name == "is_some":
        return f"{r[0]} is present"
    if name == "coalesce":
        return f"{r[0]} (defaulting to {r[1]} if absent)"
    if name == "len":
        return f"length of {r[0]}"
    if name == "get":
        return f"element {r[1]} of {r[0]} (or {r[2]} if out of range)"
    if name == "contains":
        return f"{r[0]} contains {r[1]}"
    if name == "distinct":
        return f"all elements of {r[0]} are distinct"
    if name == "to_set":
        return f"unique elements of {r[0]}"
    if name == "subset":
        return f"{r[0]} is a subset of {r[1]}"
    if name == "union":
        return f"union of {r[0]} and {r[1]}"
    if name == "inter":
        return f"intersection of {r[0]} and {r[1]}"
    if name == "diff":
        return f"difference of {r[0]} minus {r[1]}"
    if name == "min":
        return f"minimum of {r[0]} and {r[1]}"
    if name == "max":
        return f"maximum of {r[0]} and {r[1]}"
    if name == "abs":
        return f"absolute value of {r[0]}"
    return f"{name}({', '.join(r)})"


# ---------------------------------------------------------------------------
# Summary JSON & full bundle writer
# ---------------------------------------------------------------------------


def build_check_summary(result: CheckResult, *, bundle_path: str | None = None) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "schema_version": RESULT_SCHEMA_VERSION,
        "tool_version": __version__,
        "command": result.command,
        "status": result.status,
        "exit_code": result.exit_code,
        "model_id": result.model.id,
        "model_ast_digest": result.model.model_ast_digest,
        "source_clauses_digest": result.model.source_clauses_digest,
        "full_spec_clean_eligible": result.full_spec_clean_eligible,
        "clean_scope": result.clean_scope,
        "reading_profile": dict(result.reading_profile),
        "coverage_summary": dict(result.model.coverage_summary),
        "incomplete_reasons": list(result.incomplete_reasons),
        "findings": [fg.to_summary_dict(sample_cap=3) for fg in result.findings],
        "errors": [],
        "bundle_path": bundle_path,
    }
    if result.warnings:
        payload["warnings"] = [w.to_dict() for w in result.warnings]
    if result.decisions_freshness is not None:
        payload["decisions_freshness"] = result.decisions_freshness.to_dict()
    return payload


def render_trust_gate_md(result: CheckResult) -> str:
    """Render the four zero-solver-syntax Model Trust Gate artifacts (ADR-0004)."""
    model = result.model
    cov = model.coverage_summary
    lines: list[str] = [
        f"# Model Trust Gate — {model.title} (`{model.id}`)",
        "",
        f"- **Status:** `{result.status}` (exit `{result.exit_code}`)",
        f"- **Clean scope:** `{result.clean_scope}` | "
        f"**full_spec_clean_eligible:** `{str(result.full_spec_clean_eligible).lower()}`",
        f"- **Model AST digest:** `{model.model_ast_digest}`",
        f"- **Source clauses digest:** `{model.source_clauses_digest}`",
        "",
        "## 1. Coverage & Assumption Card",
        "",
        "| Bucket | Count |",
        "| --- | ---: |",
        f"| `modeled` | {cov['modeled']} |",
        f"| `competing_readings` | {cov['competing_readings']} |",
        f"| `abstracted` | {cov['abstracted']} |",
        f"| `unmodeled_unsupported` | {cov['unmodeled_unsupported']} |",
        f"| `non_normative` | {cov['non_normative']} |",
        "",
    ]
    if model.assumptions:
        lines.extend(["### Modeling Assumptions", ""])
        for a in model.assumptions:
            note = f" — {a.note}" if a.note else ""
            lines.append(
                f"- **{a.id}** (clauses {', '.join(a.source_clauses)}): "
                f"{render_ast_english(a.ast)}{note}"
            )
        lines.append("")
    else:
        lines.extend(["_No explicit Modeling Assumptions declared._", ""])

    if result.incomplete_reasons:
        lines.extend(
            [
                f"**Incomplete reasons:** {', '.join(f'`{r}`' for r in result.incomplete_reasons)}",
                "",
            ]
        )

    lines.extend(
        [
            "## 2. Clause Provenance Table",
            "",
            "| Clause | Bucket | Verbatim excerpt | Encoded rendering |",
            "| --- | --- | --- | --- |",
        ]
    )
    render_by_clause: dict[str, list[str]] = {}
    for d in model.domain_constraints:
        for cid in d.source_clauses:
            render_by_clause.setdefault(cid, []).append(
                f"domain `{d.id}`: {render_ast_english(d.ast)}"
            )
    for a in model.assumptions:
        for cid in a.source_clauses:
            render_by_clause.setdefault(cid, []).append(
                f"assumption `{a.id}`: {render_ast_english(a.ast)}"
            )
    for o in model.obligations:
        for cid in o.source_clauses:
            render_by_clause.setdefault(cid, []).append(
                f"obligation `{o.id}`: {render_ast_english(o.ast)}"
            )
    for grp in model.competing_readings:
        for cid in grp.source_clauses:
            opts = "; ".join(f"`{r.id}`: {render_ast_english(r.ast)}" for r in grp.readings)
            render_by_clause.setdefault(cid, []).append(f"competing `{grp.id}` ({opts})")
    for ov in model.coverage_overrides:
        render_by_clause.setdefault(ov.clause_id, []).append(f"{ov.status}: {ov.reason}")

    for clause in model.clauses:
        bucket = model.coverage_ledger[clause.id]
        excerpt = clause.text.replace("|", "\\|").replace("\n", " ")
        rendered = "<br>".join(render_by_clause.get(clause.id, ["—"])).replace("|", "\\|")
        lines.append(f"| `{clause.id}` | `{bucket}` | {excerpt} | {rendered} |")
    lines.append("")

    lines.extend(["## 3. Sanity Witness Pack", ""])
    if result.sanity_witnesses:
        lines.append("### Admitted scenarios")
        for sw in result.sanity_witnesses:
            lines.append(
                f"- `{sw['witness_id']}`: input `{canonical_json(sw['input'])}` → "
                f"output `{canonical_json(sw['behavior'])}`"
            )
        lines.append("")
    splits = [w for w in result.witnesses if w["kind"] == "reading_split"]
    if splits:
        lines.append("### Splitting Witnesses")
        for sw in splits:
            lines.append(
                f"- `{sw['witness_id']}` (`{sw['competing_group_id']}`): "
                f"input `{canonical_json(sw['input'])}`, output `{canonical_json(sw['behavior'])}` "
                f"— accepted by `{sw['accepted_by']}`, rejected by `{sw['rejected_by']}`"
            )
        lines.append("")
    divs = [w for w in result.witnesses if w["kind"] == "divergence"]
    if divs:
        lines.append("### Sample Divergences")
        for dw in divs[:5]:
            perm = f" (permitted by {', '.join(dw['permitted_by'])})" if dw["permitted_by"] else ""
            lines.append(
                f"- `{dw['witness_id']}` (`{dw['observer_id']}`{perm}): "
                f"input `{canonical_json(dw['input'])}` -> "
                f"`{canonical_json(dw['behavior'])}` "
                f"({canonical_json(dw['observer_values'][0])}) vs. "
                f"`{canonical_json(dw['behavior_alt'])}` "
                f"({canonical_json(dw['observer_values'][1])})"
            )
        lines.append("")
    if not result.sanity_witnesses and not splits and not divs:
        lines.extend(["_No concrete witness scenarios recorded._", ""])

    lines.extend(["## 4. Minimal Conflict Cores", ""])
    core_findings = [fg for fg in result.findings if fg.blame_core]
    if core_findings:
        for fg in core_findings:
            items = ", ".join(
                f"`{b.id}` ({b.kind}, clauses {', '.join(b.source_clauses)})" for b in fg.blame_core
            )
            lines.append(f"- **{fg.kind}** (`{fg.group_id}`): {items}")
    else:
        lines.append("_No unsatisfiable conflict cores found._")
    lines.append("")
    return "\n".join(lines)


def write_evidence_bundle(result: CheckResult, out_dir: Path) -> dict[str, Any]:
    """Write `summary.json`, `bundle.json`, `trust_gate.md`, and `witnesses/*.json`."""
    out_dir.mkdir(parents=True, exist_ok=True)
    witnesses_dir = out_dir / "witnesses"
    witnesses_dir.mkdir(parents=True, exist_ok=True)

    summary = build_check_summary(result, bundle_path=str(out_dir))
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")

    # Save all unique standalone witnesses (including sanity witnesses).
    saved_wids: dict[str, str] = {}
    for w in (*result.sanity_witnesses, *result.witnesses):
        if w.get("schema_version") != "underspec.witness/v1":
            continue
        wid = w["witness_id"]
        if wid in saved_wids:
            continue
        rel = f"witnesses/{wid}.json"
        (out_dir / rel).write_text(json.dumps(w, indent=2) + "\n", encoding="utf-8")
        saved_wids[wid] = rel

    trust_gate_md = render_trust_gate_md(result)
    (out_dir / "trust_gate.md").write_text(trust_gate_md, encoding="utf-8")

    bundle: dict[str, Any] = {
        "schema_version": "underspec.bundle/v1",
        "tool_version": __version__,
        "z3_version": result.z3_version,
        "cvc5_version": result.cvc5_version,
        "solver_params": result.solver_params,
        "model_id": result.model.id,
        "model_ast_digest": result.model.model_ast_digest,
        "source_clauses_digest": result.model.source_clauses_digest,
        "status": result.status,
        "exit_code": result.exit_code,
        "full_spec_clean_eligible": result.full_spec_clean_eligible,
        "clean_scope": result.clean_scope,
        "total_profile_count": result.total_profile_count,
        "reading_profile": dict(result.reading_profile),
        "coverage_ledger": dict(sorted(result.model.coverage_ledger.items())),
        "coverage_summary": dict(result.model.coverage_summary),
        "incomplete_reasons": list(result.incomplete_reasons),
        "profiles": [p.to_dict() for p in result.profiles_evaluated],
        "findings": [fg.to_bundle_dict() for fg in result.findings],
        "witness_files": saved_wids,
        "warnings": [w.to_dict() for w in result.warnings],
    }
    (out_dir / "bundle.json").write_text(json.dumps(bundle, indent=2) + "\n", encoding="utf-8")
    return summary
