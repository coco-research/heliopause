"""Mode switch timeout recovery on Now and Welcome, and distinct timeout vs disk-full copy."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
import pytest

ROOT = Path(__file__).resolve().parents[1]
APP_JS = ROOT / "atlas" / "static" / "app.js"
WELCOME_JS = ROOT / "atlas" / "static" / "views" / "welcome.js"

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
function walk(n, acc) { acc.push(n); n.children.forEach(function (c) { walk(c, acc); }); return acc; }
function byAction(root, act) { return walk(root, []).find(function (n) { return n.getAttribute && n.getAttribute("data-action") === act; }) || null; }
function hasClass(root, cls) { return walk(root, []).some(function (n) { return (n.className || "").split(/\s+/).indexOf(cls) >= 0; }); }

var view = new Node("div");
view.id = "hp-view";
var fakeNow = 1000;
var timers = [];
var postCalls = [];
var restored = 0;

function makeSandbox(fetchImpl) {
  view = new Node("div"); view.id = "hp-view";
  fakeNow = 1000; timers = []; postCalls = []; restored = 0;
  var doc = {
    title: "", readyState: "complete",
    documentElement: new Node("html"), head: new Node("head"),
    createElement: function (t) { return new Node(t); },
    createTextNode: function (t) { var n = new Node("#text"); n._text = String(t); return n; },
    getElementById: function (id) { return id === "hp-view" ? view : null; },
    querySelector: function () { return null; },
    querySelectorAll: function () { return []; },
    addEventListener: function () {}
  };
  var sb = {
    document: doc,
    location: { hash: "#/now", port: "4300", host: "127.0.0.1:4300", reload: function () {} },
    localStorage: { getItem: function () { return null; }, setItem: function () {} },
    Date: { now: function () { return fakeNow; } },
    setTimeout: function (fn, ms) { timers.push({ fn: fn, ms: ms }); return timers.length; },
    fetch: fetchImpl,
    Promise: Promise, Error: Error, JSON: JSON, Object: Object, String: String, console: console,
    addEventListener: function () {}
  };
  sb.window = sb;
  vm.createContext(sb);
  vm.runInContext(fs.readFileSync(process.argv[1], "utf8"), sb, { filename: "app.js" });
  vm.runInContext(fs.readFileSync(process.argv[2], "utf8"), sb, { filename: "welcome.js" });
  sb.HP.views.now = { title: "Now", render: function (r) { restored += 1; r.textContent = "NOW_RESTORED"; } };
  return sb;
}

function flush() { return new Promise(function (r) { setImmediate(r); }); }

async function runTimersUntilTimeout() {
  for (var step = 0; step < 50 && timers.length; step++) {
    var t = timers.shift();
    fakeNow += Math.max(t.ms || 0, 300);
    t.fn();
    await flush();
    await flush();
  }
}

(async function () {
  // Case 1: Now -> Switch to My Setup times out -> leaves loading, shows alert, restore returns to Now.
  var sb1 = makeSandbox(function (url, opts) {
    if (opts && opts.method === "POST") {
      postCalls.push(url);
      return Promise.resolve({ ok: true, status: 202, json: function () { return Promise.resolve({ mode: "own", restarting: true }); } });
    }
    if (url === "/api/state") return Promise.resolve({ ok: true, status: 200, json: function () { return Promise.resolve({ nonce: "n1" }); } });
    return Promise.resolve({ ok: true, status: 200, json: function () { return Promise.resolve({ mode: "sample" }); } });
  });
  sb1.HP.switchMode("own", function () {});
  await flush(); await flush();
  await runTimersUntilTimeout();
  var nowLoadingStuck = hasClass(view, "hp-loading");
  var nowAlertText = view.textContent;
  var backBtn = byAction(view, "restore-view");
  if (backBtn) backBtn.click();
  await flush();
  var nowRestored = restored > 0 && view.textContent === "NOW_RESTORED";

  // Case 2: Welcome -> Open Sample Company times out -> distinct timeout copy (not disk full).
  var sb2 = makeSandbox(function (url, opts) {
    if (opts && opts.method === "POST") {
      return Promise.resolve({ ok: true, status: 202, json: function () { return Promise.resolve({ mode: "sample", restarting: true }); } });
    }
    if (url === "/api/state") return Promise.resolve({ ok: true, status: 200, json: function () { return Promise.resolve({ nonce: "n2" }); } });
    return Promise.resolve({ ok: true, status: 200, json: function () { return Promise.resolve({ mode: "own" }); } });
  });
  sb2.HP.views.welcome.render(view, {});
  byAction(view, "open-sample").click();
  await flush(); await flush();
  await runTimersUntilTimeout();
  var welcomeTimeoutText = view.textContent;

  // Case 3: Welcome -> Open Sample Company 507 -> still shows disk-full copy.
  var sb3 = makeSandbox(function (url, opts) {
    if (opts && opts.method === "POST") {
      return Promise.resolve({ ok: false, status: 507, json: function () { return Promise.resolve({ error: "sample_unavailable" }); } });
    }
    return Promise.resolve({ ok: true, status: 200, json: function () { return Promise.resolve({ nonce: "n3" }); } });
  });
  sb3.HP.views.welcome.render(view, {});
  byAction(view, "open-sample").click();
  await flush(); await flush();
  var welcome507Text = view.textContent;

  process.stdout.write(JSON.stringify({
    nowLoadingStuck: nowLoadingStuck, nowAlertText: nowAlertText, nowRestored: nowRestored,
    welcomeTimeoutText: welcomeTimeoutText, welcome507Text: welcome507Text
  }));
})().catch(function (e) { console.error(e && e.stack ? e.stack : e); process.exit(1); });
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_mode_switch_timeout_recovers_and_distinguishes_copy() -> None:
    proc = subprocess.run(["node", "-e", _HARNESS, str(APP_JS), str(WELCOME_JS)], capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, proc.stderr + proc.stdout
    out = json.loads(proc.stdout)
    assert out["nowLoadingStuck"] is False
    assert "timed out" in out["nowAlertText"].lower()
    assert out["nowRestored"] is True
    assert "disk may be full" not in out["welcomeTimeoutText"].lower()
    assert "in time" in out["welcomeTimeoutText"].lower() or "timed out" in out["welcomeTimeoutText"].lower()
    assert "disk may be full" in out["welcome507Text"].lower()
    assert "~/heliopause-lab" in out["welcome507Text"]
    assert "~/.heliopause" not in out["welcome507Text"]
