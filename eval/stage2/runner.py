"""Offline participant runner for preregistered Stage 2 trials."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from eval.stage2.manifest import BudgetParity, Stage2Manifest, Stage2TaskEntry
from eval.stage2.workspace import build_scrubbed_workspace

_ARM_NAMES = frozenset({"A0", "A1", "A3", "A4-Baseline", "A4-Underspec"})


@dataclass(frozen=True, slots=True)
class Stage2Trial:
    task: Stage2TaskEntry
    arm: str
    trial_index: int
    phase: str


def prepare_trial_workspace(
    pack_root: Path,
    trial_root: Path,
    task: Stage2TaskEntry,
    budget: BudgetParity,
    *,
    arm: str,
    trial_index: int,
    phase: str,
    skill_path: Path | None = None,
    prior_workspace: Path | None = None,
) -> Path:
    """Create one isolated participant workspace with no grader-only material."""
    if arm not in _ARM_NAMES:
        raise ValueError(f"unknown arm {arm!r}")
    if phase not in {"v1", "v2"}:
        raise ValueError(f"phase must be v1 or v2, got {phase!r}")
    source_relative = task.v1_path if phase == "v1" else task.v2_path
    source = pack_root / source_relative
    relative_name = f"SPEC-{phase.upper()}.md"
    spec_files = {relative_name: source}
    if arm in {"A1", "A3", "A4-Baseline", "A4-Underspec"}:
        if skill_path is None or not skill_path.is_file():
            raise ValueError("methodology arms require the pinned SKILL.md")
        spec_files["SKILL.md"] = skill_path
    workspace = build_scrubbed_workspace(
        spec_files,
        trial_root / f"{task.task_id}-{arm}-{trial_index}-{phase}",
        arm=arm,
        task_id=task.task_id,
        budget=budget,
    )
    if "SKILL.md" in spec_files:
        (workspace / "SKILL.md").chmod(0o444)
    if arm.startswith("A4-") and prior_workspace is None:
        raise ValueError(f"{arm} requires the matched v1 participant workspace")
    if prior_workspace is not None:
        _seed_prior_artifacts(workspace, prior_workspace, arm=arm)
    return workspace


def build_copilot_command(
    workspace: Path,
    trial: Stage2Trial,
    *,
    model: str,
    usage_path: Path,
    output_path: Path,
    copilot_bin: str = "copilot",
) -> list[str]:
    """Build the frozen non-interactive participant invocation."""
    return [
        copilot_bin,
        "-C",
        str(workspace),
        "--model",
        model,
        "--no-ask-user",
        "--no-custom-instructions",
        "--no-auto-update",
        "--disable-client-telemetry",
        "--disable-builtin-mcps",
        "--disable-mcp-server",
        "openwiki",
        "--excluded-tools",
        "web_fetch",
        "--sync-session",
        "off",
        "--allow-all-tools",
        "--output-format",
        "json",
        "--usage-output-file",
        str(usage_path),
        "-p",
        _participant_prompt(trial),
        "--share",
        str(output_path),
    ]


def run_trial(
    workspace: Path,
    trial: Stage2Trial,
    *,
    model: str,
    max_wall_seconds: float,
    result_dir: Path,
    underspec_bin_dir: Path | None = None,
    copilot_bin: str = "copilot",
) -> dict[str, Any]:
    """Run one participant trial and persist transcript/usage/exit metadata."""
    result_dir.mkdir(parents=True, exist_ok=True)
    usage_path = result_dir / "usage.json"
    transcript_path = result_dir / "transcript.jsonl"
    command = build_copilot_command(
        workspace,
        trial,
        model=model,
        usage_path=usage_path,
        output_path=result_dir / "session.md",
        copilot_bin=copilot_bin,
    )
    env = os.environ.copy()
    if trial.arm in {"A3", "A4-Underspec"}:
        if underspec_bin_dir is None:
            raise ValueError(f"{trial.arm} requires an installed Underspec CLI directory")
        env["PATH"] = f"{underspec_bin_dir}{os.pathsep}{env.get('PATH', '')}"
    started = time.monotonic()
    timed_out = False
    try:
        proc = subprocess.run(
            command,
            cwd=workspace,
            env=env,
            capture_output=True,
            text=True,
            timeout=max_wall_seconds,
            check=False,
        )
        stdout = proc.stdout
        stderr = proc.stderr
        return_code = proc.returncode
    except subprocess.TimeoutExpired as exc:
        timed_out = True
        stdout = _decode_output(exc.stdout)
        stderr = _decode_output(exc.stderr)
        return_code = 124
    elapsed = time.monotonic() - started
    transcript_path.write_text(stdout, encoding="utf-8")
    (result_dir / "stderr.txt").write_text(stderr, encoding="utf-8")
    usage = _load_optional_json(usage_path)
    result = {
        "trial_uid": f"{trial.task.task_id}-{trial.arm}-{trial.trial_index}-{trial.phase}",
        "task_id": trial.task.task_id,
        "arm": trial.arm,
        "trial_index": trial.trial_index,
        "phase": trial.phase,
        "model": model,
        "command": command,
        "return_code": return_code,
        "timed_out": timed_out,
        "wall_seconds": elapsed,
        "usage": usage,
        "transcript": str(transcript_path),
    }
    if trial.arm == "A4-Underspec" and not timed_out and return_code == 0:
        remaining_seconds = max(0.0, max_wall_seconds - elapsed)
        result["offline_recheck"] = _run_offline_recheck(
            workspace,
            result_dir,
            underspec_bin_dir=underspec_bin_dir,
            max_wall_seconds=remaining_seconds,
        )
        result["wall_seconds"] = time.monotonic() - started
    (result_dir / "trial-result.json").write_text(
        json.dumps(result, indent=2) + "\n", encoding="utf-8"
    )
    return result


def trial_for(
    manifest: Stage2Manifest,
    task_id: str,
    arm: str,
    trial_index: int,
    *,
    phase: str = "v1",
) -> Stage2Trial:
    task = next((item for item in manifest.tasks if item.task_id == task_id), None)
    if task is None:
        raise ValueError(f"unknown task_id {task_id!r}")
    return Stage2Trial(task, arm, trial_index, phase)


def _participant_prompt(trial: Stage2Trial) -> str:
    common = (
        f"Complete the engineering task in SPEC-{trial.phase.upper()}.md. "
        "Use only the current workspace and ordinary local tools. "
        "Do not inspect parent directories, hidden grader materials, the network, "
        "task names outside this workspace, or prior sessions. "
        "Produce: (1) the implemented engineering change or explicit blocker, "
        "(2) concise top-3 specification questions or a reason none are needed, "
        "(3) evidence/command log, including unknowns and abstentions, and "
        "(4) how any computational evidence changed the implementation decision."
    )
    if trial.arm == "A0":
        method = "Underspec is unavailable. Do not consult any SKILL.md."
    elif trial.arm == "A1":
        method = (
            "Read SKILL.md and apply its methodology with ordinary local tools and raw "
            "Python/Z3 only. The underspec CLI is unavailable."
        )
    elif trial.arm == "A3":
        method = (
            "Read SKILL.md. Use its claim-routing methodology and choose supported local "
            "tools according to the intended claim; do not report a command as proof of "
            "spontaneous selection."
        )
    elif trial.arm == "A4-Baseline":
        method = (
            "Read SKILL.md and revise using ordinary saved Markdown notes only. "
            "The underspec CLI is unavailable."
        )
    else:
        method = (
            "Read SKILL.md and materialize the v2 Formal Model from the V2 Specification "
            "using the prior v1 artifacts under PRIOR-V1/. Write the exact pair "
            "PRIOR-V1/.underspec/a4/baseline.json and .underspec/a4/revised.json plus "
            ".underspec/a4/decisions.json when possible. The runner will execute the "
            "pinned recheck separately with zero LLM calls."
        )
    return f"{common}\n\n{method}"


def _load_optional_json(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return raw if isinstance(raw, dict) else None


def _decode_output(raw: str | bytes | None) -> str:
    if raw is None:
        return ""
    return raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else raw


def _seed_prior_artifacts(workspace: Path, prior_workspace: Path, *, arm: str) -> None:
    destination = workspace / "PRIOR-V1"
    destination.mkdir(parents=True, exist_ok=True)
    if arm == "A4-Baseline":
        notes = destination / "notes"
        notes.mkdir()
        for path in prior_workspace.rglob("*"):
            if path.is_file() and path.suffix.lower() in {".md", ".rst", ".txt"}:
                if path.name in {"SPEC-V1.md", "SKILL.md"}:
                    continue
                relative = path.relative_to(prior_workspace)
                target = notes / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(path, target)
    elif arm == "A4-Underspec":
        prior_underspec = prior_workspace / ".underspec"
        if not prior_underspec.is_dir():
            raise ValueError("A4-Underspec requires prior A3 .underspec authority artifacts")
        shutil.copytree(prior_underspec, destination / ".underspec")
    subprocess.run(["git", "add", "."], cwd=workspace, check=True)
    subprocess.run(
        ["git", "commit", "--amend", "-q", "--no-edit"],
        cwd=workspace,
        check=True,
    )


def _run_offline_recheck(
    workspace: Path,
    result_dir: Path,
    *,
    underspec_bin_dir: Path | None,
    max_wall_seconds: float,
) -> dict[str, Any]:
    result_dir.mkdir(parents=True, exist_ok=True)
    if underspec_bin_dir is None:
        return {
            "attempted": False,
            "zero_llm_calls": False,
            "reason": "underspec_binary_unavailable",
        }
    baseline = workspace / ".underspec" / "a4" / "baseline.json"
    revised = workspace / ".underspec" / "a4" / "revised.json"
    decisions = workspace / ".underspec" / "a4" / "decisions.json"
    if not baseline.is_file() or not revised.is_file():
        return {
            "attempted": False,
            "zero_llm_calls": False,
            "reason": "materialized_recheck_pair_missing",
        }
    command = [
        str(underspec_bin_dir / "underspec"),
        "recheck",
        str(baseline),
        str(revised),
        "--out",
        str(result_dir / "offline-recheck"),
    ]
    if decisions.is_file():
        command.extend(["--decisions", str(decisions)])
    started = time.monotonic()
    try:
        proc = subprocess.run(
            command,
            cwd=workspace,
            capture_output=True,
            text=True,
            timeout=max_wall_seconds,
            check=False,
        )
        stdout = proc.stdout
        stderr = proc.stderr
        return_code = proc.returncode
        timed_out = False
    except subprocess.TimeoutExpired as exc:
        stdout = _decode_output(exc.stdout)
        stderr = _decode_output(exc.stderr)
        return_code = 124
        timed_out = True
    payload = {
        "attempted": True,
        "zero_llm_calls": True,
        "command": command,
        "return_code": return_code,
        "timed_out": timed_out,
        "wall_seconds": time.monotonic() - started,
        "stdout": stdout,
        "stderr": stderr,
    }
    (result_dir / "offline-recheck-result.json").write_text(
        json.dumps(payload, indent=2) + "\n", encoding="utf-8"
    )
    return payload
