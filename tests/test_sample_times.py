"""Sample template clock rendering must stay in the past, ordered, and on today."""

from __future__ import annotations

import importlib.util
import json
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from atlas import roles, screens

ROOT = Path(__file__).resolve().parents[1]
NY = ZoneInfo("America/New_York")


def _demo_serve():
    path = ROOT / "scripts" / "demo_serve.py"
    spec = importlib.util.spec_from_file_location("demo_serve_times", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _parse_utc(raw: str) -> datetime:
    assert raw.endswith("Z"), f"expected UTC timestamp, got {raw!r}"
    return datetime.fromisoformat(raw[:-1]).replace(tzinfo=timezone.utc)


def _board_stamps(board: Path) -> list[datetime]:
    stamps: list[datetime] = []
    for line in board.read_text(encoding="utf-8").splitlines():
        head = line.split(" \u00b7 ", 1)[0]
        stamps.append(datetime.strptime(head, "%Y-%m-%d %H:%M").replace(tzinfo=NY))
    return stamps


@pytest.mark.parametrize(
    ("hour", "minute"),
    [(0, 5), (1, 0), (12, 0), (23, 55)],
    ids=["00:05-NY", "01:00-NY", "12:00-NY", "23:55-NY"],
)
def test_sample_times_stay_past_ordered_and_today(tmp_path: Path, hour: int, minute: int) -> None:
    moment = datetime(2026, 12, 7, hour, minute, 0, tzinfo=NY)
    moment_utc = moment.astimezone(timezone.utc)
    dest = tmp_path / f"heliopause-sample-{hour:02d}{minute:02d}"

    _demo_serve().prepare(dest, now=moment)

    # 1. Every rendered message and card timestamp is <= the render moment.
    msg_times: dict[str, datetime] = {}
    for path in sorted((dest / ".heliopause" / "done").rglob("*.json")):
        doc = json.loads(path.read_text(encoding="utf-8"))
        stamp = _parse_utc(doc["ts"])
        assert stamp <= moment_utc, f"{doc['id']} rendered in the future: {doc['ts']} > {moment_utc.isoformat()}"
        msg_times[doc["id"]] = stamp

    for path in sorted((dest / ".heliopause" / "cards").rglob("*.json")):
        doc = json.loads(path.read_text(encoding="utf-8"))
        stamp = _parse_utc(doc["ts"])
        assert stamp <= moment_utc, f"card {path.name} rendered in the future: {doc['ts']}"

    board_stamps = _board_stamps(dest / "board.md")
    assert len(board_stamps) == 3
    assert all(stamp <= moment for stamp in board_stamps), f"board time in future: {board_stamps}"

    # 2. Relative order is preserved in both messages and board lines.
    assert msg_times["m-ac0000000001"] < msg_times["m-ac0000000002"] < msg_times["m-ac0000000003"]
    assert board_stamps[0] < board_stamps[1] < board_stamps[2]

    # 3. "Today" counts and moving order stay consistent before and after a fresh message.
    before = screens.now(dest, now=moment)
    assert before["counts"]["messages_today"] == 3
    assert screens.today(dest, github_on=False, now=moment)["counts"]["messages_today"] == 3
    assert [item["id"] for item in before["moving"]] == [
        "m-ac0000000003",
        "m-ac0000000002",
        "m-ac0000000001",
    ]

    fresh = roles.new_message("hq", "heliopause", "factory", "job", "clock check", now=moment)
    roles.send(dest, fresh)
    after = screens.now(dest, now=moment)
    assert after["counts"]["messages_today"] == 4
    assert screens.today(dest, github_on=False, now=moment)["counts"]["messages_today"] == 4
    assert [item["id"] for item in after["moving"]] == [
        fresh["id"],
        "m-ac0000000003",
        "m-ac0000000002",
        "m-ac0000000001",
    ]
