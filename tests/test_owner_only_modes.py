"""Owner-only file and folder modes for Heliopause-created paths, preserving other tools' file modes."""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path

import pytest

from atlas import bus, connect, hooks, init, labfs, lifecycle, plugin

ROOT = Path(__file__).resolve().parents[1]

_UMASK_SCRIPTS = (
    ROOT / "atlas" / "templates" / "solo" / "bin" / "bus-ask",
    ROOT / "atlas" / "templates" / "solo" / "bin" / "feed-append",
    ROOT / "connectors" / "report-common.sh",
    ROOT / "plugin" / "heliopause" / "hooks" / "report.sh",
    ROOT / "plugin" / "heliopause" / "hooks" / "session-start.sh",
)


@contextmanager
def _permissive_umask(mask: int = 0o022):
    old = os.umask(mask)
    try:
        yield
    finally:
        os.umask(old)


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.lstat().st_mode)


def test_labfs_defaults_create_owner_only_files_and_folders(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir(mode=0o755)
    with _permissive_umask(0o022):
        assert labfs.write(root, "sub/a.txt", b"one") == "created"
        assert _mode(root / "sub") == 0o700
        assert _mode(root / "sub" / "a.txt") == 0o600

        assert labfs.create(root, "sub2/b.txt", b"two") is True
        assert _mode(root / "sub2") == 0o700
        assert _mode(root / "sub2" / "b.txt") == 0o600

        labfs.makedirs(root, "d1/d2")
        assert _mode(root / "d1") == 0o700
        assert _mode(root / "d1" / "d2") == 0o700

        os.close(labfs.open_dir(root, "d3", create=True))
        assert _mode(root / "d3") == 0o700

        # Editing an existing file with mode=None keeps its existing mode.
        ext = root / "other.json"
        ext.write_text('{"a": 1}\n', encoding="utf-8")
        ext.chmod(0o644)
        assert labfs.write(root, "other.json", b'{"a": 2}\n') == "replaced"
        assert _mode(ext) == 0o644


def test_init_bus_hooks_lifecycle_and_plugin_create_owner_only_modes(tmp_path: Path, monkeypatch) -> None:
    home = tmp_path / "home"
    home.mkdir(mode=0o755)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(Path, "home", lambda: home)
    monkeypatch.delenv("ATLAS_LAB", raising=False)
    monkeypatch.delenv("HELIOPAUSE_LAB", raising=False)

    lab = tmp_path / "lab"
    with _permissive_umask(0o022):
        init.ensure(lab)
        assert _mode(lab) == 0o700
        for p in lab.rglob("*"):
            if p.is_dir():
                assert _mode(p) == 0o700, f"dir {p} has mode {oct(_mode(p))}"
            elif p.is_file():
                expected = 0o700 if p.parent == lab / "bin" else 0o600
                assert _mode(p) == expected, f"file {p} has mode {oct(_mode(p))}"

        assert bus._ask(lab, "worker", "Check build", sender="lead") == 0
        asks = list((lab / "inbox").glob("ask-*.md"))
        assert len(asks) == 1 and _mode(asks[0]) == 0o600

        (lab / "bin" / "bus-ask").unlink()
        monkeypatch.setattr("builtins.input", lambda _prompt: "y")
        assert bus._install(lab) == 0
        assert _mode(lab / "bin" / "bus-ask") == 0o700

        (lab / "board.md").unlink()
        lifecycle.board_line(lab, "Worker · working · Fresh board")
        assert _mode(lab / "board.md") == 0o600

        (lab / "bin" / "atlas").unlink()
        assert hooks.run(["--lab", str(lab), "--snippet", "--yes"], home=home) == 0
        assert _mode(lab / "bin" / "atlas") == 0o700
        assert _mode(lab / "AGENTS-snippet.md") == 0o600
        assert _mode(lab / "claude-hooks.json") == 0o600

        market = plugin._build()
        assert market is not None
        for p in market.rglob("*"):
            if p.is_dir():
                assert _mode(p) == 0o700, f"marketplace dir {p} has mode {oct(_mode(p))}"
            elif p.is_file():
                expected = 0o700 if p.suffix == ".sh" else 0o600
                assert _mode(p) == expected, f"marketplace file {p} has mode {oct(_mode(p))}"


def test_other_tool_files_keep_existing_mode_when_edited(tmp_path: Path, monkeypatch) -> None:
    home = tmp_path / "home"
    home.mkdir(mode=0o755)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(Path, "home", lambda: home)

    lab = tmp_path / "lab"
    with _permissive_umask(0o022):
        init.ensure(lab)

        # Existing ~/.claude/settings.json keeps 0644 when edited; Heliopause's backups stay 0600/0700.
        claude_dir = home / ".claude"
        claude_dir.mkdir(mode=0o755)
        claude_dir.chmod(0o755)
        settings = claude_dir / "settings.json"
        settings.write_text('{"theme": "dark"}\n', encoding="utf-8")
        settings.chmod(0o644)
        assert hooks.run(["--lab", str(lab), "--yes"], home=home) == 0
        assert _mode(settings) == 0o644
        assert _mode(lab / "backups") == 0o700
        backups = list((lab / "backups").glob("settings.json.*"))
        assert len(backups) == 1 and _mode(backups[0]) == 0o600

        # New ~/.claude/settings.json created by Heliopause is 0600, and created-settings marker is 0600.
        home2 = tmp_path / "home2"
        home2.mkdir(mode=0o755)
        lab2 = tmp_path / "lab2"
        init.ensure(lab2)
        assert hooks.run(["--lab", str(lab2), "--yes"], home=home2) == 0
        assert _mode(home2 / ".claude" / "settings.json") == 0o600
        assert _mode(lab2 / "backups" / "created-settings") == 0o600

        # Existing .cursor/hooks.json keeps 0644 when edited by connect.connect.
        cursor_hooks = lab / ".cursor" / "hooks.json"
        cursor_hooks.parent.mkdir(mode=0o755)
        cursor_hooks.write_text('{"version": 1, "hooks": {}}\n', encoding="utf-8")
        cursor_hooks.chmod(0o644)
        connect.connect("cursor", lab, True)
        assert _mode(cursor_hooks) == 0o644

        # New .cursor/hooks.json created by connect.connect is 0600 inside a 0700 .cursor dir.
        connect.connect("cursor", lab2, True)
        assert _mode(lab2 / ".cursor") == 0o700
        assert _mode(lab2 / ".cursor" / "hooks.json") == 0o600


def test_scripts_set_umask_077_and_write_owner_only_files(tmp_path: Path) -> None:
    for script in _UMASK_SCRIPTS:
        lines = script.read_text(encoding="utf-8").splitlines()[:15]
        assert any(line.strip() == "umask 077" for line in lines), f"missing umask 077 near top of {script}"

    lab = tmp_path / "lab"
    init.ensure(lab)
    (lab / "feed.md").unlink()
    env = {"LAB_ROOT": str(lab), "HOME": str(tmp_path), "PATH": os.environ.get("PATH", "/usr/bin:/bin")}
    res_ask = subprocess.run(
        ["sh", "-c", 'umask 022; exec bash "$1" --to worker --type decision "Check mode"', "_", str(lab / "bin" / "bus-ask")],
        input="body\n",
        capture_output=True,
        text=True,
        env=env,
        timeout=15,
    )
    assert res_ask.returncode == 0, res_ask.stderr
    asks = list((lab / "inbox").glob("ask-*.md"))
    assert len(asks) == 1 and _mode(asks[0]) == 0o600

    res_feed = subprocess.run(
        ["sh", "-c", 'umask 022; exec bash "$1" "Mode check" "one line"', "_", str(lab / "bin" / "feed-append")],
        capture_output=True,
        text=True,
        env=env,
        timeout=15,
    )
    assert res_feed.returncode == 0, res_feed.stderr
    assert _mode(lab / "feed.md") == 0o600

    # Hook and connector report scripts create logs/ (0700) and grok-hooks.log (0600) under umask 022.
    for kind in ("plugin", "connector"):
        sub_lab = tmp_path / f"lab-{kind}"
        init.ensure(sub_lab)
        stage = tmp_path / f"stage-{kind}"
        if kind == "plugin":
            stage.mkdir(mode=0o700)
            stage.chmod(0o700)
            script_copy = stage / "report.sh"
            shutil.copy2(ROOT / "plugin" / "heliopause" / "hooks" / "report.sh", script_copy)
            script_copy.chmod(0o700)
            rt = stage / "runtime"
        else:
            tool_dir = stage / "cursor"
            tool_dir.mkdir(parents=True, mode=0o700)
            stage.chmod(0o700)
            tool_dir.chmod(0o700)
            shutil.copy2(ROOT / "connectors" / "report-common.sh", stage / "report-common.sh")
            (stage / "report-common.sh").chmod(0o700)
            script_copy = tool_dir / "report.sh"
            shutil.copy2(ROOT / "connectors" / "cursor" / "report.sh", script_copy)
            script_copy.chmod(0o700)
            rt = stage / "runtime"
        rt.write_text(f"{os.path.abspath(sys.executable)}\n{ROOT}\n{sub_lab}\n", encoding="utf-8")
        rt.chmod(0o600)
        run_env = {**env, "GROK_HOOK_EVENT": "PostToolUse"}
        proc = subprocess.run(
            ["sh", "-c", 'umask 022; exec sh "$1"', "_", str(script_copy)],
            input=json.dumps({"cwd": str(sub_lab)}) + "\n",
            capture_output=True,
            text=True,
            env=run_env,
            timeout=15,
        )
        assert proc.returncode == 0, proc.stderr
        assert _mode(sub_lab / "logs") == 0o700
        assert _mode(sub_lab / "logs" / "grok-hooks.log") == 0o600
