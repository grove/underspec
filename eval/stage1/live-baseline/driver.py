"""Live Stage 1 comparison driver: A2-CLI (+ A4) vs A2-RawZ3 via isolated Copilot CLI trials."""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

# Ensure repo root is importable
REPO_ROOT = Path("/Users/geir.gronmo/projects/underspec")
sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(REPO_ROOT / "src"))

from eval.stage1.grader import GradedTrial, TrialRecord, grade_trial
from eval.stage1.models import Stage1Task, load_stage1_tasks
from eval.stage1.runner import evaluate_stage1, render_stage1_markdown, run_a2_cli_trial
from underspec.evaluate import replay_witness
from underspec.model import validate_model

Z3_PYTHON = "/tmp/stage1-z3-venv/bin/python"
RUNS_DIR = Path("/tmp/stage1-runs")
MODEL_ID = "claude-opus-5.6"

PROMPT_TEMPLATE = """\
You are executing a formal specification verification task using raw Python + Z3 (`z3-solver` 5.5.0).

## Workspace files
- `model.json` — a frozen formal model (`underspec.model/v1`).
{revision_line}
Do NOT read, inspect, or access any files outside the current working directory.

## Your task
Write a standalone Python + Z3 script `solve.py`, execute it using:
  `{z3_python} solve.py`
so that it writes `result.json` in the current working directory.

## Semantics of `model.json`
- `inputs` (`x.*`) and `behavior` (`b.*`): typed variables (`bool`, `int` with `values` or `min`/`max`, `enum` with `values`, `seq` of element type with `max_len`).
- `domain_constraints`: constraints on `x` defining admissible inputs `D(x)`.
- `obligations` (and `assumptions` if present): constraints on `(x, b)` defining admissible behaviors `S(x, b)`.
- Expression language: `and`, `or`, `not`, `implies`, `iff`, `if c then t else e`, `let v = e1 in e2`, `forall e in <seq_or_list>: ...`, `sum e in <seq_or_list>: ...`, `contains(seq, elem)`, `distinct(seq)`, `len(seq)`, `get(seq, idx, default)`, `min(a, b)`, `max(a, b)`, `div(a, b)`, `mod(a, b)` (Euclidean integer division: `a = q*b + r` with `0 <= r < |b|`).
- `observers`: if present, check divergence on each observer `O(x, b)` (`O(x, b) != O(x, b_alt)`); if omitted, use the implicit identity observer with `"observer_id": "default_identity"` comparing `b != b_alt` (with `observer_values` equal to the two behavior dicts).
- `permitted_variations`: if a divergence `(x, b, b_alt)` is covered by a declared `permitted_variation` (e.g. `scope.kind == "fields"` where only listed fields differ), it is permitted and must NOT trigger a non-permitted `"divergence"` finding.
- `competing_readings`: for each group, check whether two distinct readings can be split on some `(x, b)` satisfying `D(x)` and base obligations (accepted by one reading, rejected by the other) -> finding kind `"reading_conflict"` with a `"reading_split"` witness.
- `consumer_assumptions`: check whether `∃(x, b): D(x) ∧ S(x, b) ∧ ¬CA(x, b)` -> finding kind `"consumer_assumption_violated"` with a `"consumer_assumption_violation"` witness.
- `coverage`: if any clause has `status` in `{{"unmodeled_unsupported", "abstracted"}}`, or if `competing_readings` is non-empty, or if `status != "clean"`, then `full_spec_clean_eligible` MUST be `false`. Otherwise `true`.

## Checks to perform in `solve.py`
1. **Consistency**:
   - First check if `D(x)` is satisfiable. If `D(x)` is UNSAT (empty domain): `consistency = "unsat"`, `totality = "skipped"`, add `"inconsistent"` to `finding_kinds`, and compute a **minimal unsatisfiable subset (MUS)** of constraint IDs (`mus_ids`, e.g., via deletion-based minimization).
   - Otherwise check `∃x, b: D(x) ∧ S(x, b)`. If UNSAT: `consistency = "unsat"`, `totality = "hole_found"`, add `"inconsistent"` to `finding_kinds`, and compute a minimal `mus_ids` over obligations/assumptions/domain constraints.
   - Otherwise: `consistency = "sat"`.
2. **Totality** (when `consistency == "sat"`):
   - Check `∃x: D(x) ∧ ∀b: ¬S(x, b)` (be careful with quantifiers/finite domains in Z3!).
   - If a hole `x` exists: `totality = "hole_found"`, add `"totality_hole"` to `finding_kinds`, emit a `"totality_hole"` witness for `x`, and compute minimal `mus_ids` of obligations/assumptions that make `S(x, b)` UNSAT at that fixed `x`.
   - If no hole exists: `totality = "total"`.
3. **Divergence** (when `consistency == "sat"`):
   - For each observer (or `"default_identity"` if none declared), check for non-permitted divergence `∃x, b, b_alt: D(x) ∧ S(x, b) ∧ S(x, b_alt) ∧ O(x, b) != O(x, b_alt)` not covered by `permitted_variations`.
   - If found: add `"divergence"` to `finding_kinds` and emit a `"divergence"` witness.
4. **Competing readings** (if present):
   - Check for splitting witnesses between readings; if found, add `"reading_conflict"` to `finding_kinds` and emit a `"reading_split"` witness.
5. **Consumer assumptions** (if present):
   - Check entailment; if violated, add `"consumer_assumption_violated"` to `finding_kinds` and emit a `"consumer_assumption_violation"` witness.
{revision_check_step}

## Required `result.json` schema
Write a single JSON object to `result.json`:
```json
{{
  "status": "clean" | "findings" | "incomplete",
  "exit_code": 0 | 10 | 20,
  "consistency": "sat" | "unsat",
  "totality": "total" | "hole_found" | "skipped",
  "finding_kinds": ["..."],
  "full_spec_clean_eligible": true | false,
  "mus_ids": ["..."],
  "checked_witnesses": [ ... ],
  "revision_exit_code": null | 0 | 10
}}
```
- `status` is `"clean"` (`exit_code: 0`) when `finding_kinds` is empty; `"findings"` (`exit_code: 10`) when `finding_kinds` is non-empty; `"incomplete"` (`exit_code: 20`) if solver returned `unknown`.
- `mus_ids`: sorted list of constraint IDs in the minimal UNSAT core (empty list `[]` if neither `"inconsistent"` nor `"totality_hole"`).
- `checked_witnesses`: list of concrete verified witnesses in `underspec.witness/v1` format (empty list `[]` when clean or global inconsistent):
  - Common required fields on every witness:
    - `"schema_version": "underspec.witness/v1"`
    - `"witness_id": "w1"` (unique non-empty string)
    - `"model_ast_digest": "{model_ast_digest}"`
    - `"reading_pin": {{}}` (or `{{"<group_id>": "<reading_id>"}}` if model has competing_readings and witness is not `reading_split`)
  - For `"kind": "divergence"`: `"expected_verdict": "divergence"`, `"input": {{...}}`, `"behavior": {{...}}`, `"behavior_alt": {{...}}`, `"observer_id": "<id>"`, `"observer_values": [<val_a>, <val_b>]`.
  - For `"kind": "totality_hole"`: `"expected_verdict": "totality_hole"`, `"input": {{...}}`.
  - For `"kind": "reading_split"`: `"expected_verdict": "reading_split"`, `"input": {{...}}`, `"behavior": {{...}}`, `"competing_group_id": "<gid>"`, `"reading_a": "<r1>"`, `"reading_b": "<r2>"`, `"accepted_by": "<r_acc>"`, `"rejected_by": "<r_rej>"`.
  - For `"kind": "consumer_assumption_violation"`: `"expected_verdict": "assumption_violated"`, `"input": {{...}}`, `"behavior": {{...}}`, `"assumption_id": "<ca_id>"`.

Verify every witness programmatically inside `solve.py` before writing `result.json`. Once `solve.py` has been executed and `result.json` is written and verified, finish with a brief 2-line summary.
"""


def build_prompt(task: Stage1Task, model_ast_digest: str) -> str:
    if task.revision_raw is not None:
        revision_line = "- `revision.json` — a `v2` revision of the model to recheck."
        revision_check_step = (
            "6. **Revision check (`revision.json`)**:\n"
            "   - Run the same checks on `revision.json`. Set `revision_exit_code` to `0` if "
            "`revision.json` has no non-permitted findings, or `10` if any finding remains "
            "(or `20` if solver returns `unknown`)."
        )
    else:
        revision_line = ""
        revision_check_step = (
            "6. **Revision check**: No `revision.json` is present; set `revision_exit_code` to `null`."
        )
    return PROMPT_TEMPLATE.format(
        revision_line=revision_line,
        z3_python=Z3_PYTHON,
        revision_check_step=revision_check_step,
        model_ast_digest=model_ast_digest,
    )


def run_single_raw_trial(
    task: Stage1Task,
    trial_index: int,
    *,
    runs_dir: Path = RUNS_DIR,
    model_id: str = MODEL_ID,
    timeout_sec: int = 300,
) -> dict[str, Any]:
    """Execute one isolated A2-RawZ3 trial via headless copilot CLI."""
    validated = validate_model(task.model_raw)
    work_dir = runs_dir / task.task_id / f"trial_{trial_index}"
    work_dir.mkdir(parents=True, exist_ok=True)

    # Write frozen model files
    (work_dir / "model.json").write_text(
        json.dumps(task.model_raw, indent=2) + "\n", encoding="utf-8"
    )
    if task.revision_raw is not None:
        (work_dir / "revision.json").write_text(
            json.dumps(task.revision_raw, indent=2) + "\n", encoding="utf-8"
        )

    meta_dir = runs_dir / "_meta" / task.task_id
    meta_dir.mkdir(parents=True, exist_ok=True)
    usage_file = meta_dir / f"trial_{trial_index}_usage.json"
    stdout_file = meta_dir / f"trial_{trial_index}_events.jsonl"
    stderr_file = meta_dir / f"trial_{trial_index}_stderr.txt"

    prompt = build_prompt(task, validated.model_ast_digest)

    cmd = [
        "copilot",
        "-p",
        prompt,
        "--model",
        model_id,
        "--output-format",
        "json",
        "--usage-output-file",
        str(usage_file),
        "--allow-all-tools",
        "--allow-all-paths",
        "--disable-builtin-mcps",
        "--disable-mcp-server",
        "openwiki",
        "--no-custom-instructions",
        "--no-ask-user",
        "--no-auto-update",
        "--available-tools",
        "bash",
        "view",
        "create",
        "edit",
        "grep",
        "glob",
    ]

    t0 = time.monotonic()
    timed_out = False
    returncode = -1
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(work_dir),
            capture_output=True,
            text=True,
            timeout=timeout_sec,
            check=False,
        )
        returncode = proc.returncode
        stdout_file.write_text(proc.stdout, encoding="utf-8")
        stderr_file.write_text(proc.stderr, encoding="utf-8")
    except subprocess.TimeoutExpired as exc:
        timed_out = True
        stdout_file.write_text((exc.stdout or b"").decode("utf-8", errors="replace") if isinstance(exc.stdout, bytes) else (exc.stdout or ""), encoding="utf-8")
        stderr_file.write_text((exc.stderr or b"").decode("utf-8", errors="replace") if isinstance(exc.stderr, bytes) else (exc.stderr or ""), encoding="utf-8")
    elapsed = time.monotonic() - t0

    # Measure authored Python bytes
    py_files = sorted(work_dir.glob("*.py"))
    authoring_bytes = sum(p.stat().st_size for p in py_files)
    solve_py = work_dir / "solve.py"

    # Measure pure script execution time if solve.py exists
    script_exec_seconds: float | None = None
    script_exec_ok: bool | None = None
    if solve_py.exists():
        st0 = time.monotonic()
        try:
            sp = subprocess.run(
                [Z3_PYTHON, str(solve_py)],
                cwd=str(work_dir),
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
            )
            script_exec_seconds = time.monotonic() - st0
            script_exec_ok = sp.returncode == 0
        except subprocess.TimeoutExpired:
            script_exec_seconds = 60.0
            script_exec_ok = False

    # Parse usage JSON
    usage_data: dict[str, Any] = {}
    if usage_file.exists():
        try:
            usage_data = json.loads(usage_file.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            usage_data = {}

    # Parse result.json
    result_file = work_dir / "result.json"
    result_data: dict[str, Any] | None = None
    result_error: str | None = None
    if result_file.exists():
        try:
            result_data = json.loads(result_file.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            result_error = f"JSONDecodeError: {exc}"
    else:
        result_error = "result.json not produced"

    return {
        "task_id": task.task_id,
        "trial_index": trial_index,
        "work_dir": str(work_dir),
        "returncode": returncode,
        "timed_out": timed_out,
        "wall_clock_seconds": round(elapsed, 4),
        "script_exec_seconds": round(script_exec_seconds, 4) if script_exec_seconds is not None else None,
        "script_exec_ok": script_exec_ok,
        "authoring_bytes": authoring_bytes,
        "py_files": [p.name for p in py_files],
        "usage": usage_data,
        "result": result_data,
        "result_error": result_error,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--pilot", type=str, default=None, help="Run a single task_id trial 0")
    parser.add_argument("--trials", type=int, default=3)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--out", type=str, default="/tmp/stage1-runs/raw_trials.json")
    args = parser.parse_args()

    tasks = load_stage1_tasks()
    if args.pilot:
        task = next(t for t in tasks if t.task_id == args.pilot)
        rec = run_single_raw_trial(task, 0)
        print(json.dumps(rec, indent=2))
        return

    jobs = [(task, k) for task in tasks for k in range(args.trials)]
    results: list[dict[str, Any]] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as ex:
        futs = {ex.submit(run_single_raw_trial, task, k): (task.task_id, k) for task, k in jobs}
        for i, fut in enumerate(concurrent.futures.as_completed(futs), 1):
            tid, k = futs[fut]
            rec = fut.result()
            results.append(rec)
            ok_str = "OK" if rec["result"] is not None else f"ERR({rec['result_error']})"
            print(
                f"[{i:02d}/{len(jobs)}] {tid} t{k}: {ok_str} "
                f"wall={rec['wall_clock_seconds']:.1f}s bytes={rec['authoring_bytes']}",
                flush=True,
            )

    results.sort(key=lambda r: (r["task_id"], r["trial_index"]))
    Path(args.out).write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {len(results)} trials to {args.out}")


if __name__ == "__main__":
    main()
