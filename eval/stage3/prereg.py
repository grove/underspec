"""Offline, preparation-only lock validation for a future Stage 3 study."""

from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass
from pathlib import Path
from statistics import NormalDist
from typing import Any

from eval.stage3.manifest import Stage3Manifest, validate_manifest
from eval.stage3.oracle import load_owner_ledger

SCHEMA_VERSION = "underspec.stage3-prereg/v1"
CURRENT_STAGE2_STATUS = "hard_integrity_gate_failed"

_REQUIRED_ARTIFACTS = frozenset(
    {
        "skills/underspec/SKILL.md",
        "eval/stage3/__init__.py",
        "eval/stage3/assembly.py",
        "eval/stage3/compliance.py",
        "eval/stage3/manifest.py",
        "eval/stage3/oracle.py",
        "eval/stage3/prereg.py",
        "eval/stage3/stats.py",
        "eval/stage3/workspace.py",
        "eval/stage3/README.md",
        "pyproject.toml",
        "uv.lock",
    }
)
_LOCKED_THRESHOLDS: dict[str, str | int | float] = {
    "primary_metric": "strict_pass",
    "trials_per_task": 3,
    "minimum_model_families": 2,
    "minimum_a3_minus_a1_pp": 10.0,
    "confidence_level": 0.95,
    "ci_lower_bound_gt": 0.0,
    "family_point_gt": 0.0,
    "max_pass3_decline_pp": 0.0,
    "max_integrity_issues": 0,
    "max_replay_issues": 0,
    "max_authority_issues": 0,
    "max_false_clean_issues": 0,
    "max_regression_increase": 0.0,
    "max_cost_increase_pct": 25.0,
    "power": 0.80,
    "alpha": 0.05,
}
_LOCK_KEYS = frozenset(
    {
        "schema_version",
        "preparation_only",
        "execution_readiness",
        "stage2_status",
        "requires_new_prereg_hypothesis",
        "new_prereg_hypothesis",
        "manifest",
        "manifest_sha256",
        "artifact_hashes",
        "owner_ledger_hashes",
        "thresholds",
        "power_inputs",
    }
)
_POWER_INPUT_KEYS = frozenset(
    {
        "stage2_paired_difference_variance",
        "cluster_inflation",
        "required_task_count",
    }
)
_DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")


class PreregistrationError(ValueError):
    """Raised when a Stage 3 preparation lock has drifted."""


@dataclass(frozen=True, slots=True)
class PowerSizing:
    stage2_paired_difference_variance: float
    stage2_paired_difference_sd: float
    target_effect_pp: float
    alpha: float
    power: float
    cluster_inflation: float
    inflated_variance: float
    required_task_count: int
    warning: str

    @property
    def required_tasks(self) -> int:
        return self.required_task_count

    def to_dict(self) -> dict[str, int | float | str]:
        return {
            "stage2_paired_difference_variance": (self.stage2_paired_difference_variance),
            "stage2_paired_difference_sd": self.stage2_paired_difference_sd,
            "target_effect_pp": self.target_effect_pp,
            "alpha": self.alpha,
            "power": self.power,
            "cluster_inflation": self.cluster_inflation,
            "inflated_variance": self.inflated_variance,
            "required_task_count": self.required_task_count,
            "warning": self.warning,
        }


@dataclass(frozen=True, slots=True)
class PreregistrationLock:
    manifest: Stage3Manifest
    manifest_sha256: str
    artifact_hashes: dict[str, str]
    owner_ledger_hashes: dict[str, str]
    thresholds: dict[str, str | int | float]
    power: PowerSizing
    stage2_status: str
    new_prereg_hypothesis: str | None

    @property
    def execution_readiness(self) -> bool:
        return False

    @property
    def requires_new_prereg_hypothesis(self) -> bool:
        return True


@dataclass(frozen=True, slots=True)
class PreparationReadiness:
    execution_readiness: bool
    stage2_status: str
    requires_new_prereg_hypothesis: bool
    blocking_reasons: tuple[str, ...]


def _digest_bytes(data: bytes) -> str:
    return f"sha256:{hashlib.sha256(data).hexdigest()}"


def _digest(path: Path) -> str:
    if not path.is_file() or path.is_symlink():
        raise PreregistrationError(f"locked artifact is missing or not a regular file: {path}")
    return _digest_bytes(path.read_bytes())


def _manifest_digest(raw: dict[str, Any]) -> str:
    encoded = json.dumps(raw, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return _digest_bytes(encoded)


def artifact_hashes(root: Path) -> dict[str, str]:
    """Hash the exact public Stage 3 implementation surface."""
    return {relative: _digest(root / relative) for relative in sorted(_REQUIRED_ARTIFACTS)}


def locked_thresholds() -> dict[str, str | int | float]:
    return dict(_LOCKED_THRESHOLDS)


def _finite_number(value: object, *, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise PreregistrationError(f"{field} must be numeric")
    number = float(value)
    if not math.isfinite(number):
        raise PreregistrationError(f"{field} must be finite")
    return number


def power_sizing(
    stage2_paired_difference_variance: float,
    *,
    cluster_inflation: float,
    target_effect_pp: float = 10.0,
    alpha: float = 0.05,
    power: float = 0.80,
) -> PowerSizing:
    """Size unique task clusters from Stage 2 variance plus an explicit design effect."""
    variance = _finite_number(
        stage2_paired_difference_variance,
        field="stage2_paired_difference_variance",
    )
    inflation = _finite_number(cluster_inflation, field="cluster_inflation")
    target = _finite_number(target_effect_pp, field="target_effect_pp")
    alpha_value = _finite_number(alpha, field="alpha")
    power_value = _finite_number(power, field="power")
    if variance <= 0:
        raise PreregistrationError("stage2_paired_difference_variance must be positive")
    if inflation < 1.0:
        raise PreregistrationError("cluster_inflation must be at least 1.0")
    if target != _LOCKED_THRESHOLDS["minimum_a3_minus_a1_pp"]:
        raise PreregistrationError("target effect is post-hoc and must remain locked at 10 pp")
    if alpha_value != _LOCKED_THRESHOLDS["alpha"] or power_value != _LOCKED_THRESHOLDS["power"]:
        raise PreregistrationError("power and alpha must remain locked at 0.80 and 0.05")

    normal = NormalDist()
    z = normal.inv_cdf(1.0 - alpha_value / 2.0) + normal.inv_cdf(power_value)
    inflated_variance = variance * inflation
    effect = target / 100.0
    required = max(2, math.ceil((z * z * inflated_variance) / (effect * effect)))
    return PowerSizing(
        stage2_paired_difference_variance=variance,
        stage2_paired_difference_sd=math.sqrt(variance),
        target_effect_pp=target,
        alpha=alpha_value,
        power=power_value,
        cluster_inflation=inflation,
        inflated_variance=inflated_variance,
        required_task_count=required,
        warning=(
            "Stage 2 variance is preliminary; the recorded result is planning-only "
            "and applies the explicit cluster inflation to unique tasks."
        ),
    )


def preparation_readiness(
    lock: PreregistrationLock | None = None,
) -> PreparationReadiness:
    """Report why preparation cannot authorize a real Stage 3 execution."""
    stage2_status = lock.stage2_status if lock else CURRENT_STAGE2_STATUS
    hypothesis = lock.new_prereg_hypothesis if lock else None
    reasons = [
        f"Stage 2 status is {stage2_status}",
        "the preparation schema accepts no real held-out manifest, lock tag, or run",
    ]
    if not hypothesis:
        reasons.append("a new preregistered hypothesis has not been supplied")
    return PreparationReadiness(
        execution_readiness=False,
        stage2_status=stage2_status,
        requires_new_prereg_hypothesis=True,
        blocking_reasons=tuple(reasons),
    )


def _validate_hypothesis(raw: object) -> str | None:
    if raw is None:
        return None
    if not isinstance(raw, str) or not raw.strip():
        raise PreregistrationError(
            "new_prereg_hypothesis must be null or a non-empty hypothesis string"
        )
    return raw.strip()


def _validate_power_inputs(raw: object) -> PowerSizing:
    if not isinstance(raw, dict) or set(raw) != _POWER_INPUT_KEYS:
        raise PreregistrationError(f"power_inputs must contain exactly {sorted(_POWER_INPUT_KEYS)}")
    plan = power_sizing(
        raw["stage2_paired_difference_variance"],
        cluster_inflation=raw["cluster_inflation"],
    )
    required = raw["required_task_count"]
    if required != plan.required_task_count:
        raise PreregistrationError(
            "power required_task_count must exactly match the locked variance, "
            "effect, alpha, power, and cluster inflation"
        )
    return plan


def _ledger_hashes(manifest: Stage3Manifest, pack_root: Path) -> dict[str, str]:
    result: dict[str, str] = {}
    for task in manifest.tasks:
        result[task.owner_ledger_path] = _digest(pack_root / task.owner_ledger_path)
        load_owner_ledger(pack_root / task.owner_ledger_path)
    return result


def validate_preregistration(
    raw: dict[str, Any],
    root: Path,
    *,
    pack_root: Path | None = None,
) -> PreregistrationLock:
    """Validate exact implementation, synthetic manifest, ledgers, thresholds, and power."""
    if not isinstance(raw, dict) or set(raw) != _LOCK_KEYS:
        actual = set(raw) if isinstance(raw, dict) else set()
        raise PreregistrationError(
            f"lock fields must exactly match {_LOCK_KEYS!s}: got {sorted(actual)!r}"
        )
    if raw["schema_version"] != SCHEMA_VERSION:
        raise PreregistrationError(f"schema_version must be {SCHEMA_VERSION!r}")
    if raw["preparation_only"] is not True:
        raise PreregistrationError("preparation_only must be true")
    if raw["execution_readiness"] is not False:
        raise PreregistrationError("execution_readiness must be false in the preparation lock")
    if raw["stage2_status"] != CURRENT_STAGE2_STATUS:
        raise PreregistrationError(f"stage2_status must remain {CURRENT_STAGE2_STATUS!r}")
    if raw["requires_new_prereg_hypothesis"] is not True:
        raise PreregistrationError("requires_new_prereg_hypothesis must be true")
    hypothesis = _validate_hypothesis(raw["new_prereg_hypothesis"])

    manifest_raw = raw["manifest"]
    if not isinstance(manifest_raw, dict):
        raise PreregistrationError("manifest must be an object")
    manifest = validate_manifest(manifest_raw)
    manifest_hash = raw["manifest_sha256"]
    if not isinstance(manifest_hash, str) or not _DIGEST_RE.fullmatch(manifest_hash):
        raise PreregistrationError("manifest_sha256 must be a sha256: digest")
    if manifest_hash != _manifest_digest(manifest_raw):
        raise PreregistrationError("manifest semantic hash drifted")

    hashes = raw["artifact_hashes"]
    if not isinstance(hashes, dict):
        raise PreregistrationError("artifact_hashes must be an object")
    if set(hashes) != _REQUIRED_ARTIFACTS:
        raise PreregistrationError(
            f"artifact_hashes mismatch: missing={sorted(_REQUIRED_ARTIFACTS - set(hashes))}, "
            f"unknown={sorted(set(hashes) - _REQUIRED_ARTIFACTS)}"
        )
    actual_hashes = artifact_hashes(root)
    if hashes != actual_hashes:
        drifted = sorted(path for path in hashes if hashes[path] != actual_hashes[path])
        raise PreregistrationError(f"artifact hash drift: {drifted}")

    thresholds = raw["thresholds"]
    if thresholds != _LOCKED_THRESHOLDS:
        raise PreregistrationError(f"thresholds must exactly match {_LOCKED_THRESHOLDS!r}")
    power = _validate_power_inputs(raw["power_inputs"])

    ledger_paths = {task.owner_ledger_path for task in manifest.tasks}
    ledger_hashes = raw["owner_ledger_hashes"]
    if not isinstance(ledger_hashes, dict) or set(ledger_hashes) != ledger_paths:
        raise PreregistrationError(
            "owner_ledger_hashes must contain exactly one entry for every task ledger"
        )
    for relative, expected in ledger_hashes.items():
        if not isinstance(expected, str) or not _DIGEST_RE.fullmatch(expected):
            raise PreregistrationError(f"ledger hash {relative!r} must be a sha256: digest")

    if pack_root is not None:
        manifest_path = pack_root / "manifest.json"
        try:
            actual_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise PreregistrationError(f"manifest is invalid JSON: {exc}") from exc
        if actual_manifest != manifest_raw:
            raise PreregistrationError("manifest no longer matches the locked manifest")
        if _manifest_digest(actual_manifest) != manifest_hash:
            raise PreregistrationError("held-out/synthetic manifest hash changed")
        if _ledger_hashes(manifest, pack_root) != ledger_hashes:
            raise PreregistrationError("owner ledger hash changed")

    return PreregistrationLock(
        manifest=manifest,
        manifest_sha256=manifest_hash,
        artifact_hashes=dict(hashes),
        owner_ledger_hashes=dict(ledger_hashes),
        thresholds=dict(thresholds),
        power=power,
        stage2_status=str(raw["stage2_status"]),
        new_prereg_hypothesis=hypothesis,
    )


def build_preparation_lock(
    root: Path,
    pack_root: Path,
    *,
    stage2_paired_difference_variance: float,
    cluster_inflation: float,
    new_prereg_hypothesis: str | None = None,
) -> dict[str, Any]:
    """Build an in-memory synthetic/preparation lock; it never authorizes execution."""
    manifest_path = pack_root / "manifest.json"
    try:
        manifest_raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise PreregistrationError(f"cannot read synthetic manifest: {exc}") from exc
    if not isinstance(manifest_raw, dict):
        raise PreregistrationError("synthetic manifest must be an object")
    manifest = validate_manifest(manifest_raw)
    plan = power_sizing(
        stage2_paired_difference_variance,
        cluster_inflation=cluster_inflation,
    )
    hypothesis = _validate_hypothesis(new_prereg_hypothesis)
    return {
        "schema_version": SCHEMA_VERSION,
        "preparation_only": True,
        "execution_readiness": False,
        "stage2_status": CURRENT_STAGE2_STATUS,
        "requires_new_prereg_hypothesis": True,
        "new_prereg_hypothesis": hypothesis,
        "manifest": manifest_raw,
        "manifest_sha256": _manifest_digest(manifest_raw),
        "artifact_hashes": artifact_hashes(root),
        "owner_ledger_hashes": _ledger_hashes(manifest, pack_root),
        "thresholds": locked_thresholds(),
        "power_inputs": {
            "stage2_paired_difference_variance": plan.stage2_paired_difference_variance,
            "cluster_inflation": plan.cluster_inflation,
            "required_task_count": plan.required_task_count,
        },
    }


def load_lock_file(
    path: Path,
    root: Path,
    *,
    pack_root: Path | None = None,
) -> PreregistrationLock:
    """Load and validate a preparation-only lock without touching trial execution."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise PreregistrationError(f"cannot read preregistration lock: {exc}") from exc
    if not isinstance(raw, dict):
        raise PreregistrationError("preregistration lock must be a JSON object")
    return validate_preregistration(raw, root, pack_root=pack_root)


Stage3PreregistrationError = PreregistrationError
Stage3PreregistrationLock = PreregistrationLock
Stage3PowerSizing = PowerSizing
validate_stage3_preregistration = validate_preregistration
build_stage3_preparation_lock = build_preparation_lock
