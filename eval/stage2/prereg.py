"""Offline preregistration lock validation for Stage 2."""

from __future__ import annotations

import hashlib
import json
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
    "copilot_cli_version": "1.0.122",
    "python_version": "3.13.14",
    "z3_version": "5.5.0",
    "runtime_profile": "production-default",
}


class PreregistrationError(ValueError):
    """Raised when an evaluation lock differs from the settled Stage 2 protocol."""


@dataclass(frozen=True, slots=True)
class PreregistrationLock:
    manifest: Stage2Manifest
    artifact_hashes: dict[str, str]
    schema_versions: dict[str, str]
    thresholds: dict[str, int | float]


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
    return PreregistrationLock(
        manifest=manifest,
        artifact_hashes=checked,
        schema_versions=dict(schemas),
        thresholds=dict(thresholds),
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


def load_lock_file(path: Path, root: Path) -> PreregistrationLock:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise PreregistrationError(f"cannot read preregistration lock: {exc}") from exc
    if not isinstance(raw, dict):
        raise PreregistrationError("preregistration lock must be a JSON object")
    return validate_preregistration(raw, root)
