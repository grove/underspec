"""Single-commit git-scrubbed workspace generator enforcing budget parity (ADR-0006)."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

from eval.stage2.manifest import BudgetParity

_FORBIDDEN_SUBSTRINGS = ("ground-truth", ".git", "spoilers")


def build_scrubbed_workspace(
    spec_files: dict[str, Path],
    dest_dir: Path,
    *,
    arm: str,
    task_id: str,
    budget: BudgetParity,
) -> Path:
    """Create a fresh single-commit git repository containing only the selected spec files."""
    for rel_name, src_path in spec_files.items():
        combined = f"{rel_name} {src_path}".lower()
        for bad in _FORBIDDEN_SUBSTRINGS:
            if bad in combined:
                raise ValueError(f"Refusing to copy forbidden spoiler/git path: {src_path}")
        if not src_path.is_file():
            raise FileNotFoundError(f"Missing spec file: {src_path}")

    if dest_dir.exists():
        shutil.rmtree(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)

    for rel_name, src_path in spec_files.items():
        target = dest_dir / rel_name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src_path, target)

    meta = {
        "task_id": task_id,
        "arm": arm,
        "budget": budget.to_dict(),
    }
    (dest_dir / "TASK_BUDGET.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")

    # Initialize clean single-commit repo with zero prior history.
    subprocess.run(["git", "init", "-q"], cwd=dest_dir, check=True)
    subprocess.run(
        ["git", "config", "user.email", "eval@underspec.local"], cwd=dest_dir, check=True
    )
    subprocess.run(["git", "config", "user.name", "Underspec Eval"], cwd=dest_dir, check=True)
    subprocess.run(["git", "add", "."], cwd=dest_dir, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "task snapshot"], cwd=dest_dir, check=True)
    return dest_dir
