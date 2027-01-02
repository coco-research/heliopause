"""Per-project error isolation inside tighten_lab's projects/ loop."""

from __future__ import annotations

import errno
import os
import stat
from pathlib import Path

from atlas import labfs


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.lstat().st_mode)


def _seed_projects_lab(tmp_path: Path) -> Path:
    lab = tmp_path / "lab"
    projects = lab / "projects"
    for name in ("a-bad", "b-good"):
        folder = projects / name
        folder.mkdir(parents=True, mode=0o755)
        folder.chmod(0o755)
        start = folder / "START-HERE.md"
        start.write_text(f"# {name}\n", encoding="utf-8")
        start.chmod(0o644)
    projects.chmod(0o700)
    lab.chmod(0o700)
    return lab


def test_tighten_lab_skips_only_failing_project_on_stat_oserror(tmp_path: Path, monkeypatch) -> None:
    lab = _seed_projects_lab(tmp_path)
    real_stat = os.stat

    def fail_bad_project(path, *args, **kwargs):
        if path == "a-bad" and kwargs.get("dir_fd") is not None:
            raise PermissionError(errno.EACCES, "permission denied", path)
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(os, "stat", fail_bad_project)

    changed = labfs.tighten_lab(lab, (), ())

    assert changed == 1
    assert _mode(lab / "projects" / "a-bad" / "START-HERE.md") == 0o644
    assert _mode(lab / "projects" / "b-good" / "START-HERE.md") == 0o600


def test_tighten_lab_continues_past_project_file_stat_oserror_and_closes_sfd(tmp_path: Path, monkeypatch) -> None:
    lab = _seed_projects_lab(tmp_path)
    real_open = os.open
    real_stat = os.stat
    real_close = os.close
    bad_sfd: list[int] = []
    open_bad_sfd: list[int] = []
    closed_fds: list[int] = []

    def track_open(path, *args, **kwargs):
        fd = real_open(path, *args, **kwargs)
        if path == "a-bad" and kwargs.get("dir_fd") is not None:
            bad_sfd.append(fd)
            open_bad_sfd.append(fd)
        return fd

    def fail_bad_file_stat(path, *args, **kwargs):
        if path == "START-HERE.md" and open_bad_sfd and kwargs.get("dir_fd") == open_bad_sfd[0]:
            raise PermissionError(errno.EACCES, "permission denied", path)
        return real_stat(path, *args, **kwargs)

    def track_close(fd: int) -> None:
        closed_fds.append(fd)
        if fd in open_bad_sfd:
            open_bad_sfd.remove(fd)
        real_close(fd)

    monkeypatch.setattr(os, "open", track_open)
    monkeypatch.setattr(os, "stat", fail_bad_file_stat)
    monkeypatch.setattr(os, "close", track_close)

    changed = labfs.tighten_lab(lab, (), ())

    assert len(bad_sfd) == 1
    assert bad_sfd[0] in closed_fds
    assert changed == 1
    assert _mode(lab / "projects" / "a-bad" / "START-HERE.md") == 0o644
    assert _mode(lab / "projects" / "b-good" / "START-HERE.md") == 0o600


def test_tighten_lab_handles_projects_listdir_oserror_and_closes_pfd(tmp_path: Path, monkeypatch) -> None:
    lab = _seed_projects_lab(tmp_path)
    real_open = os.open
    real_listdir = os.listdir
    real_close = os.close
    projects_fd: list[int] = []
    closed_fds: list[int] = []

    def track_open(path, *args, **kwargs):
        fd = real_open(path, *args, **kwargs)
        if path == "projects" and kwargs.get("dir_fd") is not None:
            projects_fd.append(fd)
        return fd

    def fail_projects_listdir(path):
        if projects_fd and path == projects_fd[0]:
            raise PermissionError(errno.EACCES, "permission denied", "projects")
        return real_listdir(path)

    def track_close(fd: int) -> None:
        closed_fds.append(fd)
        real_close(fd)

    monkeypatch.setattr(os, "open", track_open)
    monkeypatch.setattr(os, "listdir", fail_projects_listdir)
    monkeypatch.setattr(os, "close", track_close)

    changed = labfs.tighten_lab(lab, (), ())

    assert changed == 0
    assert len(projects_fd) == 1
    assert projects_fd[0] in closed_fds
    assert _mode(lab / "projects" / "a-bad" / "START-HERE.md") == 0o644
    assert _mode(lab / "projects" / "b-good" / "START-HERE.md") == 0o644
