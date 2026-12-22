"""Honest check-in state, message connectivity, optional read-only feed, and legacy banner tests."""

from __future__ import annotations

import json, shutil, subprocess
from datetime import datetime, timezone
from pathlib import Path
import pytest

from atlas.screens import now

ROOT = Path(__file__).resolve().parents[1]
APP_JS, NOW_JS = ROOT / "atlas" / "static" / "app.js", ROOT / "atlas" / "static" / "views" / "now.js"
CLOCK = datetime(2026, 10, 22, 16, 0, tzinfo=timezone.utc)


def _card(lab: Path, tool: str, session: str, state: str, ts: str, repo: str = "app") -> None:
    d = lab / ".heliopause" / "cards" / tool
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{session}.json").write_text(
        json.dumps({"repo": repo, "session": session, "state": state, "tool": tool, "ts": ts}, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def test_cardless_seats_report_no_checkin_even_when_atlas_json_claims_working(tmp_path: Path) -> None:
    lab = tmp_path / "named"
    lab.mkdir()
    doc = {
        "v": 1, "owner": "Owner", "tz": "America/New_York", "company": "Example Team",
        "nodes": [
            {"id": "lead", "label": "Lead", "role": "hq", "state": "idle"},
            {"id": "planner", "label": "Planner", "role": "lab", "tool": "claude-code", "state": "working"},
            {"id": "product", "label": "Product", "role": "lab", "tool": "codex", "state": "idle"},
            {"id": "worker", "label": "Worker", "role": "factory", "tool": "antigravity", "state": "working"},
        ],
        "roles": {"hq": "you", "lab": "claude-code", "factory": ["codex"]},
    }
    (lab / "atlas.json").write_text(json.dumps(doc), encoding="utf-8")
    body = now(lab, now=CLOCK)
    assert body["counts"]["tools_connected"] == 0
    assert all(s["state"] == "no_checkin" and s["since"] is None for r in ("hq", "lab", "factory") for s in body["seats"][r])
    assert body["seats"]["factory"][0]["tool"] == "antigravity"

    _card(lab, "claude-code", "s1", "working", "2026-10-22T15:59:00Z")
    by_name = {s["name"]: s for r in ("hq", "lab", "factory") for s in now(lab, now=CLOCK)["seats"][r]}
    assert by_name["Planner"]["state"] == "working" and by_name["Planner"]["since"] == "2026-10-22T15:59:00Z"
    assert by_name["Product"]["state"] == "no_checkin" and by_name["Worker"]["state"] == "no_checkin"

    plain = tmp_path / "plain"
    plain.mkdir()
    (plain / "atlas.json").write_text(json.dumps({"roles": {"hq": "you", "lab": "claude-code", "factory": ["codex"]}}), encoding="utf-8")
    _card(plain, "claude-code", "s2", "working", "2026-10-22T15:58:00Z")
    plain_body = now(plain, now=CLOCK)
    assert plain_body["seats"]["lab"][0]["state"] == "working"
    assert plain_body["seats"]["factory"][0]["state"] == "no_checkin" and plain_body["seats"]["factory"][0]["since"] is None


def test_now_reports_messages_disconnected_until_store_card_or_feed_exists(tmp_path: Path) -> None:
    empty = tmp_path / "empty"; empty.mkdir()
    body = now(empty, now=CLOCK)
    assert body["messages_connected"] is False and body["counts"]["messages_today"] == 0
    with_card = tmp_path / "card"; with_card.mkdir()
    _card(with_card, "cursor", "s1", "idle", "2026-10-22T15:59:00Z")
    assert now(with_card, now=CLOCK)["messages_connected"] is True
    with_feed = tmp_path / "feed"; with_feed.mkdir()
    (with_feed / "messages-readonly.json").write_text(json.dumps({"date": "2026-10-22", "count_today": 0, "messages": []}), encoding="utf-8")
    fb = now(with_feed, now=CLOCK)
    assert fb["messages_connected"] is True and fb["counts"]["messages_today"] == 0


def test_readonly_message_feed_count_subjects_and_stale_or_symlink_safety(tmp_path: Path) -> None:
    lab = tmp_path / "lab"; lab.mkdir()
    (lab / "atlas.json").write_text(json.dumps({"tz": "America/New_York"}), encoding="utf-8")
    feed = {
        "v": 1, "date": "2026-10-22", "count_today": 12,
        "messages": [
            {"ts": "2026-10-22T15:40:00Z", "from": "lab/alpha", "to": "hq/beta", "summary": "Newest sanitized subject", "repo": "alpha-repo", "state": "done"},
            {"ts": "2026-10-22T14:10:00Z", "from": "hq/beta", "to": "lab/alpha", "summary": "Earlier sanitized subject", "state": "sent"},
            {"ts": "2026-10-21T14:10:00Z", "from": "hq/beta", "to": "lab/alpha", "summary": "Yesterday entry", "state": "done"},
        ],
    }
    (lab / "messages-readonly.json").write_text(json.dumps(feed), encoding="utf-8")
    body = now(lab, now=CLOCK)
    assert body["messages_connected"] is True and body["counts"]["messages_today"] == 12
    assert [m["summary"] for m in body["moving"]] == ["Newest sanitized subject", "Earlier sanitized subject"]
    assert body["moving"][0]["from"]["label"] == "lab/alpha" and body["moving"][0]["to"]["label"] == "hq/beta"

    feed["date"] = "2026-10-21"
    feed["generated"] = "2026-10-21T16:00:00Z"
    (lab / "messages-readonly.json").write_text(json.dumps(feed), encoding="utf-8")
    stale = now(lab, now=CLOCK)
    assert stale["messages_connected"] is False and stale["counts"]["messages_today"] == 0 and stale["moving"] == []
    if shutil.which("node"):
        proc = subprocess.run(["node", "-e", _JS, str(APP_JS), str(NOW_JS), json.dumps(stale)], capture_output=True, text=True, timeout=20)
        assert proc.returncode == 0, proc.stderr + proc.stdout
        rendered = json.loads(proc.stdout)["stale"]["text"]
        assert "Messages not connected" in rendered and "0 messages today" not in rendered

    for bad in (
        {"date": "2026-10-21", "generated": "2026-10-22T15:00:00Z", "count_today": 3, "messages": []},
        {"date": "not-a-date", "generated": "2026-10-22T15:00:00Z", "count_today": 3, "messages": []},
        {"date": "not-a-date", "count_today": 3, "messages": []},
        {"count_today": 3, "messages": []},
    ):
        (lab / "messages-readonly.json").write_text(json.dumps(bad), encoding="utf-8")
        bb = now(lab, now=CLOCK)
        assert bb["messages_connected"] is False and bb["counts"]["messages_today"] == 0 and bb["moving"] == []
    (lab / "messages-readonly.json").write_text(json.dumps({"generated": "2026-10-22T15:00:00Z", "count_today": 3, "messages": []}), encoding="utf-8")
    gen_ok = now(lab, now=CLOCK)
    assert gen_ok["messages_connected"] is True and gen_ok["counts"]["messages_today"] == 3

    feed["date"] = "2026-10-22"
    feed["generated"] = "2026-10-22T16:00:00Z"
    target = tmp_path / "outside.json"; target.write_text(json.dumps(feed), encoding="utf-8")
    sym = tmp_path / "sym"; sym.mkdir()
    reg_file = sym / "messages-readonly.json"
    reg_file.write_text(json.dumps(feed), encoding="utf-8")
    reg = now(sym, now=CLOCK)
    assert reg["messages_connected"] is True and reg["counts"]["messages_today"] == 12
    reg_file.unlink(); reg_file.symlink_to(target)
    sb = now(sym, now=CLOCK)
    assert sb["messages_connected"] is False and sb["counts"]["messages_today"] == 0 and sb["moving"] == []


_JS = r"""
const fs = require("fs"), vm = require("vm");
function N(t) { this.tag = t || "#text"; this.children = []; this.attrs = {}; this._text = ""; this.className = ""; this.listeners = {}; }
N.prototype.appendChild = function (c) { c.parentNode = this; this.children.push(c); return c; };
N.prototype.removeChild = function (c) { var i = this.children.indexOf(c); if (i >= 0) this.children.splice(i, 1); return c; };
Object.defineProperty(N.prototype, "firstChild", { get: function () { return this.children[0] || null; } });
Object.defineProperty(N.prototype, "textContent", {
  get: function () { return this.tag === "#text" ? this._text : (this.children.length ? this.children.map(function (c) { return c.textContent; }).join("") : this._text); },
  set: function (v) { this.children = []; this._text = String(v); }
});
N.prototype.setAttribute = function (k, v) { this.attrs[k] = String(v); };
N.prototype.getAttribute = function (k) { return Object.prototype.hasOwnProperty.call(this.attrs, k) ? this.attrs[k] : null; };
N.prototype.addEventListener = function (t, fn) { (this.listeners[t] = this.listeners[t] || []).push(fn); };
function walk(n, a) { a.push(n); n.children.forEach(function (c) { walk(c, a); }); return a; }
function flush() { return new Promise(function (r) { setImmediate(r); }); }
async function run(payload, rolesState) {
  var root = new N("div");
  var sb = {
    document: { title: "", createElement: function (t) { return new N(t); }, createTextNode: function (t) { var n = new N("#text"); n._text = String(t); return n; },
      getElementById: function () { return null; }, addEventListener: function () {}, removeEventListener: function () {} },
    location: { hash: "#/now", port: "4310", host: "127.0.0.1:4310", reload: function () {} },
    localStorage: { getItem: function () { return null; }, setItem: function () {} },
    setInterval: function () { return 1; }, clearInterval: function () {},
    Date: Date, Intl: Intl, Promise: Promise, Math: Math, isNaN: isNaN, JSON: JSON, Object: Object, String: String,
    HP: { views: {}, rolesState: rolesState }
  };
  sb.window = sb; vm.createContext(sb);
  vm.runInContext(fs.readFileSync(process.argv[1], "utf8"), sb, { filename: "app.js" });
  vm.runInContext(fs.readFileSync(process.argv[2], "utf8"), sb, { filename: "now.js" });
  sb.HP.views.now.render(root, { api: function () { return Promise.resolve(payload); } });
  await flush();
  var banner = walk(root, []).find(function (n) { return n.className && n.className.indexOf("hp-legacy-banner") >= 0; });
  var text = root.textContent; if (root._hpStop) root._hpStop();
  return { text: text, hasLegacy: !!banner };
}
(async function () {
  if (process.argv[3]) {
    var stale = await run(JSON.parse(process.argv[3]), { mode: "own" });
    process.stdout.write(JSON.stringify({ stale: stale }));
    return;
  }
  var disc = await run({
    generated: "2026-10-22T16:00:00Z", sentence: "Nothing yet. No tool has checked in.",
    counts: { messages_today: 0, jobs_done_today: 0, tools_connected: 0, repos: 2 },
    messages_connected: false, needs_you: [], moving: [], github: false,
    seats: { hq: [{ name: "Lead", tool: null, state: "no_checkin", since: null, repo: null, waiting: 0 }],
      lab: [{ name: "Worker", tool: "antigravity", state: "working", since: null, repo: null, waiting: 0 }], factory: [] }
  }, { mode: "own", migration: { legacy: true, legacy_present: [".atlas"] } });
  var conn = await run({
    generated: "2026-10-22T16:00:00Z", sentence: "Nothing needs you.",
    counts: { messages_today: 12, jobs_done_today: 0, tools_connected: 0, repos: 2 },
    messages_connected: true, needs_you: [], github: false,
    seats: { hq: [], lab: [{ name: "Worker", tool: "antigravity", state: "no_checkin", since: null, repo: null, waiting: 0 }], factory: [] },
    moving: [{ id: null, from: { role: "", tool: "", label: "sender-a" }, to: { role: "", tool: "", label: "receiver-b" },
      kind: "note", summary: "Sanitized subject", repo: "alpha", state: "done", ts: "2026-10-22T15:40:00Z", waiting_on_you: false }]
  }, { mode: "own", roles: { hq: "you", lab: "claude-code", factory: ["cursor"] }, migration: { legacy: true, legacy_present: [".atlas"] } });
  process.stdout.write(JSON.stringify({ disc: disc, conn: conn }));
})().catch(function (e) { console.error(e && e.stack || e); process.exit(1); });
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_now_js_renders_no_checkin_messages_not_connected_and_hides_legacy_after_roles() -> None:
    proc = subprocess.run(["node", "-e", _JS, str(APP_JS), str(NOW_JS)], capture_output=True, text=True, timeout=20)
    assert proc.returncode == 0, proc.stderr + proc.stdout
    out = json.loads(proc.stdout)
    d, c = out["disc"], out["conn"]
    assert "No check-in yet" in d["text"] and "Working" not in d["text"] and "Antigravity" in d["text"]
    assert "Messages not connected" in d["text"] and "0 messages today" not in d["text"] and d["hasLegacy"] is True
    assert "12 messages today · 0 tools connected" in c["text"] and "sender-a" in c["text"] and "receiver-b" in c["text"]
    assert "Sanitized subject" in c["text"] and c["hasLegacy"] is False
