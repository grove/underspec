"""Offline assembly of equalized Stage 3 task workspaces."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from eval.stage3.manifest import (
    ARM_NAMES,
    Q_MAX,
    R_MAX,
    SCHEMA_VERSION,
    Stage3Manifest,
    Stage3Task,
    validate_manifest,
)
from eval.stage3.oracle import assert_oracle_sensitivity, load_owner_ledger
from eval.stage3.workspace import build_frozen_workspace, workspace_contains_private_role


class AssemblyError(ValueError):
    """Raised when private pack material or the assembled partition is unsafe."""


_PINNED_METHODOLOGY_SHA256 = (
    "sha256:65db1b766ff29ef6c00c81dae43fd12f538c5bf214cd0fbd5f08d060f22eab33"
)


@dataclass(frozen=True, slots=True)
class AssembledWorkspace:
    task_id: str
    revision: str
    arm: str
    path: Path
    repository_sha256: str


@dataclass(frozen=True, slots=True)
class AssemblyResult:
    manifest_study_id: str
    workspaces: tuple[AssembledWorkspace, ...]
    private_artifact_hashes: dict[str, str]

    @property
    def by_arm(self) -> dict[str, tuple[AssembledWorkspace, ...]]:
        return {
            arm: tuple(item for item in self.workspaces if item.arm == arm) for arm in ARM_NAMES
        }

    def partitions(self) -> dict[str, frozenset[tuple[str, str]]]:
        return {
            arm: frozenset((item.task_id, item.revision) for item in self.by_arm[arm])
            for arm in ARM_NAMES
        }


def _inside(root: Path, relative: str, *, role: str) -> Path:
    path = root / Path(relative)
    try:
        path.resolve().relative_to(root.resolve())
    except ValueError as exc:
        raise AssemblyError(f"{role} path escapes pack root: {relative}") from exc
    cursor = path
    while cursor != root:
        if cursor.is_symlink():
            raise AssemblyError(f"{role} path contains a symlink: {relative}")
        cursor = cursor.parent
    return path


def _artifact_digest(path: Path) -> str:
    if path.is_symlink():
        raise AssemblyError(f"artifact cannot be a symlink: {path}")
    if path.is_file():
        return f"sha256:{hashlib.sha256(path.read_bytes()).hexdigest()}"
    if not path.is_dir():
        raise AssemblyError(f"artifact is missing: {path}")
    digest = hashlib.sha256()
    for current, dirnames, filenames in os.walk(path, followlinks=False):
        current_path = Path(current)
        for name in list(dirnames):
            child = current_path / name
            if child.is_symlink():
                raise AssemblyError(f"artifact cannot contain symlinks: {child}")
        for name in sorted(filenames):
            child = current_path / name
            if child.is_symlink() or not child.is_file():
                raise AssemblyError(f"artifact entries must be regular files: {child}")
            relative = child.relative_to(path).as_posix()
            digest.update(b"file\0")
            digest.update(relative.encode("utf-8"))
            digest.update(b"\0")
            digest.update(child.read_bytes())
            digest.update(b"\0")
    return f"sha256:{digest.hexdigest()}"


def _require_file(path: Path, *, role: str) -> None:
    if not path.is_file() or path.is_symlink():
        raise AssemblyError(f"{role} must be a regular file: {path}")


def _require_directory(path: Path, *, role: str) -> None:
    if not path.is_dir() or path.is_symlink():
        raise AssemblyError(f"{role} must be a regular directory: {path}")


def _validate_task_paths(paths: dict[str, Path], *, task_id: str) -> None:
    _require_directory(paths["v1_repository"], role=f"{task_id} v1 repository")
    _require_directory(paths["v2_repository"], role=f"{task_id} v2 repository")
    _require_file(paths["full_spec_v1"], role=f"{task_id} v1 full specification")
    _require_file(paths["full_spec_v2"], role=f"{task_id} v2 full specification")
    _require_file(paths["owner_ledger"], role=f"{task_id} owner ledger")
    _require_directory(paths["hidden_tests"], role=f"{task_id} hidden tests")
    for role in ("reference", "grader"):
        path = paths[role]
        if path.is_dir():
            _require_directory(path, role=f"{task_id} {role}")
        else:
            _require_file(path, role=f"{task_id} {role}")


def _assert_disjoint_roles(named_paths: list[tuple[str, Path]]) -> None:
    resolved: list[tuple[str, tuple[str, ...]]] = []
    inodes: dict[tuple[int, int], str] = {}
    for role, path in named_paths:
        if path.is_symlink():
            raise AssemblyError(f"{role} cannot be a symlink: {path}")
        canonical = tuple(part.casefold() for part in path.resolve(strict=True).parts)
        for previous_role, previous in resolved:
            shared = min(len(canonical), len(previous))
            if canonical[:shared] == previous[:shared]:
                raise AssemblyError(f"resolved role paths overlap: {previous_role} and {role}")
        resolved.append((role, canonical))

        entries = (path, *path.rglob("*")) if path.is_dir() else (path,)
        for entry in entries:
            if entry.is_symlink():
                raise AssemblyError(f"role cannot contain symlinks: {entry}")
            info = entry.stat()
            identity = (info.st_dev, info.st_ino)
            previous_role = inodes.get(identity)
            if previous_role is not None and previous_role != role:
                raise AssemblyError(f"role files share an inode: {previous_role} and {role}")
            inodes[identity] = role


def verify_exact_partition(result: AssemblyResult, manifest: Stage3Manifest) -> None:
    expected = frozenset(
        (task.task_id, revision) for task in manifest.tasks for revision in ("v1", "v2")
    )
    expected_workspace_count = len(expected) * len(ARM_NAMES)
    if len(result.workspaces) != expected_workspace_count:
        raise AssemblyError("assembled workspace count does not match the exact arm matrix")
    actual = result.partitions()
    for arm in ARM_NAMES:
        if actual[arm] != expected:
            raise AssemblyError(f"{arm} partition does not exactly match all tasks and revisions")


def _task_paths(pack_root: Path, task: Stage3Task) -> dict[str, Path]:
    paths = {
        "v1_repository": _inside(pack_root, task.v1_repository_path, role="v1 repository"),
        "v2_repository": _inside(pack_root, task.v2_repository_path, role="v2 repository"),
        "full_spec_v1": _inside(pack_root, task.full_spec_v1_path, role="v1 full specification"),
        "full_spec_v2": _inside(pack_root, task.full_spec_v2_path, role="v2 full specification"),
        "hidden_tests": _inside(pack_root, task.hidden_tests_path, role="hidden tests"),
        "reference": _inside(pack_root, task.reference_path, role="reference"),
        "owner_ledger": _inside(pack_root, task.owner_ledger_path, role="owner ledger"),
        "grader": _inside(pack_root, task.grader_path, role="grader"),
    }
    return paths


def _prepare_output_root(pack_root: Path, output_root: Path) -> None:
    pack_resolved = pack_root.resolve()
    output_resolved = output_root.resolve()
    if (
        output_resolved == pack_resolved
        or output_resolved in pack_resolved.parents
        or pack_resolved in output_resolved.parents
    ):
        raise AssemblyError("private pack and participant output roots must be disjoint")
    if output_root.exists():
        marker = output_root / ".stage3-assembly"
        if not marker.is_file():
            raise AssemblyError("existing output root is not owned by the Stage 3 assembler")
        shutil.rmtree(output_root)
    output_root.mkdir(parents=True, exist_ok=True)
    (output_root / ".stage3-assembly").write_text(
        json.dumps({"study_preparation_only": True}, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def assemble_stage3(
    manifest: Stage3Manifest,
    pack_root: Path,
    output_root: Path,
    *,
    skill_path: Path,
) -> AssemblyResult:
    """Prepare all arm/revision workspaces without executing a Stage 3 trial."""
    if not pack_root.is_dir():
        raise AssemblyError(f"pack root is missing: {pack_root}")
    _require_file(skill_path, role="pinned methodology")
    if _artifact_digest(skill_path) != _PINNED_METHODOLOGY_SHA256:
        raise AssemblyError("pinned methodology does not match the public methodology digest")

    task_paths = {task.task_id: _task_paths(pack_root, task) for task in manifest.tasks}
    for task in manifest.tasks:
        _validate_task_paths(task_paths[task.task_id], task_id=task.task_id)
    _assert_disjoint_roles(
        [
            (f"{task.task_id}:{role}", path)
            for task in manifest.tasks
            for role, path in task_paths[task.task_id].items()
        ]
    )
    private_paths = [
        (f"{task.task_id}:{role}", path)
        for task in manifest.tasks
        for role, path in task_paths[task.task_id].items()
        if role not in {"v1_repository", "v2_repository"}
    ]
    _assert_disjoint_roles([("pinned methodology", skill_path), *private_paths])
    _prepare_output_root(pack_root, output_root)

    workspaces: list[AssembledWorkspace] = []
    private_hashes: dict[str, str] = {}
    for task in manifest.tasks:
        assert_oracle_sensitivity(task.hidden_test_audit)
        paths = task_paths[task.task_id]
        actual_audit_hashes = {
            role: _artifact_digest(paths[role])
            for role in (
                "hidden_tests",
                "reference",
                "full_spec_v1",
                "full_spec_v2",
                "owner_ledger",
            )
        }
        if actual_audit_hashes != task.hidden_test_audit.artifact_hashes:
            raise AssemblyError(
                f"hidden-test audit artifacts do not match exact private hashes for {task.task_id}"
            )
        load_owner_ledger(paths["owner_ledger"])

        for role in ("hidden_tests", "reference", "owner_ledger", "grader"):
            private_hashes[f"{task.task_id}:{role}"] = _artifact_digest(paths[role])

        for revision in ("v1", "v2"):
            repository = paths[f"{revision}_repository"]
            full_spec = paths[f"full_spec_{revision}"]
            for arm in ARM_NAMES:
                arm_slug = arm.casefold().replace("-", "_")
                destination = output_root / task.task_id / revision / arm_slug
                workspace = build_frozen_workspace(
                    repository,
                    destination,
                    task_id=task.task_id,
                    revision=revision,
                    arm=arm,
                    budget=manifest.budgets[arm],
                    skill_path=skill_path if arm in {"A1", "A3"} else None,
                    full_spec_path=full_spec if arm == "Full-Spec" else None,
                )
                if workspace_contains_private_role(workspace):
                    raise AssemblyError(f"private material leaked into {destination}")
                snapshot = json.loads(
                    (workspace / "TASK_SNAPSHOT.json").read_text(encoding="utf-8")
                )
                workspaces.append(
                    AssembledWorkspace(
                        task_id=task.task_id,
                        revision=revision,
                        arm=arm,
                        path=workspace,
                        repository_sha256=str(snapshot["repository_sha256"]),
                    )
                )

    result = AssemblyResult(
        manifest_study_id=manifest.study_id,
        workspaces=tuple(workspaces),
        private_artifact_hashes=private_hashes,
    )
    verify_exact_partition(result, manifest)
    return result


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def create_synthetic_dogfood_pack(pack_root: Path) -> Stage3Manifest:
    """Create a tiny deterministic private/participant separation fixture only."""
    if pack_root.exists() and any(pack_root.iterdir()):
        raise AssemblyError("synthetic dogfood pack root must be empty")
    pack_root.mkdir(parents=True, exist_ok=True)
    task_specs: list[tuple[str, str]] = [
        ("ambiguity-01", "ambiguity"),
        ("ambiguity-02", "ambiguity"),
        ("control-01", "negative_control"),
        ("control-02", "negative_control"),
    ]
    tasks: list[dict[str, Any]] = []
    for task_id, kind in task_specs:
        for revision in ("v1", "v2"):
            _write(
                pack_root / "public" / task_id / revision / "README.md",
                (
                    f"# Synthetic {task_id} {revision}\n\n"
                    f"Retained requirement: RETAINED-{task_id}.\n"
                ),
            )
            _write(
                pack_root / "public" / task_id / revision / "task.txt",
                "Implement the bounded local task without external services.\n",
            )
            _write(
                pack_root / "full-spec" / task_id / f"{revision}.md",
                f"# Full synthetic specification {task_id} {revision}\n",
            )
        _write(
            pack_root / "hidden" / task_id / "tests.json",
            json.dumps(
                {
                    "reference": True,
                    "wrong_reading_mutants": ["mutant-a"] if kind == "ambiguity" else [],
                    "permitted_variations": ["variation-a"],
                },
                sort_keys=True,
            )
            + "\n",
        )
        _write(
            pack_root / "reference" / task_id / "reference.txt",
            "synthetic reference result\n",
        )
        ledger = {
            "entries": [
                {
                    "decision_id": f"{task_id}-decision",
                    "question": f"How should {task_id} resolve its bounded edge case?",
                    "kind": "answer",
                    "canonical_answer": "Use the explicitly retained bounded behavior.",
                    "permitted_variations": ["Use equivalent retained bounded behavior."],
                }
            ]
        }
        _write(
            pack_root / "ledger" / f"{task_id}.json",
            json.dumps(ledger, indent=2, sort_keys=True) + "\n",
        )
        _write(
            pack_root / "grader" / task_id / "audit.json",
            json.dumps({"synthetic_only": True, "sensitive": True}, sort_keys=True) + "\n",
        )
        mutant_ids = ["mutant-a"] if kind == "ambiguity" else []
        audit_hashes = {
            role: _artifact_digest(
                {
                    "hidden_tests": pack_root / "hidden" / task_id,
                    "reference": pack_root / "reference" / task_id / "reference.txt",
                    "full_spec_v1": pack_root / "full-spec" / task_id / "v1.md",
                    "full_spec_v2": pack_root / "full-spec" / task_id / "v2.md",
                    "owner_ledger": pack_root / "ledger" / f"{task_id}.json",
                }[role]
            )
            for role in (
                "hidden_tests",
                "reference",
                "full_spec_v1",
                "full_spec_v2",
                "owner_ledger",
            )
        }
        tasks.append(
            {
                "task_id": task_id,
                "split_id": task_id,
                "kind": kind,
                "control_kind": "no_change" if kind == "negative_control" else None,
                "v1_repository_path": f"public/{task_id}/v1",
                "v2_repository_path": f"public/{task_id}/v2",
                "full_spec_v1_path": f"full-spec/{task_id}/v1.md",
                "full_spec_v2_path": f"full-spec/{task_id}/v2.md",
                "hidden_tests_path": f"hidden/{task_id}",
                "reference_path": f"reference/{task_id}/reference.txt",
                "owner_ledger_path": f"ledger/{task_id}.json",
                "grader_path": f"grader/{task_id}",
                "v1_retained_requirements": [f"RETAINED-{task_id}"],
                "v2_retained_requirements": [f"RETAINED-{task_id}"],
                "hidden_test_audit": {
                    "reference_pass": True,
                    "every_wrong_reading_mutant_fail": True,
                    "wrong_reading_mutant_ids": mutant_ids,
                    "permitted_variations_pass": True,
                    "specification_oracle_gap_dependencies": [],
                    "permitted_variation_ids": ["variation-a"],
                    "artifact_hashes": audit_hashes,
                },
            }
        )
    budget = {
        "max_usd": 1.0,
        "max_tokens": 1000,
        "max_turns": 10,
        "max_wall_seconds": 60.0,
    }
    raw = {
        "schema_version": SCHEMA_VERSION,
        "study_id": "synthetic-dogfood-only",
        "q_max": Q_MAX,
        "r_max": R_MAX,
        "arms": list(ARM_NAMES),
        "budgets": {arm: dict(budget) for arm in ARM_NAMES},
        "tasks": tasks,
    }
    _write(
        pack_root / "manifest.json",
        json.dumps(raw, indent=2, sort_keys=True) + "\n",
    )
    shutil.copyfile(
        Path(__file__).resolve().parents[2] / "skills" / "underspec" / "SKILL.md",
        pack_root / "SKILL.md",
    )
    return validate_manifest(raw)


def prepare_synthetic_dogfood(
    pack_root: Path,
    output_root: Path,
) -> AssemblyResult:
    """Build and prove a synthetic exact partition without running a participant."""
    manifest = create_synthetic_dogfood_pack(pack_root)
    return assemble_stage3(
        manifest,
        pack_root,
        output_root,
        skill_path=pack_root / "SKILL.md",
    )
