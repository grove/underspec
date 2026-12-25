"""Grade and forensically analyze the live Stage 1 A2-CLI vs A2-RawZ3 (+ A4) results."""

from __future__ import annotations

import json
import statistics
import sys
from collections import Counter
from pathlib import Path
from typing import Any

REPO_ROOT = Path("/Users/geir.gronmo/projects/underspec")
sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(REPO_ROOT / "src"))

from eval.stage1.grader import GradedTrial, TrialRecord, grade_trial
from eval.stage1.models import Stage1Task, load_stage1_tasks
from eval.stage1.runner import evaluate_stage1, render_stage1_markdown, run_a2_cli_trial
from underspec.evaluate import replay_witness
from underspec.model import validate_model


def extract_tokens(usage: dict[str, Any]) -> dict[str, int]:
    """Extract token breakdown from copilot --usage-output-file JSON."""
    mm = usage.get("modelMetrics", {})
    if not mm:
        return {"total": 0, "input": 0, "output": 0, "cache_read": 0, "cache_write": 0, "reasoning": 0, "api_calls": 0}
    m = next(iter(mm.values()))
    u = m.get("usage", {})
    inp = int(u.get("inputTokens", 0))
    out = int(u.get("outputTokens", 0))
    cr = int(u.get("cacheReadTokens", 0))
    cw = int(u.get("cacheWriteTokens", 0))
    rs = int(u.get("reasoningTokens", 0))
    calls = int(m.get("requests", {}).get("count", 0))
    # inputTokens in copilot usage already includes cache_read + cache_write + uncached input
    return {
        "total": inp + out,
        "input": inp,
        "output": out,
        "cache_read": cr,
        "cache_write": cw,
        "reasoning": rs,
        "non_cached": (inp - cr) + out,
        "api_calls": calls,
    }


def main() -> None:
    tasks = load_stage1_tasks()
    task_map = {t.task_id: t for t in tasks}

    # 1. Run real A2-CLI (+ A4) across K=3
    cli_records = [run_a2_cli_trial(t, k) for t in tasks for k in range(3)]

    # 2. Load raw A2-RawZ3 trial dumps
    raw_dumps: list[dict[str, Any]] = json.loads(
        Path("/tmp/stage1-runs/raw_trials.json").read_text(encoding="utf-8")
    )

    raw_records: list[TrialRecord] = []
    forensics: list[dict[str, Any]] = []

    for dump in raw_dumps:
        tid = dump["task_id"]
        k = dump["trial_index"]
        task = task_map[tid]
        model = validate_model(task.model_raw)
        res = dump["result"] or {}
        toks = extract_tokens(dump.get("usage", {}))

        witnesses = res.get("checked_witnesses") or []
        replay_details: list[dict[str, Any]] = []
        replay_all_ok = True
        for w in witnesses:
            try:
                outcome = replay_witness(model, w)
                replay_details.append(
                    {
                        "witness_id": outcome.witness_id,
                        "kind": outcome.kind,
                        "ok": outcome.ok,
                        "message": outcome.message,
                    }
                )
                if not outcome.ok:
                    replay_all_ok = False
            except Exception as exc:
                replay_all_ok = False
                replay_details.append(
                    {
                        "witness_id": str(w.get("witness_id", "?")),
                        "kind": str(w.get("kind", "?")),
                        "ok": False,
                        "message": f"Exception: {exc}",
                    }
                )

        # Build normalized TrialRecord
        rec = TrialRecord(
            arm="A2-RawZ3",
            task_id=tid,
            trial_index=k,
            status=str(res.get("status", "incomplete")),
            exit_code=int(res.get("exit_code", 20)) if res.get("exit_code") is not None else 20,
            consistency=res.get("consistency"),
            totality=res.get("totality"),
            finding_kinds=tuple(sorted(str(x) for x in (res.get("finding_kinds") or []))),
            full_spec_clean_eligible=bool(res.get("full_spec_clean_eligible", False)),
            mus_ids=tuple(sorted(str(x) for x in (res.get("mus_ids") or []))),
            checked_witnesses=tuple(witnesses),
            authoring_bytes=int(dump["authoring_bytes"]),
            wall_clock_seconds=float(dump["wall_clock_seconds"]),
            tokens=toks["total"],
            cost_usd=0.0,
            revision_exit_code=res.get("revision_exit_code"),
            revision_wall_clock_seconds=None,
        )
        raw_records.append(rec)

        # Grade without raising so we inspect every single trial
        try:
            g = grade_trial(task, rec, strict_gates=False)
            grade_exc = None
        except Exception as exc:
            grade_exc = str(exc)
            # If replay_witness raised UnderspecError inside grade_trial, build synthetic GradedTrial
            g = GradedTrial(
                arm="A2-RawZ3",
                task_id=tid,
                trial_index=k,
                verdict_match=(
                    rec.status == task.expected_status
                    and rec.exit_code == task.expected_exit_code
                    and task.expected_finding_kinds.issubset(set(rec.finding_kinds))
                ),
                totality_match=(
                    (task.expected_totality is None or rec.totality == task.expected_totality)
                    and (task.expected_consistency is None or rec.consistency == task.expected_consistency)
                ),
                mus_match=(not task.expected_mus_ids or set(rec.mus_ids) == set(task.expected_mus_ids)),
                revision_match=(
                    (rec.revision_exit_code == task.expected_revision_exit_code)
                    if task.expected_revision_exit_code is not None and rec.revision_exit_code is not None
                    else None
                ),
                replay_ok=False,
                false_full_spec_clean=(rec.full_spec_clean_eligible and not task.expected_full_spec_clean_eligible),
                authoring_bytes=rec.authoring_bytes,
                wall_clock_seconds=rec.wall_clock_seconds,
                tokens=rec.tokens,
                cost_usd=0.0,
            )

        forensics.append(
            {
                "task_id": tid,
                "trial_index": k,
                "family": task.family,
                "verdict_match": g.verdict_match,
                "totality_match": g.totality_match,
                "mus_match": g.mus_match,
                "revision_match": g.revision_match,
                "replay_ok": g.replay_ok and replay_all_ok,
                "false_full_spec_clean": g.false_full_spec_clean,
                "grade_exception": grade_exc,
                "replay_details": replay_details,
                "observed": {
                    "status": rec.status,
                    "exit_code": rec.exit_code,
                    "consistency": rec.consistency,
                    "totality": rec.totality,
                    "finding_kinds": list(rec.finding_kinds),
                    "full_spec_clean_eligible": rec.full_spec_clean_eligible,
                    "mus_ids": list(rec.mus_ids),
                    "revision_exit_code": rec.revision_exit_code,
                },
                "expected": {
                    "status": task.expected_status,
                    "exit_code": task.expected_exit_code,
                    "consistency": task.expected_consistency,
                    "totality": task.expected_totality,
                    "finding_kinds": sorted(task.expected_finding_kinds),
                    "full_spec_clean_eligible": task.expected_full_spec_clean_eligible,
                    "mus_ids": sorted(task.expected_mus_ids),
                    "revision_exit_code": task.expected_revision_exit_code,
                },
                "authoring_bytes": rec.authoring_bytes,
                "wall_clock_seconds": rec.wall_clock_seconds,
                "script_exec_seconds": dump["script_exec_seconds"],
                "script_exec_ok": dump["script_exec_ok"],
                "tokens": toks,
            }
        )

    # Check A2-CLI strict grading
    graded_cli = [grade_trial(task_map[r.task_id], r, strict_gates=True) for r in cli_records]
    cli_hard_ok = all(g.replay_ok and not g.false_full_spec_clean for g in graded_cli)
    cli_rel = sum(
        1
        for g in graded_cli
        if g.verdict_match and g.totality_match and g.mus_match and (g.revision_match is None or g.revision_match)
    ) / len(graded_cli)

    # RawZ3 aggregate stats
    raw_hard_ok = all(f["replay_ok"] and not f["false_full_spec_clean"] for f in forensics)
    raw_verdict_ok = sum(1 for f in forensics if f["verdict_match"])
    raw_totality_ok = sum(1 for f in forensics if f["totality_match"])
    raw_mus_ok = sum(1 for f in forensics if f["mus_match"])
    raw_rev_items = [f for f in forensics if f["revision_match"] is not None]
    raw_rev_ok = sum(1 for f in raw_rev_items if f["revision_match"])
    raw_all_ok = sum(
        1
        for f in forensics
        if f["verdict_match"]
        and f["totality_match"]
        and f["mus_match"]
        and (f["revision_match"] is None or f["revision_match"])
    )
    raw_all_plus_gates = sum(
        1
        for f in forensics
        if f["verdict_match"]
        and f["totality_match"]
        and f["mus_match"]
        and (f["revision_match"] is None or f["revision_match"])
        and f["replay_ok"]
        and not f["false_full_spec_clean"]
    )
    raw_replay_fails = [f for f in forensics if not f["replay_ok"]]
    raw_false_clean = [f for f in forensics if f["false_full_spec_clean"]]

    # Try calling evaluate_stage1(strict_gates=False) if no UnderspecError occurs
    try:
        summary, _ = evaluate_stage1(tasks, cli_records, raw_records, trials_per_task=3, strict_gates=False)
        eval_md = render_stage1_markdown(summary)
        summary_dict = summary.to_dict()
    except Exception as exc:
        eval_md = f"evaluate_stage1 raised: {exc}"
        summary_dict = {"error": str(exc)}

    cli_bytes_mean = statistics.fmean(r.authoring_bytes for r in cli_records)
    raw_bytes_mean = statistics.fmean(r.authoring_bytes for r in raw_records)
    cli_secs_mean = statistics.fmean(r.wall_clock_seconds for r in cli_records)
    raw_secs_mean = statistics.fmean(r.wall_clock_seconds for r in raw_records)
    raw_script_secs = [f["script_exec_seconds"] for f in forensics if f["script_exec_seconds"] is not None]
    raw_script_mean = statistics.fmean(raw_script_secs) if raw_script_secs else 0.0
    raw_tok_total_mean = statistics.fmean(f["tokens"]["total"] for f in forensics)
    raw_tok_out_mean = statistics.fmean(f["tokens"]["output"] for f in forensics)
    raw_tok_noncache_mean = statistics.fmean(f["tokens"]["non_cached"] for f in forensics)
    raw_api_calls_mean = statistics.fmean(f["tokens"]["api_calls"] for f in forensics)
    a4_secs = [r.revision_wall_clock_seconds for r in cli_records if r.revision_wall_clock_seconds is not None]

    print("=== AGGREGATE SUMMARY ===")
    print(f"A2-CLI reliability: {cli_rel:.1%} ({len(graded_cli)}/{len(graded_cli)}), hard_gates_ok={cli_hard_ok}")
    print(f"A2-RawZ3 reliability (verdict+tot+mus+rev): {raw_all_ok}/{len(forensics)} ({raw_all_ok/len(forensics):.1%})")
    print(f"A2-RawZ3 reliability (incl. hard gates):    {raw_all_plus_gates}/{len(forensics)} ({raw_all_plus_gates/len(forensics):.1%})")
    print(f"  verdict_match:  {raw_verdict_ok}/{len(forensics)}")
    print(f"  totality_match: {raw_totality_ok}/{len(forensics)}")
    print(f"  mus_match:      {raw_mus_ok}/{len(forensics)}")
    print(f"  revision_match: {raw_rev_ok}/{len(raw_rev_items)}")
    print(f"  replay_ok:      {len(forensics) - len(raw_replay_fails)}/{len(forensics)} (fails: {len(raw_replay_fails)})")
    print(f"  false_clean:    {len(raw_false_clean)}/{len(forensics)}")
    print()
    print(f"Authoring bytes:  CLI mean={cli_bytes_mean:.0f} B | RawZ3 mean={raw_bytes_mean:.0f} B | ratio={raw_bytes_mean/cli_bytes_mean:.2f}x (total RawZ3={sum(r.authoring_bytes for r in raw_records):,} B)")
    print(f"Wall-clock time:  CLI mean={cli_secs_mean:.4f} s | RawZ3 mean={raw_secs_mean:.2f} s | ratio={raw_secs_mean/cli_secs_mean:.1f}x")
    print(f"Script exec time: RawZ3 solve.py mean={raw_script_mean:.4f} s vs CLI={cli_secs_mean:.4f} s (ratio={raw_script_mean/cli_secs_mean:.2f}x)")
    print(f"Tokens (RawZ3):   mean total={raw_tok_total_mean:,.0f} (output={raw_tok_out_mean:,.0f}, non-cached={raw_tok_noncache_mean:,.0f}, calls={raw_api_calls_mean:.1f}) | total across 42 trials={sum(f['tokens']['total'] for f in forensics):,}")
    print(f"A4 recheck:       pass={sum(1 for g in graded_cli if g.revision_match)}/{len(a4_secs)}, mean={statistics.fmean(a4_secs):.4f} s, 0 LLM tokens")
    print()
    print("=== PER-TASK BREAKDOWN ===")
    for t in tasks:
        tf = [f for f in forensics if f["task_id"] == t.task_id]
        c0 = next(r for r in cli_records if r.task_id == t.task_id and r.trial_index == 0)
        ok_n = sum(
            1
            for f in tf
            if f["verdict_match"]
            and f["totality_match"]
            and f["mus_match"]
            and (f["revision_match"] is None or f["revision_match"])
        )
        gate_n = sum(1 for f in tf if f["replay_ok"] and not f["false_full_spec_clean"])
        mb = statistics.fmean(f["authoring_bytes"] for f in tf)
        ms = statistics.fmean(f["wall_clock_seconds"] for f in tf)
        mt = statistics.fmean(f["tokens"]["total"] for f in tf)
        print(
            f"{t.task_id:27s} | rel={ok_n}/3 gates={gate_n}/3 | "
            f"bytes: {c0.authoring_bytes:4d} -> {mb:6.0f} ({mb/c0.authoring_bytes:5.1f}x) | "
            f"wall: {c0.wall_clock_seconds:.3f}s -> {ms:5.1f}s | tok={mt:7,.0f}"
        )

    print("\n=== ALL FAILURES & ANOMALIES ===")
    for f in forensics:
        issues = []
        if not f["verdict_match"]:
            issues.append(f"VERDICT(obs={f['observed']['status']}/{f['observed']['exit_code']}/{f['observed']['finding_kinds']} vs exp={f['expected']['status']}/{f['expected']['exit_code']}/{f['expected']['finding_kinds']})")
        if not f["totality_match"]:
            issues.append(f"TOTALITY(obs={f['observed']['consistency']}/{f['observed']['totality']} vs exp={f['expected']['consistency']}/{f['expected']['totality']})")
        if not f["mus_match"]:
            issues.append(f"MUS(obs={f['observed']['mus_ids']} vs exp={f['expected']['mus_ids']})")
        if f["revision_match"] is False:
            issues.append(f"REV(obs={f['observed']['revision_exit_code']} vs exp={f['expected']['revision_exit_code']})")
        if not f["replay_ok"]:
            bad_msgs = [d["message"] for d in f["replay_details"] if not d["ok"]]
            issues.append(f"REPLAY_FAIL({bad_msgs}, exc={f['grade_exception']})")
        if f["false_full_spec_clean"]:
            issues.append("FALSE_FULL_SPEC_CLEAN")
        if issues:
            print(f"  {f['task_id']} t{f['trial_index']}: " + " ; ".join(issues))

    print("\n=== evaluate_stage1 MARKDOWN ===")
    print(eval_md)

    Path("/tmp/stage1-runs/forensics.json").write_text(
        json.dumps(
            {
                "summary": summary_dict,
                "forensics": forensics,
                "cli_records": [
                    {
                        "task_id": r.task_id,
                        "trial_index": r.trial_index,
                        "status": r.status,
                        "exit_code": r.exit_code,
                        "consistency": r.consistency,
                        "totality": r.totality,
                        "finding_kinds": list(r.finding_kinds),
                        "full_spec_clean_eligible": r.full_spec_clean_eligible,
                        "mus_ids": list(r.mus_ids),
                        "authoring_bytes": r.authoring_bytes,
                        "wall_clock_seconds": round(r.wall_clock_seconds, 4),
                        "revision_exit_code": r.revision_exit_code,
                        "revision_wall_clock_seconds": round(r.revision_wall_clock_seconds, 4)
                        if r.revision_wall_clock_seconds is not None
                        else None,
                    }
                    for r in cli_records
                ],
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )


if __name__ == "__main__":
    main()
