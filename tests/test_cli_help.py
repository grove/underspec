"""Exercise the exact Probe example shown to CLI users."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from underspec import cli, solver


def test_focused_help_is_read_only_and_describes_subjects(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("COLUMNS", "80")
    monkeypatch.setattr(solver.SolverSession, "__init__", lambda *_a, **_kw: pytest.fail("solver"))

    def help_text(*args: str) -> str:
        assert cli.main([*args, "--help"]) == 0
        captured = capsys.readouterr()
        assert not captured.err
        return " ".join(captured.out.split())

    top = help_text()
    assert "underspec refute --help" in top
    assert "mixed" in top and "mktemp" not in top
    compare = help_text("compare")
    for side in ("left", "right"):
        assert f"{side} underspec.probe/v1 or underspec.model/v1" in compare
        assert f"--{side}-decisions" in compare
    assert "approved" in compare and "mixed" in compare
    assert "underspec.probe/v1" in help_text("replay")
    for command in ("refute", "inspect"):
        assert "underspec.probe/v1" in help_text(command)
    assert not list(tmp_path.iterdir())


def _example(root: Path, command: str, width: int) -> str:
    help_text = subprocess.check_output(
        ["underspec", command, "--help"],
        cwd=root,
        env={**os.environ, "COLUMNS": str(width)},
        text=True,
    )
    assert "Replay" in help_text and "owner approval" in help_text
    assert "underspec lookup --model-id box" in help_text and "applicability" in help_text
    assert "Retention is optional" in help_text and "Omit --out" in help_text
    start = help_text.index("\n(\n")
    return help_text[start : help_text.index("\n)\n", start) + 3]


def test_displayed_probe_runs_replays_and_tracks_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", str(Path(sys.executable).parent) + os.pathsep + os.environ["PATH"])
    example = _example(tmp_path, "inspect", 80)
    assert _example(tmp_path, "compare", 40) == _example(tmp_path, "refute", 120) == example
    assert not list(tmp_path.iterdir())

    scratch_root = tmp_path / "scratch space"
    scratch_root.mkdir()
    monkeypatch.setenv("TMPDIR", str(scratch_root))
    source = tmp_path / "rule.txt"
    source.write_text("existing project file")
    result = subprocess.run(
        ["sh", "-eu"], input=example, cwd=tmp_path, text=True, capture_output=True, check=False
    )
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert not result.stderr
    assert source.read_text() == "existing project file"
    scratch, output = result.stdout.split("\n", 1)
    project = Path(scratch)
    assert project.parent.samefile(scratch_root)
    finding, end = json.JSONDecoder().raw_decode(output)
    assert finding["exit_code"] == 10 and finding["full_spec_clean_eligible"] is False
    replay = json.loads(output[end:])
    assert replay["status"] == "replay_ok" and replay["digest_match"]
    assert replay["subjects"][0]["authority"] == "agent_authored"
    assert len(replay["replayed_witnesses"]) == 1
    assert replay["replayed_witnesses"][0]["ok"]

    store = project / ".underspec"
    (witness,) = store.glob("out/*/witnesses/*.json")
    example_witness = json.loads(witness.read_text())
    assert example_witness["kind"] == "assertion_counterexample"
    assert example_witness["input"] == {"items": 5}
    assert example_witness["behavior"] == {"fits": False}
    (probe,) = store.glob("probes/*.json")

    def lookup(*options: str) -> list[dict]:
        (store / "index.json").unlink(missing_ok=True)
        data = subprocess.check_output(["underspec", "lookup", *options], cwd=project)
        return json.loads(data)["records"]

    fresh = lookup("--model-id", "box")
    assert len(fresh) == 4
    assert all(r["freshness"] == "fresh" and r["reuse_eligible"] for r in fresh)
    rule = project / "rule.txt"
    original = rule.read_text()
    rule.write_text(original + "\nUnrelated information.\n")
    assert lookup() == fresh
    for reason in ("source_clause_changed", "source_missing"):
        if reason == "source_clause_changed":
            rule.write_text("A box now fits 5 items.\n")
        else:
            rule.unlink()
        assert lookup() == []
        records = lookup("--include-stale")
        assert len(records) == 4
        for record in records:
            assert not record["reuse_eligible"]
            assert any(r.startswith(reason) for r in record["freshness_reasons"])

    rule.write_text(original)
    misplaced = probe.rename(store / "out" / probe.name)
    assert lookup() == []
    misplaced.rename(probe)
    (store / "out").rename(project / "omitted")
    assert [r["locator"] for r in lookup()] == [probe.relative_to(project).as_posix()]

    summary = subprocess.run(
        ["underspec", "refute", str(probe), "--assertion", "always"],
        cwd=project,
        capture_output=True,
        check=False,
    )
    assert summary.returncode == 10 and json.loads(summary.stdout)["bundle_path"] is None
    assert not (store / "out").exists()
