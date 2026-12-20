"""Loop configuration, held-out sealing, and score execution (.heliopause/loop.json)."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import shlex
import signal
import subprocess
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from atlas import labfs

CONFIG_REL = ".heliopause/loop.json"
_TEMPLATES = ("pytest", "shell", "grep")
_FORBIDDEN_HELD_OUT_CHARS = frozenset("*?[]!#\\")
_NUMBER_RE = re.compile(r"(?<![A-Za-z0-9_.])[-+]?\d+(?:\.\d+)?(?![A-Za-z0-9_.])")
_PYTEST_SUMMARY_RE = re.compile(r"\bin\s+\d+(?:\.\d+)?s(?:\s+\(\d+:\d{2}:\d{2}\))?$")
_PYTEST_PASSED_RE = re.compile(r"(?<![A-Za-z0-9_.])(\d+)\s+passed\b")
_PYTEST_FAILED_RE = re.compile(r"(?<![A-Za-z0-9_.])(\d+)\s+(?:failed|errors?)\b")


def _render_template(template: str, held_out: str) -> str:
    if template == "pytest":
        return f"pytest -q {shlex.quote(held_out)} || [ $? -eq 1 ]"
    if template == "shell":
        return f"sh {shlex.quote(f'{held_out}/score.sh')}"
    if template == "grep":
        return f"grep -c '^PASS' {shlex.quote(f'{held_out}/results.txt')} || [ $? -eq 1 ]"
    raise ValueError(f"unknown template: {template}")


def minutes_per_turn(cfg: Dict[str, object]) -> float:
    budget = cfg.get("budget")
    raw = budget.get("minutes_per_turn", 15) if isinstance(budget, dict) else 15
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return 15.0
    val = float(raw)
    return val if math.isfinite(val) and val > 0 else 15.0


def _norm_held_out(raw: object) -> str:
    if not isinstance(raw, str):
        raise ValueError("held-out path must be a non-empty relative directory inside the repo")
    cleaned = raw.strip()
    if not cleaned or cleaned.startswith("/") or os.path.isabs(cleaned):
        raise ValueError(f"invalid held-out path: {raw!r} (must be a relative directory inside the repo)")
    bad = sorted(ch for ch in _FORBIDDEN_HELD_OUT_CHARS if ch in cleaned)
    if bad:
        raise ValueError(
            f"invalid held-out path: {raw!r} (must not contain sparse-checkout or glob characters: {' '.join(bad)})"
        )
    trimmed = cleaned.rstrip("/")
    if not trimmed:
        raise ValueError(f"invalid held-out path: {raw!r} (must be a relative directory inside the repo)")
    try:
        parts = labfs.parts_of(trimmed)
    except labfs.Refused as err:
        raise ValueError(f"invalid held-out path: {raw!r} ({err.why})") from err
    if not parts:
        raise ValueError(f"invalid held-out path: {raw!r} (must be a relative directory inside the repo)")
    return "/".join(parts)


def validate_held_out(repo: Path, raw: object) -> str:
    norm = _norm_held_out(raw)
    real_repo = labfs.real_root(repo)
    cur = Path(real_repo)
    for part in norm.split("/"):
        cur = cur / part
        if cur.is_symlink():
            raise ValueError(f"held-out path contains symlink: {norm}")
    if not cur.is_dir():
        raise ValueError(f"held-out folder not found inside repo: {norm}")
    real_target = os.path.realpath(os.fspath(cur))
    if os.path.commonpath([real_repo, real_target]) != real_repo or real_target == real_repo:
        raise ValueError(f"held-out path must stay inside the repo: {norm}")
    return norm


def compute_seal(repo: Path, held_out: object) -> Dict[str, str]:
    """Return sorted {posix_rel: sha256_hex} for every regular file under repo/held_out."""
    norm = validate_held_out(repo, held_out)
    target = repo / norm
    if target.is_symlink() or not target.is_dir():
        raise FileNotFoundError(f"held-out folder not found: {norm}")
    digests: Dict[str, str] = {}
    for root, dirs, files in os.walk(target, followlinks=False):
        dirs[:] = sorted(d for d in dirs if d != "__pycache__")
        for d in dirs:
            if os.path.islink(os.path.join(root, d)):
                raise labfs.Refused(os.path.join(root, d), "symlink inside held-out folder")
        for fname in sorted(files):
            if fname.endswith(".pyc") or fname == ".DS_Store":
                continue
            rel = (Path(root) / fname).relative_to(repo).as_posix()
            data = labfs.read(repo, rel)
            if data is None:
                raise FileNotFoundError(f"missing held-out file: {rel}")
            digests[rel] = hashlib.sha256(data).hexdigest()
    return dict(sorted(digests.items()))


def load_config(repo: Path) -> Dict[str, object]:
    raw = labfs.read(repo, CONFIG_REL)
    if raw is None:
        raise FileNotFoundError(f"missing {CONFIG_REL}; run heliopause init first")
    data = json.loads(raw.decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"invalid {CONFIG_REL}")
    return data


def save_config(repo: Path, cfg: Dict[str, object]) -> None:
    labfs.write(repo, CONFIG_REL, (json.dumps(cfg, indent=2, sort_keys=True) + "\n").encode("utf-8"), 0o644)


def verify_seal(repo: Path, cfg: Dict[str, object]) -> Tuple[bool, List[str]]:
    held_out, seal = cfg.get("held_out"), cfg.get("seal")
    if not isinstance(held_out, str) or not held_out:
        return False, ["missing held_out path in loop.json"]
    if not isinstance(seal, dict) or not isinstance(seal.get("files"), dict) or not seal["files"]:
        return False, ["missing or empty seal in loop.json; run heliopause loop seal"]
    expected: Dict[str, str] = seal["files"]
    try:
        actual = compute_seal(repo, held_out)
    except (OSError, ValueError) as err:
        return False, [str(err)]
    diffs = [
        f"removed: {p}" if p not in actual else (f"added: {p}" if p not in expected else f"changed: {p}")
        for p in sorted(set(expected) | set(actual))
        if expected.get(p) != actual.get(p)
    ]
    return not diffs, diffs


def _parse_pytest_passed(output: str) -> Optional[float]:
    # ponytail: ceiling = candidate code runs inside the pytest process, so a hostile candidate can
    # still print a fake summary after the real one (the seal protects the test files, not the runner);
    # upgrade path = run candidate code in a separate process or read a pytest report from a private fd.
    summary: Optional[str] = None
    for raw_line in reversed(output.splitlines()):
        candidate = raw_line.strip().strip("=").strip()
        if not candidate:
            continue
        if _PYTEST_SUMMARY_RE.search(candidate):
            summary = candidate
            break
    if summary is None:
        return None
    passed = _PYTEST_PASSED_RE.search(summary)
    if passed:
        return float(passed.group(1))
    if _PYTEST_FAILED_RE.search(summary):
        return 0.0
    return None


def parse_score(output: str, mode: Optional[str] = None) -> Optional[float]:
    if mode == "pytest-passed":
        return _parse_pytest_passed(output)
    matches = _NUMBER_RE.findall(output)
    return float(matches[-1]) if matches else None


def _stderr_tail(text: str, limit: int = 8) -> str:
    return "\n".join([line for line in text.splitlines() if line.strip()][-limit:])


def run_score(
    repo: Path,
    cfg: Dict[str, object],
    *,
    timeout_s: Optional[float] = None,
    extra_env: Optional[Dict[str, str]] = None,
) -> Tuple[int, Optional[float], str, str]:
    cmd = cfg.get("score_cmd")
    if not isinstance(cmd, str) or not cmd.strip():
        return 2, None, "", "missing score_cmd in loop.json"
    if timeout_s is None:
        timeout_s = max(10.0, minutes_per_turn(cfg) * 60.0)
    env = os.environ.copy()
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    if extra_env:
        env.update(extra_env)
    proc = subprocess.Popen(
        ["/bin/sh", "-c", cmd],
        cwd=str(repo),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        start_new_session=True,
    )
    try:
        out, err = proc.communicate(timeout=timeout_s)
    except subprocess.TimeoutExpired as exc:
        out_raw = exc.stdout
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except OSError:
            pass
        try:
            out_raw, _ = proc.communicate(timeout=1.0)
        except subprocess.TimeoutExpired as term_exc:
            if term_exc.stdout:
                out_raw = term_exc.stdout
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                pass
            try:
                out_raw, _ = proc.communicate(timeout=5.0)
            except subprocess.TimeoutExpired as kill_exc:
                if kill_exc.stdout:
                    out_raw = kill_exc.stdout
                for stream in (proc.stdout, proc.stderr):
                    if stream is not None:
                        try:
                            stream.close()
                        except OSError:
                            pass
                proc.poll()
        if out_raw is None:
            out_raw = exc.stdout
        out_text = out_raw.decode("utf-8", errors="replace") if isinstance(out_raw, bytes) else (out_raw or "")
        return 124, None, out_text, f"score command timed out after {timeout_s:g}s"
    parse_mode = cfg.get("score_parse")
    mode = parse_mode if isinstance(parse_mode, str) else None
    return proc.returncode, (parse_score(out, mode=mode) if proc.returncode == 0 else None), out, err


def run_init(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="heliopause loop init",
        description="Configure a repo improvement loop (higher-is-better score).",
    )
    parser.add_argument("--repo", default=".")
    parser.add_argument("--score-cmd", default=None, help="shell command that prints a higher-is-better score")
    parser.add_argument("--template", choices=_TEMPLATES, default=None)
    parser.add_argument("--held-out", required=True)
    parser.add_argument("--turns-per-day", type=int, default=1)
    parser.add_argument("--minutes-per-turn", type=int, default=15)
    parser.add_argument("--agent", choices=("claude", "cursor"), default="claude")
    args = parser.parse_args(argv)
    repo = Path(args.repo).expanduser().resolve()
    try:
        held_out = validate_held_out(repo, args.held_out)
    except (OSError, ValueError) as err:
        print(f"heliopause loop init: {err}", file=sys.stderr)
        return 1
    score_cmd = args.score_cmd or (_render_template(args.template, held_out) if args.template else None)
    if not score_cmd:
        print("heliopause loop init: pass --score-cmd or --template", file=sys.stderr)
        return 2
    try:
        files = compute_seal(repo, held_out)
    except (OSError, ValueError) as err:
        print(f"heliopause loop init: {err}", file=sys.stderr)
        return 1
    if not files:
        print(f"heliopause loop init: held-out folder {held_out} has no files to seal", file=sys.stderr)
        return 1
    cfg: Dict[str, object] = {
        "v": 1, "score_cmd": score_cmd, "held_out": held_out,
        "budget": {"turns_per_day": args.turns_per_day, "minutes_per_turn": args.minutes_per_turn},
        "agent": args.agent, "seal": {"algo": "sha256", "files": files},
    }
    if not args.score_cmd and args.template == "pytest":
        cfg["score_parse"] = "pytest-passed"
    save_config(repo, cfg)
    rc, score, _out, err = run_score(repo, cfg)
    tail = _stderr_tail(err)
    if rc != 0 or score is None:
        msg = f"score command failed (exit {rc})" if rc != 0 else "score command printed no number"
        print(f"heliopause loop init: {msg}", file=sys.stderr)
        if tail:
            print(tail, file=sys.stderr)
        return rc if rc != 0 else 1
    cfg["last_score"] = score
    save_config(repo, cfg)
    print(f"Configured {CONFIG_REL} ({len(files)} held-out files sealed); score: {score:g}")
    return 0


def run_seal(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="heliopause loop seal", description="Re-seal the held-out folder.")
    parser.add_argument("--repo", default=".")
    args = parser.parse_args(argv)
    repo = Path(args.repo).expanduser().resolve()
    try:
        cfg = load_config(repo)
        held_out = validate_held_out(repo, cfg.get("held_out"))
        files = compute_seal(repo, held_out)
    except (OSError, ValueError) as err:
        print(f"heliopause loop seal: {err}", file=sys.stderr)
        return 1
    if not files:
        print(f"heliopause loop seal: held-out folder {held_out} has no files", file=sys.stderr)
        return 1
    cfg["seal"] = {"algo": "sha256", "files": files}
    save_config(repo, cfg)
    print(f"Sealed {len(files)} files in {held_out}")
    return 0


def run_score_cmd(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="heliopause loop score", description="Verify seal and run score command.")
    parser.add_argument("--repo", default=".")
    parser.add_argument("--json", action="store_true", dest="as_json")
    args = parser.parse_args(argv)
    repo = Path(args.repo).expanduser().resolve()
    try:
        cfg = load_config(repo)
    except (OSError, ValueError) as err:
        print(f"heliopause loop score: {err}", file=sys.stderr)
        return 1
    ok, diffs = verify_seal(repo, cfg)
    if not ok:
        print("heliopause loop score: broken held-out seal; run heliopause loop seal:", file=sys.stderr)
        for line in diffs:
            print(f"  {line}", file=sys.stderr)
        return 2
    rc, score, _out, err = run_score(repo, cfg)
    if rc != 0 or score is None:
        tail = _stderr_tail(err)
        msg = f"command failed (exit {rc})" if rc != 0 else "command printed no number"
        print(f"heliopause loop score: {msg}", file=sys.stderr)
        if tail:
            print(tail, file=sys.stderr)
        return rc if rc != 0 else 1
    print(json.dumps({"score": score, "seal_ok": True, "exit_code": rc}) if args.as_json else f"{score:g}")
    return 0


def run_cli(argv: Optional[List[str]] = None) -> int:
    args = list(argv or [])

    def _run_found(rest: Optional[List[str]] = None) -> int:
        from atlas import found

        return found.run_found(rest)

    def _run_turn(rest: Optional[List[str]] = None) -> int:
        from atlas import turn

        return turn.run_turn(rest)

    cmds = {
        "init": run_init,
        "seal": run_seal,
        "score": run_score_cmd,
        "found": _run_found,
        "turn": _run_turn,
    }
    if not args or args[0] in ("-h", "--help"):
        print("heliopause loop subcommands: " + ", ".join(cmds))
        return 0
    fn = cmds.get(args[0])
    if fn is None:
        print(f"heliopause loop: unknown subcommand {args[0]!r} (expected: {', '.join(cmds)})", file=sys.stderr)
        return 2
    return fn(args[1:])
