"""Regression tests for running Heliopause without a lab folder vs stopped.

A real server started without --lab answers 404 {"error": "no lab"} on
/api/now. The page must explain that no lab folder is connected and show how
to restart with --lab, rather than saying the server stopped. An unreachable
server must still show the stopped message.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from http.client import HTTPConnection
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
_LISTEN_RE = re.compile(r"http://127\.0\.0\.1:(\d+)/")

_HARNESS = r"""
const vm = require("vm");
function Node(tag) {
  this.tag = tag || "#text"; this.children = []; this.parentNode = null;
  this.attrs = {}; this._text = ""; this.className = ""; this.style = {};
  this.hidden = false; this.disabled = false; this.type = ""; this.id = "";
  this.src = ""; this.href = ""; this.listeners = {};
  var self = this;
  this.classList = {
    toggle: function (name, force) {
      var parts = self.className.split(/\s+/).filter(Boolean), has = parts.indexOf(name) >= 0;
      var on = force === undefined ? !has : !!force;
      if (on && !has) parts.push(name);
      if (!on) parts = parts.filter(function (p) { return p !== name; });
      self.className = parts.join(" "); return on;
    }
  };
}
Node.prototype.appendChild = function (c) {
  c.parentNode = this; this.children.push(c);
  if (typeof this._onAppend === "function") this._onAppend(c);
  return c;
};
Node.prototype.removeChild = function (c) {
  var i = this.children.indexOf(c);
  if (i >= 0) this.children.splice(i, 1);
  c.parentNode = null; return c;
};
Object.defineProperty(Node.prototype, "firstChild", { get: function () { return this.children[0] || null; } });
Object.defineProperty(Node.prototype, "textContent", {
  get: function () {
    return this.children.length ? this.children.map(function (c) { return c.textContent; }).join("") : this._text;
  },
  set: function (v) { this.children = []; this._text = String(v); }
});
Node.prototype.setAttribute = function (k, v) { this.attrs[k] = String(v); };
Node.prototype.getAttribute = function (k) { return Object.prototype.hasOwnProperty.call(this.attrs, k) ? this.attrs[k] : null; };
Node.prototype.removeAttribute = function (k) { delete this.attrs[k]; };
Node.prototype.addEventListener = function (t, fn) { (this.listeners[t] = this.listeners[t] || []).push(fn); };
Node.prototype.removeEventListener = function (t, fn) {
  var list = this.listeners[t] || [], i = list.indexOf(fn);
  if (i >= 0) list.splice(i, 1);
};
Node.prototype.click = function () { (this.listeners.click || []).slice().forEach(function (fn) { fn({}); }); };
Node.prototype.querySelectorAll = function () { return []; };

function walk(n, fn) { fn(n); n.children.forEach(function (c) { walk(c, fn); }); }
function findById(root, id) {
  var found = null; walk(root, function (n) { if (!found && n.id === id) found = n; }); return found;
}
function sleep(ms) { return new Promise(function (r) { setTimeout(r, ms); }); }

(async function () {
  var cfg = JSON.parse(process.argv[1]), origin = cfg.origin, assets = cfg.assets || {};
  var copied = [], reqs = [], intervals = [], body = new Node("body");
  var view = new Node("div"); view.id = "hp-view";
  var liveNarrow = new Node("span"); liveNarrow.id = "hp-live-narrow"; liveNarrow.textContent = "Live";
  var badge = new Node("span"); badge.id = "hp-now-badge"; badge.hidden = true;
  [view, liveNarrow, badge, "hp-priv", "hp-addr", "hp-mid-priv"].forEach(function (x) {
    if (typeof x === "string") { var n = new Node("span"); n.id = x; body.appendChild(n); }
    else body.appendChild(x);
  });
  function fetchFromOrigin(rawUrl, init) {
    var target = new URL(String(rawUrl), origin).toString();
    reqs.push(new URL(target).pathname);
    return fetch(target, init);
  }
  function assetText(path) {
    if (Object.prototype.hasOwnProperty.call(assets, path)) return Promise.resolve(assets[path]);
    return fetchFromOrigin(path).then(function (r) {
      if (!r.ok) throw new Error("HTTP " + r.status + " for " + path);
      return r.text();
    });
  }
  var doc = {
    title: "Heliopause", documentElement: new Node("html"), body: body, activeElement: null,
    createElement: function (t) { return new Node(t); },
    createTextNode: function (t) { var n = new Node("#text"); n._text = String(t); return n; },
    getElementById: function (id) { return findById(body, id); },
    querySelectorAll: function () { return []; },
    addEventListener: function () {}, removeEventListener: function () {}
  };
  var url = new URL(origin);
  var sb = {
    document: doc,
    location: { protocol: url.protocol, host: url.host, port: url.port, hash: "#/now", reload: function () {} },
    localStorage: { getItem: function () { return null; }, setItem: function () {} },
    navigator: { clipboard: { writeText: function (t) { copied.push(String(t)); return Promise.resolve(); } } },
    matchMedia: function () { return { matches: false, addEventListener: function () {}, removeEventListener: function () {} }; },
    addEventListener: function () {}, removeEventListener: function () {},
    fetch: fetchFromOrigin,
    setInterval: function (fn, ms) { var id = setInterval(fn, ms); intervals.push(id); return id; },
    clearInterval: clearInterval, setTimeout: setTimeout, clearTimeout: clearTimeout,
    Date: Date, Intl: Intl, Promise: Promise, Error: Error, JSON: JSON,
    Object: Object, String: String, Math: Math, Map: Map, Set: Set, isNaN: isNaN, console: console
  };
  sb.window = sb; vm.createContext(sb);
  body._onAppend = function (child) {
    if (child.tag !== "script" || !child.src) return;
    assetText(child.src).then(function (code) {
      vm.runInContext(code, sb, { filename: child.src });
      if (typeof child.onload === "function") child.onload();
    }, function () { if (typeof child.onerror === "function") child.onerror(); });
  };
  vm.runInContext(await assetText("/app.js"), sb, { filename: "/app.js" });
  function hasAlert() {
    var hit = false; walk(view, function (n) { if (n.getAttribute("role") === "alert") hit = true; }); return hit;
  }
  var deadline = Date.now() + 5000;
  while (Date.now() < deadline && !hasAlert()) await sleep(25);
  var buttons = [], connectBtn = null, copyBtn = null;
  walk(view, function (n) {
    if (n.tag === "button") {
      buttons.push(n.textContent);
      if (n.textContent === "Connect a tool") connectBtn = n;
      if (n.textContent === "Copy command") copyBtn = n;
    }
  });
  var titleEl = findById(view, "hp-no-lab-title");
  var stepsEl = findById(view, "hp-no-lab-steps");
  var stepsHiddenBefore = stepsEl ? stepsEl.hidden : null;
  var expandedBefore = connectBtn ? connectBtn.getAttribute("aria-expanded") : null;
  if (cfg.clickConnect && connectBtn) { connectBtn.click(); await sleep(25); }
  var stepsHiddenAfter = stepsEl ? stepsEl.hidden : null;
  var expandedAfter = connectBtn ? connectBtn.getAttribute("aria-expanded") : null;
  if (cfg.clickCopy && copyBtn) { copyBtn.click(); await sleep(25); }
  var liveHead = findById(view, "hp-live");
  var out = {
    text: view.textContent, title: titleEl ? titleEl.textContent : "",
    live: liveHead ? liveHead.textContent : "",
    liveClass: liveHead ? liveHead.className : "", liveNarrow: liveNarrow.textContent,
    hasAlert: hasAlert(), buttons: buttons, copied: copied, requests: reqs,
    stepsHiddenBefore: stepsHiddenBefore, stepsHiddenAfter: stepsHiddenAfter,
    expandedBefore: expandedBefore, expandedAfter: expandedAfter
  };
  if (typeof view._hpStop === "function") view._hpStop();
  intervals.forEach(clearInterval);
  process.stdout.write(JSON.stringify(out));
  process.exit(0);
})().catch(function (err) { console.error(err && err.stack ? err.stack : err); process.exit(1); });
"""


def _start_no_lab_server(home: Path) -> tuple[subprocess.Popen[str], int]:
    env = {k: v for k, v in os.environ.items() if k not in ("ATLAS_LAB", "HELIOPAUSE_LAB")}
    env["HOME"] = str(home)
    proc = subprocess.Popen(
        [sys.executable, "-B", "-m", "atlas", "--port", "0", "--root", str(home), "--no-ring"],
        cwd=str(ROOT), env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    assert proc.stdout is not None
    line = proc.stdout.readline()
    match = _LISTEN_RE.search(line)
    if match is None:
        proc.terminate()
        _out, err = proc.communicate(timeout=5)
        raise AssertionError(f"server did not print listen URL; stdout={line!r} stderr={err!r}")
    return proc, int(match.group(1))


def _stop_server(proc: subprocess.Popen[str]) -> None:
    if proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=5)


def _get(port: int, path: str) -> tuple[int, bytes]:
    conn = HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.request("GET", path, headers={"Host": f"127.0.0.1:{port}"})
        resp = conn.getresponse()
        return resp.status, resp.read()
    finally:
        conn.close()


def _run_page(
    origin: str,
    assets: dict[str, str] | None = None,
    click_copy: bool = False,
    click_connect: bool = False,
) -> dict:
    payload = json.dumps({
        "origin": origin,
        "assets": assets or {},
        "clickCopy": click_copy,
        "clickConnect": click_connect,
    })
    proc = subprocess.run(["node", "-e", _HARNESS, payload], capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, proc.stderr + proc.stdout
    return json.loads(proc.stdout)


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_no_lab_server_shows_no_lab_message(tmp_path: Path) -> None:
    proc, port = _start_no_lab_server(tmp_path)
    try:
        page_status, page_body = _get(port, "/")
        api_status, api_body = _get(port, "/api/now")
        assert page_status == 200 and "/app.js" in page_body.decode("utf-8")
        assert api_status == 404 and json.loads(api_body.decode("utf-8")) == {"error": "no lab"}
        out = _run_page(f"http://127.0.0.1:{port}", click_connect=True, click_copy=True)
    finally:
        _stop_server(proc)
    cmd = f"python3 -B -m atlas up --lab /path/to/lab --port {port}"
    assert out["hasAlert"] is True and "/api/now" in out["requests"]
    assert out["title"] == "Nothing connected yet"
    assert "Connect one of your AI tools and its work shows up here." in out["text"]
    assert "Connect a tool" in out["buttons"]
    assert out["stepsHiddenBefore"] is True and out["expandedBefore"] == "false"
    assert out["stepsHiddenAfter"] is False and out["expandedAfter"] == "true"
    assert cmd in out["text"]
    assert "Copy command" in out["buttons"] and "Retry" in out["buttons"]
    assert out["copied"] == [cmd]
    assert out["live"] == "Nothing connected yet" and out["liveNarrow"] == "Nothing connected yet"
    assert "off" in out["liveClass"].split()
    assert "Heliopause stopped" not in out["text"]
    assert "Offline" not in out["text"] and "Offline" not in out["live"]


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_stopped_server_shows_stopped_message(tmp_path: Path) -> None:
    proc, port = _start_no_lab_server(tmp_path)
    try:
        app_status, app_js = _get(port, "/app.js")
        now_status, now_js = _get(port, "/views/now.js")
        assert app_status == 200 and now_status == 200
        assets = {"/app.js": app_js.decode("utf-8"), "/views/now.js": now_js.decode("utf-8")}
    finally:
        _stop_server(proc)
    out = _run_page(f"http://127.0.0.1:{port}", assets=assets)
    assert out["hasAlert"] is True and "/api/now" in out["requests"]
    assert "Heliopause stopped at" in out["text"]
    assert out["live"].startswith("Offline since ")
    assert "Nothing connected yet" not in out["text"]
