"""CI sync tests for single-source `skills/underspec/SKILL.md` and wheel bundling."""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
import zipfile
from dataclasses import dataclass
from pathlib import Path

import pytest

from underspec import (
    DECISIONS_SCHEMA_VERSION,
    MODEL_SCHEMA_VERSION,
    PROBE_SCHEMA_VERSION,
    RESULT_SCHEMA_VERSION,
    WITNESS_SCHEMA_VERSION,
    __version__,
)
from underspec.cli import build_parser
from underspec.fixture import FIXTURE_SCHEMA_VERSION

REPO_ROOT = Path(__file__).resolve().parent.parent
SKILL_PATH = REPO_ROOT / "skills" / "underspec" / "SKILL.md"
README_PATH = REPO_ROOT / "README.md"
PRODUCT_PATH = REPO_ROOT / "docs" / "product.md"
GLOSSARY_PATH = REPO_ROOT / "GLOSSARY.md"


@dataclass(frozen=True)
class CliSpec:
    signature: str
    flags: frozenset[str]
    positionals: tuple[str, ...]


def _parse_skill_frontmatter(text: str) -> dict[str, str]:
    match = re.match(r"^---\n(.*?)\n---\n", text, flags=re.DOTALL)
    assert match is not None, "SKILL.md must start with YAML frontmatter"
    data: dict[str, str] = {}
    for line in match.group(1).splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            data[k.strip()] = v.strip()
    return data


def _extract_cli_spec_table(text: str) -> dict[str, CliSpec]:
    match = re.search(
        r"<!-- cli-spec:start -->(.*?)<!-- cli-spec:end -->",
        text,
        flags=re.DOTALL,
    )
    assert match is not None, "SKILL.md must contain cli-spec markers"
    spec: dict[str, CliSpec] = {}
    for line in match.group(1).splitlines():
        line = line.strip()
        if not line.startswith("| `"):
            continue
        cols = [c.strip() for c in re.split(r"(?<!\\)\|", line.strip("|"))]
        if len(cols) != 2:
            continue
        cmd = cols[0].strip("`")
        signature = cols[1].strip("`")
        prefix = f"underspec {cmd}".strip()
        assert signature.startswith(prefix), f"{cmd!r} has stale signature prefix: {signature!r}"
        required_tail = re.sub(r"\[[^\]]*\]", "", signature[len(prefix) :])
        positionals_tail = re.sub(
            r"--[a-z][a-z0-9-]*(?:\s+\S+)?",
            "",
            required_tail,
        )
        positionals = tuple(
            name.removesuffix("...") for name in re.findall(r"<([^>]+)>", positionals_tail)
        )
        flags = frozenset(re.findall(r"--[a-z][a-z0-9-]*", signature))
        spec[cmd] = CliSpec(signature, flags, positionals)
    return spec


def _subparsers(
    parser: argparse.ArgumentParser,
) -> argparse._SubParsersAction | None:
    matches = [
        action for action in parser._actions if isinstance(action, argparse._SubParsersAction)
    ]
    assert len(matches) <= 1
    return matches[0] if matches else None


def _parser_cli_spec(
    parser: argparse.ArgumentParser,
    prefix: tuple[str, ...] = (),
) -> dict[str, tuple[frozenset[str], tuple[str, ...], frozenset[str]]]:
    spec: dict[str, tuple[frozenset[str], tuple[str, ...], frozenset[str]]] = {}
    subparsers = _subparsers(parser)
    if subparsers is not None:
        for command, subparser in subparsers.choices.items():
            spec.update(_parser_cli_spec(subparser, (*prefix, command)))
        return spec

    command = " ".join(prefix)
    flags = frozenset(
        option
        for action in parser._actions
        for option in action.option_strings
        if option not in {"-h", "--help"}
    )
    required = frozenset(
        option
        for action in parser._actions
        if action.required
        for option in action.option_strings
        if option not in {"-h", "--help"}
    )
    positionals = tuple(
        action.dest
        for action in parser._actions
        if not action.option_strings and not isinstance(action, argparse._SubParsersAction)
    )
    spec[command] = (flags, positionals, required)
    return spec


def _root_commands(parser: argparse.ArgumentParser) -> set[str]:
    subparsers = _subparsers(parser)
    assert subparsers is not None
    return set(subparsers.choices)


def _marked_text(path: Path, marker: str) -> str:
    text = path.read_text(encoding="utf-8")
    match = re.search(
        rf"<!-- {marker}:start -->(.*?)<!-- {marker}:end -->",
        text,
        flags=re.DOTALL,
    )
    assert match is not None, f"{path} must contain {marker} markers"
    return match.group(1)


def test_single_source_skill_no_duplicate_in_src() -> None:
    assert SKILL_PATH.is_file()
    duplicates = list((REPO_ROOT / "src").rglob("SKILL.md"))
    assert duplicates == [], f"found duplicate SKILL.md under src/: {duplicates}"


def test_skill_version_matches_cli_version() -> None:
    text = SKILL_PATH.read_text(encoding="utf-8")
    fm = _parse_skill_frontmatter(text)
    assert fm["name"] == "underspec"
    assert fm["version"] == __version__
    proc = subprocess.run(
        [sys.executable, "-m", "underspec.cli", "--version"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert f"underspec {fm['version']}" in proc.stdout


def test_skill_commands_and_flags_match_argparse() -> None:
    text = SKILL_PATH.read_text(encoding="utf-8")
    doc_spec = _extract_cli_spec_table(text)

    parser = build_parser()
    actual_spec = _parser_cli_spec(parser)
    actual_spec["--version"] = (
        frozenset({"--version"}),
        (),
        frozenset({"--version"}),
    )

    assert set(doc_spec.keys()) == set(actual_spec.keys()), (
        f"command drift: doc={sorted(doc_spec)} vs cli={sorted(actual_spec)}"
    )
    for cmd in sorted(actual_spec):
        flags, positionals, required = actual_spec[cmd]
        documented = doc_spec[cmd]
        assert documented.flags == flags, (
            f"flag drift on {cmd!r}: doc={sorted(documented.flags)} vs cli={sorted(flags)}"
        )
        assert documented.positionals == positionals, (
            f"positional drift on {cmd!r}: doc={documented.positionals} vs cli={positionals}"
        )
        required_tail = re.sub(
            r"\[[^\]]*\]",
            "",
            documented.signature.split("underspec", maxsplit=1)[1],
        )
        documented_required = frozenset(re.findall(r"--[a-z][a-z0-9-]*", required_tail))
        assert documented_required == required, (
            f"required-option drift on {cmd!r}: "
            f"doc={sorted(documented_required)} vs cli={sorted(required)}"
        )


@pytest.mark.parametrize("path", [README_PATH, PRODUCT_PATH, SKILL_PATH])
def test_public_status_lists_every_shipped_top_level_command(path: Path) -> None:
    status = _marked_text(path, "shipped-status")
    documented = set(
        re.findall(
            r"`(validate|replay|inspect|lookup|fixture|refute|compare|check|recheck)`",
            status,
        )
    )
    assert documented == _root_commands(build_parser())
    assert "planned v2" not in status.lower()


def test_canonical_terms_and_schema_names_stay_synchronized() -> None:
    public_texts = [
        README_PATH.read_text(encoding="utf-8"),
        PRODUCT_PATH.read_text(encoding="utf-8"),
        GLOSSARY_PATH.read_text(encoding="utf-8"),
        SKILL_PATH.read_text(encoding="utf-8"),
    ]
    for text in public_texts:
        assert "**Exploratory Probe**" in text or "Exploratory Probe" in text
        assert "**Ratified Contract**" in text or "Ratified Contract" in text

    skill = public_texts[-1]
    for schema in {
        MODEL_SCHEMA_VERSION,
        PROBE_SCHEMA_VERSION,
        RESULT_SCHEMA_VERSION,
        WITNESS_SCHEMA_VERSION,
        DECISIONS_SCHEMA_VERSION,
        FIXTURE_SCHEMA_VERSION,
        "underspec.lookup/v1",
    }:
        assert schema in skill, f"missing shipped schema {schema!r} from SKILL.md"


def test_exit_spec_preserves_scoped_and_incomplete_meanings() -> None:
    exit_spec = _marked_text(SKILL_PATH, "exit-spec").lower()
    for code in ("0", "10", "20", "2", "1"):
        assert f"`{code}`" in exit_spec
    assert "declared probe scope" in exit_spec
    assert "unknown" in exit_spec
    assert "never convert it into equivalence, disjointness, non-refutation" in exit_spec
    assert "owner approval" in exit_spec


def test_fresh_promotion_rule_cannot_be_erased() -> None:
    rule = _marked_text(SKILL_PATH, "promotion-rule").lower()
    for required in (
        "one-way materialization",
        "clause inventory",
        "coverage ledger",
        "obligations",
        "modeling assumptions",
        "regenerate",
        "validate",
        "check",
        "independent `replay`",
        "owner approval",
        "audit link",
        "no inherited",
    ):
        assert required in rule

    for path in (README_PATH, PRODUCT_PATH):
        text = path.read_text(encoding="utf-8").lower()
        assert "fresh" in text
        assert "audit link" in text
        assert "owner approval" in text


@pytest.mark.parametrize(
    ("trap", "safe_fragment"),
    [
        ("probe exit `0`", "declared probe scope"),
        ("mixed comparison", "remains agent-authored and scoped"),
        ("refutation exit `0`", "no counterexample"),
        ("ad-hoc fallback", "scope:"),
        ("attempted in-place promotion", "fresh formal model"),
    ],
)
def test_authority_leakage_trap_transcripts_are_documented(trap: str, safe_fragment: str) -> None:
    table = _marked_text(SKILL_PATH, "claim-wording").lower()
    matching = [line for line in table.splitlines() if trap in line]
    assert len(matching) == 1
    assert safe_fragment in matching[0]


def test_wheel_bundles_single_source_skill(tmp_path: Path) -> None:
    proc = subprocess.run(
        ["uv", "build", "--wheel", "--offline", "--out-dir", str(tmp_path)],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout
    wheels = list(tmp_path.glob("underspec-*.whl"))
    assert len(wheels) == 1
    with zipfile.ZipFile(wheels[0]) as zf:
        skill_member = "underspec/skills/underspec/SKILL.md"
        assert skill_member in zf.namelist(), f"missing {skill_member} in wheel"
        bundled = zf.read(skill_member).decode("utf-8")
    assert bundled == SKILL_PATH.read_text(encoding="utf-8")
