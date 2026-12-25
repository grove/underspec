"""In-process Z3 SMT-LIB 2 runner, deterministic MUS, and optional cvc5 cross-check."""

from __future__ import annotations

import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from underspec.errors import Diagnostic, UnderspecError


@dataclass(frozen=True, slots=True)
class SolverConfig:
    """Deterministic solver defaults per ADR-0008 (all CLI-overridable)."""

    random_seed: int = 0
    smt_random_seed: int = 0
    sat_random_seed: int = 0
    threads: int = 1
    timeout_ms: int = 10_000
    max_seconds: float = 60.0
    minimize_timeout_ms: int = 2_000
    max_profiles: int = 16
    max_witnesses_per_group: int = 50
    cross_check: str | None = None  # None | "cvc5"
    cvc5_bin: str | None = None
    keep_smt: bool = False

    def to_metadata(self) -> dict[str, Any]:
        return {
            "random_seed": self.random_seed,
            "smt.random_seed": self.smt_random_seed,
            "sat.random_seed": self.sat_random_seed,
            "threads": self.threads,
            "timeout_ms": self.timeout_ms,
            "max_seconds": self.max_seconds,
            "minimize_timeout_ms": self.minimize_timeout_ms,
            "max_profiles": self.max_profiles,
            "max_witnesses_per_group": self.max_witnesses_per_group,
            "cross_check": self.cross_check,
        }


@dataclass(frozen=True, slots=True)
class QueryResult:
    status: str  # "sat" | "unsat" | "unknown"
    model: Any = None
    reason: str | None = None
    smt2: str = ""
    cross_check_status: str | None = None


class SolverSession:
    """Stateful command session enforcing wall-clock caps and optional SMT dumping."""

    def __init__(self, config: SolverConfig, *, smt_dir: Path | None = None) -> None:
        self.config = config
        self.smt_dir = smt_dir if config.keep_smt else None
        self.started_at = time.monotonic()
        self.cvc5_path: str | None = None
        self.cvc5_version: str | None = None
        if config.cross_check is not None:
            if config.cross_check != "cvc5":
                raise UnderspecError(
                    [
                        Diagnostic(
                            "unsupported_cross_check",
                            "--cross-check",
                            f"unsupported cross-check solver {config.cross_check!r} (only 'cvc5')",
                        )
                    ]
                )
            self.cvc5_path, self.cvc5_version = _resolve_cvc5(config.cvc5_bin)

    @property
    def z3_version(self) -> str:
        import z3

        return str(z3.get_version_string())

    def remaining_ms(self) -> int:
        elapsed = time.monotonic() - self.started_at
        rem_wall_ms = int((self.config.max_seconds - elapsed) * 1000)
        if rem_wall_ms <= 0:
            return 0
        return min(self.config.timeout_ms, rem_wall_ms)

    def check_smt(self, name: str, smt2: str, *, timeout_ms: int | None = None) -> QueryResult:
        import z3

        rem = self.remaining_ms()
        if rem <= 0:
            return QueryResult(status="unknown", reason="timeout", smt2=smt2)
        effective_timeout = min(rem, timeout_ms) if timeout_ms is not None else rem

        if self.smt_dir is not None:
            self.smt_dir.mkdir(parents=True, exist_ok=True)
            safe_name = "".join(ch if (ch.isalnum() or ch in "_-.") else "_" for ch in name)
            (self.smt_dir / f"{safe_name}.smt2").write_text(smt2, encoding="utf-8")

        z3.set_param("smt.random_seed", self.config.smt_random_seed)
        z3.set_param("sat.random_seed", self.config.sat_random_seed)
        solver = z3.Solver()
        solver.set("timeout", effective_timeout)
        solver.set("random_seed", self.config.random_seed)
        solver.set("threads", self.config.threads)

        try:
            solver.from_string(smt2)
        except z3.Z3Exception as exc:
            return QueryResult(status="unknown", reason=f"z3_error:{exc}", smt2=smt2)

        res = solver.check()
        if res == z3.sat:
            return QueryResult(status="sat", model=solver.model(), smt2=smt2)
        if res == z3.unsat:
            xc_status: str | None = None
            if self.cvc5_path is not None:
                xc_status = _run_cvc5(self.cvc5_path, smt2, effective_timeout)
                if xc_status != "unsat":
                    return QueryResult(
                        status="unknown",
                        reason=f"cvc5_cross_check:{xc_status}",
                        smt2=smt2,
                        cross_check_status=xc_status,
                    )
            return QueryResult(status="unsat", smt2=smt2, cross_check_status=xc_status)
        reason = solver.reason_unknown() or "solver_unknown"
        return QueryResult(
            status="unknown",
            reason="timeout" if "timeout" in reason.lower() else "solver_unknown",
            smt2=smt2,
        )

    def minimal_unsat_core(
        self,
        name: str,
        *,
        build_script_fn: Any,
        items: list[tuple[str, str]],
    ) -> tuple[list[str] | None, str | None]:
        """Deterministic deletion-based minimal UNSAT core (MUS).

        Returns `(core_labels, incomplete_reason)`.
        - If the full set is SAT: returns `(None, None)`.
        - If any query is UNKNOWN: keeps the candidate item conservatively and records reason.
        """
        full_smt = build_script_fn([expr for _, expr in items])
        full_res = self.check_smt(f"{name}_mus_full", full_smt)
        if full_res.status == "sat":
            return None, None
        if full_res.status == "unknown":
            return [lbl for lbl, _ in items], full_res.reason

        active = list(items)
        incomplete_reason: str | None = None
        for idx in range(len(items) - 1, -1, -1):
            label = items[idx][0]
            candidate = [it for it in active if it[0] != label]
            cand_smt = build_script_fn([expr for _, expr in candidate])
            cand_res = self.check_smt(f"{name}_mus_drop_{label}", cand_smt)
            if cand_res.status == "unsat":
                active = candidate
            elif cand_res.status == "unknown":
                incomplete_reason = cand_res.reason
        return [lbl for lbl, _ in active], incomplete_reason


def _resolve_cvc5(explicit_bin: str | None) -> tuple[str, str]:
    path = explicit_bin if explicit_bin is not None else shutil.which("cvc5")
    if not path:
        raise UnderspecError(
            [
                Diagnostic(
                    "cvc5_unavailable",
                    "--cross-check",
                    "cvc5 binary not found on PATH (pass --cvc5-bin <path>)",
                )
            ]
        )
    try:
        proc = subprocess.run(
            [path, "--version"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except OSError as exc:
        raise UnderspecError(
            [
                Diagnostic(
                    "cvc5_unavailable",
                    "--cvc5-bin",
                    f"failed to execute cvc5 binary {path!r}: {exc}",
                )
            ]
        ) from exc
    if proc.returncode != 0:
        raise UnderspecError(
            [
                Diagnostic(
                    "cvc5_unavailable",
                    "--cvc5-bin",
                    f"cvc5 --version exited {proc.returncode}",
                )
            ]
        )
    first_line = (proc.stdout.strip().splitlines() or ["cvc5"])[0]
    return path, first_line


def _run_cvc5(cvc5_path: str, smt2: str, timeout_ms: int) -> str:
    try:
        proc = subprocess.run(
            [cvc5_path, "--lang", "smt2", f"--tlimit={max(1, timeout_ms)}"],
            input=smt2,
            capture_output=True,
            text=True,
            timeout=max(2.0, timeout_ms / 1000.0 + 2.0),
            check=False,
        )
    except subprocess.TimeoutExpired:
        return "timeout"
    except OSError as exc:
        return f"error:{exc}"
    out = proc.stdout.strip().splitlines()
    if not out:
        return f"exit_{proc.returncode}"
    verdict = out[0].strip().lower()
    if verdict in {"sat", "unsat", "unknown"}:
        return verdict
    return verdict
