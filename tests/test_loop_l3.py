"""Tests for loop L3: `heliopause loop turn` via existing harness adapter."""

from __future__ import annotations

import json, os, subprocess, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FAKE_HARNESS = ROOT / "tests" / "fixtures" / "fake-harness"


def _git(cwd: Path, *args: str) -> str:
    res = subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True)
    return res.stdout.strip()


def _cli(home: Path, cwd: Path, path_prefix: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = {
        **os.environ,
        "HOME": str(home),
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

    orig_run = turn.subprocess.run

    def fake_run(cmd, *a, **kw):
        if isinstance(cmd, list) and "harness" in cmd:
            raise subprocess.TimeoutExpired(cmd=cmd, timeout=0.2)
        return orig_run(cmd, *a, **kw)

    monkeypatch.setattr(turn, "_make_worktree", track_wt)
    monkeypatch.setattr(turn.subprocess, "run", fake_run)
    monkeypatch.setenv("HOME", str(home))
    assert turn.run_turn(["--repo", str(repo), "--timeout", "0.2"]) == 0
    rows = [json.loads(line) for line in (repo / ".heliopause" / "turns.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(rows) == 1
    assert rows[0]["decision"] == "dropped" and rows[0]["reason"] == "agent_timeout"
    assert seen_wt and not seen_wt[0].exists()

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


def test_turn_refuses_dirty_tracked_files_and_ignores_heliopause_dir(tmp_path: Path) -> None:
    home, repo = _setup_repo(tmp_path, _BASE_SCORE)
    bins = tmp_path / "bin"
    wt_probe = tmp_path / "should_not_run.txt"
    _make_fake_claude(
        bins,
        f"Path({str(wt_probe)!r}).write_text(str(Path.cwd()), encoding='utf-8')\n"
        "Path('app.py').write_text('VALUE = 5\\n', encoding='utf-8')\n",
    )
    wt_before = _git(repo, "worktree", "list", "--porcelain")

    # Modify a tracked file without committing it.
    (repo / "app.py").write_text("VALUE = 0\n", encoding="utf-8")
    res = _cli(home, repo, bins, "loop", "turn")
    assert res.returncode == 1, f"expected exit 1, got {res.returncode}; stdout={res.stdout!r} stderr={res.stderr!r}"
    assert "app.py" in res.stderr and "uncommitted" in res.stderr.lower()
    assert not (repo / ".heliopause" / "turns.jsonl").exists()
    assert not wt_probe.exists()
    assert _git(repo, "worktree", "list", "--porcelain") == wt_before
    assert _git(repo, "branch", "--list", "heliopause/turn-*") == ""

    # Restore tracked file and commit .heliopause files, then dirty only .heliopause/found.jsonl: turn must proceed.
    (repo / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    _git(repo, "add", ".heliopause")
    _git(repo, "commit", "-m", "track loop files")
    assert _cli(home, repo, bins, "loop", "found", "another miss").returncode == 0
    assert ".heliopause/found.jsonl" in _git(repo, "status", "--porcelain", "--untracked-files=no")

    ok = _cli(home, repo, bins, "loop", "turn", "--json")
    assert ok.returncode == 0, ok.stderr
    rec = json.loads(ok.stdout)
    assert rec["decision"] == "kept" and rec["after"] == 5.0
