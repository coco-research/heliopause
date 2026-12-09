"""Now view keeps live polling active after a test message is delivered."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
APP_JS = ROOT / "atlas" / "static" / "app.js"
COMPOSER_JS = ROOT / "atlas" / "static" / "views" / "composer.js"
NOW_JS = ROOT / "atlas" / "static" / "views" / "now.js"

_HARNESS = r"""
const fs = require("fs");
const vm = require("vm");

function Node(tag) {
  this.tag = tag || "#text";
  this.children = [];
  this.attrs = {};
  this._text = "";
  this.className = "";
  this.style = {};
  this.disabled = false;
  this.value = "";
  this.id = "";
  this.listeners = {};
}
Node.prototype.appendChild = function (c) { this.children.push(c); return c; };
Node.prototype.removeChild = function (c) {
  var i = this.children.indexOf(c);
  if (i >= 0) this.children.splice(i, 1);
  return c;
};
Object.defineProperty(Node.prototype, "firstChild", { get: function () { return this.children[0] || null; } });
Object.defineProperty(Node.prototype, "textContent", {
  get: function () { return this.children.length ? this.children.map(function (c) { return c.textContent; }).join("") : this._text; },
  set: function (v) { this.children = []; this._text = String(v); }
});
Node.prototype.setAttribute = function (k, v) { this.attrs[k] = String(v); };
Node.prototype.getAttribute = function (k) { return Object.prototype.hasOwnProperty.call(this.attrs, k) ? this.attrs[k] : null; };
Node.prototype.addEventListener = function (t, fn) { (this.listeners[t] = this.listeners[t] || []).push(fn); };
Node.prototype.click = function () { (this.listeners.click || []).slice().forEach(function (fn) { fn({}); }); };
Node.prototype.dispatch = function (t) { (this.listeners[t] || []).slice().forEach(function (fn) { fn({}); }); };
Node.prototype.focus = function () { doc.activeElement = this; };
Node.prototype.setSelectionRange = function (s, e) { this.selectionStart = s; this.selectionEnd = e; };
function walk(n, acc) { acc.push(n); n.children.forEach(function (c) { walk(c, acc); }); return acc; }
function byAction(root, act) { return walk(root, []).find(function (n) { return n.getAttribute && n.getAttribute("data-action") === act; }) || null; }
function byId(root, id) { return walk(root, []).find(function (n) { return n.id === id; }) || null; }

var root = new Node("div");
var intervals = [];
var doc = {
  activeElement: null,
  createElement: function (t) { return new Node(t); },
  createTextNode: function (t) { var n = new Node("#text"); n._text = String(t); return n; },
  getElementById: function (id) { return byId(root, id); },
  addEventListener: function () {},
  removeEventListener: function () {}
};
var sb = {
  document: doc,
  location: { hash: "#/now", port: "4300", host: "127.0.0.1:4300", reload: function () {} },
  localStorage: { getItem: function () { return null; }, setItem: function () {} },
  setInterval: function (fn, ms) { intervals.push({ fn: fn, ms: ms }); return intervals.length; },
  clearInterval: function () {},
  setTimeout: function (fn) { fn(); return 1; },
  Date: Date, Promise: Promise, Error: Error, JSON: JSON, Object: Object, String: String, Math: Math, console: console,
  HP: {
    views: {},
    rolesState: {
      mode: "sample",
      company: "Acme Studio",
      nodes: [
        { id: "builder", label: "Builder", role: "factory" },
        { id: "planner", label: "Planner", role: "lab" }
      ],
      roles: { hq: "you", lab: "claude-code", factory: ["cursor"] }
    },
    setLive: function () {},
    switchMode: function () {}
  }
};
sb.window = sb;
vm.createContext(sb);
vm.runInContext(fs.readFileSync(process.argv[1], "utf8"), sb, { filename: "app.js" });
vm.runInContext(fs.readFileSync(process.argv[2], "utf8"), sb, { filename: "composer.js" });
vm.runInContext(fs.readFileSync(process.argv[3], "utf8"), sb, { filename: "now.js" });

function flush() { return new Promise(function (r) { setImmediate(r); }); }

function payload(messages) {
  return {
    generated: "2026-12-07T15:00:00Z",
    sentence: "All quiet.",
    counts: { messages_today: messages.length, jobs_done_today: 1, tools_connected: 2, repos: 1 },
    needs_you: [],
    seats: { hq: [], lab: [], factory: [] },
    moving: messages,
    github: false
  };
}

var nowStep = 0;
var msg1 = { id: "m-111111111111", kind: "job", state: "done", summary: "initial sample item", from: { role: "hq" }, to: { role: "factory" }, ts: "2026-12-07T14:50:00Z" };
var msgSent = { id: "m-222222222222", kind: "job", state: "done", summary: "Hello from Now. This is a test message.", from: { role: "hq" }, to: { role: "factory" }, ts: "2026-12-07T15:00:01Z" };
var msgLater = { id: "m-333333333333", kind: "job", state: "done", summary: "later live poll update", from: { role: "lab" }, to: { role: "factory" }, ts: "2026-12-07T15:00:05Z" };

var ctx = {
  api: function (url, opts) {
    if (url === "/api/test-message" && opts && opts.method === "POST") {
      return Promise.resolve({ ok: true, id: msgSent.id, ms: 4, file: ".heliopause/done/factory/" + msgSent.id + ".json" });
    }
    if (url === "/api/now") {
      nowStep += 1;
      if (nowStep === 1) return Promise.resolve(payload([msg1]));
      if (nowStep === 2) return Promise.resolve(payload([msgSent, msg1]));
      return Promise.resolve(payload([msgLater, msgSent, msg1]));
    }
    return Promise.resolve({});
  },
  setLive: function () {}
};

(async function () {
  sb.HP.views.now.render(root, ctx);
  await flush(); await flush();
  var openBtn = byAction(root, "open-test-composer");
  openBtn.click();
  await flush();

  var submitBtn = byAction(root, "submit-test-message");
  submitBtn.click();
  await flush(); await flush(); await flush();
  var afterSendText = root.textContent;

  // Simulate the user typing a second message and picking another role while the delivered result shows.
  var mode = process.argv[4] || "basic";
  var typed = "second message in progress";
  if (mode === "typing") {
    var selBefore = byId(root, "hp-compose-to");
    var inpBefore = byId(root, "hp-compose-msg");
    selBefore.value = "lab";
    inpBefore.focus();
    inpBefore.value = typed;
    inpBefore.selectionStart = 12;
    inpBefore.selectionEnd = 12;
    inpBefore.dispatch("input");
  }

  // Trigger the next live poll interval after delivery.
  intervals[0].fn();
  await flush(); await flush(); await flush();
  var afterPollText = root.textContent;
  var inpAfter = byId(root, "hp-compose-msg");
  var selAfter = byId(root, "hp-compose-to");

  console.log(JSON.stringify({
    pollCount: intervals.length,
    nowStep: nowStep,
    hasDeliveredAfterSend: afterSendText.indexOf("Delivered") >= 0,
    hasSentAfterSend: afterSendText.indexOf(msgSent.summary) >= 0,
    hasLaterAfterPoll: afterPollText.indexOf(msgLater.summary) >= 0,
    stillShowsDelivered: afterPollText.indexOf("Delivered") >= 0,
    inputValueAfterPoll: inpAfter ? inpAfter.value : null,
    roleValueAfterPoll: selAfter ? selAfter.value : null,
    focusedInputAfterPoll: doc.activeElement === inpAfter,
    selectionStartAfterPoll: inpAfter ? inpAfter.selectionStart : null,
    selectionEndAfterPoll: inpAfter ? inpAfter.selectionEnd : null,
    counterUpdated: afterPollText.indexOf(typed.length + " / 200") >= 0
  }));
})();
"""


def _run_harness(mode: str = "basic") -> dict:
    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")
    res = subprocess.run(
        [node, "-e", _HARNESS, str(APP_JS), str(COMPOSER_JS), str(NOW_JS), mode],
        capture_output=True,
        text=True,
        timeout=15,
        check=True,
    )
    return json.loads(res.stdout.strip())


def test_now_poll_redraws_list_after_test_message_delivery() -> None:
    out = _run_harness("basic")
    assert out["pollCount"] >= 1
    assert out["hasDeliveredAfterSend"] is True
    assert out["hasSentAfterSend"] is True
    assert out["hasLaterAfterPoll"] is True, f"Now view froze after delivery: {out}"
    assert out["stillShowsDelivered"] is True


def test_now_poll_keeps_typed_text_and_focus_after_delivery() -> None:
    out = _run_harness("typing")
    assert out["hasLaterAfterPoll"] is True
    assert out["stillShowsDelivered"] is True
    assert out["inputValueAfterPoll"] == "second message in progress", f"poll cleared typed text: {out}"
    assert out["roleValueAfterPoll"] == "lab", f"poll reset role selection: {out}"
    assert out["focusedInputAfterPoll"] is True, f"poll lost input focus: {out}"
    assert out["selectionStartAfterPoll"] == 12 and out["selectionEndAfterPoll"] == 12
    assert out["counterUpdated"] is True
