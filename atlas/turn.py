"""Improvement loop turn runner: measure, isolate worktree, run harness, keep or drop."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from atlas import found, labfs, loop

_PKG_ROOT = Path(__file__).resolve().parents[1]
TURNS_REL = ".heliopause/turns.jsonl"
RSI_OFF_REL = ".heliopause/RSI.OFF"
_EXIT_OUTCOME = {0: "ok", 75: "busy", 77: "not_signed_in", 124: "timeout", 127: "harness_missing"}


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _git(cwd: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", "-C", str(cwd), *args], check=check, capture_output=True, text=True)


def _branch_exists(repo: Path, branch: str) -> bool:
    return _git(repo, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}", check=False).returncode == 0


def _is_heliopause_path(path: str) -> bool:
    cleaned = path.strip('"')
    return cleaned == ".heliopause" or cleaned.startswith(".heliopause/")


def _dirty_tracked_files(repo: Path) -> List[str]:
    res = _git(repo, "status", "--porcelain", "--untracked-files=no", check=False)
    if res.returncode != 0:
        return []
    dirty: List[str] = []
    for line in res.stdout.splitlines():
        if len(line) < 4:
            continue
        entry = line[3:]
        if " -> " in entry:
            old_path, new_path = entry.split(" -> ", 1)
            if _is_heliopause_path(old_path) and _is_heliopause_path(new_path):
                continue
            dirty.append(new_path.strip('"'))
            continue
        if _is_heliopause_path(entry):
            continue
        dirty.append(entry.strip('"'))
    return dirty


def _next_turn_number(repo: Path) -> int:
    raw = labfs.read(repo, TURNS_REL)
    if not raw:
        n = 1
    else:
        lines = [line for line in raw.decode("utf-8").splitlines() if line.strip()]
        n = len(lines) + 1
    while _branch_exists(repo, f"heliopause/turn-{n}"):
        n += 1
    return n


def _append_turn(repo: Path, record: Dict[str, object]) -> None:
    labfs.append(repo, TURNS_REL, (json.dumps(record, sort_keys=True) + "\n").encode("utf-8"), 0o644)


def _last_kept_score(repo: Path, cfg: Dict[str, object]) -> Optional[float]:
    raw = labfs.read(repo, TURNS_REL)
    if raw:
        for line in reversed(raw.decode("utf-8").splitlines()):
            text = line.strip()
            if not text:
                continue
            try:
                row = json.loads(text)
            except ValueError:
                continue
            if isinstance(row, dict) and row.get("decision") == "kept":
                val = row.get("after")
                if not isinstance(val, bool) and isinstance(val, (int, float)):
                    return float(val)
    prev = cfg.get("last_score")
    if not isinstance(prev, bool) and isinstance(prev, (int, float)):
        return float(prev)
    return None


def _measure_baseline(repo: Path, cfg: Dict[str, object]) -> Tuple[int, Optional[float], List[Dict[str, object]]]:
    steps: List[Dict[str, object]] = []
    rc1, s1, _out1, _err1 = loop.run_score(repo, cfg)
    steps.append({"step": "measure", "run": 1, "score": s1, "exit_code": rc1})
    prev = _last_kept_score(repo, cfg)
    flaky = rc1 != 0 or s1 is None or (prev is not None and s1 != prev)
    if flaky:
        rc2, s2, _out2, _err2 = loop.run_score(repo, cfg)
        steps.append({"step": "rescore", "run": 2, "of": 2, "score": s2, "exit_code": rc2})
        return rc2, s2, steps
    return rc1, s1, steps


def _make_worktree(repo: Path, branch: str, held_out: str) -> Path:
    # ponytail: if the held-out files are committed, the agent can still read them through
    # git objects (`git show HEAD:<path>`). Upgrade path: keep held-out untracked and sealed
    # by hash only.
    wt = Path(tempfile.mkdtemp(prefix="heliopause-turn-")).resolve()
    branch_created = False
    try:
        _git(repo, "config", "extensions.worktreeConfig", "true")
        _git(repo, "worktree", "add", "--no-checkout", "-b", branch, str(wt), "HEAD")
        branch_created = True
        _git(wt, "sparse-checkout", "init", "--no-cone")
        _git(wt, "sparse-checkout", "set", "--no-cone", "/*", f"!/{held_out}/", f"!/{held_out}")
        _git(wt, "checkout", "HEAD")
    except Exception:
        _cleanup_worktree(repo, wt, branch, delete_branch=branch_created)
        raise
    return wt


def _cleanup_worktree(repo: Path, wt: Path, branch: str, *, delete_branch: bool) -> None:
    _git(repo, "worktree", "remove", "--force", str(wt), check=False)
    _git(repo, "worktree", "prune", check=False)
    labfs.rmdir(wt.parent, wt.name)
    if delete_branch:
        _git(repo, "branch", "-D", branch, check=False)


def _diff_stat(wt: Path) -> str:
    res = _git(wt, "diff", "--shortstat", "HEAD", check=False)
    return res.stdout.strip()


def _commit_if_dirty(wt: Path, turn_num: int, miss_id: str) -> bool:
    status = _git(wt, "status", "--porcelain", check=False).stdout.strip()
    if not status:
        return False
    _git(wt, "add", "-A")
    _git(
        wt, "-c", "user.name=Heliopause", "-c", "user.email=heliopause@localhost",
        "commit", "-m", f"turn {turn_num}: {miss_id}",
    )
    return True


def _run_harness_cli(
    agent: str, prompt: str, wt: Path, timeout_s: float, model: Optional[str],
) -> Tuple[str, int]:
    cmd = [sys.executable, "-B", "-m", "harness", "run", "--name", agent, "--cwd", str(wt), "--timeout", str(timeout_s)]
    if model:
        cmd.extend(["--model", model])
    if agent == "cursor":
        cmd.append("--force")
    existing = os.environ.get("PYTHONPATH", "")
    py_path = f"{_PKG_ROOT}{os.pathsep}{existing}" if existing else str(_PKG_ROOT)
    env = {**os.environ, "PYTHONPATH": py_path, "PYTHONDONTWRITEBYTECODE": "1"}
    try:
        proc = subprocess.run(cmd, input=prompt, env=env, capture_output=True, text=True, timeout=timeout_s + 15.0)
    except subprocess.TimeoutExpired:
        return "timeout", 124
    outcome = _EXIT_OUTCOME.get(proc.returncode, "error")
    for line in proc.stderr.splitlines():
        if line.startswith("outcome: "):
            outcome = line[len("outcome: "):].strip() or outcome
            break
    return outcome, proc.returncode


def run_turn(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="heliopause loop turn", description="Run one held-out improvement turn.")
    parser.add_argument("--repo", default=".")
    parser.add_argument("--agent", choices=("claude", "cursor"), default=None)
    parser.add_argument("--model", default=None)
    parser.add_argument("--timeout", type=float, default=None)
    parser.add_argument("--json", action="store_true", dest="as_json")
    args = parser.parse_args(argv)
    repo = Path(args.repo).expanduser().resolve()

    if labfs.lstat(repo, RSI_OFF_REL) is not None:
        print("heliopause loop turn: stopped because .heliopause/RSI.OFF is present", file=sys.stderr)
        return 3

    try:
        cfg = loop.load_config(repo)
    except (OSError, ValueError) as err:
        print(f"heliopause loop turn: {err}", file=sys.stderr)
        return 1

    seal_ok, diffs = loop.verify_seal(repo, cfg)
    if not seal_ok:
        print("heliopause loop turn: broken held-out seal; run heliopause loop seal:", file=sys.stderr)
        for line in diffs:
            print(f"  {line}", file=sys.stderr)
        return 2

    miss = found.oldest_open(repo)
    if miss is None:
        print("heliopause loop turn: no open misses in .heliopause/found.jsonl", file=sys.stderr)
        return 1

    dirty = _dirty_tracked_files(repo)
    if dirty:
        shown = ", ".join(dirty[:5])
        more = f" (+{len(dirty) - 5} more)" if len(dirty) > 5 else ""
        print(
            f"heliopause loop turn: tracked files have uncommitted changes ({shown}{more}); commit or stash them first",
            file=sys.stderr,
        )
        return 1

    rc_before, before, steps = _measure_baseline(repo, cfg)
    if rc_before != 0 or before is None:
        print("heliopause loop turn: baseline score failed", file=sys.stderr)
        return 1

    held_out = str(cfg["held_out"])
    agent = args.agent or str(cfg.get("agent") or "claude")
    timeout_s = args.timeout or max(10.0, loop.minutes_per_turn(cfg) * 60.0)
    turn_num = _next_turn_number(repo)
    branch = f"heliopause/turn-{turn_num}"
    wt = _make_worktree(repo, branch, held_out)
    kept = False
    reason = ""
    after: Optional[float] = None
    diff_summary = ""
    try:
        outcome, agent_rc = _run_harness_cli(agent, miss["miss"], wt, timeout_s, args.model)
        steps.append({"step": "agent", "agent": agent, "outcome": outcome, "exit_code": agent_rc})
        if (wt / held_out).exists():
            reason = "held_out_modified"
        elif outcome != "ok":
            reason = f"agent_{outcome}"
        else:
            diff_summary = _diff_stat(wt)
            _git(wt, "sparse-checkout", "disable")
            cand_seal_ok, _diffs = loop.verify_seal(wt, cfg)
            if not cand_seal_ok:
                reason = "held_out_seal_broken"
            else:
                rc_after, after, _out, _err = loop.run_score(wt, cfg, timeout_s=timeout_s)
                steps.append({"step": "candidate_score", "score": after, "exit_code": rc_after})
                if rc_after != 0 or after is None:
                    reason = "score_failed"
                elif after > before:
                    _commit_if_dirty(wt, turn_num, miss["id"])
                    kept = True
                    reason = "score_improved"
                elif after < before:
                    reason = "score_regressed"
                else:
                    reason = "score_unchanged"
    finally:
        _cleanup_worktree(repo, wt, branch, delete_branch=not kept)

    record: Dict[str, object] = {
        "turn": turn_num, "ts": _utc_now(), "miss_id": miss["id"], "branch": branch if kept else "",
        "before": before, "after": after, "decision": "kept" if kept else "dropped",
        "reason": reason, "diff_stat": diff_summary, "steps": steps,
    }
    _append_turn(repo, record)
    if kept and after is not None:
        delta = after - before
        found.close_miss(
            repo, miss["id"],
            evidence=f"kept {branch}: score {before:g} -> {after:g} ({delta:+g})",
            closed_by="turn",
        )
    print(json.dumps(record) if args.as_json else f"turn {turn_num}: {record['decision']} ({reason})")
    return 0
