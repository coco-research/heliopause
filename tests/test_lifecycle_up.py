"""AC-1c tests for `heliopause up` on a clean Mac, empty folder, foreign folder, and legacy lab."""

from __future__ import annotations

import json
import os
import re
import stat
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
_PORT_RE = re.compile(r"http://127\.0\.0\.1:(\d+)/")


def _env(home: Path, tmp_dir: Path) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("ATLAS_", "HELIOPAUSE_"))}
    env.update(
        HOME=str(home),
        TMPDIR=str(tmp_dir),
        PYTHONPATH=str(REPO),
        PYTHONDONTWRITEBYTECODE="1",
    )
    return env


def _snap(root: Path) -> dict[str, tuple]:
    out: dict[str, tuple] = {}
    for path in sorted(root.rglob("*")):
        st = path.lstat()
        rel = str(path.relative_to(root))
        if path.is_symlink():
            out[rel] = ("link", os.readlink(path))
        elif path.is_dir():
            out[rel] = ("dir", stat.S_IMODE(st.st_mode))
        else:
            out[rel] = ("file", stat.S_IMODE(st.st_mode), path.read_bytes())
    return out


def _start_and_probe(
    home: Path, tmp_dir: Path, log_stem: str, *extra: str
) -> tuple[str, str, dict]:
    out_log = tmp_dir / f"{log_stem}.out"
    err_log = tmp_dir / f"{log_stem}.err"
    with out_log.open("w", encoding="utf-8") as fout, err_log.open("w", encoding="utf-8") as ferr:
        proc = subprocess.Popen(
            [sys.executable, "-B", "-m", "heliopause", "up", "--port", "0", *extra],
            cwd=REPO, env=_env(home, tmp_dir), stdin=subprocess.DEVNULL, stdout=fout, stderr=ferr,
        )
    try:
        port = None
        deadline = time.monotonic() + 20.0
        while time.monotonic() < deadline:
            text = out_log.read_text(encoding="utf-8")
            match = _PORT_RE.search(text)
            if match:
                port = int(match.group(1))
                break
            assert proc.poll() is None, err_log.read_text(encoding="utf-8")
            time.sleep(0.1)
        assert port is not None, f"server did not print listening port:\n{out_log.read_text()}\n{err_log.read_text()}"
        state = None
        while time.monotonic() < deadline:
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/state", timeout=2) as res:
                    state = json.load(res)
                break
            except OSError:
                assert proc.poll() is None, err_log.read_text(encoding="utf-8")
                time.sleep(0.1)
        assert isinstance(state, dict) and state
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
    return out_log.read_text(encoding="utf-8"), err_log.read_text(encoding="utf-8"), state


def test_up_creates_missing_lab_0700_and_echoes_only_once(tmp_path: Path) -> None:
    home = tmp_path / "home"
    tmp_dir = tmp_path / "tmp"
    home.mkdir()
    tmp_dir.mkdir()
    lab = home / "heliopause-lab"

    out1, err1, state1 = _start_and_probe(home, tmp_dir, "first")
    assert err1 == ""
    assert f"Created {lab}. Nothing outside it changed." in out1
    assert stat.S_IMODE(lab.stat().st_mode) == 0o700
    assert [p.name for p in home.iterdir()] == ["heliopause-lab"]
    assert (lab / "atlas.json").is_file()
    assert sorted(state1["nodes"]) == ["lead", "owner", "worker"]
    assert len(list((lab / ".heliopause" / "done" / "factory").glob("m-*.json"))) == 1
    assert list((lab / "queue" / "done").glob("echo-*.md")) == []
    board_after_first = (lab / "board.md").read_text(encoding="utf-8")
    assert board_after_first.count("Echo job delivered") == 1

    out2, err2, _state2 = _start_and_probe(home, tmp_dir, "second")
    assert err2 == ""
    assert "Created " not in out2
    assert len(list((lab / ".heliopause" / "done" / "factory").glob("m-*.json"))) == 1
    assert (lab / "board.md").read_text(encoding="utf-8") == board_after_first


def test_up_creates_empty_real_folder(tmp_path: Path) -> None:
    home = tmp_path / "home"
    tmp_dir = tmp_path / "tmp"
    lab = tmp_path / "empty-lab"
    home.mkdir()
    tmp_dir.mkdir()
    lab.mkdir(mode=0o755)

    out, err, _state = _start_and_probe(home, tmp_dir, "empty", "--lab", str(lab))
    assert err == ""
    assert f"Created {lab}. Nothing outside it changed." in out
    assert stat.S_IMODE(lab.stat().st_mode) == 0o700
    assert len(list((lab / ".heliopause" / "done" / "factory").glob("m-*.json"))) == 1
    assert list(home.iterdir()) == []


def test_up_refuses_non_empty_foreign_folder_byte_identical(tmp_path: Path) -> None:
    home = tmp_path / "home"
    tmp_dir = tmp_path / "tmp"
    foreign = tmp_path / "foreign"
    home.mkdir()
    tmp_dir.mkdir()
    foreign.mkdir()
    (foreign / "notes.txt").write_bytes(b"keep these bytes\n")
    before = _snap(foreign)

    res = subprocess.run(
        [sys.executable, "-B", "-m", "heliopause", "up", "--lab", str(foreign), "--port", "0"],
        cwd=REPO, env=_env(home, tmp_dir), capture_output=True, text=True, timeout=30,
    )
    assert res.returncode == 2
    assert "atlas up: run atlas init first" in res.stderr
    assert _snap(foreign) == before
    assert list(home.iterdir()) == []


def test_up_existing_legacy_lab_writes_nothing_and_skips_echo(tmp_path: Path) -> None:
    home = tmp_path / "home"
    tmp_dir = tmp_path / "tmp"
    home.mkdir()
    tmp_dir.mkdir()
    env = _env(home, tmp_dir)

    legacy_lab = home / "atlas-lab"
    init_res = subprocess.run(
        [sys.executable, "-B", "-m", "atlas", "init", "--yes", "--dir", str(legacy_lab)],
        cwd=REPO, env=env, capture_output=True, text=True, timeout=30,
    )
    assert init_res.returncode == 0, init_res.stderr
    # Simulate an already-used legacy lab (config pointer + existing lab write token).
    cfg = home / ".atlas"
    cfg.mkdir(mode=0o700)
    cfg.chmod(0o700)
    (cfg / "lab").write_text(f"{legacy_lab}\n", encoding="utf-8")
    tok_dir = legacy_lab / ".atlas"
    tok_dir.mkdir(mode=0o700)
    tok_dir.chmod(0o700)
    (tok_dir / "token").write_text("existing-legacy-token\n", encoding="utf-8")
    (tok_dir / "token").chmod(0o600)

    before_home = _snap(home)
    out, err, state = _start_and_probe(home, tmp_dir, "legacy")
    assert err == ""
    assert "Created " not in out
    assert sorted(state["nodes"]) == ["lead", "owner", "worker"]
    assert list((legacy_lab / ".heliopause" / "done" / "factory").glob("m-*.json")) == []
    assert _snap(home) == before_home
    assert not (home / ".heliopause").exists() and not (home / "heliopause-lab").exists()


@pytest.mark.parametrize("bad_port", ["99999", "-1", "65536", "abc"])
def test_up_rejects_invalid_port_before_creating_lab(tmp_path: Path, bad_port: str) -> None:
    home = tmp_path / "home"
    tmp_dir = tmp_path / "tmp"
    home.mkdir()
    tmp_dir.mkdir()

    res = subprocess.run(
        [sys.executable, "-B", "-m", "heliopause", "up", "--port", bad_port],
        cwd=REPO, env=_env(home, tmp_dir), capture_output=True, text=True, timeout=30,
    )
    assert res.returncode == 2
    assert "Traceback" not in res.stderr
    assert "0" in res.stderr and "65535" in res.stderr
    assert list(home.iterdir()) == []
    assert list(tmp_dir.iterdir()) == []


@pytest.mark.parametrize("prefix", [["up", "--demo"], ["doctor"], []])
@pytest.mark.parametrize("bad_port", ["99999", "-1"])
def test_port_validation_covers_demo_doctor_and_main(tmp_path: Path, prefix: list[str], bad_port: str) -> None:
    home = tmp_path / "home"
    tmp_dir = tmp_path / "tmp"
    home.mkdir()
    tmp_dir.mkdir()

    res = subprocess.run(
        [sys.executable, "-B", "-m", "heliopause", *prefix, "--port", bad_port],
        cwd=REPO, env=_env(home, tmp_dir), capture_output=True, text=True, timeout=30,
    )
    assert res.returncode == 2
    assert "Traceback" not in res.stderr
    assert "0" in res.stderr and "65535" in res.stderr
    assert list(home.iterdir()) == []
    assert list(tmp_dir.iterdir()) == []


def test_up_prints_page_root_listen_url(tmp_path: Path) -> None:
    home = tmp_path / "home"
    tmp_dir = tmp_path / "tmp"
    home.mkdir()
    tmp_dir.mkdir()

    out, err, _state = _start_and_probe(home, tmp_dir, "listen-url")
    assert err == ""
    match = _PORT_RE.search(out)
    assert match is not None, out
    port = int(match.group(1))
    assert f"Heliopause on http://127.0.0.1:{port}/ (Ctrl-C stops)" in out
    assert "/api/state" not in out
