"""One-time owner-only mode tightening for existing labs on `up`, without touching symlinks or other tools."""

from __future__ import annotations

import errno
import os
import stat
from pathlib import Path

from atlas import init, labfs, lifecycle


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.lstat().st_mode)


def _setup_env(tmp_path: Path, monkeypatch) -> None:
    home = tmp_path / "home"
    home.mkdir(mode=0o700, exist_ok=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(Path, "home", lambda: home)
    monkeypatch.delenv("ATLAS_LAB", raising=False)
    monkeypatch.delenv("HELIOPAUSE_LAB", raising=False)


def _run_up(monkeypatch, lab: Path) -> None:
    import atlas.__main__ as entry

    started: list[list[str]] = []
    monkeypatch.setattr(entry, "main", lambda argv: started.append(argv))
    assert lifecycle.up(["--lab", str(lab), "--port", "0"]) == 0
    assert started


def _make_old_lab(lab: Path) -> None:
    init.ensure(lab)
    for rel in ("CLAUDE.md", "START-HERE.md", "AGENTS-snippet.md", "claude-hooks.json"):
        (lab / rel).write_text(f"# {rel}\n", encoding="utf-8")
    for rel in (".atlas", ".heliopause/done/factory", "outbox", "backups", "logs"):
        (lab / rel).mkdir(parents=True, exist_ok=True)
    (lab / ".atlas" / "token").write_text("existing-token\n", encoding="utf-8")
    (lab / "logs" / "grok-hooks.log").write_text("line\n", encoding="utf-8")
    (lab / "projects" / "app").mkdir(parents=True, exist_ok=True)
    (lab / "projects" / "app" / "START-HERE.md").write_text("start\n", encoding="utf-8")
    (lab / "projects" / "app" / "main.py").write_text("print('hi')\n", encoding="utf-8")
    lab.chmod(0o755)
    for path in lab.rglob("*"):
        if path.is_symlink():
            continue
        if path.is_dir():
            path.chmod(0o755)
        elif path.is_file():
            path.chmod(0o755 if path.parent == lab / "bin" else 0o644)


def test_up_tightens_old_lab_once_and_preserves_other_tools(tmp_path: Path, monkeypatch) -> None:
    _setup_env(tmp_path, monkeypatch)
    lab = tmp_path / "old-lab"
    _make_old_lab(lab)

    other_files = (".claude/settings.json", ".cursor/hooks.json", ".codex/config.toml", "settings.json", "hooks.json")
    for rel in other_files:
        target = lab / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.parent.chmod(0o755)
        target.write_text("keep\n", encoding="utf-8")
        target.chmod(0o644)

    _run_up(monkeypatch, lab)

    assert _mode(lab) == 0o700
    for rel in (
        "atlas.json", "CLAUDE.md", "START-HERE.md", "BUS.md", "board.md", "feed.md",
        "AGENTS-snippet.md", "claude-hooks.json", ".atlas/token", ".atlas/modes-tightened",
        "nodes/lead.md", "logs/grok-hooks.log", "projects/app/START-HERE.md",
    ):
        assert _mode(lab / rel) == 0o600, rel
    for rel in (
        "bin", ".atlas", ".heliopause", ".heliopause/done/factory", "inbox", "outbox",
        "done", "queue", "queue/done", "nodes", "decisions", "briefs", "backups", "logs", "projects",
    ):
        assert _mode(lab / rel) == 0o700, rel
    for script in (lab / "bin").iterdir():
        assert _mode(script) == 0o700

    for rel in other_files:
        assert _mode(lab / rel) == 0o644
    for rel in (".claude", ".cursor", ".codex", "projects/app"):
        assert _mode(lab / rel) == 0o755
    assert _mode(lab / "projects" / "app" / "main.py") == 0o644

    # Marker present: a second `up` skips the pass even if a file becomes permissive.
    (lab / "board.md").chmod(0o644)
    _run_up(monkeypatch, lab)
    assert _mode(lab / "board.md") == 0o644


def test_up_never_follows_symlinks_or_hard_links_when_tightening(tmp_path: Path, monkeypatch) -> None:
    _setup_env(tmp_path, monkeypatch)
    outside = tmp_path / "outside"
    outside.mkdir(mode=0o755)
    outside.chmod(0o755)
    ext_file = outside / "secret.txt"
    ext_file.write_text("leave alone\n", encoding="utf-8")
    ext_file.chmod(0o644)
    ext_dir = outside / "dir"
    ext_dir.mkdir(mode=0o755)
    ext_dir.chmod(0o755)
    ext_dir_file = ext_dir / "nested.txt"
    ext_dir_file.write_text("nested\n", encoding="utf-8")
    ext_dir_file.chmod(0o644)
    hard_target = outside / "hard.txt"
    hard_target.write_text("hard\n", encoding="utf-8")
    hard_target.chmod(0o644)

    lab = tmp_path / "lab"
    _make_old_lab(lab)
    (lab / "inbox" / "linked-file.md").symlink_to(ext_file)
    (lab / "logs" / "grok-hooks.log").unlink()
    (lab / "logs").rmdir()
    (lab / "logs").symlink_to(ext_dir, target_is_directory=True)
    (lab / "nodes" / "sub").symlink_to(ext_dir, target_is_directory=True)
    os.link(hard_target, lab / "inbox" / "hard.md")

    _run_up(monkeypatch, lab)

    assert _mode(lab / "board.md") == 0o600
    assert _mode(lab / ".atlas" / "modes-tightened") == 0o600
    assert _mode(ext_file) == 0o644
    assert _mode(ext_dir) == 0o755
    assert _mode(ext_dir_file) == 0o644
    assert _mode(hard_target) == 0o644


def test_up_writes_no_marker_when_existing_lab_is_already_owner_only(tmp_path: Path, monkeypatch) -> None:
    _setup_env(tmp_path, monkeypatch)
    lab = tmp_path / "clean-lab"
    init.ensure(lab)
    (lab / ".atlas").mkdir(mode=0o700)
    (lab / ".atlas").chmod(0o700)
    (lab / ".atlas" / "token").write_text("tok\n", encoding="utf-8")
    (lab / ".atlas" / "token").chmod(0o600)

    _run_up(monkeypatch, lab)

    assert not (lab / ".atlas" / "modes-tightened").exists()


def test_up_ignores_symlinked_marker_and_still_tightens(tmp_path: Path, monkeypatch) -> None:
    _setup_env(tmp_path, monkeypatch)
    outside = tmp_path / "outside-marker.txt"
    outside.write_text("leave\n", encoding="utf-8")
    outside.chmod(0o644)

    lab = tmp_path / "lab-linked-marker"
    _make_old_lab(lab)
    (lab / ".atlas" / "modes-tightened").symlink_to(outside)

    _run_up(monkeypatch, lab)

    assert _mode(lab / "board.md") == 0o600
    assert (lab / ".atlas" / "modes-tightened").is_symlink()
    assert _mode(outside) == 0o644


def test_tighten_dir_continues_past_child_oserror(tmp_path: Path, monkeypatch) -> None:
    lab = tmp_path / "lab"
    inbox = lab / "inbox"
    sub = inbox / "c-sub"
    sub.mkdir(parents=True)
    bad = inbox / "a-bad.md"
    sibling = inbox / "b-good.md"
    nested = sub / "nested.md"
    for path in (bad, sibling, nested):
        path.write_text("data\n", encoding="utf-8")
        path.chmod(0o644)
    for folder in (lab, inbox, sub):
        folder.chmod(0o755)

    real_stat = os.stat

    def failing_stat(path, *args, **kwargs):
        if path == "a-bad.md" and kwargs.get("dir_fd") is not None and kwargs.get("follow_symlinks") is False:
            raise PermissionError(errno.EACCES, "permission denied", path)
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(os, "stat", failing_stat)

    changed = labfs.tighten_lab(lab, (), (("inbox", 0o600),))

    assert _mode(lab) == 0o700
    assert _mode(inbox) == 0o700
    assert _mode(bad) == 0o644
    assert _mode(sibling) == 0o600
    assert _mode(sub) == 0o700
    assert _mode(nested) == 0o600
    assert changed == 5
