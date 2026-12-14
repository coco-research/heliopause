"""Tests for loop L5: repo loop.json config and fenced spare-port S1-S4 scorer."""

from __future__ import annotations

import json, os, subprocess, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FIXTURE_HELD_OUT = ROOT / "tests" / "fixtures" / "loop-heldout"


def test_repo_loop_json_has_config_and_heldout_path_only() -> None:
    cfg_path = ROOT / ".heliopause" / "loop.json"
    assert cfg_path.is_file()
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    assert isinstance(cfg.get("score_cmd"), str) and "loop_score.py" in cfg["score_cmd"]
    assert isinstance(cfg.get("budget"), dict)
    assert cfg["budget"]["turns_per_day"] >= 1 and cfg["budget"]["minutes_per_turn"] >= 1
    assert isinstance(cfg.get("held_out"), str) and cfg["held_out"]
    # Addendum 1: do not create/fill real held-out folder or commit turn-0 baseline.
    assert not (ROOT / cfg["held_out"]).exists()
    assert not (ROOT / "rsi" / "turns" / "0.json").exists()


def test_loop_score_runs_in_fenced_home_on_spare_port_with_valid_s1_to_s4(tmp_path: Path) -> None:
    home = tmp_path / "fenced-home"
    home.mkdir()
    env = {
        **os.environ,
        "HOME": str(home),
        "NO_PROXY": "127.0.0.1,localhost",
        "no_proxy": "127.0.0.1,localhost",
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    res = subprocess.run(
        [sys.executable, "-B", str(ROOT / "scripts" / "loop_score.py"), "--held-out", str(FIXTURE_HELD_OUT)],
        cwd=ROOT, env=env, capture_output=True, text=True, timeout=60,
    )
    assert res.returncode == 0, res.stderr
    lines = [line.strip() for line in res.stdout.splitlines() if line.strip()]
    assert len(lines) >= 2
    payload = json.loads(lines[0])
    assert payload["port"] != 4300 and payload["port"] > 0
    assert 0.0 <= payload["s1"] <= 1.0
    assert isinstance(payload["s2"], int) and payload["s2"] >= 0
    assert 0.0 <= payload["s3"] <= 1.0
    assert isinstance(payload["s4"], int) and payload["s4"] >= 0
    assert str(home) not in res.stdout and str(home.resolve()) not in res.stdout
    from atlas.loop import parse_score
    score = parse_score(res.stdout)
    assert score is not None and score > 0.0


def test_loop_score_refuses_port_4300_and_py39_without_orig_argv(tmp_path: Path) -> None:
    home = tmp_path / "fenced-home"
    home.mkdir()
    env = {**os.environ, "HOME": str(home), "PYTHONDONTWRITEBYTECODE": "1"}
    bad = subprocess.run(
        [sys.executable, "-B", str(ROOT / "scripts" / "loop_score.py"), "--port", "4300"],
        cwd=ROOT, env=env, capture_output=True, text=True, timeout=20,
    )
    assert bad.returncode != 0 and "4300" in bad.stderr

    code = (
        "import importlib.util, sys; "
        "hasattr(sys, 'orig_argv') and delattr(sys, 'orig_argv'); "
        f"spec = importlib.util.spec_from_file_location('loop_score', {str(ROOT / 'scripts' / 'loop_score.py')!r}); "
        "mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod); "
        "assert hasattr(mod, 'main')"
    )
    py39 = subprocess.run([sys.executable, "-B", "-c", code], cwd=ROOT, env=env, capture_output=True, text=True, timeout=20)
    assert py39.returncode == 0, py39.stderr
