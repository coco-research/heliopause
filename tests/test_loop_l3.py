"""Tests for loop L3: `heliopause loop turn` via existing harness adapter."""

from __future__ import annotations

import json, os, subprocess, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FAKE_HARNESS = ROOT / "tests" / "fixtures" / "fake-harness"


def _git(cwd: Path, *args: str) -> str:
    env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    res = subprocess.run(
        ["git", "-c", "commit.gpgsign=false", "-C", str(cwd), *args],
        check=True, capture_output=True, text=True, env=env,
    )
    return res.stdout.strip()


def _cli(home: Path, cwd: Path, path_prefix: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = {
        **os.environ,
        "HOME": str(home),
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONPATH": str(ROOT),
        "PATH": f"{path_prefix}{os.pathsep}{os.environ.get('PATH', '')}",
    }
    return subprocess.run(
        [sys.executable, "-B", "-m", "heliopause", *args],
        cwd=cwd, env=env, capture_output=True, text=True, timeout=30,
    )


def _setup_repo(tmp_path: Path, score_py: str) -> tuple[Path, Path]:
    home, repo = tmp_path / "home", tmp_path / "repo"
    home.mkdir(parents=True, exist_ok=True)
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test User")
    (repo / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    (repo / "tests" / "heldout").mkdir(parents=True)
    (repo / "tests" / "heldout" / "eval_score.py").write_text(score_py, encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "initial")
    cmd = f"{sys.executable} tests/heldout/eval_score.py"
    res = _cli(home, repo, FAKE_HARNESS, "loop", "init", "--score-cmd", cmd, "--held-out", "tests/heldout")
    assert res.returncode == 0, res.stderr
    assert _cli(home, repo, FAKE_HARNESS, "loop", "found", "raise VALUE to 5").returncode == 0
    return home, repo


def _make_fake_claude(bin_dir: Path, body: str) -> None:
    bin_dir.mkdir(parents=True, exist_ok=True)
    shim = bin_dir / "claude"
    shim.write_text(
        f"#!{sys.executable}\nimport json, os, sys\nfrom pathlib import Path\n"
        "prompt = sys.stdin.read()\n"
        f"{body}\n"
        "print(json.dumps({'text': prompt}))\n",
        encoding="utf-8",
    )
    shim.chmod(0o755)


_BASE_SCORE = "from pathlib import Path\nprint(Path('app.py').read_text(encoding='utf-8').split('=')[1].strip())\n"


def test_turn_keeps_improving_change_hides_heldout_and_stays_public_clean(tmp_path: Path) -> None:
    home, repo = _setup_repo(tmp_path, _BASE_SCORE)
    main_before = _git(repo, "rev-parse", "main")
    probe = tmp_path / "probe.json"
    bins = tmp_path / "bin"
    _make_fake_claude(
        bins,
        f"Path({str(probe)!r}).write_text(json.dumps({{'held_exists': (Path.cwd() / 'tests' / 'heldout').exists(), 'prompt': prompt}}), encoding='utf-8')\n"
        "Path('app.py').write_text('VALUE = 5\\n', encoding='utf-8')\n",
    )
    help_res = _cli(home, repo, bins, "loop")
    assert help_res.returncode == 0
    assert all(name in help_res.stdout for name in ("init", "seal", "score", "found", "turn"))
    res = _cli(home, repo, bins, "loop", "turn", "--json")
    assert res.returncode == 0, res.stderr
    rec = json.loads(res.stdout)
    assert rec["decision"] == "kept" and rec["branch"] == "heliopause/turn-1"
    assert rec["before"] == 1.0 and rec["after"] == 5.0
    assert _git(repo, "rev-parse", "main") == main_before
    assert _git(repo, "rev-parse", "--verify", "heliopause/turn-1") != main_before
    seen = json.loads(probe.read_text(encoding="utf-8"))
    assert seen["held_exists"] is False
    assert seen["prompt"].strip() == "raise VALUE to 5"
    turns_raw = (repo / ".heliopause" / "turns.jsonl").read_text(encoding="utf-8")
    assert str(home) not in turns_raw and str(home.resolve()) not in turns_raw
    misses = json.loads(_cli(home, repo, bins, "loop", "found", "list", "--json").stdout)
    assert misses[0]["status"] == "closed" and "+4" in misses[0]["evidence"]


def test_turn_drops_regression_removes_worktree_and_preserves_main(tmp_path: Path) -> None:
    home, repo = _setup_repo(tmp_path, _BASE_SCORE)
    main_before = _git(repo, "rev-parse", "main")
    wt_probe = tmp_path / "wt_path.txt"
    bins = tmp_path / "bin"
    _make_fake_claude(
        bins,
        f"Path({str(wt_probe)!r}).write_text(str(Path.cwd().resolve()), encoding='utf-8')\n"
        "Path('app.py').write_text('VALUE = 0\\n', encoding='utf-8')\n",
    )
    res = _cli(home, repo, bins, "loop", "turn", "--json")
    assert res.returncode == 0, res.stderr
    rec = json.loads(res.stdout)
    assert rec["decision"] == "dropped" and rec["after"] == 0.0
    assert _git(repo, "rev-parse", "main") == main_before
    wt_path = Path(wt_probe.read_text(encoding="utf-8").strip())
    assert not wt_path.exists()
    assert not (repo / ".heliopause" / "worktrees" / "turn-1").exists()
    assert _git(repo, "branch", "--list", "heliopause/turn-1") == ""


def test_turn_worktree_is_outside_repo_and_ancestors_lack_heldout(tmp_path: Path) -> None:
    home, repo = _setup_repo(tmp_path, _BASE_SCORE)
    probe = tmp_path / "wt_iso.json"
    bins = tmp_path / "bin"
    _make_fake_claude(
        bins,
        "cwd = Path.cwd().resolve()\n"
        "ancestors_have_heldout = any((p / 'tests' / 'heldout').exists() for p in [cwd, *cwd.parents])\n"
        f"Path({str(probe)!r}).write_text(json.dumps({{'cwd': str(cwd), 'ancestors_have_heldout': ancestors_have_heldout}}), encoding='utf-8')\n"
        "Path('app.py').write_text('VALUE = 3\\n', encoding='utf-8')\n",
    )
    res = _cli(home, repo, bins, "loop", "turn", "--json")
    assert res.returncode == 0, res.stderr
    info = json.loads(probe.read_text(encoding="utf-8"))
    wt_path = Path(info["cwd"])
    assert os.path.commonpath([str(repo.resolve()), str(wt_path)]) != str(repo.resolve())
    assert info["ancestors_have_heldout"] is False
    assert not wt_path.exists()


def test_kept_turn_leaves_loop_json_byte_identical_and_reads_prev_from_turns(tmp_path: Path) -> None:
    counter = tmp_path / "score_calls.txt"
    score_py = (
        f"from pathlib import Path\n"
        f"p = Path({str(counter)!r})\n"
        "n = int(p.read_text()) + 1 if p.exists() else 1\n"
        "p.write_text(str(n))\n"
        "val = int(Path('app.py').read_text(encoding='utf-8').split('=')[1].strip())\n"
        "# Turn 1 init=1, baseline=1, candidate=5 (calls 1..3); Turn 2 baseline first call returns 4 (!=5 -> rescore), second returns 5\n"
        "print(4 if n == 4 else val)\n"
    )
    home, repo = _setup_repo(tmp_path, score_py)
    loop_json = repo / ".heliopause" / "loop.json"
    before_bytes = loop_json.read_bytes()
    bins = tmp_path / "bin"
    _make_fake_claude(bins, "Path('app.py').write_text('VALUE = 5\\n', encoding='utf-8')\n")

    res1 = _cli(home, repo, bins, "loop", "turn", "--json")
    assert res1.returncode == 0, res1.stderr
    rec1 = json.loads(res1.stdout)
    assert rec1["decision"] == "kept" and rec1["after"] == 5.0
    assert loop_json.read_bytes() == before_bytes

    assert _cli(home, repo, bins, "loop", "found", "second miss").returncode == 0
    _make_fake_claude(bins, "Path('app.py').write_text('VALUE = 5\\n', encoding='utf-8')\n")
    res2 = _cli(home, repo, bins, "loop", "turn", "--json")
    assert res2.returncode == 0, res2.stderr
    rec2 = json.loads(res2.stdout)
    assert any(step.get("step") == "rescore" and step.get("run") == 2 for step in rec2["steps"])
    assert loop_json.read_bytes() == before_bytes


def test_turn_harness_timeout_records_agent_timeout_and_removes_worktree(tmp_path: Path, monkeypatch) -> None:
    from atlas import turn

    # 1) Direct subprocess.TimeoutExpired inside _run_harness_cli (would raise unhandled without fix)
    home, repo = _setup_repo(tmp_path / "case1", _BASE_SCORE)
    seen_wt: list[Path] = []
    orig_make = turn._make_worktree

    def track_wt(*a, **kw):
        wt = orig_make(*a, **kw)
        seen_wt.append(wt)
        return wt

    class StubTimeoutProc:
        pid = 999999
        returncode = None
        stdin = stdout = stderr = None

        def communicate(self, input=None, timeout=None):
            raise subprocess.TimeoutExpired(cmd=["harness"], timeout=timeout or 0.2)

        def poll(self):
            return None

    orig_popen = turn.subprocess.Popen

    def fake_popen(cmd, *a, **kw):
        if isinstance(cmd, list) and "harness" in cmd:
            return StubTimeoutProc()
        return orig_popen(cmd, *a, **kw)

    monkeypatch.setattr(turn, "_make_worktree", track_wt)
    monkeypatch.setattr(turn.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(turn.os, "killpg", lambda pid, sig: None)
    monkeypatch.setenv("HOME", str(home))
    assert turn.run_turn(["--repo", str(repo), "--timeout", "0.2"]) == 0
    rows = [json.loads(line) for line in (repo / ".heliopause" / "turns.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(rows) == 1
    assert rows[0]["decision"] == "dropped" and rows[0]["reason"] == "agent_timeout"
    assert seen_wt and all(not wt_p.exists() for wt_p in seen_wt)

    # 2) Real fake harness + tiny timeout end-to-end
    monkeypatch.undo()
    home2, repo2 = _setup_repo(tmp_path / "case2", _BASE_SCORE)
    wt_probe = tmp_path / "timeout_wt.txt"
    bins = tmp_path / "bin"
    _make_fake_claude(
        bins,
        "import time\n"
        f"Path({str(wt_probe)!r}).write_text(str(Path.cwd().resolve()), encoding='utf-8')\n"
        "time.sleep(30)\n",
    )
    res = _cli(home2, repo2, bins, "loop", "turn", "--timeout", "0.2", "--json")
    assert res.returncode == 0, res.stderr
    rec = json.loads(res.stdout)
    assert rec["decision"] == "dropped" and rec["reason"] == "agent_timeout"
    assert wt_probe.exists() and not Path(wt_probe.read_text(encoding="utf-8").strip()).exists()


def test_loop_unknown_subcommand_and_bare_close_refused(tmp_path: Path) -> None:
    home, repo = _setup_repo(tmp_path, _BASE_SCORE)
    bad = _cli(home, repo, FAKE_HARNESS, "loop", "bogus")
    assert bad.returncode == 2
    assert "expected: init, seal, score, found, turn" in bad.stderr

    bare_close = _cli(home, repo, FAKE_HARNESS, "loop", "close", "f-0001", "--evidence", "should fail")
    assert bare_close.returncode == 2
    assert "unknown subcommand" in bare_close.stderr
    assert "expected: init, seal, score, found, turn" in bare_close.stderr


def test_turn_honors_rsi_off_before_creating_worktree(tmp_path: Path) -> None:
    home, repo = _setup_repo(tmp_path, _BASE_SCORE)
    (repo / ".heliopause" / "RSI.OFF").write_text("paused\n", encoding="utf-8")
    res = _cli(home, repo, FAKE_HARNESS, "loop", "turn")
    assert res.returncode != 0 and "rsi.off" in res.stderr.lower()
    assert not (repo / ".heliopause" / "worktrees").exists()


def test_turn_flaky_baseline_records_rescore_step(tmp_path: Path) -> None:
    counter = tmp_path / "calls.txt"
    flaky_score = (
        f"from pathlib import Path\n"
        f"p = Path({str(counter)!r})\n"
        "n = int(p.read_text()) + 1 if p.exists() else 1\n"
        "p.write_text(str(n))\n"
        "val = Path('app.py').read_text(encoding='utf-8').split('=')[1].strip()\n"
        "print(0 if n == 2 else val)\n"
    )
    home, repo = _setup_repo(tmp_path, flaky_score)
    res = _cli(home, repo, FAKE_HARNESS, "loop", "turn", "--json")
    assert res.returncode == 0, res.stderr
    rec = json.loads(res.stdout)
    assert any(step.get("step") == "rescore" and step.get("run") == 2 and step.get("of") == 2 for step in rec["steps"])


def test_turn_skips_existing_turn_branch_and_preserves_its_commit(tmp_path: Path) -> None:
    home, repo = _setup_repo(tmp_path, _BASE_SCORE)
    _git(repo, "checkout", "-b", "heliopause/turn-1")
    (repo / "kept_work.txt").write_text("do not lose\n", encoding="utf-8")
    _git(repo, "add", "kept_work.txt")
    _git(repo, "commit", "-m", "prior kept work")
    keep_sha = _git(repo, "rev-parse", "heliopause/turn-1")
    _git(repo, "checkout", "main")

    bins = tmp_path / "bin"
    _make_fake_claude(bins, "Path('app.py').write_text('VALUE = 5\\n', encoding='utf-8')\n")
    res = _cli(home, repo, bins, "loop", "turn", "--json")
    assert res.returncode == 0, res.stderr
    rec = json.loads(res.stdout)
    assert rec["decision"] == "kept"
    assert rec["turn"] == 2
    assert rec["branch"] == "heliopause/turn-2"
    assert _git(repo, "rev-parse", "--verify", "heliopause/turn-1") == keep_sha
    assert _git(repo, "rev-parse", "--verify", "heliopause/turn-2") != keep_sha


def test_make_worktree_collision_preserves_existing_branch_and_removes_empty_tempdir(tmp_path: Path, monkeypatch) -> None:
    import pytest
    from atlas import turn

    _home, repo = _setup_repo(tmp_path, _BASE_SCORE)
    _git(repo, "checkout", "-b", "heliopause/turn-1")
    (repo / "kept_work.txt").write_text("precious\n", encoding="utf-8")
    _git(repo, "add", "kept_work.txt")
    _git(repo, "commit", "-m", "existing branch commit")
    keep_sha = _git(repo, "rev-parse", "heliopause/turn-1")
    _git(repo, "checkout", "main")

    created_dirs: list[Path] = []
    orig_mkdtemp = turn.tempfile.mkdtemp

    def track_mkdtemp(*a, **kw):
        d = orig_mkdtemp(*a, **kw)
        created_dirs.append(Path(d).resolve())
        return d

    monkeypatch.setattr(turn.tempfile, "mkdtemp", track_mkdtemp)
    with pytest.raises(subprocess.CalledProcessError):
        turn._make_worktree(repo, "heliopause/turn-1", "tests/heldout")

    assert _git(repo, "rev-parse", "--verify", "heliopause/turn-1") == keep_sha
    assert created_dirs and not created_dirs[0].exists()


def test_py39_without_orig_argv_works(tmp_path: Path) -> None:
    home, repo = _setup_repo(tmp_path, _BASE_SCORE)
    env = {
        **os.environ, "HOME": str(home), "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONPATH": str(ROOT), "PATH": f"{FAKE_HARNESS}{os.pathsep}{os.environ.get('PATH', '')}",
    }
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
        f"assert call(['loop', 'turn', '--repo', {str(repo)!r}]) == 0\n"
    )
    res = subprocess.run([sys.executable, "-B", "-c", code], cwd=repo, env=env, capture_output=True, text=True, timeout=30)
    assert res.returncode == 0, res.stderr


def test_loop_dispatcher_lists_all_five_and_removes_turn_run_loop_cli(tmp_path: Path) -> None:
    from atlas import turn

    home, repo = _setup_repo(tmp_path, _BASE_SCORE)
    assert not hasattr(turn, "run_loop_cli")

    help_res = _cli(home, repo, FAKE_HARNESS, "loop")
    assert help_res.returncode == 0
    for name in ("init", "seal", "score", "found", "turn"):
        assert name in help_res.stdout

    bad = _cli(home, repo, FAKE_HARNESS, "loop", "bogus")
    assert bad.returncode == 2
    assert "expected: init, seal, score, found, turn" in bad.stderr


def test_turn_baseline_uses_clean_head_worktree_ignoring_untracked_and_uses_live_cfg(tmp_path: Path) -> None:
    score_py = (
        "from pathlib import Path\n"
        "if Path('poison.txt').exists():\n"
        "    print(0)\n"
        "else:\n"
        "    print(Path('app.py').read_text(encoding='utf-8').split('=')[1].strip())\n"
    )
    home, repo = _setup_repo(tmp_path, score_py)
    bins = tmp_path / "bin"
    # Candidate makes no real change.
    _make_fake_claude(bins, "pass\n")

    # An untracked file in the live tree would lower a live-tree baseline to 0,
    # falsely making an unchanged candidate (score 1) look like an improvement.
    (repo / "poison.txt").write_text("untracked noise\n", encoding="utf-8")
    res = _cli(home, repo, bins, "loop", "turn", "--json")
    assert res.returncode == 0, res.stderr
    rec = json.loads(res.stdout)
    assert rec["before"] == 1.0 and rec["after"] == 1.0
    assert rec["decision"] == "dropped" and rec["reason"] == "score_unchanged"
    assert _git(repo, "branch", "--list", "heliopause/turn-*") == ""

    # Commit a broken loop.json into HEAD while keeping the live repo's loop.json valid:
    # both baseline and candidate must score using the live repo's config, not the worktree copy.
    (repo / "poison.txt").unlink()
    live_cfg = (repo / ".heliopause" / "loop.json").read_text(encoding="utf-8")
    (repo / ".heliopause" / "loop.json").write_text('{"v": 1, "score_cmd": "exit 99", "held_out": "tests/heldout"}\n', encoding="utf-8")
    _git(repo, "add", ".heliopause/loop.json")
    _git(repo, "commit", "-m", "commit stale loop.json")
    (repo / ".heliopause" / "loop.json").write_text(live_cfg, encoding="utf-8")

    _make_fake_claude(bins, "Path('app.py').write_text('VALUE = 5\\n', encoding='utf-8')\n")
    ok = _cli(home, repo, bins, "loop", "turn", "--json")
    assert ok.returncode == 0, ok.stderr
    rec2 = json.loads(ok.stdout)
    assert rec2["before"] == 1.0 and rec2["after"] == 5.0 and rec2["decision"] == "kept"


def test_turn_failed_baseline_removes_baseline_worktree_and_git_entry(tmp_path: Path, monkeypatch) -> None:
    from atlas import turn

    home, repo = _setup_repo(tmp_path, _BASE_SCORE)
    # Replace eval_score.py in HEAD with one that fails, then re-seal so seal passes and baseline score fails.
    (repo / "tests" / "heldout" / "eval_score.py").write_text("import sys\nsys.exit(3)\n", encoding="utf-8")
    _git(repo, "add", "tests/heldout/eval_score.py")
    _git(repo, "commit", "-m", "failing scorer")
    assert _cli(home, repo, FAKE_HARNESS, "loop", "seal").returncode == 0

    wt_before = _git(repo, "worktree", "list", "--porcelain")
    created_dirs: list[Path] = []
    orig_mkdtemp = turn.tempfile.mkdtemp

    def track_mkdtemp(*a, **kw):
        d = orig_mkdtemp(*a, **kw)
        created_dirs.append(Path(d).resolve())
        return d

    monkeypatch.setattr(turn.tempfile, "mkdtemp", track_mkdtemp)
    monkeypatch.setenv("HOME", str(home))
    rc = turn.run_turn(["--repo", str(repo)])
    assert rc == 1
    assert created_dirs, "expected baseline worktree temp dir to be created"
    assert all(not d.exists() for d in created_dirs)
    assert _git(repo, "worktree", "list", "--porcelain") == wt_before


def test_turn_harness_timeout_kills_process_group_leaving_no_orphan_child(tmp_path: Path, monkeypatch) -> None:
    import signal, time
    from atlas import turn

    fake_pkg = tmp_path / "fake_pkg"
    (fake_pkg / "harness").mkdir(parents=True)
    pid_file = tmp_path / "orphan.pid"
    (fake_pkg / "harness" / "__init__.py").write_text("", encoding="utf-8")
    (fake_pkg / "harness" / "__main__.py").write_text(
        "import subprocess, sys, time\n"
        "from pathlib import Path\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])\n"
        f"Path({str(pid_file)!r}).write_text(str(child.pid), encoding='utf-8')\n"
        "time.sleep(30)\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(turn, "_PKG_ROOT", fake_pkg)
    if hasattr(turn, "_HARNESS_GRACE_S"):
        monkeypatch.setattr(turn, "_HARNESS_GRACE_S", 0.3)

    wt = tmp_path / "wt"
    wt.mkdir()
    monkeypatch.chdir(wt)
    child_pid = None
    try:
        outcome, rc = turn._run_harness_cli("claude", "hello", wt, 0.1, None)
        assert outcome == "timeout" and rc == 124
        assert pid_file.exists()
        child_pid = int(pid_file.read_text(encoding="utf-8").strip())
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            try:
                os.kill(child_pid, 0)
            except ProcessLookupError:
                break
            time.sleep(0.05)
        else:
            raise AssertionError(f"harness child process {child_pid} lingered after timeout")
    finally:
        if child_pid is not None:
            try:
                os.kill(child_pid, signal.SIGKILL)
            except OSError:
                pass


def test_turn_commits_before_scoring_so_score_artifacts_stay_out_of_kept_commit(tmp_path: Path) -> None:
    score_py = (
        "from pathlib import Path\n"
        "cache = Path('.pytest_cache') / 'v' / 'cache'\n"
        "cache.mkdir(parents=True, exist_ok=True)\n"
        "(cache / 'lastfailed').write_text('{}\\n', encoding='utf-8')\n"
        "print(Path('app.py').read_text(encoding='utf-8').split('=')[1].strip())\n"
    )
    home, repo = _setup_repo(tmp_path, score_py)
    bins = tmp_path / "bin"
    _make_fake_claude(bins, "Path('app.py').write_text('VALUE = 5\\n', encoding='utf-8')\n")

    res = _cli(home, repo, bins, "loop", "turn", "--json")
    assert res.returncode == 0, res.stderr
    rec = json.loads(res.stdout)
    assert rec["decision"] == "kept" and rec["branch"] == "heliopause/turn-1"
    committed = _git(repo, "ls-tree", "-r", "--name-only", "heliopause/turn-1").splitlines()
    assert not any(path.startswith(".pytest_cache") for path in committed), committed


def test_turn_failing_commit_hook_drops_turn_with_commit_failed_reason(tmp_path: Path) -> None:
    home, repo = _setup_repo(tmp_path, _BASE_SCORE)
    hook = repo / ".git" / "hooks" / "pre-commit"
    hook.write_text("#!/bin/sh\necho 'hook refused commit' >&2\nexit 1\n", encoding="utf-8")
    hook.chmod(0o755)
    bins = tmp_path / "bin"
    _make_fake_claude(bins, "Path('app.py').write_text('VALUE = 5\\n', encoding='utf-8')\n")

    res = _cli(home, repo, bins, "loop", "turn", "--json")
    assert res.returncode == 0, res.stderr
    assert "Traceback" not in res.stderr
    rec = json.loads(res.stdout)
    assert rec["decision"] == "dropped" and rec["reason"] == "commit_failed"
    assert rec["branch"] == ""
    assert _git(repo, "branch", "--list", "heliopause/turn-1") == ""
    rows = [json.loads(line) for line in (repo / ".heliopause" / "turns.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(rows) == 1 and rows[0]["reason"] == "commit_failed"


def test_git_helper_ignores_host_gpgsign_config(tmp_path: Path, monkeypatch) -> None:
    cfg = tmp_path / "gitconfig"
    cfg.write_text("[commit]\n\tgpgsign = true\n[tag]\n\tgpgsign = true\n[gpg]\n\tprogram = /usr/bin/false\n", encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(cfg))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    _home, repo = _setup_repo(tmp_path, _BASE_SCORE)
    assert _git(repo, "rev-parse", "--verify", "HEAD")
