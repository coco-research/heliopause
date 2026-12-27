"""Round-trip init, hooks, the echo job, and uninstall."""

from __future__ import annotations

import json, socket, sys

import pytest

from atlas import connect, hooks, init, labfs, lifecycle, paths, roles
from atlas.__main__ import main
from atlas.lifecycle import echo_job, uninstall

_SETTINGS = json.dumps({
    "theme": "dark",
    "env": {"A": "1"},
    "hooks": {"PreToolUse": [{"hooks": [{"type": "command", "command": "/bin/true"}]}]},
}, indent=2) + "\n"


def _files(root):
    found = {}
    if root.exists():
        for path in root.rglob("*"):
            if path.is_file():
                found[str(path.relative_to(root))] = (path.read_bytes(), path.stat().st_mode & 0o777)
    return found


def _home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    (home / "keep.txt").write_text("keep\n", encoding="utf-8")
    (home / "keep.txt").chmod(0o644)
    return home


@pytest.mark.parametrize("settings,decision", [(True, "stay\n"), (True, None), (False, None)])
def test_roundtrip(tmp_path, monkeypatch, settings, decision):
    home = _home(tmp_path, monkeypatch)
    if settings:
        path = home / ".claude" / "settings.json"
        path.parent.mkdir()
        path.write_text(_SETTINGS, encoding="utf-8")
        path.chmod(0o644)
    before = _files(home)
    lab = tmp_path / "lab"
    init.run(["--yes", "--dir", str(lab)])
    hooks.run(["--lab", str(lab), "--yes"])
    hooked = home / ".claude" / "settings.json"
    start = hooks.hook_commands(lab)[0]
    assert start.startswith(str(home / ".heliopause" / "hooks" / "atlas-hook-start-"))
    assert hooked.is_file() and start in hooked.read_text(encoding="utf-8")
    assert str(lab / "bin" / "atlas-hook-start") not in hooked.read_text(encoding="utf-8")
    if settings:
        assert hooked.stat().st_mode & 0o777 == 0o644
        # L7: uninstall restores the settings file at 0600, whatever mode the lab backup carries.
        before[".claude/settings.json"] = (before[".claude/settings.json"][0], 0o600)
    assert echo_job(lab) is True
    if decision is not None:
        (lab / "decisions" / "ruling.md").write_text(decision, encoding="utf-8")
    assert uninstall(["--lab", str(lab), "--yes"]) == 0
    assert _files(home) == before and not lab.exists()
    kept = _kept(lab)
    if decision is None:
        assert not kept.exists()
    else:
        assert (kept / "ruling.md").read_text(encoding="utf-8") == decision
    if not settings:
        assert not (home / ".claude").exists()


def _kept(lab):
    return lab.parent / (lab.name + ".decisions-kept")


def test_doctor_fresh_ok_and_broken_json(tmp_path, monkeypatch, capsys):
    _home(tmp_path, monkeypatch)
    lab = tmp_path / "lab"
    init.run(["--yes", "--dir", str(lab)])
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    with pytest.raises(SystemExit) as exc:
        main(["doctor", "--lab", str(lab), "--port", str(port)])
    out = capsys.readouterr().out
    assert exc.value.code == 0 and "FIX:" not in out
    assert "run atlas hooks" not in out
    assert "hooks: not connected (optional:" in out
    assert "plugin install --host claude" in out
    (lab / "atlas.json").write_text("{", encoding="utf-8")
    with pytest.raises(SystemExit) as exc:
        main(["doctor", "--lab", str(lab), "--port", str(port)])
    assert exc.value.code == 1 and "FIX:" in capsys.readouterr().out


def test_doctor_recognizes_claude_and_cursor_plugins(tmp_path, monkeypatch, capsys):
    home = _home(tmp_path, monkeypatch)
    lab = tmp_path / "lab"
    init.run(["--yes", "--dir", str(lab)])
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()

    # Claude plugin recorded in <config>/plugin-hosts
    hosts_file = home / paths.config_rel() / "plugin-hosts"
    hosts_file.parent.mkdir(parents=True, exist_ok=True)
    hosts_file.write_text("claude\n", encoding="utf-8")
    with pytest.raises(SystemExit) as exc:
        main(["doctor", "--lab", str(lab), "--port", str(port)])
    out = capsys.readouterr().out
    assert exc.value.code == 0 and "hooks: ok (plugin: claude)" in out

    # Cursor connected in <lab>/.cursor/hooks.json alongside Claude plugin
    cursor_hooks = lab / ".cursor" / "hooks.json"
    cursor_hooks.parent.mkdir(parents=True, exist_ok=True)
    cursor_hooks.write_text(
        json.dumps({"version": 1, "hooks": {ev: [{"command": connect.CURSOR_COMMAND}] for ev in connect._EVENTS}}),
        encoding="utf-8",
    )
    with pytest.raises(SystemExit) as exc:
        main(["doctor", "--lab", str(lab), "--port", str(port)])
    out = capsys.readouterr().out
    assert exc.value.code == 0 and "hooks: ok (plugin: claude, cursor)" in out

    # Cursor only (remove Claude plugin-hosts)
    hosts_file.unlink()
    with pytest.raises(SystemExit) as exc:
        main(["doctor", "--lab", str(lab), "--port", str(port)])
    out = capsys.readouterr().out
    assert exc.value.code == 0 and "hooks: ok (plugin: cursor)" in out

    # Corrupt .cursor/hooks.json degrades cleanly without crashing doctor
    cursor_hooks.write_text("{", encoding="utf-8")
    with pytest.raises(SystemExit) as exc:
        main(["doctor", "--lab", str(lab), "--port", str(port)])
    out = capsys.readouterr().out
    assert exc.value.code == 0 and "hooks: not connected (optional:" in out and "run atlas hooks" not in out


def test_echo_job_once(tmp_path, monkeypatch):
    _home(tmp_path, monkeypatch)
    lab = tmp_path / "lab"
    init.run(["--yes", "--dir", str(lab)])
    assert echo_job(lab) is True
    done = list((lab / ".heliopause" / "done" / "factory").glob("m-*.json"))
    assert len(done) == 1
    msg = json.loads(done[0].read_text(encoding="utf-8"))
    assert msg["from"] == {"role": "hq", "tool": "heliopause"} and msg["to"] == {"role": "factory"}
    assert msg["kind"] == "job" and msg["state"] == "done" and msg["summary"] == roles.ECHO_SUMMARY
    marker = lab / ".heliopause" / "done" / "factory" / ".echo-done"
    assert marker.is_file() and (marker.stat().st_mode & 0o777) == 0o600
    board = (lab / "board.md").read_text(encoding="utf-8")
    assert board.count(" · Worker · working · Echo job started") == 1
    assert board.count(" · Worker · done · Echo job delivered") == 1
    assert echo_job(lab) is False and (lab / "board.md").read_text(encoding="utf-8") == board
    assert list((lab / "queue" / "done").glob("echo-*.md")) == []
    assert list((lab / ".heliopause" / "inbox" / "factory").glob("m-*.json")) == []


def test_echo_job_respects_legacy_echo_file_and_old_text_and_skips_rescan(tmp_path, monkeypatch):
    _home(tmp_path, monkeypatch)

    # (a) Existing lab with legacy queue/done/echo-hello.md gets no second echo on echo_job or up.
    old_file_lab = tmp_path / "old-file-lab"
    init.run(["--yes", "--dir", str(old_file_lab)])
    (old_file_lab / "queue" / "done" / "echo-hello.md").write_text("done\n", encoding="utf-8")
    board_before = (old_file_lab / "board.md").read_text(encoding="utf-8")
    assert echo_job(old_file_lab) is False
    assert (old_file_lab / "board.md").read_text(encoding="utf-8") == board_before
    assert list((old_file_lab / ".heliopause" / "done" / "factory").glob("m-*.json")) == []
    import atlas.__main__ as entry

    monkeypatch.setattr(entry, "main", lambda _argv: None)
    assert lifecycle.up(["--lab", str(old_file_lab), "--port", "0"]) == 0
    assert (old_file_lab / "board.md").read_text(encoding="utf-8") == board_before
    assert list((old_file_lab / ".heliopause" / "done" / "factory").glob("m-*.json")) == []

    # A symlinked legacy echo file or symlinked queue/done folder is ignored, never followed.
    sym_lab = tmp_path / "sym-lab"
    init.run(["--yes", "--dir", str(sym_lab)])
    outside = tmp_path / "outside.md"
    outside.write_text("outside\n", encoding="utf-8")
    (sym_lab / "queue" / "done" / "echo-hello.md").symlink_to(outside)
    assert roles.has_echo(sym_lab) is False
    (sym_lab / "queue" / "done" / "echo-hello.md").unlink()
    (sym_lab / "queue" / "done").rmdir()
    outside_dir = tmp_path / "outside-dir"
    outside_dir.mkdir()
    (outside_dir / "echo-hello.md").write_text("outside\n", encoding="utf-8")
    (sym_lab / "queue" / "done").symlink_to(outside_dir, target_is_directory=True)
    assert roles.has_echo(sym_lab) is False

    # (b) Existing lab with old-text echo JSON (without marker) gets no second echo;
    # plain has_echo stays read-only, while echo_job writes the marker for future O(1) checks.
    old_text_lab = tmp_path / "old-text-lab"
    init.run(["--yes", "--dir", str(old_text_lab)])
    roles.echo(old_text_lab, "factory", roles._LEGACY_ECHO_SUMMARIES[0])
    marker = old_text_lab / ".heliopause" / "done" / "factory" / ".echo-done"
    assert not marker.exists()
    assert roles.has_echo(old_text_lab) is True
    assert not marker.exists()
    board_old = (old_text_lab / "board.md").read_text(encoding="utf-8")
    assert echo_job(old_text_lab) is False
    assert (old_text_lab / "board.md").read_text(encoding="utf-8") == board_old
    assert len(list((old_text_lab / ".heliopause" / "done" / "factory").glob("m-*.json"))) == 1
    assert marker.is_file() and (marker.stat().st_mode & 0o777) == 0o600

    # (d) Repeated has_echo / echo_job uses marker + role lock without rescanning done/factory.
    scans: list[str] = []
    real_listdir = labfs.listdir

    def spy_listdir(root, rel=None):
        scans.append(str(rel))
        return real_listdir(root, rel)

    locks: list[str] = []
    real_lock = roles._role_lock

    def spy_lock(root, role):
        locks.append(role)
        return real_lock(root, role)

    monkeypatch.setattr(labfs, "listdir", spy_listdir)
    monkeypatch.setattr(roles, "_role_lock", spy_lock)
    assert roles.has_echo(old_text_lab) is True
    assert echo_job(old_text_lab) is False
    assert scans == []
    assert locks == ["factory", "factory"]


def test_uninstall_without_yes_changes_nothing(tmp_path, monkeypatch):
    home = _home(tmp_path, monkeypatch)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    lab = tmp_path / "lab"
    init.run(["--yes", "--dir", str(lab)])
    hooks.run(["--lab", str(lab), "--yes"])
    (lab / "decisions" / "ruling.md").write_text("stay\n", encoding="utf-8")
    before_home, before_lab = _files(home), _files(lab)
    assert uninstall(["--lab", str(lab)]) == 0
    assert _files(home) == before_home and _files(lab) == before_lab
    assert not _kept(lab).exists()


def test_uninstall_refuses_home_and_non_labs(tmp_path, monkeypatch):
    home = tmp_path / "home"
    (home / "stuff").mkdir(parents=True)
    (home / "stuff" / "keep.txt").write_text("mine", encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    for target in (home, tmp_path, home / "stuff"):
        with pytest.raises(SystemExit) as raised:
            uninstall(["--lab", str(target), "--yes"])
        assert raised.value.code == 2
    assert (home / "stuff" / "keep.txt").read_text(encoding="utf-8") == "mine"


def test_up_serves_the_lab_and_leaves_home_alone(tmp_path):
    import os, subprocess, time, urllib.request
    from pathlib import Path

    home = tmp_path / "home"
    home.mkdir()
    # WHY: macOS's python3 keeps its bytecode cache in ~/Library/Caches/com.apple.python
    # (sys.pycache_prefix). That is Python's cache, not Atlas's, so keep it out of HOME here.
    env = {**os.environ, "HOME": str(home), "PYTHONDONTWRITEBYTECODE": "1"}
    env.pop("ATLAS_LAB", None)
    lab = tmp_path / "lab"
    repo = Path(__file__).resolve().parents[1]
    subprocess.run([sys.executable, "-m", "atlas", "init", "--yes", "--dir", str(lab)], cwd=repo, env=env, check=True, capture_output=True)
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    proc = subprocess.Popen([sys.executable, "-m", "atlas", "up", "--lab", str(lab), "--port", str(port)], cwd=repo, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        state = None
        for _ in range(50):
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/state", timeout=1) as res:
                    state = json.load(res)
                break
            except OSError:
                time.sleep(0.2)
        assert state is not None
        assert sorted(state["nodes"]) == ["lead", "owner", "worker"]
    finally:
        proc.terminate()
        proc.wait(timeout=10)
    assert list(home.iterdir()) == []


def test_uninstall_stops_when_settings_unreadable(tmp_path, monkeypatch):
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    lab = tmp_path / "lab"
    init.run(["--yes", "--dir", str(lab)])
    (home / ".claude" / "settings.json").write_text("{not json", encoding="utf-8")
    with pytest.raises(SystemExit) as raised:
        uninstall(["--lab", str(lab), "--yes"])
    assert raised.value.code == 1
    assert (lab / "atlas.json").is_file()


def test_uninstall_through_a_symlinked_lab(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    real = tmp_path / "real-lab"
    init.run(["--yes", "--dir", str(real)])
    link = tmp_path / "lab-link"
    link.symlink_to(real)
    assert uninstall(["--lab", str(link), "--yes"]) == 0
    assert not real.exists() and not link.exists() and not link.is_symlink()


def test_up_with_broken_config_exits_2(tmp_path):
    import os, subprocess
    from pathlib import Path

    home = tmp_path / "home"
    home.mkdir()
    # WHY: macOS's python3 keeps its bytecode cache in ~/Library/Caches/com.apple.python
    # (sys.pycache_prefix). That is Python's cache, not Atlas's, so keep it out of HOME here.
    env = {**os.environ, "HOME": str(home), "PYTHONDONTWRITEBYTECODE": "1"}
    env.pop("ATLAS_LAB", None)
    lab = tmp_path / "lab"
    repo = Path(__file__).resolve().parents[1]
    subprocess.run([sys.executable, "-m", "atlas", "init", "--yes", "--dir", str(lab)], cwd=repo, env=env, check=True, capture_output=True)
    (lab / "atlas.json").write_text('{"v": 1}', encoding="utf-8")
    res = subprocess.run([sys.executable, "-m", "atlas", "up", "--lab", str(lab), "--port", "0"], cwd=repo, env=env, capture_output=True, text=True, timeout=30)
    assert res.returncode == 2
    assert "Traceback" not in res.stderr and "atlas.json" in res.stderr


def test_atlas_turns_off_bytecode_caching(tmp_path):
    # macOS python3 would cache Atlas's compiled code under ~/Library/Caches; Atlas switches that off.
    import os, subprocess
    from pathlib import Path

    env = {k: v for k, v in os.environ.items() if k != "PYTHONDONTWRITEBYTECODE"}
    repo = Path(__file__).resolve().parents[1]
    res = subprocess.run([sys.executable, "-c", "import atlas, sys; print(sys.dont_write_bytecode)"], cwd=repo, env=env, capture_output=True, text=True, check=True)
    assert res.stdout.strip() == "True"
