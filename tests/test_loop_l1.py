"""Tests for loop L1: loop init, loop seal, and loop score against .heliopause/loop.json."""

from __future__ import annotations

import json, os, subprocess, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _run_cli(home: Path, cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "HOME": str(home), "PYTHONDONTWRITEBYTECODE": "1", "PYTHONPATH": str(ROOT)}
    return subprocess.run(
        [sys.executable, "-B", "-m", "heliopause", *args],
        cwd=cwd, env=env, capture_output=True, text=True, timeout=20,
    )


def _make_repo(tmp_path: Path) -> tuple[Path, Path]:
    home, repo = tmp_path / "home", tmp_path / "repo"
    home.mkdir()
    (repo / "tests" / "heldout").mkdir(parents=True)
    (repo / "tests" / "heldout" / "case_a.txt").write_text("alpha\n", encoding="utf-8")
    (repo / "tests" / "heldout" / "case_b.txt").write_text("beta\n", encoding="utf-8")
    return home, repo


def test_loop_no_subcommand_lists_subcommands_and_exits_zero(tmp_path: Path) -> None:
    home, repo = _make_repo(tmp_path)
    res = _run_cli(home, repo, "loop")
    assert res.returncode == 0
    assert all(name in res.stdout for name in ("init", "seal", "score"))


def test_loop_init_writes_loop_json_seals_and_runs_initial_score(tmp_path: Path) -> None:
    home, repo = _make_repo(tmp_path)
    cmd = f"{sys.executable} -c \"print('passed 3 of 5'); print('score 0.625')\""
    res = _run_cli(
        home, repo, "loop", "init", "--score-cmd", cmd, "--held-out", "tests/heldout",
        "--turns-per-day", "2", "--minutes-per-turn", "10",
    )
    assert res.returncode == 0, res.stderr
    assert "0.625" in res.stdout
    cfg = json.loads((repo / ".heliopause" / "loop.json").read_text(encoding="utf-8"))
    assert cfg["score_cmd"] == cmd and cfg["held_out"] == "tests/heldout"
    assert cfg["budget"] == {"turns_per_day": 2, "minutes_per_turn": 10}
    assert sorted(cfg["seal"]["files"]) == ["tests/heldout/case_a.txt", "tests/heldout/case_b.txt"]
    assert cfg["last_score"] == 0.625


def test_loop_init_fails_when_score_command_prints_no_number_or_errors(tmp_path: Path) -> None:
    home, repo = _make_repo(tmp_path)
    no_num = f"{sys.executable} -c \"import sys; print('all done'); sys.stderr.write('no metric\\n')\""
    res = _run_cli(home, repo, "loop", "init", "--score-cmd", no_num, "--held-out", "tests/heldout")
    assert res.returncode != 0 and "no number" in res.stderr.lower()

    failing = f"{sys.executable} -c \"import sys; sys.stderr.write('boom line\\n'); sys.exit(7)\""
    res2 = _run_cli(home, repo, "loop", "init", "--score-cmd", failing, "--held-out", "tests/heldout")
    assert res2.returncode == 7 and "7" in res2.stderr and "boom line" in res2.stderr


def test_loop_score_parses_last_number_blocks_broken_seal_and_reseals(tmp_path: Path) -> None:
    home, repo = _make_repo(tmp_path)
    cmd = f"{sys.executable} -c \"print('run 1: 10'); print('final: 42.5')\""
    assert _run_cli(home, repo, "loop", "init", "--score-cmd", cmd, "--held-out", "tests/heldout").returncode == 0

    ok = _run_cli(home, repo, "loop", "score", "--json")
    assert ok.returncode == 0 and json.loads(ok.stdout)["score"] == 42.5

    (repo / "tests" / "heldout" / "case_a.txt").write_text("tampered\n", encoding="utf-8")
    blocked = _run_cli(home, repo, "loop", "score")
    assert blocked.returncode != 0 and "seal" in blocked.stderr.lower()
    assert "tests/heldout/case_a.txt" in blocked.stderr

    assert _run_cli(home, repo, "loop", "seal").returncode == 0
    after = _run_cli(home, repo, "loop", "score")
    assert after.returncode == 0 and "42.5" in after.stdout


def test_py39_without_orig_argv_works(tmp_path: Path) -> None:
    home, repo = _make_repo(tmp_path)
    cmd = f"{sys.executable} -c \"print('score 9')\""
    env = {**os.environ, "HOME": str(home), "PYTHONDONTWRITEBYTECODE": "1", "PYTHONPATH": str(ROOT)}
    code = (
        "import sys; hasattr(sys, 'orig_argv') and delattr(sys, 'orig_argv'); "
        "from atlas.loop import run_cli; "
        f"assert run_cli(['init', '--repo', {str(repo)!r}, '--score-cmd', {cmd!r}, '--held-out', 'tests/heldout']) == 0; "
        f"assert run_cli(['score', '--repo', {str(repo)!r}]) == 0"
    )
    res = subprocess.run([sys.executable, "-B", "-c", code], cwd=repo, env=env, capture_output=True, text=True, timeout=20)
    assert res.returncode == 0, res.stderr
