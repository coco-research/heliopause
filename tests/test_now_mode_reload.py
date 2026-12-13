"""Now view reloads when /api/now reports a different server mode than HP.rolesState."""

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
function walk(n, acc) { acc.push(n); n.children.forEach(function (c) { walk(c, acc); }); return acc; }
function byId(root, id) { return walk(root, []).find(function (n) { return n.id === id; }) || null; }

function flush() { return new Promise(function (r) { setImmediate(r); }); }

function makePayload(mode) {
  return {
    generated: "2026-01-01T15:00:00Z",
    mode: mode,
    sentence: "All quiet.",
    counts: { messages_today: 0, jobs_done_today: 0, tools_connected: 2, repos: 1 },
    needs_you: [],
    seats: { hq: [], lab: [], factory: [] },
    moving: [],
    github: false
  };
}

async function runCase(rolesState, steps) {
  var root = new Node("div");
  var intervals = [];
  var reloads = 0;
  var doc = {
    title: "",
    activeElement: null,
    createElement: function (t) { return new Node(t); },
    createTextNode: function (t) { var n = new Node("#text"); n._text = String(t); return n; },
    getElementById: function (id) { return byId(root, id); },
    addEventListener: function () {},
    removeEventListener: function () {}
  };
  var sb = {
    document: doc,
    location: { hash: "#/now", port: "4300", host: "127.0.0.1:4300", reload: function () { reloads += 1; } },
    localStorage: { getItem: function () { return null; }, setItem: function () {} },
    setInterval: function (fn, ms) { intervals.push({ fn: fn, ms: ms }); return intervals.length; },
    clearInterval: function () {},
    setTimeout: function (fn) { fn(); return 1; },
    Date: Date, Promise: Promise, Error: Error, JSON: JSON, Object: Object, String: String, Math: Math, console: console,
    HP: {
      views: {},
      rolesState: rolesState,
      setLive: function () {},
      switchMode: function () {}
    }
  };
  sb.window = sb;
  vm.createContext(sb);
  vm.runInContext(fs.readFileSync(process.argv[1], "utf8"), sb, { filename: "app.js" });
  vm.runInContext(fs.readFileSync(process.argv[2], "utf8"), sb, { filename: "composer.js" });
  vm.runInContext(fs.readFileSync(process.argv[3], "utf8"), sb, { filename: "now.js" });

  var idx = 0;
  var ctx = {
    api: function (url) {
      if (url !== "/api/now") return Promise.reject(new Error("unexpected " + url));
      var step = steps[Math.min(idx, steps.length - 1)];
      idx += 1;
      if (step === "reject") return Promise.reject(new Error("offline"));
      return Promise.resolve(makePayload(step));
    }
  };

  sb.HP.views.now.render(root, ctx);
  await flush();
  await flush();
  for (var i = 1; i < steps.length; i++) {
    intervals[0].fn();
    await flush();
    await flush();
  }
  if (root._hpStop) root._hpStop();
  return reloads;
}

(async function () {
  var afterOutage = await runCase({ mode: "sample" }, ["reject", "own"]);
  var afterMidOutage = await runCase({ mode: "sample" }, ["sample", "reject", "own"]);
  var fastRestart = await runCase({ mode: "sample" }, ["sample", "own"]);
  var sameMode = await runCase({ mode: "sample" }, ["sample", "sample"]);
  var nullRoles = await runCase(null, ["sample", "own"]);
  process.stdout.write(JSON.stringify({
    afterOutage: afterOutage,
    afterMidOutage: afterMidOutage,
    fastRestart: fastRestart,
    sameMode: sameMode,
    nullRoles: nullRoles
  }));
})().catch(function (e) { console.error(e && e.stack ? e.stack : e); process.exit(1); });
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_now_reloads_when_server_mode_changes() -> None:
    proc = subprocess.run(
        ["node", "-e", _HARNESS, str(APP_JS), str(COMPOSER_JS), str(NOW_JS)],
        capture_output=True, text=True, timeout=30,
    )
    assert proc.returncode == 0, proc.stderr + proc.stdout
    out = json.loads(proc.stdout)
    assert out["afterOutage"] == 1
    assert out["afterMidOutage"] == 1
    assert out["fastRestart"] == 1
    assert out["sameMode"] == 0
    assert out["nullRoles"] == 0
