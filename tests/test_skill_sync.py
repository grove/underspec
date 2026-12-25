"""CI sync tests for single-source `skills/underspec/SKILL.md` and wheel bundling."""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
import zipfile
from pathlib import Path

from underspec import __version__
from underspec.cli import build_parser

REPO_ROOT = Path(__file__).resolve().parent.parent
SKILL_PATH = REPO_ROOT / "skills" / "underspec" / "SKILL.md"


def _parse_skill_frontmatter(text: str) -> dict[str, str]:
    match = re.match(r"^---\n(.*?)\n---\n", text, flags=re.DOTALL)
    assert match is not None, "SKILL.md must start with YAML frontmatter"
    data: dict[str, str] = {}
    for line in match.group(1).splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            data[k.strip()] = v.strip()
    return data


def _extract_cli_spec_table(text: str) -> dict[str, set[str]]:
    match = re.search(
        r"<!-- cli-spec:start -->(.*?)<!-- cli-spec:end -->",
        text,
        flags=re.DOTALL,
    )
    assert match is not None, "SKILL.md must contain cli-spec markers"
    spec: dict[str, set[str]] = {}
    for line in match.group(1).splitlines():
        line = line.strip()
        if not line.startswith("| `"):
            continue
        cols = [c.strip() for c in line.strip("|").split("|")]
        if len(cols) != 2:
            continue
        cmd = cols[0].strip("`")
        flags = set(re.findall(r"--[a-z][a-z0-9-]*", cols[1]))
        spec[cmd] = flags
    return spec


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
    actual_spec: dict[str, set[str]] = {"--version": {"--version"}}
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            for cmd, subparser in action.choices.items():
                flags = {
                    opt
                    for act in subparser._actions
                    for opt in act.option_strings
                    if opt not in {"-h", "--help"}
                }
                actual_spec[cmd] = flags

    assert set(doc_spec.keys()) == set(actual_spec.keys()), (
        f"command drift: doc={sorted(doc_spec)} vs cli={sorted(actual_spec)}"
    )
    for cmd in sorted(actual_spec):
        assert doc_spec[cmd] == actual_spec[cmd], (
            f"flag drift on {cmd!r}: doc={sorted(doc_spec[cmd])} vs cli={sorted(actual_spec[cmd])}"
        )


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
