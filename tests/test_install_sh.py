"""Tests for root install.sh in a fenced HOME and TMPDIR."""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

from atlas import __version__

REPO = Path(__file__).resolve().parent.parent
INSTALLER = REPO / "install.sh"
TAG = "v1.0.0"


def _clean_env(home: Path, tmp_dir: Path, path_env: str | None = None) -> dict[str, str]:
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("ATLAS_", "HELIOPAUSE_", "GIT_")) and k != "PYTHONPATH"
    }
    env["HOME"] = str(home)
    env["TMPDIR"] = str(tmp_dir)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    env["GIT_CONFIG_GLOBAL"] = os.devnull
    if path_env is not None:
        env["PATH"] = path_env
    return env


def _local_origin(tmp_path: Path, env: dict[str, str]) -> Path:
    origin = tmp_path / "origin"
    origin.mkdir()
    ignore = shutil.ignore_patterns("__pycache__", "*.pyc")
    shutil.copytree(REPO / "atlas", origin / "atlas", ignore=ignore)
    shutil.copytree(REPO / "heliopause", origin / "heliopause", ignore=ignore)
    for cmd in (
        ["git", "init", "-q"],
        ["git", "add", "."],
        ["git", "-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-q", "-m", "init"],
        ["git", "tag", TAG],
    ):
        subprocess.run(cmd, cwd=origin, env=env, check=True, capture_output=True, text=True, timeout=30)
    return origin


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


def test_install_happy_path_and_idempotent(tmp_path: Path) -> None:
    home = tmp_path / "home"
    tmp_dir = tmp_path / "tmp"
    home.mkdir()
    tmp_dir.mkdir()
    base_path = os.environ.get("PATH", "/usr/bin:/bin")
    env = _clean_env(home, tmp_dir, path_env=base_path)
    origin = _local_origin(tmp_path, env)

    first = subprocess.run(
        ["sh", str(INSTALLER), "--from", str(origin)],
        cwd=tmp_path, env=env, capture_output=True, text=True, timeout=60,
    )
    assert first.returncode == 0, first.stderr + first.stdout
    assert f"Cloning {TAG} into ~/.local/share/heliopause/{TAG} ok" in first.stdout
    assert "Wrote ~/.local/bin/heliopause and ~/.local/bin/atlas" in first.stdout
    assert "Installed. Nothing else on this machine was changed." in first.stdout
    assert "on this Mac" not in first.stdout
    assert "Next: heliopause up" in first.stdout
    assert '~/.local/bin is not on your PATH. Add it with:  export PATH="$HOME/.local/bin:$PATH"' in first.stdout
    combined = first.stdout + first.stderr
    assert "detached HEAD" not in combined
    assert "Note: switching to" not in combined

    # Nothing outside $HOME/.local was created.
    assert [p.name for p in home.iterdir()] == [".local"]

    for name in ("heliopause", "atlas"):
        launcher = home / ".local" / "bin" / name
        assert launcher.is_file() and os.access(launcher, os.X_OK)
        lines = launcher.read_text(encoding="utf-8").splitlines()
        assert len(lines) == 3 and lines[0] == "#!/bin/sh" and lines[1] == "# heliopause-launcher"
        for flag in ("--version", "-V"):
            got = subprocess.run(
                [str(launcher), flag],
                cwd=tmp_path, env=env, capture_output=True, text=True, timeout=30,
            )
            assert got.returncode == 0, got.stderr
            assert got.stdout == f"{__version__}\n" and got.stderr == ""

    before = _snap(home)
    mtimes_before = {
        name: (home / ".local" / "bin" / name).stat().st_mtime_ns for name in ("heliopause", "atlas")
    }
    second = subprocess.run(
        ["sh", str(INSTALLER), "--from", str(origin)],
        cwd=tmp_path, env=env, capture_output=True, text=True, timeout=60,
    )
    assert second.returncode == 0, second.stderr + second.stdout
    assert f"Already have {TAG} in ~/.local/share/heliopause/{TAG} ok" in second.stdout
    assert _snap(home) == before
    mtimes_after = {
        name: (home / ".local" / "bin" / name).stat().st_mtime_ns for name in ("heliopause", "atlas")
    }
    assert mtimes_after == mtimes_before


@pytest.mark.parametrize(
    "tool, script",
    [
        ("python3", "#!/bin/sh\nexit 1\n"),
        ("git", "#!/bin/sh\necho 'xcode-select: note: no developer tools were found' >&2\nexit 1\n"),
    ],
)
def test_install_refuses_clt_stub_and_writes_nothing(tmp_path: Path, tool: str, script: str) -> None:
    home = tmp_path / "home"
    tmp_dir = tmp_path / "tmp"
    stub_bin = tmp_path / "stub_bin"
    home.mkdir()
    tmp_dir.mkdir()
    stub_bin.mkdir()
    stub = stub_bin / tool
    stub.write_text(script, encoding="utf-8")
    stub.chmod(0o755)
    env = _clean_env(home, tmp_dir, path_env=f"{stub_bin}:{os.environ.get('PATH', '/usr/bin:/bin')}")

    res = subprocess.run(
        ["sh", str(INSTALLER), "--from", str(tmp_path / "unused")],
        cwd=tmp_path, env=env, capture_output=True, text=True, timeout=30,
    )
    assert res.returncode == 1
    expected = (
        f"Checking {tool} ... not found. Run xcode-select --install, "
        "wait for it to finish, then run the same command again. Nothing was installed."
    )
    assert expected in res.stderr
    assert list(home.iterdir()) == []


@pytest.mark.parametrize("name", ["heliopause", "atlas"])
def test_install_refuses_foreign_launcher_without_changing_it(tmp_path: Path, name: str) -> None:
    home = tmp_path / "home"
    tmp_dir = tmp_path / "tmp"
    bin_dir = home / ".local" / "bin"
    bin_dir.mkdir(parents=True)
    tmp_dir.mkdir()
    foreign = bin_dir / name
    payload = b"#!/bin/sh\necho foreign-binary\n"
    foreign.write_bytes(payload)
    foreign.chmod(0o755)

    env = _clean_env(home, tmp_dir)
    origin = _local_origin(tmp_path, env)
    res = subprocess.run(
        ["sh", str(INSTALLER), "--from", str(origin)],
        cwd=tmp_path, env=env, capture_output=True, text=True, timeout=30,
    )
    assert res.returncode == 1
    assert f"{foreign} exists and isn't ours; nothing changed." in res.stderr
    assert foreign.read_bytes() == payload
    assert not (home / ".local" / "share").exists()


def test_install_help_writes_nothing(tmp_path: Path) -> None:
    home = tmp_path / "home"
    tmp_dir = tmp_path / "tmp"
    home.mkdir()
    tmp_dir.mkdir()
    env = _clean_env(home, tmp_dir)
    res = subprocess.run(
        ["sh", str(INSTALLER), "--help"],
        cwd=tmp_path, env=env, capture_output=True, text=True, timeout=30,
    )
    assert res.returncode == 0
    assert "Usage:" in res.stdout
    assert list(home.iterdir()) == []


@pytest.mark.parametrize("name", ["heliopause", "atlas"])
def test_install_refuses_symlinked_launcher_pointing_outside(tmp_path: Path, name: str) -> None:
    home = tmp_path / "home"
    tmp_dir = tmp_path / "tmp"
    bin_dir = home / ".local" / "bin"
    bin_dir.mkdir(parents=True)
    tmp_dir.mkdir()
    outside = tmp_path / "outside-target"
    # Include the launcher marker so a broken check that follows symlinks would overwrite it.
    payload = b"#!/bin/sh\n# heliopause-launcher\n# outside-sentinel\n"
    outside.write_bytes(payload)
    outside.chmod(0o755)
    link = bin_dir / name
    link.symlink_to(outside)

    env = _clean_env(home, tmp_dir)
    origin = _local_origin(tmp_path, env)
    res = subprocess.run(
        ["sh", str(INSTALLER), "--from", str(origin)],
        cwd=tmp_path, env=env, capture_output=True, text=True, timeout=30,
    )
    assert res.returncode == 1
    assert f"{link} exists and isn't ours; nothing changed." in res.stderr
    assert outside.read_bytes() == payload
    assert link.is_symlink() and os.readlink(link) == str(outside)
    assert not (home / ".local" / "share").exists()


def test_install_refuses_symlinked_dest_and_writes_nothing(tmp_path: Path) -> None:
    home = tmp_path / "home"
    tmp_dir = tmp_path / "tmp"
    share_dir = home / ".local" / "share" / "heliopause"
    share_dir.mkdir(parents=True)
    tmp_dir.mkdir()
    env = _clean_env(home, tmp_dir)
    origin = _local_origin(tmp_path, env)
    dest = share_dir / TAG
    # Point DEST at a real v1.0.0 repo so a broken check that follows symlinks would succeed.
    dest.symlink_to(origin)

    res = subprocess.run(
        ["sh", str(INSTALLER), "--from", str(origin)],
        cwd=tmp_path, env=env, capture_output=True, text=True, timeout=30,
    )
    assert res.returncode == 1
    assert f"{dest} exists and isn't ours; nothing changed." in res.stderr
    assert dest.is_symlink() and os.readlink(dest) == str(origin)
    assert not (home / ".local" / "bin").exists()


def test_install_refuses_dest_at_other_tag(tmp_path: Path) -> None:
    home = tmp_path / "home"
    tmp_dir = tmp_path / "tmp"
    dest = home / ".local" / "share" / "heliopause" / TAG
    dest.mkdir(parents=True)
    tmp_dir.mkdir()
    env = _clean_env(home, tmp_dir)
    sentinel = dest / "keep.txt"
    sentinel_bytes = b"existing-tag-checkout\n"
    sentinel.write_bytes(sentinel_bytes)
    for cmd in (
        ["git", "init", "-q"],
        ["git", "add", "."],
        ["git", "-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-q", "-m", "old"],
        ["git", "tag", "v0.9.0"],
    ):
        subprocess.run(cmd, cwd=dest, env=env, check=True, capture_output=True, text=True, timeout=30)

    origin = _local_origin(tmp_path, env)
    res = subprocess.run(
        ["sh", str(INSTALLER), "--from", str(origin)],
        cwd=tmp_path, env=env, capture_output=True, text=True, timeout=30,
    )
    assert res.returncode == 1
    assert "is not v1.0.0" in res.stderr
    assert sentinel.read_bytes() == sentinel_bytes
    assert not (home / ".local" / "bin").exists()


@pytest.mark.parametrize("flag", ["--prefix", "--bin", "--from"])
def test_install_refuses_newline_in_path_args(tmp_path: Path, flag: str) -> None:
    home = tmp_path / "home"
    tmp_dir = tmp_path / "tmp"
    home.mkdir()
    tmp_dir.mkdir()
    env = _clean_env(home, tmp_dir)
    bad_arg = f"{tmp_path}/bad\ninjected"

    res = subprocess.run(
        ["sh", str(INSTALLER), flag, bad_arg],
        cwd=tmp_path, env=env, capture_output=True, text=True, timeout=30,
    )
    assert res.returncode == 2
    assert "newline" in res.stderr.lower()
    assert list(home.iterdir()) == []


def test_install_rejects_upload_pack_option_injection_in_from(tmp_path: Path) -> None:
    home = tmp_path / "home"
    tmp_dir = tmp_path / "tmp"
    home.mkdir()
    tmp_dir.mkdir()
    env = _clean_env(home, tmp_dir)
    marker = tmp_path / "x"
    payload = f"--upload-pack=touch {marker}"

    res = subprocess.run(
        ["sh", str(INSTALLER), "--from", payload],
        cwd=tmp_path, env=env, capture_output=True, text=True, timeout=30,
    )
    assert res.returncode != 0
    assert not marker.exists()
    # Confirms `--` passed --upload-pack=... as the repository positional arg, not a git option.
    assert "--upload-pack=" in res.stderr
    assert not (home / ".local" / "bin").exists()


@pytest.mark.parametrize(
    "stub_body, expected_xy",
    [
        ("printf '3.8.18\\n'\n", "3.8"),
        ("printf 'warning: sitecustomize\\n' >&2\nprintf '3.8.18\\n'\n", "3.8"),
        ("printf '2.7.18\\n'\n", "2.7"),
    ],
)
def test_install_refuses_old_python3_with_version_message(
    tmp_path: Path, stub_body: str, expected_xy: str
) -> None:
    home = tmp_path / "home"
    tmp_dir = tmp_path / "tmp"
    stub_bin = tmp_path / "stub_bin"
    home.mkdir()
    tmp_dir.mkdir()
    stub_bin.mkdir()
    stub = stub_bin / "python3"
    stub.write_text(f"#!/bin/sh\n{stub_body}", encoding="utf-8")
    stub.chmod(0o755)
    env = _clean_env(home, tmp_dir, path_env=f"{stub_bin}:{os.environ.get('PATH', '/usr/bin:/bin')}")

    res = subprocess.run(
        ["sh", str(INSTALLER), "--from", str(tmp_path / "unused")],
        cwd=tmp_path, env=env, capture_output=True, text=True, timeout=30,
    )
    assert res.returncode == 1
    assert f"python3 {expected_xy} found; Heliopause needs 3.9 or newer." in res.stderr
    assert "xcode-select" not in res.stderr
    assert list(home.iterdir()) == []
