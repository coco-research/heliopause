"""Append-only miss register (.heliopause/found.jsonl) with mandatory evidence closure."""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional

from atlas import labfs

FOUND_REL = ".heliopause/found.jsonl"
_ID_RE = re.compile(r"^f-(\d+)$")


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _read_rows(repo: Path) -> List[Dict[str, str]]:
    raw = labfs.read(repo, FOUND_REL)
    if not raw:
        return []
    rows: List[Dict[str, str]] = []
    for lineno, raw_line in enumerate(raw.splitlines(), start=1):
        if not raw_line.strip():
            continue
        try:
            text = raw_line.decode("utf-8").strip()
            item = json.loads(text)
        except (UnicodeDecodeError, ValueError):
            print(f"heliopause loop found: skipping corrupt line {lineno} in {FOUND_REL}", file=sys.stderr)
            continue
        if not isinstance(item, dict):
            print(f"heliopause loop found: skipping corrupt line {lineno} in {FOUND_REL}", file=sys.stderr)
            continue
        rows.append(item)
    return rows


def load_misses(repo: Path) -> List[Dict[str, str]]:
    """Fold append-only rows by id while keeping original open order (oldest first)."""
    order: List[str] = []
    latest: Dict[str, Dict[str, str]] = {}
    for row in _read_rows(repo):
        miss_id = row.get("id")
        if not isinstance(miss_id, str) or not miss_id:
            continue
        if miss_id not in latest:
            order.append(miss_id)
        latest[miss_id] = row
    return [latest[miss_id] for miss_id in order]


def oldest_open(repo: Path) -> Optional[Dict[str, str]]:
    for row in load_misses(repo):
        if row.get("status") == "open":
            return row
    return None


def _next_id(rows: List[Dict[str, str]]) -> str:
    highest = 0
    for row in rows:
        match = _ID_RE.match(str(row.get("id", "")))
        if match:
            highest = max(highest, int(match.group(1)))
    return f"f-{highest + 1:04d}"


def add_miss(
    repo: Path,
    miss: str,
    *,
    by: str = "user",
    found_by: str = "manual",
    fix: str = "",
) -> Dict[str, str]:
    clean = miss.strip()
    if not clean:
        raise ValueError("miss text cannot be empty")
    # ponytail: ceiling = single-user CLI (two adds at the same moment can take the same id);
    # upgrade path = check the id after the append.
    rows = _read_rows(repo)
    record = {
        "id": _next_id(rows),
        "ts": _utc_now(),
        "by": by.strip() or "user",
        "miss": clean,
        "found_by": found_by.strip() or "manual",
        "fix": fix.strip(),
        "status": "open",
        "closed_by": "",
        "evidence": "",
    }
    line = (json.dumps(record, sort_keys=False) + "\n").encode("utf-8")
    labfs.append(repo, FOUND_REL, line, 0o644)
    return record


def close_miss(
    repo: Path,
    miss_id: str,
    *,
    evidence: str,
    closed_by: str = "user",
    fix: Optional[str] = None,
) -> Dict[str, str]:
    clean_ev = evidence.strip()
    if not clean_ev:
        raise ValueError("close requires non-empty --evidence")
    current = {row["id"]: row for row in load_misses(repo)}
    if miss_id not in current:
        raise KeyError(f"unknown miss id: {miss_id}")
    prev = current[miss_id]
    if prev.get("status") == "closed":
        raise ValueError(f"miss {miss_id} is already closed")
    record = {
        "id": miss_id,
        "ts": _utc_now(),
        "by": str(prev.get("by", "user")),
        "miss": str(prev.get("miss", "")),
        "found_by": str(prev.get("found_by", "manual")),
        "fix": fix.strip() if fix is not None else str(prev.get("fix", "")),
        "status": "closed",
        "closed_by": closed_by.strip() or "user",
        "evidence": clean_ev,
    }
    line = (json.dumps(record, sort_keys=False) + "\n").encode("utf-8")
    labfs.append(repo, FOUND_REL, line, 0o644)
    return record


def run_found(argv: Optional[List[str]] = None) -> int:
    raw = list(argv or [])
    if raw and raw[0] == "close":
        return run_close(raw[1:])
    if raw and raw[0] == "add":
        raw = raw[1:]
    elif raw and raw[0] == "list":
        raw = ["--list", *raw[1:]]
    parser = argparse.ArgumentParser(
        prog="heliopause loop found",
        description='Record, list, or close misses. If a miss starts with "-", pass "--" first (e.g. found -- "-x broke").',
    )
    parser.add_argument("text", nargs="?", help="description of what went wrong")
    parser.add_argument("--by", default="user")
    parser.add_argument("--found-by", default="manual")
    parser.add_argument("--fix", default="")
    parser.add_argument("--list", action="store_true", dest="list_all")
    parser.add_argument("--open", action="store_true", dest="only_open")
    parser.add_argument("--json", action="store_true", dest="as_json")
    parser.add_argument("--repo", default=".")
    args = parser.parse_args(raw)
    repo = Path(args.repo).expanduser().resolve()
    if args.list_all or args.only_open:
        items = load_misses(repo)
        if args.only_open:
            items = [row for row in items if row.get("status") == "open"]
        if args.as_json:
            print(json.dumps(items))
        else:
            for row in items:
                print(f"{row.get('id', '')} [{row.get('status', '')}] {row.get('miss', '')}")
        return 0
    if not args.text or not args.text.strip():
        print("heliopause loop found: pass miss text, add, close, or --list", file=sys.stderr)
        return 2
    rec = add_miss(repo, args.text, by=args.by, found_by=args.found_by, fix=args.fix)
    print(rec["id"])
    return 0


def run_close(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="heliopause loop found close", description="Close a miss with evidence.")
    parser.add_argument("id", help="miss id to close")
    parser.add_argument("--evidence", required=True, help="evidence proving closure")
    parser.add_argument("--by", default="user")
    parser.add_argument("--fix", default=None)
    parser.add_argument("--repo", default=".")
    args = parser.parse_args(argv)
    repo = Path(args.repo).expanduser().resolve()
    try:
        rec = close_miss(repo, args.id, evidence=args.evidence, closed_by=args.by, fix=args.fix)
    except (KeyError, ValueError, OSError) as err:
        print(f"heliopause loop found close: {err}", file=sys.stderr)
        return 2
    print(f"{rec['id']} closed")
    return 0
