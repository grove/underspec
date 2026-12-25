"""Frozen participant repository construction with private material excluded."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
from pathlib import Path

from eval.stage3.manifest import (
    ARM_NAMES,
    Q_MAX,
    R_MAX,
    TrialBudget,
)

_TASK_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")
_PRIVATE_ROOT_NAMES = frozenset(
    {
        "grader",
        "graders",
        "hidden",
        "hidden-tests",
        "hidden_tests",
        "ledger",
        "owner-ledger",
        "owner_ledger",
        "oracle",
        "reference",
        "reference-implementation",
    }
)
_PRIVATE_MARKERS = (
    "canonical_answer",
    "expected_trial_answer",
    "grader_only",
    "reference_pass",
    "specification_oracle_gap_dependencies",
    "wrong_reading_mutant_ids",
)
_RESERVED_EXPOSURE_NAMES = frozenset(
    {"skill.md", "full-spec.md", "task_budget.json", "task_snapshot.json"}
)


class WorkspaceError(ValueError):
    """Raised when public task material cannot be frozen safely."""


def _source_files(source: Path) -> list[Path]:
    if not source.exists() or not source.is_dir() or source.is_symlink():
        raise WorkspaceError(f"repository source must be a regular directory: {source}")
    files: list[Path] = []
    for current, dirnames, filenames in os.walk(source, followlinks=False):
        current_path = Path(current)
        for name in list(dirnames):
            child = current_path / name
            if child.is_symlink():
                raise WorkspaceError(f"symlinks are forbidden in repository material: {child}")
            if name.lower() in {".git", ".hg", ".svn"}:
                dirnames.remove(name)
                continue
            if name.lower() in _PRIVATE_ROOT_NAMES:
                raise WorkspaceError(f"private material is not allowed in repository: {child}")
            if name.lower() in _RESERVED_EXPOSURE_NAMES:
                raise WorkspaceError(f"reserved arm-exposure artifact in repository: {child}")
        for name in filenames:
            child = current_path / name
            if child.is_symlink() or not child.is_file():
                raise WorkspaceError(f"repository entries must be regular files: {child}")
            if name.lower() == ".gitmodules":
                raise WorkspaceError(f"submodules are forbidden in repository material: {child}")
            if name.lower() in _RESERVED_EXPOSURE_NAMES:
                raise WorkspaceError(f"reserved arm-exposure artifact in repository: {child}")
            files.append(child)
    return sorted(files, key=lambda path: path.relative_to(source).as_posix())


def repository_digest(source: Path) -> str:
    """Hash the public repository tree independently of timestamps and git state."""
    digest = hashlib.sha256()
    for path in _source_files(source):
        relative = path.relative_to(source).as_posix()
        mode = stat.S_IMODE(path.stat().st_mode)
        digest.update(b"file\0")
        digest.update(relative.encode("utf-8"))
        digest.update(b"\0")
        digest.update(f"{mode:o}".encode("ascii"))
        digest.update(b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    return f"sha256:{digest.hexdigest()}"


def _copy_regular_file(source: Path, destination: Path) -> None:
    if source.is_symlink() or not source.is_file():
        raise WorkspaceError(f"artifact must be a regular file: {source}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, destination)


def _copy_repository(source: Path, destination: Path) -> str:
    files = _source_files(source)
    destination.mkdir(parents=True, exist_ok=True)
    for path in files:
        relative = path.relative_to(source)
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            text = ""
        lower = text.lower()
        if any(marker in lower for marker in _PRIVATE_MARKERS):
            raise WorkspaceError(f"grader-only marker in repository material: {path}")
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)
    return repository_digest(source)


def _safe_destination(source: Path, destination: Path) -> None:
    source_resolved = source.resolve()
    destination_resolved = destination.resolve()
    if (
        destination_resolved == source_resolved
        or source_resolved in destination_resolved.parents
        or destination_resolved in source_resolved.parents
    ):
        raise WorkspaceError("source and destination repository trees must be disjoint")


def build_frozen_workspace(
    source_repository: Path,
    destination: Path,
    *,
    task_id: str,
    revision: str,
    arm: str,
    budget: TrialBudget,
    skill_path: Path | None = None,
    full_spec_path: Path | None = None,
) -> Path:
    """Build one scrubbed, local-only, single-commit task workspace."""
    if arm not in ARM_NAMES:
        raise WorkspaceError(f"unknown Stage 3 arm: {arm!r}")
    if not _TASK_ID_RE.fullmatch(task_id):
        raise WorkspaceError("task_id must be opaque and path-free")
    if revision not in {"v1", "v2"}:
        raise WorkspaceError("revision must be v1 or v2")
    if arm in {"A1", "A3"} and skill_path is None:
        raise WorkspaceError(f"{arm} requires a pinned SKILL.md")
    if arm == "Full-Spec" and full_spec_path is None:
        raise WorkspaceError("Full-Spec requires a separate full specification")
    if (
        min(
            budget.max_usd,
            budget.max_tokens,
            budget.max_turns,
            budget.max_wall_seconds,
        )
        <= 0
    ):
        raise WorkspaceError("arm budget must be positive")

    _safe_destination(source_repository, destination)
    if destination.is_symlink():
        raise WorkspaceError("destination cannot be a symlink")
    if destination.exists():
        shutil.rmtree(destination)
    destination.mkdir(parents=True, exist_ok=True)

    source_digest = _copy_repository(source_repository, destination)
    if arm in {"A1", "A3"}:
        assert skill_path is not None
        _copy_regular_file(skill_path, destination / "SKILL.md")
        (destination / "SKILL.md").chmod(0o444)
    if arm == "Full-Spec":
        assert full_spec_path is not None
        _copy_regular_file(full_spec_path, destination / "FULL-SPEC.md")

    metadata = {
        "schema_version": "underspec.stage3-task/v1",
        "task_id": task_id,
        "revision": revision,
        "arm": arm,
        "local_only": True,
        "external_services_allowed": False,
        "q_max": Q_MAX,
        "r_max": R_MAX,
        "budget": budget.to_dict(),
    }
    (destination / "TASK_BUDGET.json").write_text(
        json.dumps(metadata, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    (destination / "TASK_SNAPSHOT.json").write_text(
        json.dumps(
            {
                "schema_version": "underspec.stage3-snapshot/v1",
                "task_id": task_id,
                "revision": revision,
                "repository_sha256": source_digest,
            },
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )

    subprocess.run(
        ["git", "init", "-q", "--initial-branch=main"],
        cwd=destination,
        check=True,
    )
    subprocess.run(
        ["git", "config", "user.email", "stage3@underspec.local"],
        cwd=destination,
        check=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "Underspec Stage 3"],
        cwd=destination,
        check=True,
    )
    subprocess.run(
        ["git", "config", "commit.gpgSign", "false"],
        cwd=destination,
        check=True,
    )
    subprocess.run(["git", "add", "-f", "--", "."], cwd=destination, check=True)
    commit_env = os.environ.copy()
    commit_env.update(
        {
            "GIT_AUTHOR_DATE": "2000-01-01T00:00:00Z",
            "GIT_COMMITTER_DATE": "2000-01-01T00:00:00Z",
        }
    )
    subprocess.run(
        [
            "git",
            "commit",
            "-q",
            "--no-gpg-sign",
            "-m",
            "frozen task snapshot",
        ],
        cwd=destination,
        env=commit_env,
        check=True,
    )
    return destination


def workspace_contains_private_role(workspace: Path) -> bool:
    """Cheap postcondition check for material that must remain outside a workspace."""
    for path in workspace.rglob("*"):
        relative = path.relative_to(workspace)
        if ".git" in relative.parts:
            continue
        if any(part.lower() in _PRIVATE_ROOT_NAMES for part in relative.parts):
            return True
        if path.is_file():
            try:
                text = path.read_text(encoding="utf-8").lower()
            except UnicodeDecodeError:
                continue
            if any(marker in text for marker in _PRIVATE_MARKERS):
                return True
    return False
