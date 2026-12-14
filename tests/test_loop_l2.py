"""Tests for loop L2: append-only found-log with mandatory evidence closure."""

from __future__ import annotations

import json, os, subprocess, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REQUIRED_FIELDS = ("id", "ts", "by", "miss", "found_by", "fix", "status", "closed_by", "evidence")


def _run_cli(home: Path, cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "HOME": str(home), "PYTHONDONTWRITEBYTECODE": "1", "PYTHONPATH": str(ROOT)}
    return subprocess.run(
        [sys.executable, "-B", "-m", "heliopause", *args],
        cwd=cwd, env=env, capture_output=True, text=True, timeout=20,
    )


def _make_repo(tmp_path: Path) -> tuple[Path, Path]:
    home, repo = tmp_path / "home", tmp_path / "repo"
    home.mkdir()
    repo.mkdir()
    return home, repo


def test_found_appends_required_fields_and_stable_ids(tmp_path: Path) -> None:
    home, repo = _make_repo(tmp_path)
    r1 = _run_cli(home, repo, "found", "parser drops trailing newline", "--by", "alice", "--found-by", "test")
    assert r1.returncode == 0 and r1.stdout.strip() == "f-0001"
    r2 = _run_cli(home, repo, "found", "timeout flag ignored")
    assert r2.returncode == 0 and r2.stdout.strip() == "f-0002"

    lines = (repo / ".heliopause" / "found.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    first = json.loads(lines[0])
    assert all(key in first for key in REQUIRED_FIELDS)
    assert first["id"] == "f-0001" and first["by"] == "alice" and first["status"] == "open"
    assert first["miss"] == "parser drops trailing newline" and first["found_by"] == "test"
    assert first["closed_by"] == "" and first["evidence"] == ""


def test_close_refuses_missing_or_blank_evidence(tmp_path: Path) -> None:
    home, repo = _make_repo(tmp_path)
    id1 = _run_cli(home, repo, "found", "broken retry").stdout.strip()
    log = repo / ".heliopause" / "found.jsonl"
    before = log.read_bytes()

    assert _run_cli(home, repo, "close", id1).returncode != 0
    assert log.read_bytes() == before
    blank = _run_cli(home, repo, "close", id1, "--evidence", "   ")
    assert blank.returncode != 0 and "evidence" in blank.stderr.lower()
    assert log.read_bytes() == before


def test_close_is_append_only_and_keeps_ids_stable(tmp_path: Path) -> None:
    home, repo = _make_repo(tmp_path)
    id1 = _run_cli(home, repo, "found", "first miss").stdout.strip()
    id2 = _run_cli(home, repo, "found", "second miss").stdout.strip()
    log = repo / ".heliopause" / "found.jsonl"
    before = log.read_bytes()

    closed = _run_cli(home, repo, "close", id1, "--evidence", "fixed in commit abc123", "--by", "bob")
    assert closed.returncode == 0, closed.stderr
    after = log.read_bytes()
    assert after.startswith(before) and len(after.decode("utf-8").splitlines()) == 3
    assert _run_cli(home, repo, "found", "third miss").stdout.strip() == "f-0003"

    listed = _run_cli(home, repo, "found", "--list", "--open", "--json")
    assert listed.returncode == 0
    assert [row["id"] for row in json.loads(listed.stdout)] == [id2, "f-0003"]


def test_py39_without_orig_argv_works(tmp_path: Path) -> None:
    home, repo = _make_repo(tmp_path)
    env = {**os.environ, "HOME": str(home), "PYTHONDONTWRITEBYTECODE": "1", "PYTHONPATH": str(ROOT)}
    code = (
        "import sys; hasattr(sys, 'orig_argv') and delattr(sys, 'orig_argv'); "
        "from atlas.found import run_found, run_close; "
        f"assert run_found(['--repo', {str(repo)!r}, 'sample miss']) == 0; "
        f"assert run_close(['--repo', {str(repo)!r}, 'f-0001', '--evidence', 'verified']) == 0"
    )
    res = subprocess.run([sys.executable, "-B", "-c", code], cwd=repo, env=env, capture_output=True, text=True, timeout=20)
    assert res.returncode == 0, res.stderr
