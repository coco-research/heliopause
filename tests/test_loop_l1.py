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


def test_run_score_times_out_and_kills_process_group(tmp_path: Path) -> None:
    import time
    from atlas import loop

    _home, repo = _make_repo(tmp_path)
    pid_file = tmp_path / "child.pid"
    cmd = f"sleep 30 & echo $! > {str(pid_file)!r}; wait"
    t0 = time.monotonic()
    rc, score, _out, err = loop.run_score(repo, {"score_cmd": cmd}, timeout_s=1.0)
    elapsed = time.monotonic() - t0
    assert rc == 124
    assert score is None
    assert "score command timed out after 1s" in err
    assert elapsed < 5.0
    if pid_file.exists():
        child_pid = int(pid_file.read_text(encoding="utf-8").strip())
        # Process group kill must terminate the lingering sleep child.
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            try:
                os.kill(child_pid, 0)
            except ProcessLookupError:
                break
            time.sleep(0.05)
        else:
            raise AssertionError(f"child process {child_pid} lingered after timeout")


def test_init_and_seal_refuse_invalid_held_out_paths(tmp_path: Path) -> None:
    home, repo = _make_repo(tmp_path)
    (repo / "plain.txt").write_text("not a dir\n", encoding="utf-8")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "x.txt").write_text("x\n", encoding="utf-8")
    cmd = f"{sys.executable} -c \"print('1')\""
    bad_paths = ["", "   ", ".", str(repo / "tests" / "heldout"), "../outside", "tests/../tests/heldout", "tests/missing", "plain.txt"]

    for bad in bad_paths:
        res = _run_cli(home, repo, "loop", "init", "--score-cmd", cmd, "--held-out", bad)
        assert res.returncode != 0, f"init accepted invalid held_out={bad!r}"
        assert "Traceback" not in res.stderr, f"traceback on init held_out={bad!r}: {res.stderr}"

    ok = _run_cli(home, repo, "loop", "init", "--score-cmd", cmd, "--held-out", "tests/heldout")
    assert ok.returncode == 0, ok.stderr
    cfg_path = repo / ".heliopause" / "loop.json"
    base_cfg = json.loads(cfg_path.read_text(encoding="utf-8"))

    for bad in bad_paths:
        mutated = {**base_cfg, "held_out": bad}
        cfg_path.write_text(json.dumps(mutated, indent=2) + "\n", encoding="utf-8")
        res = _run_cli(home, repo, "loop", "seal")
        assert res.returncode != 0, f"seal accepted invalid held_out={bad!r}"
        assert "Traceback" not in res.stderr, f"traceback on seal held_out={bad!r}: {res.stderr}"


def test_budget_null_missing_or_non_number_falls_back_to_15(tmp_path: Path) -> None:
    from atlas import loop

    _home, repo = _make_repo(tmp_path)
    cmd = f"{sys.executable} -c \"print('3.5')\""
    for budget in ({"minutes_per_turn": None}, {}, {"minutes_per_turn": "bad"}, {"minutes_per_turn": True}, None):
        cfg = {"score_cmd": cmd, "budget": budget}
        rc, score, _out, err = loop.run_score(repo, cfg)
        assert rc == 0 and score == 3.5, err
        assert loop.minutes_per_turn(cfg) == 15.0


def test_templates_quote_held_out_with_spaces(tmp_path: Path) -> None:
    home, repo = _make_repo(tmp_path)
    spaced = repo / "tests" / "held out"
    spaced.mkdir(parents=True)
    (spaced / "score.sh").write_text("#!/bin/sh\necho 7\n", encoding="utf-8")
    (spaced / "results.txt").write_text("PASS one\nFAIL two\nPASS three\n", encoding="utf-8")

    res = _run_cli(home, repo, "loop", "init", "--template", "shell", "--held-out", "tests/held out")
    assert res.returncode == 0, res.stderr
    assert "7" in res.stdout

    res2 = _run_cli(home, repo, "loop", "init", "--template", "grep", "--held-out", "tests/held out")
    assert res2.returncode == 0, res2.stderr
    assert "2" in res2.stdout


def test_py39_without_orig_argv_works(tmp_path: Path) -> None:
    home, repo = _make_repo(tmp_path)
    cmd = f"{sys.executable} -c \"print('score 9')\""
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
        f"assert call(['loop', 'init', '--repo', {str(repo)!r}, '--score-cmd', {cmd!r}, '--held-out', 'tests/heldout']) == 0\n"
        f"assert call(['loop', 'score', '--repo', {str(repo)!r}]) == 0\n"
    )
    res = subprocess.run([sys.executable, "-B", "-c", code], cwd=repo, env=env, capture_output=True, text=True, timeout=20)
    assert res.returncode == 0, res.stderr
