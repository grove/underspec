"""Single-commit git-scrubbed workspace generator enforcing budget parity (ADR-0006)."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

from eval.stage2.manifest import BudgetParity

_FORBIDDEN_SUBSTRINGS = ("ground-truth", ".git", "spoilers")
_GRADER_ONLY_NAMES = (
    "manifest",
    "rubric",
    "grader",
    "trap-expect",
    "expected-operation",
    "required-authority",
    "authority-class",
    "private-fixture",
)
_PUBLIC_SPEC_SUFFIXES = frozenset({".md", ".rst", ".txt"})
_GRADER_ONLY_MARKERS = (
    "expected_operations",
    "required_authority",
    "authority_class",
    "trap_expectations",
    "target_decisions",
    "acceptable_alternate_phrasings",
    "v1_path",
    "v2_path",
)
_TASK_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")


def build_scrubbed_workspace(
    spec_files: dict[str, Path],
    dest_dir: Path,
    *,
    arm: str,
    task_id: str,
    budget: BudgetParity,
) -> Path:
    """Create a fresh single-commit git repository containing only the selected spec files."""
    if not _TASK_ID_RE.fullmatch(task_id):
        raise ValueError("task_id must be opaque and path-free")
    if not spec_files:
        raise ValueError("At least one public spec file is required")

    for rel_name, src_path in spec_files.items():
        relative = Path(rel_name)
        if (
            relative.is_absolute()
            or ".." in relative.parts
            or relative.name in {"", ".", ".."}
            or relative.suffix.lower() not in _PUBLIC_SPEC_SUFFIXES
        ):
            raise ValueError(f"Refusing to copy non-public task material: {rel_name}")
        normalized_rel = rel_name.lower().replace("_", "-")
        if any(name in normalized_rel for name in _GRADER_ONLY_NAMES):
            raise ValueError(f"Refusing to copy grader-only task material: {rel_name}")
        combined = f"{rel_name} {src_path}".lower()
        for bad in _FORBIDDEN_SUBSTRINGS:
            if bad in combined:
                raise ValueError(f"Refusing to copy forbidden spoiler/git path: {src_path}")
        if src_path.is_symlink() or not src_path.is_file():
            raise FileNotFoundError(f"Missing spec file: {src_path}")
        text = src_path.read_text(encoding="utf-8")
        if any(marker in text.lower() for marker in _GRADER_ONLY_MARKERS):
            raise ValueError(f"Refusing to copy grader-only task material: {src_path}")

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
