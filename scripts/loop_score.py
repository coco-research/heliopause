#!/usr/bin/env python3
"""Fenced spare-port S1-S4 scorer for Heliopause's own improvement loop."""

from __future__ import annotations

import argparse
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

ROOT = Path(__file__).resolve().parents[1]
_EXT_ASSET_RE = re.compile(r"""(?:src|href)\s*=\s*["']https?://""", re.IGNORECASE)


def _is_under_temp(path: Path) -> bool:
    resolved = path.resolve()
    roots = [Path(tempfile.gettempdir()).resolve(), Path("/tmp").resolve()]
    return any(resolved == base or base in resolved.parents for base in roots)


def _pick_spare_port() -> int:
    for _ in range(10):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", 0))
            port = int(sock.getsockname()[1])
        if port != 4300:
            return port
    raise RuntimeError("could not allocate spare port")


def _http_get(port: int, path: str) -> Tuple[int, str]:
    opener = build_opener(ProxyHandler({}))
    req = Request(f"http://127.0.0.1:{port}{path}")
    try:
        with opener.open(req, timeout=4) as res:
            return int(res.status), res.read().decode("utf-8", "replace")
    except HTTPError as err:
        return int(err.code), err.read().decode("utf-8", "replace")


def _wait_ready(port: int, deadline: float) -> bool:
    while time.monotonic() < deadline:
        try:
            code, _body = _http_get(port, "/api/state")
            if code == 200:
                return True
        except OSError:
            time.sleep(0.05)
    return False


def _run_cmd(env: Dict[str, str], *args: str, timeout: float = 20.0) -> int:
    proc = subprocess.run(
        [sys.executable, "-B", "-m", "atlas", *args],
        cwd=str(ROOT), env=env, capture_output=True, text=True, timeout=timeout,
    )
    return proc.returncode


def _check_s4_static() -> int:
    violations = 0
    static_dir = ROOT / "atlas" / "static"
    for suffix in ("*.html", "*.css", "*.js"):
        for item in sorted(static_dir.rglob(suffix)):
            text = item.read_text(encoding="utf-8", errors="replace")
            violations += len(_EXT_ASSET_RE.findall(text))
    app_html = (static_dir / "app.html").read_text(encoding="utf-8", errors="replace")
    if "aria-" not in app_html and "role=" not in app_html:
        violations += 1
    return violations


def _run_held_out_fixtures(port: int, held_out: Optional[Path]) -> Tuple[int, int]:
    if held_out is None or not held_out.is_dir():
        return 0, 0
    passed, total = 0, 0
    for item in sorted(held_out.glob("*.json")):
        data = json.loads(item.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or "path" not in data:
            continue
        total += 1
        code, _body = _http_get(port, str(data["path"]))
        if code == int(data.get("expected_status", 200)):
            passed += 1
    return passed, total


def measure(fenced_home: Path, port: int, held_out: Optional[Path]) -> Dict[str, object]:
    lab = fenced_home / "heliopause-lab"
    env = {
        **os.environ,
        "HOME": str(fenced_home),
        "PYTHONDONTWRITEBYTECODE": "1",
        "NO_PROXY": "127.0.0.1,localhost",
        "no_proxy": "127.0.0.1,localhost",
    }
    for key in ("ATLAS_LAB", "HELIOPAUSE_LAB", "ATLAS_URL", "ATLAS_TOKEN_FILE"):
        env.pop(key, None)

    errors = 0
    if _run_cmd(env, "init", "--yes", "--dir", str(lab)) != 0:
        errors += 1

    log_path = fenced_home / "server.log"
    with open(log_path, "w", encoding="utf-8") as log_fh:
        proc = subprocess.Popen(
            [sys.executable, "-B", "-m", "atlas", "--lab", str(lab), "--port", str(port), "--no-ring"],
            cwd=str(ROOT), env=env, stdout=log_fh, stderr=subprocess.STDOUT,
        )
    try:
        ready = _wait_ready(port, time.monotonic() + 12.0)
        endpoints = ["/", "/api/state", "/api/today", "/api/roles", "/api/hooks", "/api/messages"]
        s1_pass = 0
        if ready:
            for ep in endpoints:
                code, body = _http_get(port, ep)
                if code == 200 and body.strip():
                    s1_pass += 1
                else:
                    errors += 1
        else:
            errors += 1

        ho_pass, ho_total = _run_held_out_fixtures(port, held_out) if ready else (0, 0)
        s1_pass += ho_pass
        s1_total = len(endpoints) + ho_total

        truth_cmds = [
            ("doctor", "--lab", str(lab), "--port", str(port)),
            ("hooks-list", "--lab", str(lab)),
            ("--version",),
        ]
        s3_pass = 0
        for cmd in truth_cmds:
            rc = _run_cmd(env, *cmd)
            if rc == 0:
                s3_pass += 1
            else:
                errors += 1
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)

    if log_path.is_file() and "Traceback (most recent call last):" in log_path.read_text(encoding="utf-8", errors="replace"):
        errors += 1

    s1 = round(s1_pass / max(1, s1_total), 4)
    s3 = round(s3_pass / len(truth_cmds), 4)
    s4 = _check_s4_static()
    composite = round(max(0.0, (s1 * 50.0) + (s3 * 50.0) - (errors * 10.0) - (s4 * 5.0)), 2)
    return {"port": port, "s1": s1, "s2": errors, "s3": s3, "s4": s4, "score": composite}


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Measure fenced S1-S4 Heliopause loop score.")
    parser.add_argument("--port", type=int, default=0, help="spare loopback port (0 = auto; 4300 refused)")
    parser.add_argument("--held-out", default=None, help="optional fixture held-out directory")
    args = parser.parse_args(argv)
    if args.port == 4300:
        print("loop_score: refusing port 4300", file=sys.stderr)
        return 2
    env_home = os.environ.get("HOME", "")
    port = args.port or _pick_spare_port()
    held_out = Path(args.held_out).resolve() if args.held_out else None
    if env_home and _is_under_temp(Path(env_home)):
        with tempfile.TemporaryDirectory(dir=env_home, prefix="hp-score-") as tmp:
            result = measure(Path(tmp), port, held_out)
    else:
        with tempfile.TemporaryDirectory(prefix="hp-score-") as tmp:
            result = measure(Path(tmp), port, held_out)
    print(json.dumps(result, sort_keys=True))
    print(f"score: {result['score']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
