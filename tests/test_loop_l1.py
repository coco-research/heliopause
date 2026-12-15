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


def test_pytest_template_scores_passed_count_ignoring_skips_and_warnings(tmp_path: Path) -> None:
    home, repo = _make_repo(tmp_path)
    held = repo / "tests" / "heldout"
    (held / "test_sample.py").write_text(
        "import warnings\n"
        "import pytest\n\n"
        "def test_ok_one():\n"
        "    assert 1 + 1 == 2\n\n"
        "def test_ok_with_warning():\n"
        "    warnings.warn('sample warning', UserWarning)\n"
        "    assert True\n\n"
        "@pytest.mark.skip(reason='not applicable')\n"
        "def test_skipped():\n"
        "    assert False\n",
        encoding="utf-8",
    )
    res = _run_cli(home, repo, "loop", "init", "--template", "pytest", "--held-out", "tests/heldout")
    assert res.returncode == 0, res.stderr
    cfg = json.loads((repo / ".heliopause" / "loop.json").read_text(encoding="utf-8"))
    assert cfg["last_score"] == 2.0
    assert cfg.get("score_parse") == "pytest-passed"

    scored = _run_cli(home, repo, "loop", "score", "--json")
    assert scored.returncode == 0, scored.stderr
    assert json.loads(scored.stdout)["score"] == 2.0


def test_parse_score_pytest_passed_and_custom_default() -> None:
    from atlas import loop

    assert loop.parse_score("5 passed, 1 skipped in 0.12s", mode="pytest-passed") == 5.0
    assert loop.parse_score("no tests ran in 0.01s", mode="pytest-passed") is None
    assert loop.parse_score("1 skipped in 0.01s", mode="pytest-passed") is None
    assert loop.parse_score("run 1: 10\nfinal: 42.5") == 42.5


def test_run_score_bounds_communicate_after_sigkill(tmp_path: Path, monkeypatch) -> None:
    from atlas import loop

    _home, repo = _make_repo(tmp_path)
    timeouts: list[object] = []

    class StubProc:
        pid = 999999

        def __init__(self) -> None:
            self.returncode = None
            self.stdout = None
            self.stderr = None

        def communicate(self, timeout=None):
            timeouts.append(timeout)
            raise subprocess.TimeoutExpired(cmd=["/bin/sh", "-c", "stub"], timeout=timeout or 0, output="partial\n")

        def poll(self):
            return None

    monkeypatch.setattr(loop.subprocess, "Popen", lambda *a, **kw: StubProc())
    monkeypatch.setattr(loop.os, "killpg", lambda pid, sig: None)

    rc, score, out, err = loop.run_score(repo, {"score_cmd": "echo hi"}, timeout_s=1.0)
    assert rc == 124
    assert score is None
    assert "partial" in out
    assert "timed out" in err
    assert len(timeouts) == 3 and all(isinstance(t, (int, float)) and t > 0 for t in timeouts)


def test_missing_seal_message_names_loop_seal(tmp_path: Path) -> None:
    from atlas import loop

    _home, repo = _make_repo(tmp_path)
    ok, diffs = loop.verify_seal(repo, {"held_out": "tests/heldout", "seal": {}})
    assert not ok
    assert any("heliopause loop seal" in line for line in diffs)
    assert not any("run heliopause seal" in line for line in diffs)


def test_grep_template_zero_matches_scores_zero_and_missing_file_fails(tmp_path: Path) -> None:
    home, repo = _make_repo(tmp_path)
    (repo / "tests" / "heldout" / "results.txt").write_text("FAIL one\nFAIL two\n", encoding="utf-8")

    res = _run_cli(home, repo, "loop", "init", "--template", "grep", "--held-out", "tests/heldout")
    assert res.returncode == 0, res.stderr
    cfg = json.loads((repo / ".heliopause" / "loop.json").read_text(encoding="utf-8"))
    assert cfg["last_score"] == 0.0

    scored = _run_cli(home, repo, "loop", "score", "--json")
    assert scored.returncode == 0, scored.stderr
    assert json.loads(scored.stdout)["score"] == 0.0

    (repo / "tests" / "heldout" / "results.txt").unlink()
    missing = _run_cli(home, repo, "loop", "init", "--template", "grep", "--held-out", "tests/heldout")
    assert missing.returncode != 0


def test_compute_seal_skips_ds_store(tmp_path: Path) -> None:
    home, repo = _make_repo(tmp_path)
    cmd = f"{sys.executable} -c \"print('4')\""
    assert _run_cli(home, repo, "loop", "init", "--score-cmd", cmd, "--held-out", "tests/heldout").returncode == 0

    (repo / "tests" / "heldout" / ".DS_Store").write_bytes(b"\x00\x00\x00\x01Bud1")
    after = _run_cli(home, repo, "loop", "score", "--json")
    assert after.returncode == 0, after.stderr
    assert json.loads(after.stdout)["score"] == 4.0


def test_pytest_template_scores_passed_count_when_some_tests_fail(tmp_path: Path) -> None:
    home, repo = _make_repo(tmp_path)
    held = repo / "tests" / "heldout"
    (held / "test_mixed.py").write_text(
        "def test_pass_one():\n"
        "    assert 1 + 1 == 2\n\n"
        "def test_pass_two():\n"
        "    assert 2 + 2 == 4\n\n"
        "def test_fail_one():\n"
        "    assert 1 == 2\n",
        encoding="utf-8",
    )
    res = _run_cli(home, repo, "loop", "init", "--template", "pytest", "--held-out", "tests/heldout")
    assert res.returncode == 0, res.stderr
    cfg = json.loads((repo / ".heliopause" / "loop.json").read_text(encoding="utf-8"))
    assert cfg["last_score"] == 2.0

    scored = _run_cli(home, repo, "loop", "score", "--json")
    assert scored.returncode == 0, scored.stderr
    assert json.loads(scored.stdout)["score"] == 2.0


def test_pytest_template_still_fails_on_syntax_error(tmp_path: Path) -> None:
    home, repo = _make_repo(tmp_path)
    held = repo / "tests" / "heldout"
    (held / "test_broken.py").write_text("def test_syntax_error(:\n    pass\n", encoding="utf-8")
    res = _run_cli(home, repo, "loop", "init", "--template", "pytest", "--held-out", "tests/heldout")
    assert res.returncode != 0


def test_pytest_template_all_failing_ignores_captured_stdout_and_scores_zero(tmp_path: Path) -> None:
    home, repo = _make_repo(tmp_path)
    held = repo / "tests" / "heldout"
    (held / "test_all_fail.py").write_text(
        "def test_noisy_fail():\n"
        "    print('999 passed')\n"
        "    assert False\n\n"
        "def test_quiet_fail():\n"
        "    assert False\n",
        encoding="utf-8",
    )
    res = _run_cli(home, repo, "loop", "init", "--template", "pytest", "--held-out", "tests/heldout")
    assert res.returncode == 0, res.stderr
    cfg = json.loads((repo / ".heliopause" / "loop.json").read_text(encoding="utf-8"))
    assert cfg["last_score"] == 0.0

    scored = _run_cli(home, repo, "loop", "score", "--json")
    assert scored.returncode == 0, scored.stderr
    assert json.loads(scored.stdout)["score"] == 0.0


def test_pytest_template_all_failing_silent_scores_zero_and_init_succeeds(tmp_path: Path) -> None:
    home, repo = _make_repo(tmp_path)
    held = repo / "tests" / "heldout"
    (held / "test_silent_fail.py").write_text(
        "def test_fail_a():\n"
        "    assert False\n\n"
        "def test_fail_b():\n"
        "    assert False\n",
        encoding="utf-8",
    )
    res = _run_cli(home, repo, "loop", "init", "--template", "pytest", "--held-out", "tests/heldout")
    assert res.returncode == 0, res.stderr
    cfg = json.loads((repo / ".heliopause" / "loop.json").read_text(encoding="utf-8"))
    assert cfg["last_score"] == 0.0


def test_parse_score_pytest_summary_line_variants() -> None:
    from atlas import loop

    assert loop.parse_score("999 passed\n2 failed in 0.02s\n", mode="pytest-passed") == 0.0
    assert loop.parse_score("2 failed in 0.02s\n", mode="pytest-passed") == 0.0
    assert loop.parse_score("1 error in 0.02s\n", mode="pytest-passed") == 0.0
    assert loop.parse_score("2 passed, 1 skipped, 1 warning in 0.04s\n", mode="pytest-passed") == 2.0
    assert loop.parse_score("==== 2 passed, 1 skipped, 1 warning in 61.12s (0:01:01) ====\n", mode="pytest-passed") == 2.0
    assert loop.parse_score("999 passed\n", mode="pytest-passed") is None


def test_run_score_decodes_non_utf8_output_without_traceback(tmp_path: Path) -> None:
    home, repo = _make_repo(tmp_path)
    cmd = f"{sys.executable} -c \"import sys; sys.stdout.buffer.write(b'raw \\xff score 7\\n'); sys.stdout.buffer.flush()\""
    res = _run_cli(home, repo, "loop", "init", "--score-cmd", cmd, "--held-out", "tests/heldout")
    assert res.returncode == 0, res.stderr
    assert "Traceback" not in res.stderr
    cfg = json.loads((repo / ".heliopause" / "loop.json").read_text(encoding="utf-8"))
    assert cfg["last_score"] == 7.0


def test_loop_init_help_states_higher_is_better(tmp_path: Path) -> None:
    home, repo = _make_repo(tmp_path)
    res = _run_cli(home, repo, "loop", "init", "--help")
    assert res.returncode == 0
    assert "higher-is-better" in res.stdout.lower()


def test_loop_init_refuses_held_out_with_sparse_or_glob_chars(tmp_path: Path) -> None:
    home, repo = _make_repo(tmp_path)
    cmd = f"{sys.executable} -c \"print('1')\""
    for name in ("held*out", "held?out", "held[1]", "held!out", "held#out"):
        folder = repo / "tests" / name
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "case.txt").write_text("x\n", encoding="utf-8")
        res = _run_cli(home, repo, "loop", "init", "--score-cmd", cmd, "--held-out", f"tests/{name}")
        assert res.returncode != 0, f"init accepted glob/sparse char in tests/{name}"
        assert "Traceback" not in res.stderr
        assert "glob" in res.stderr.lower() or "sparse" in res.stderr.lower()

    res_bs = _run_cli(home, repo, "loop", "init", "--score-cmd", cmd, "--held-out", "tests\\heldout")
    assert res_bs.returncode != 0 and "Traceback" not in res_bs.stderr
