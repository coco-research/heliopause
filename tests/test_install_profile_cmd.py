"""INSTALL.md section 3 managed-machine profile command refuses to clobber existing files."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
_SECTION_HEADING = "## 3. Managed-machine profile (optional)"
_FENCE = re.compile(r"^```(?:bash|sh)\n(.*?)^```", re.M | re.S)


def _shells() -> list[str]:
    found = ["/bin/bash"]
    zsh = shutil.which("zsh")
    if zsh:
        found.append(zsh)
    return found


_SHELLS = _shells()


def _section_command() -> str:
    lines = (ROOT / "INSTALL.md").read_text(encoding="utf-8").splitlines(keepends=True)
    start = next((i + 1 for i, line in enumerate(lines) if line.strip() == _SECTION_HEADING), None)
    assert start is not None, f"INSTALL.md has no {_SECTION_HEADING!r} heading"
    end = next(
        (j for j in range(start, len(lines)) if re.match(r"#{1,6} ", lines[j])),
        len(lines),
    )
    body = "".join(lines[start:end])
    blocks = _FENCE.findall(body)
    assert len(blocks) == 1, f"expected 1 fenced shell block in section 3, found {len(blocks)}"
    return blocks[0]


def _run_in_home(shell: str, home: Path) -> subprocess.CompletedProcess[str]:
    env = {
        "HOME": str(home),
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
    }
    return subprocess.run(
        [shell, "-c", _section_command()],
        cwd=home,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


@pytest.mark.parametrize("shell", _SHELLS)
def test_install_profile_creates_file_in_empty_home(tmp_path: Path, shell: str) -> None:
    home = tmp_path / "home"
    home.mkdir()

    proc = _run_in_home(shell, home)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    atlas_json = home / "heliopause-lab" / "atlas.json"
    assert atlas_json.is_file() and not atlas_json.is_symlink()
    assert atlas_json.read_text(encoding="utf-8") == '{"profile": "work"}\n'


@pytest.mark.parametrize("shell", _SHELLS)
@pytest.mark.parametrize(
    "raw",
    [
        json.dumps(
            {
                "profile": "personal",
                "github": {"enabled": True, "org": "acme"},
                "owner": "ada",
                "lead": "Ada",
            },
            indent=2,
        )
        + "\n",
        "{broken json\n",
        "",
    ],
    ids=["three-keys", "broken-json", "empty-file"],
)
def test_install_profile_refuses_existing_file(tmp_path: Path, shell: str, raw: str) -> None:
    home = tmp_path / "home"
    lab = home / "heliopause-lab"
    lab.mkdir(parents=True)
    atlas_json = lab / "atlas.json"
    before = raw.encode("utf-8")
    atlas_json.write_bytes(before)

    proc = _run_in_home(shell, home)
    assert proc.returncode != 0, f"{shell} must refuse to overwrite existing atlas.json"
    assert atlas_json.read_bytes() == before


@pytest.mark.parametrize("shell", _SHELLS)
def test_install_profile_refuses_links(tmp_path: Path, shell: str) -> None:
    # Live symlink
    home1 = tmp_path / "home1"
    lab1 = home1 / "heliopause-lab"
    lab1.mkdir(parents=True)
    outside = tmp_path / "outside.json"
    outside_before = b'{"keep": true}\n'
    outside.write_bytes(outside_before)
    (lab1 / "atlas.json").symlink_to(outside)

    proc1 = _run_in_home(shell, home1)
    assert proc1.returncode != 0, f"{shell} must refuse live symlink"
    assert (lab1 / "atlas.json").is_symlink()
    assert outside.read_bytes() == outside_before

    # Dangling symlink
    home2 = tmp_path / "home2"
    lab2 = home2 / "heliopause-lab"
    lab2.mkdir(parents=True)
    missing = tmp_path / "never-create.json"
    (lab2 / "atlas.json").symlink_to(missing)

    proc2 = _run_in_home(shell, home2)
    assert proc2.returncode != 0, f"{shell} must refuse dangling symlink"
    assert (lab2 / "atlas.json").is_symlink()
    assert not missing.exists()
