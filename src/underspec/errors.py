"""Structured validation errors and diagnostic codes."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True, slots=True)
class Diagnostic:
    """Single structured error or warning matching `underspec.result/v1`."""

    code: str
    path: str
    message: str
    clause_ids: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "path": self.path,
            "message": self.message,
            "clause_ids": list(self.clause_ids),
        }


class UnderspecError(Exception):
    """Raised internally when validation fails with one or more diagnostics."""

    def __init__(self, diagnostics: list[Diagnostic]) -> None:
        super().__init__(diagnostics[0].message if diagnostics else "validation error")
        self.diagnostics = diagnostics
