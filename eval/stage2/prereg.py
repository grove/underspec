"""Offline preregistration lock validation for Stage 2."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from eval.stage2.manifest import Stage2Manifest, validate_manifest

_REQUIRED_ARTIFACTS = frozenset(
    {
        "skills/underspec/SKILL.md",
        "src/underspec/cli.py",
        "src/underspec/probe.py",
        "src/underspec/compare.py",
        "src/underspec/refutation.py",
        "src/underspec/fixture.py",
        "src/underspec/adapter.py",
        "src/underspec/index.py",
        "src/underspec/inspection.py",
        "src/underspec/evaluate.py",
        "eval/stage2/manifest.py",
        "eval/stage2/compliance.py",
        "eval/stage2/blind.py",
        "eval/stage2/stats.py",
        "eval/stage2/runner.py",
        "eval/stage2/prereg.py",
        "eval/stage2/workspace.py",
        "eval/stage2/README.md",
        "eval/stage2/manifest.json",
        "docs/adr/0006-preregistered-falsification-protocol.md",
        "docs/evaluation.md",
        "pyproject.toml",
        "uv.lock",
    }
)
_SCHEMA_VERSIONS = {
    "model": "underspec.model/v1",
    "probe": "underspec.probe/v1",
    "result": "underspec.result/v1",
    "witness": "underspec.witness/v1",
    "fixture": "underspec.fixture/v1",
    "lookup": "underspec.lookup/v1",
}
_LOCKED_THRESHOLDS = {
    "trials_per_task": 3,
    "discovery_uplift_pp": 20.0,
    "efficiency_delta_floor_pp": -5.0,
    "efficiency_cost_reduction_pct": 40.0,
    "a4_persistence_coverage": 0.90,
    "max_authority_leakages": 0,
    "promotion_integrity_rate": 1.0,
}
_LOCKED_RUNTIME = {
    "skill_version": "0.1.0",
    "cli_tag": "985f087602838c2d4a7c69ca03de87697352ce64",
    "underspec_version": "0.1.0",
    "primary_model_id": "claude-opus-5.6",
    "copilot_cli_version": "1.0.115",
    "python_version": "3.13.14",
    "z3_version": "5.5.0",
    "runtime_profile": "production-default",
}
_HELDOUT_HASH_KEYS = frozenset(
    {"manifest_sha256", "inventory_sha256", "quality_review_sha256", "entry_count"}
)
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


class PreregistrationError(ValueError):
    """Raised when an evaluation lock differs from the settled Stage 2 protocol."""


@dataclass(frozen=True, slots=True)
class PreregistrationLock:
    manifest: Stage2Manifest
    artifact_hashes: dict[str, str]
    schema_versions: dict[str, str]
    thresholds: dict[str, int | float]
    heldout: dict[str, str | int]


def validate_preregistration(raw: dict[str, Any], root: Path) -> PreregistrationLock:
    """Validate a manifest, exact implementation surface, and locked metric contract."""
    manifest_raw = raw.get("manifest")
    if not isinstance(manifest_raw, dict):
        raise PreregistrationError("manifest must be an object")
    manifest = validate_manifest(manifest_raw)
    runtime = {key: getattr(manifest, key) for key in _LOCKED_RUNTIME}
    if runtime != _LOCKED_RUNTIME:
        raise PreregistrationError(f"runtime pin must exactly match {_LOCKED_RUNTIME!r}")

    hashes = raw.get("artifact_hashes")
    if not isinstance(hashes, dict):
        raise PreregistrationError("artifact_hashes must be an object")
    required = sorted(_REQUIRED_ARTIFACTS)
    missing = [path for path in required if path not in hashes]
    unknown = sorted(set(hashes) - _REQUIRED_ARTIFACTS)
    if missing or unknown:
        raise PreregistrationError(
            f"artifact_hashes mismatch: missing={missing}, unknown={unknown}"
        )
    checked: dict[str, str] = {}
    for relative in required:
        expected = hashes.get(relative)
        if not isinstance(expected, str):
            raise PreregistrationError(f"artifact hash {relative!r} must be a string")
        path = root / relative
        if not path.is_file() or path.is_symlink():
            raise PreregistrationError(
                f"locked artifact is missing or not a regular file: {relative}"
            )
        actual = f"sha256:{hashlib.sha256(path.read_bytes()).hexdigest()}"
        if actual != expected:
            raise PreregistrationError(
                f"artifact hash drift for {relative}: expected {expected}, got {actual}"
            )
        checked[relative] = actual

    schemas = raw.get("schema_versions")
    if schemas != _SCHEMA_VERSIONS:
        raise PreregistrationError(f"schema_versions must exactly match {_SCHEMA_VERSIONS!r}")
    thresholds = raw.get("thresholds")
    if thresholds != _LOCKED_THRESHOLDS:
        raise PreregistrationError(f"thresholds must exactly match {_LOCKED_THRESHOLDS!r}")
    heldout = raw.get("heldout")
    if not isinstance(heldout, dict) or set(heldout) != _HELDOUT_HASH_KEYS:
        raise PreregistrationError(f"heldout must contain exactly {sorted(_HELDOUT_HASH_KEYS)}")
    for key in ("manifest_sha256", "inventory_sha256", "quality_review_sha256"):
        value = heldout.get(key)
        if not isinstance(value, str) or not _SHA256_RE.fullmatch(value):
            raise PreregistrationError(f"heldout.{key} must be a lowercase SHA256")
    entry_count = heldout.get("entry_count")
    if not isinstance(entry_count, int) or entry_count <= 0:
        raise PreregistrationError("heldout.entry_count must be a positive integer")
    return PreregistrationLock(
        manifest=manifest,
        artifact_hashes=checked,
        schema_versions=dict(schemas),
        thresholds=dict(thresholds),
        heldout=dict(heldout),
    )


def artifact_hashes(root: Path) -> dict[str, str]:
    """Compute the exact hashes used in a Stage 2 lock bundle."""
    return {
        relative: f"sha256:{hashlib.sha256((root / relative).read_bytes()).hexdigest()}"
        for relative in sorted(_REQUIRED_ARTIFACTS)
    }


def schema_versions() -> dict[str, str]:
    return dict(_SCHEMA_VERSIONS)


def locked_thresholds() -> dict[str, int | float]:
    return dict(_LOCKED_THRESHOLDS)


def locked_runtime() -> dict[str, str]:
    return dict(_LOCKED_RUNTIME)


def verify_heldout_pack(lock: PreregistrationLock, pack_root: Path) -> None:
    """Hash-check private held-out files without returning Spec or rubric contents."""
    manifest_path = pack_root / "manifest.json"
    inventory_path = pack_root / "inventory.json"
    review_path = pack_root / "quality-review.json"
    actual_manifests = (
        hashlib.sha256(manifest_path.read_bytes()).hexdigest() if manifest_path.is_file() else None
    )
    actual_inventory = (
        hashlib.sha256(inventory_path.read_bytes()).hexdigest()
        if inventory_path.is_file()
        else None
    )
    actual_review = (
        hashlib.sha256(review_path.read_bytes()).hexdigest() if review_path.is_file() else None
    )
    expected = lock.heldout
    if actual_manifests != expected["manifest_sha256"]:
        raise PreregistrationError("held-out manifest hash changed")
    if actual_inventory != expected["inventory_sha256"]:
        raise PreregistrationError("held-out inventory hash changed")
    if actual_review != expected["quality_review_sha256"]:
        raise PreregistrationError("held-out quality review hash changed")
    inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
    files = inventory.get("files") if isinstance(inventory, dict) else None
    if not isinstance(files, list) or len(files) != expected["entry_count"]:
        raise PreregistrationError("held-out inventory entry count changed")
    for item in files:
        if not isinstance(item, dict):
            raise PreregistrationError("held-out inventory entry is malformed")
        relative = item.get("path")
        expected_hash = item.get("sha256")
        if (
            not isinstance(relative, str)
            or not isinstance(expected_hash, str)
            or not _SHA256_RE.fullmatch(expected_hash)
        ):
            raise PreregistrationError("held-out inventory entry is malformed")
        path = pack_root / relative
        if not path.is_file() or path.is_symlink():
            raise PreregistrationError(f"held-out artifact missing: {relative}")
        actual = hashlib.sha256(path.read_bytes()).hexdigest()
        if actual != expected_hash:
            raise PreregistrationError(f"held-out artifact hash changed: {relative}")
    manifest_raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(manifest_raw, dict) or validate_manifest(manifest_raw) != lock.manifest:
        raise PreregistrationError("held-out manifest no longer matches locked manifest")


def load_lock_file(
    path: Path,
    root: Path,
    *,
    pack_root: Path | None = None,
) -> PreregistrationLock:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise PreregistrationError(f"cannot read preregistration lock: {exc}") from exc
    if not isinstance(raw, dict):
        raise PreregistrationError("preregistration lock must be a JSON object")
    lock = validate_preregistration(raw, root)
    if pack_root is not None:
        verify_heldout_pack(lock, pack_root)
    return lock
