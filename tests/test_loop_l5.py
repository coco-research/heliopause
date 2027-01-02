"""Tests for loop L5: repo loop.json config and fenced spare-port S1-S4 scorer."""

from __future__ import annotations

import importlib.util, json, os, shutil, subprocess, sys, time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RUNNER = ROOT / "rsi" / "heldout" / "loop_score.py"
FIXTURE_HELD_OUT = ROOT / "tests" / "fixtures" / "loop-heldout"


def _load_runner():
    spec = importlib.util.spec_from_file_location("loop_score_mod", str(RUNNER))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_repo_loop_json_has_config_and_heldout_path_only() -> None:
    cfg_path = ROOT / ".heliopause" / "loop.json"
    assert cfg_path.is_file()
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    assert cfg.get("score_cmd") == "python3 -B rsi/heldout/loop_score.py --held-out rsi/heldout"
    assert isinstance(cfg.get("budget"), dict)
    assert cfg["budget"]["turns_per_day"] >= 1 and cfg["budget"]["minutes_per_turn"] >= 1
    assert cfg.get("held_out") == "rsi/heldout"
    assert RUNNER.is_file()
    assert not (ROOT / "scripts" / "loop_score.py").exists()
    # Held-out cases are created and sealed separately; only the runner lives here.
    entries = sorted(p.name for p in (ROOT / cfg["held_out"]).iterdir() if p.name != "__pycache__")
    assert entries == ["loop_score.py"]
    assert not (ROOT / "rsi" / "turns" / "0.json").exists()
    # Keep release zips free of rsi/.
    excludes = [line.strip() for line in (ROOT / ".public-exclude").read_text(encoding="utf-8").splitlines()]
    assert "rsi/" in excludes
    runner_src = RUNNER.read_text(encoding="utf-8")
    assert "ponytail:" in runner_src and "git show HEAD:" in runner_src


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
        [sys.executable, "-B", str(RUNNER), "--held-out", str(FIXTURE_HELD_OUT)],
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
        [sys.executable, "-B", str(RUNNER), "--port", "4300", "--held-out", str(FIXTURE_HELD_OUT)],
        cwd=ROOT, env=env, capture_output=True, text=True, timeout=20,
    )
    assert bad.returncode != 0 and "4300" in bad.stderr

    code = (
        "import importlib.util, sys; "
        "hasattr(sys, 'orig_argv') and delattr(sys, 'orig_argv'); "
        f"spec = importlib.util.spec_from_file_location('loop_score', {str(RUNNER)!r}); "
        "mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod); "
        "assert hasattr(mod, 'main')"
    )
    py39 = subprocess.run([sys.executable, "-B", "-c", code], cwd=ROOT, env=env, capture_output=True, text=True, timeout=20)
    assert py39.returncode == 0, py39.stderr


def test_loop_score_fails_closed_when_server_exits_immediately(tmp_path: Path, monkeypatch, capsys) -> None:
    mod = _load_runner()
    home = tmp_path / "fenced-home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    orig_popen = mod.subprocess.Popen

    def dying_server(cmd, *a, **kw):
        return orig_popen([sys.executable, "-c", "import sys; sys.exit(1)"], *a, **kw)

    monkeypatch.setattr(mod.subprocess, "Popen", dying_server)
    t0 = time.monotonic()
    rc = mod.main(["--held-out", str(FIXTURE_HELD_OUT)])
    elapsed = time.monotonic() - t0
    captured = capsys.readouterr()
    assert rc != 0
    assert "score:" not in captured.out
    assert captured.err.strip()
    assert elapsed < 5.0


def test_loop_score_fails_closed_on_dropped_connection_and_cli_timeout(tmp_path: Path, monkeypatch, capsys) -> None:
    mod = _load_runner()
    home = tmp_path / "fenced-home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))

    # Case 1: dropped connection after readiness check succeeds
    orig_get = mod._http_get
    calls = {"n": 0}

    def flaky_get(port: int, path: str):
        calls["n"] += 1
        if calls["n"] == 1:
            return orig_get(port, path)
        raise ConnectionResetError("connection dropped")

    monkeypatch.setattr(mod, "_http_get", flaky_get)
    rc1 = mod.main(["--held-out", str(FIXTURE_HELD_OUT)])
    cap1 = capsys.readouterr()
    assert rc1 != 0 and "score:" not in cap1.out and cap1.err.strip()

    # Case 2: hung CLI step raises TimeoutExpired
    monkeypatch.undo()
    monkeypatch.setenv("HOME", str(home))
    orig_run = mod.subprocess.run

    def hanging_truth(cmd, *a, **kw):
        if "doctor" in cmd:
            raise subprocess.TimeoutExpired(cmd=cmd, timeout=1.0)
        return orig_run(cmd, *a, **kw)

    monkeypatch.setattr(mod.subprocess, "run", hanging_truth)
    rc2 = mod.main(["--held-out", str(FIXTURE_HELD_OUT)])
    cap2 = capsys.readouterr()
    assert rc2 != 0 and "score:" not in cap2.out and cap2.err.strip()


def test_loop_score_fails_closed_on_missing_or_empty_held_out(tmp_path: Path) -> None:
    home = tmp_path / "fenced-home"
    home.mkdir()
    empty_dir = tmp_path / "empty-heldout"
    empty_dir.mkdir()
    env = {**os.environ, "HOME": str(home), "NO_PROXY": "127.0.0.1,localhost", "PYTHONDONTWRITEBYTECODE": "1"}

    for extra_args in (
        [],
        ["--held-out", str(tmp_path / "does-not-exist")],
        ["--held-out", str(empty_dir)],
        ["--held-out", str(ROOT / "rsi" / "heldout")],
    ):
        res = subprocess.run(
            [sys.executable, "-B", str(RUNNER), *extra_args],
            cwd=ROOT, env=env, capture_output=True, text=True, timeout=30,
        )
        assert res.returncode != 0, f"expected failure for args={extra_args}, stdout={res.stdout!r}"
        assert "score:" not in res.stdout
        assert res.stderr.strip()


def test_loop_score_refuses_fixture_path_without_leading_slash(tmp_path: Path) -> None:
    home = tmp_path / "fenced-home"
    home.mkdir()
    bad_dir = tmp_path / "bad-heldout"
    bad_dir.mkdir()
    (bad_dir / "bad.json").write_text(json.dumps({"path": "api/state", "expected_status": 200}), encoding="utf-8")
    env = {**os.environ, "HOME": str(home), "NO_PROXY": "127.0.0.1,localhost", "PYTHONDONTWRITEBYTECODE": "1"}

    res = subprocess.run(
        [sys.executable, "-B", str(RUNNER), "--held-out", str(bad_dir)],
        cwd=ROOT, env=env, capture_output=True, text=True, timeout=30,
    )
    assert res.returncode != 0, res.stdout
    assert "score:" not in res.stdout
    assert "Traceback" not in res.stderr
    assert "must start with '/'" in res.stderr


def test_seal_refuses_candidate_edit_to_sealed_runner(tmp_path: Path) -> None:
    from atlas import loop

    repo = tmp_path / "repo"
    held = repo / "rsi" / "heldout"
    held.mkdir(parents=True)
    shutil.copy2(RUNNER, held / "loop_score.py")
    shutil.copy2(FIXTURE_HELD_OUT / "case.json", held / "case.json")

    files = loop.compute_seal(repo, "rsi/heldout")
    assert "rsi/heldout/loop_score.py" in files
    cfg = {
        "v": 1,
        "held_out": "rsi/heldout",
        "score_cmd": "python3 -B rsi/heldout/loop_score.py --held-out rsi/heldout",
        "seal": {"algo": "sha256", "files": files},
    }
    ok_before, diffs_before = loop.verify_seal(repo, cfg)
    assert ok_before and not diffs_before

    # Candidate edits the runner inside the sealed held-out folder.
    (held / "loop_score.py").write_text(
        (held / "loop_score.py").read_text(encoding="utf-8") + "\n# tampered\n",
        encoding="utf-8",
    )
    ok_after, diffs_after = loop.verify_seal(repo, cfg)
    assert not ok_after
    assert "changed: rsi/heldout/loop_score.py" in diffs_after
