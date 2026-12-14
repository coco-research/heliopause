"""Tests for loop L2: append-only found-log under `heliopause loop found`."""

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


def test_loop_no_subcommand_and_found_add_stable_ids(tmp_path: Path) -> None:
    home, repo = _make_repo(tmp_path)
    help_res = _run_cli(home, repo, "loop")
    assert help_res.returncode == 0 and "found" in help_res.stdout

    r1 = _run_cli(home, repo, "loop", "found", "add", "parser drops trailing newline", "--by", "alice", "--found-by", "test")
    assert r1.returncode == 0 and r1.stdout.strip() == "f-0001"
    r2 = _run_cli(home, repo, "loop", "found", "timeout flag ignored")
    assert r2.returncode == 0 and r2.stdout.strip() == "f-0002"

    lines = (repo / ".heliopause" / "found.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    first = json.loads(lines[0])
    assert all(key in first for key in REQUIRED_FIELDS)
    assert first["id"] == "f-0001" and first["by"] == "alice" and first["status"] == "open"
    assert first["miss"] == "parser drops trailing newline" and first["found_by"] == "test"


def test_loop_found_close_refuses_missing_or_blank_evidence(tmp_path: Path) -> None:
    home, repo = _make_repo(tmp_path)
    id1 = _run_cli(home, repo, "loop", "found", "broken retry").stdout.strip()
    log = repo / ".heliopause" / "found.jsonl"
    before = log.read_bytes()

    assert _run_cli(home, repo, "loop", "found", "close", id1).returncode != 0
    assert log.read_bytes() == before
    blank = _run_cli(home, repo, "loop", "found", "close", id1, "--evidence", "   ")
    assert blank.returncode != 0 and "evidence" in blank.stderr.lower()
    assert log.read_bytes() == before


def test_loop_found_close_is_append_only_and_keeps_ids_stable(tmp_path: Path) -> None:
    home, repo = _make_repo(tmp_path)
    id1 = _run_cli(home, repo, "loop", "found", "first miss").stdout.strip()
    id2 = _run_cli(home, repo, "loop", "found", "second miss").stdout.strip()
    log = repo / ".heliopause" / "found.jsonl"
    before = log.read_bytes()

    closed = _run_cli(home, repo, "loop", "found", "close", id1, "--evidence", "fixed in commit abc123", "--by", "bob")
    assert closed.returncode == 0, closed.stderr
    after = log.read_bytes()
    assert after.startswith(before) and len(after.decode("utf-8").splitlines()) == 3
    assert _run_cli(home, repo, "loop", "found", "third miss").stdout.strip() == "f-0003"

    listed = _run_cli(home, repo, "loop", "found", "list", "--open", "--json")
    assert listed.returncode == 0
    assert [row["id"] for row in json.loads(listed.stdout)] == [id2, "f-0003"]


def test_loop_unknown_subcommand_and_bare_close_refused(tmp_path: Path) -> None:
    home, repo = _make_repo(tmp_path)
    id1 = _run_cli(home, repo, "loop", "found", "sample miss").stdout.strip()
    bad = _run_cli(home, repo, "loop", "bogus")
    assert bad.returncode == 2
    assert "expected:" in bad.stderr and "found" in bad.stderr
    assert "close" not in bad.stderr.split("expected:", 1)[1]

    bare_close = _run_cli(home, repo, "loop", "close", id1, "--evidence", "should fail")
    assert bare_close.returncode == 2
    assert "unknown subcommand" in bare_close.stderr
    assert "expected:" in bare_close.stderr and "found" in bare_close.stderr
    assert "close" not in bare_close.stderr.split("expected:", 1)[1]


def test_py39_without_orig_argv_works(tmp_path: Path) -> None:
    home, repo = _make_repo(tmp_path)
    env = {**os.environ, "HOME": str(home), "PYTHONDONTWRITEBYTECODE": "1", "PYTHONPATH": str(ROOT)}
    code = (
        "import sys\n"
        "hasattr(sys, 'orig_argv') and delattr(sys, 'orig_argv')\n"
        "import atlas.__main__ as m\n"
        "def call(args):\n"
        "    try:\n"
        "        m.main(args)\n"
        "    except SystemExit as e:\n"
        "        return e.code\n"
        "    return 0\n"
        f"assert call(['loop', 'found', '--repo', {str(repo)!r}, 'sample miss']) == 0\n"
        f"assert call(['loop', 'found', 'close', '--repo', {str(repo)!r}, 'f-0001', '--evidence', 'verified']) == 0\n"
    )
    res = subprocess.run([sys.executable, "-B", "-c", code], cwd=repo, env=env, capture_output=True, text=True, timeout=20)
    assert res.returncode == 0, res.stderr


def test_loop_lists_init_seal_score_found_and_unknown_expected_names_all_four(tmp_path: Path) -> None:
    from atlas import found

    home, repo = _make_repo(tmp_path)
    assert not hasattr(found, "run_loop_cli")

    help_res = _run_cli(home, repo, "loop")
    assert help_res.returncode == 0
    for name in ("init", "seal", "score", "found"):
        assert name in help_res.stdout

    bad = _run_cli(home, repo, "loop", "bogus")
    assert bad.returncode == 2
    assert "expected:" in bad.stderr
    expected_part = bad.stderr.split("expected:", 1)[1]
    for name in ("init", "seal", "score", "found"):
        assert name in expected_part


def test_found_skips_corrupt_and_non_utf8_lines_with_stderr_warning(tmp_path: Path) -> None:
    home, repo = _make_repo(tmp_path)
    r1 = _run_cli(home, repo, "loop", "found", "add", "valid first miss")
    assert r1.returncode == 0 and r1.stdout.strip() == "f-0001"

    log = repo / ".heliopause" / "found.jsonl"
    existing = log.read_bytes()
    # Line 2: malformed JSON; Line 3: invalid UTF-8 bytes
    log.write_bytes(existing + b"{broken json\n" + b"\xff\xfe bad bytes\n")

    listed = _run_cli(home, repo, "loop", "found", "list", "--json")
    assert listed.returncode == 0, listed.stderr
    assert "Traceback" not in listed.stderr
    warn_lines = [line for line in listed.stderr.splitlines() if line.strip()]
    assert len(warn_lines) == 2 and "line 2" in warn_lines[0] and "line 3" in warn_lines[1]
    rows = json.loads(listed.stdout)
    assert [row["id"] for row in rows] == ["f-0001"]

    added = _run_cli(home, repo, "loop", "found", "add", "second valid miss")
    assert added.returncode == 0, added.stderr
    assert "Traceback" not in added.stderr
    add_warns = [line for line in added.stderr.splitlines() if line.strip()]
    assert len(add_warns) == 2 and "line 2" in add_warns[0] and "line 3" in add_warns[1]
    assert added.stdout.strip() == "f-0002"

    listed2 = _run_cli(home, repo, "loop", "found", "list", "--json")
    assert listed2.returncode == 0, listed2.stderr
    assert [row["id"] for row in json.loads(listed2.stdout)] == ["f-0001", "f-0002"]


def test_found_plain_list_handles_sparse_row_missing_status_and_miss(tmp_path: Path) -> None:
    home, repo = _make_repo(tmp_path)
    (repo / ".heliopause").mkdir(parents=True, exist_ok=True)
    (repo / ".heliopause" / "found.jsonl").write_text('{"id": "f-0001"}\n', encoding="utf-8")

    listed = _run_cli(home, repo, "loop", "found", "--list")
    assert listed.returncode == 0, listed.stderr
    assert "Traceback" not in listed.stderr
    assert "f-0001" in listed.stdout


def test_found_help_documents_double_dash_for_leading_hyphen(tmp_path: Path) -> None:
    home, repo = _make_repo(tmp_path)
    res = _run_cli(home, repo, "loop", "found", "--help")
    assert res.returncode == 0
    assert "--" in res.stdout and 'found -- "-x broke"' in res.stdout
