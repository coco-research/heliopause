"""Heliopause: a local view of your agents."""

from __future__ import annotations

__version__ = "1.0.0"  # x-release-please-version

import sys

# WHY: macOS python3 caches compiled code in ~/Library/Caches/com.apple.python (sys.pycache_prefix).
# Heliopause promises no trace outside the lab, so nothing it imports after this line is cached.
sys.dont_write_bytecode = True

import shlex
from pathlib import Path

_SAFE_PATH_CHARS = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._/~+-")


def _via_launcher() -> bool:
    spec = getattr(sys.modules.get("__main__"), "__spec__", None)
    if spec is not None and (getattr(spec, "name", None) or "").startswith("heliopause"):
        return True
    orig = getattr(sys, "orig_argv", None) or []
    for i, arg in enumerate(orig):
        if arg == "-m" and i + 1 < len(orig):
            return orig[i + 1].split(".", 1)[0] == "heliopause"
    if len(orig) >= 2 and Path(orig[1]).name == "heliopause":
        return True
    return not orig and "heliopause" in sys.modules


def _clone_dir() -> str:
    absolute = Path(__file__).resolve().parents[1]
    try:
        relative = absolute.relative_to(Path.home().resolve())
    except (ValueError, RuntimeError):
        shown = str(absolute)
    else:
        shown = "~" if relative == Path(".") else "~/" + relative.as_posix()
    if any(char not in _SAFE_PATH_CHARS for char in shown):
        return shlex.quote(str(absolute))
    return shown


def plugin_install_cmd(host: str) -> str:
    """User-facing plugin install command for how this copy of Heliopause was started."""
    # ponytail: a pip `atlas` console script gets the clone form; add a console-script branch if pip becomes a documented install route.
    if _via_launcher():
        return f"heliopause plugin install --host {host}"
    return f"cd {_clone_dir()} && python3 -B -m atlas plugin install --host {host}"
