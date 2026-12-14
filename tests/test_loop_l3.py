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
    home.mkdir()
    repo.mkdir()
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
    bins = tmp_path / "bin"
    _make_fake_claude(bins, "Path('app.py').write_text('VALUE = 0\\n', encoding='utf-8')\n")
    res = _cli(home, repo, bins, "loop", "turn", "--json")
    assert res.returncode == 0, res.stderr
    rec = json.loads(res.stdout)
    assert rec["decision"] == "dropped" and rec["after"] == 0.0
    assert _git(repo, "rev-parse", "main") == main_before
    assert not (repo / ".heliopause" / "worktrees" / "turn-1").exists()
    assert _git(repo, "branch", "--list", "heliopause/turn-1") == ""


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


def test_py39_without_orig_argv_works(tmp_path: Path) -> None:
    home, repo = _setup_repo(tmp_path, _BASE_SCORE)
    env = {
        **os.environ, "HOME": str(home), "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONPATH": str(ROOT), "PATH": f"{FAKE_HARNESS}{os.pathsep}{os.environ.get('PATH', '')}",
    }
    code = (
        "import sys; hasattr(sys, 'orig_argv') and delattr(sys, 'orig_argv'); "
        "from atlas.turn import run_loop_cli; "
        f"assert run_loop_cli(['turn', '--repo', {str(repo)!r}]) == 0"
    )
    res = subprocess.run([sys.executable, "-B", "-c", code], cwd=repo, env=env, capture_output=True, text=True, timeout=30)
    assert res.returncode == 0, res.stderr
