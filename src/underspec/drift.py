"""Offline zero-LLM prose-drift detection for `source_file` and `clauses[]`."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from underspec.errors import Diagnostic
from underspec.model import Clause, FormalModel
from underspec.typesys import sha256_text


def normalize_prose(text: str) -> str:
    """Normalize CRLF/CR to LF and strip trailing horizontal whitespace per line."""
    lf = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = [line.rstrip(" \t") for line in lf.split("\n")]
    return "\n".join(lines)


def normalized_prose_sha256(text: str) -> str:
    return sha256_text(normalize_prose(text))


@dataclass(frozen=True, slots=True)
class ClauseDrift:
    clause_id: str
    kind: str  # "line_shifted" | "text_changed" | "clause_missing"
    file: str
    message: str


@dataclass(frozen=True, slots=True)
class DriftReport:
    warnings: tuple[Diagnostic, ...] = field(default_factory=tuple)
    clause_drifts: tuple[ClauseDrift, ...] = field(default_factory=tuple)
    unindexed_file_change: bool = False
    current_source_file_sha256: str | None = None

    @property
    def substantive(self) -> bool:
        return self.unindexed_file_change or any(
            d.kind in {"text_changed", "clause_missing"} for d in self.clause_drifts
        )

    @property
    def stale_clause_ids(self) -> frozenset[str]:
        return frozenset(
            d.clause_id for d in self.clause_drifts if d.kind in {"text_changed", "clause_missing"}
        )

    @property
    def incomplete_reasons(self) -> list[str]:
        return ["source_prose_drifted"] if self.substantive else []


def check_prose_drift(
    model: FormalModel,
    *,
    base_dir: Path | None = None,
    expected_source_file_sha256: str | None = None,
) -> DriftReport:
    """Check `model.clauses` against on-disk `source_file` / `clause.file` without AI."""
    if model.source_file is None:
        return DriftReport()

    root = base_dir if base_dir is not None else Path.cwd()
    warnings: list[Diagnostic] = []
    drifts: list[ClauseDrift] = []
    file_cache: dict[str, list[str] | None] = {}
    file_sha_cache: dict[str, str | None] = {}
    matched_spans: dict[str, list[tuple[int, int]]] = {}

    def load_lines(rel_path: str) -> list[str] | None:
        if rel_path in file_cache:
            return file_cache[rel_path]
        target = Path(rel_path)
        if not target.is_absolute():
            target = root / target
        try:
            raw = target.read_text(encoding="utf-8")
        except OSError:
            file_cache[rel_path] = None
            file_sha_cache[rel_path] = None
            return None
        norm = normalize_prose(raw)
        file_sha_cache[rel_path] = sha256_text(norm)
        lines = norm.split("\n")
        file_cache[rel_path] = lines
        return lines

    # Ensure primary source_file digest is always computed.
    primary_lines = load_lines(model.source_file)
    current_sha = file_sha_cache.get(model.source_file)

    for clause in model.clauses:
        cfile = clause.file or model.source_file
        lines = load_lines(cfile)
        if lines is None:
            drifts.append(
                ClauseDrift(
                    clause_id=clause.id,
                    kind="clause_missing",
                    file=cfile,
                    message=f"source file {cfile!r} is missing or unreadable",
                )
            )
            continue

        norm_clause = normalize_prose(clause.text)
        expected_lines = norm_clause.split("\n")
        span_len = len(expected_lines)
        start = clause.line_start
        end = clause.line_end

        # Verify declared sha256 matches clause text if supplied.
        sha_matches = _clause_digest_matches(clause, norm_clause)

        if (
            start is not None
            and end is not None
            and 1 <= start <= end <= len(lines)
            and lines[start - 1 : end] == expected_lines
            and sha_matches
        ):
            matched_spans.setdefault(cfile, []).append((start, end))
            continue

        found_start = _find_contiguous_slice(lines, expected_lines)
        if found_start is not None and sha_matches:
            found_end = found_start + span_len - 1
            matched_spans.setdefault(cfile, []).append((found_start, found_end))
            warnings.append(
                Diagnostic(
                    "line_shifted",
                    f"$.clauses[{clause.id}]",
                    (
                        f"clause {clause.id!r} moved from lines {start}-{end} "
                        f"to {found_start}-{found_end} in {cfile}"
                    ),
                    (clause.id,),
                )
            )
            drifts.append(
                ClauseDrift(
                    clause_id=clause.id,
                    kind="line_shifted",
                    file=cfile,
                    message=f"moved from lines {start}-{end} to {found_start}-{found_end}",
                )
            )
            continue

        if start is not None and end is not None and 1 <= start <= len(lines):
            drifts.append(
                ClauseDrift(
                    clause_id=clause.id,
                    kind="text_changed",
                    file=cfile,
                    message=f"clause {clause.id!r} text changed or digest mismatch in {cfile}",
                )
            )
        else:
            drifts.append(
                ClauseDrift(
                    clause_id=clause.id,
                    kind="clause_missing",
                    file=cfile,
                    message=f"clause {clause.id!r} not found in {cfile}",
                )
            )

    unindexed_change = False
    if (
        expected_source_file_sha256 is not None
        and primary_lines is not None
        and current_sha is not None
        and current_sha != expected_source_file_sha256
        and not any(d.kind in {"text_changed", "clause_missing"} for d in drifts)
        and _has_non_empty_outside_spans(primary_lines, matched_spans.get(model.source_file, []))
    ):
        unindexed_change = True

    return DriftReport(
        warnings=tuple(warnings),
        clause_drifts=tuple(drifts),
        unindexed_file_change=unindexed_change,
        current_source_file_sha256=current_sha,
    )


def _clause_digest_matches(clause: Clause, norm_clause: str) -> bool:
    if clause.sha256 is None:
        return True
    expected = clause.sha256 if clause.sha256.startswith("sha256:") else f"sha256:{clause.sha256}"
    return sha256_text(norm_clause) == expected


def _find_contiguous_slice(haystack: list[str], needle: list[str]) -> int | None:
    if not needle or len(needle) > len(haystack):
        return None
    limit = len(haystack) - len(needle) + 1
    for i in range(limit):
        if haystack[i : i + len(needle)] == needle:
            return i + 1  # 1-based line number
    return None


def _has_non_empty_outside_spans(lines: list[str], spans: list[tuple[int, int]]) -> bool:
    covered: set[int] = set()
    for start, end in spans:
        covered.update(range(start, end + 1))
    return any(idx not in covered and line.strip() != "" for idx, line in enumerate(lines, start=1))
