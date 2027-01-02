"""Unit tests for composer error/role handling, legacy banner wording, and shared duration formatter."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
APP_JS = ROOT / "atlas" / "static" / "app.js"
APP_HTML = ROOT / "atlas" / "static" / "app.html"
COMPOSER_JS = ROOT / "atlas" / "static" / "views" / "composer.js"
NOW_JS = ROOT / "atlas" / "static" / "views" / "now.js"
SETUP_JS = ROOT / "atlas" / "static" / "views" / "setup.js"

_DOM_STUB = r"""
const fs = require("fs");
const vm = require("vm");
function Node(tag) {
  this.tag = tag || "#text"; this.children = []; this.attrs = {};
  this._text = ""; this.className = ""; this.disabled = false; this.value = ""; this.id = ""; this.listeners = {};
}
Node.prototype.appendChild = function (c) { this.children.push(c); return c; };
Node.prototype.removeChild = function (c) { var i = this.children.indexOf(c); if (i >= 0) this.children.splice(i, 1); return c; };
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
function flush() { return new Promise(function (r) { setImmediate(r); }); }
"""

_COMPOSER_HARNESS = _DOM_STUB + r"""
function byAction(root, act) { return walk(root, []).find(function (n) { return n.getAttribute && n.getAttribute("data-action") === act; }) || null; }
function byId(root, id) { return walk(root, []).find(function (n) { return n.id === id; }) || null; }

var postHandler = null;
var capturedApi = null;
var viewRoot = new Node("div");
var sb = {
  document: {
    body: viewRoot,
    documentElement: new Node("html"),
    createElement: function (t) { return new Node(t); },
    createTextNode: function (s) { var n = new Node("#text"); n._text = String(s); return n; },
    getElementById: function (id) { return id === "hp-view" ? viewRoot : null; },
    querySelectorAll: function () { return []; },
    addEventListener: function () {},
    removeEventListener: function () {}
  },
  location: { hash: "#/now", port: "4300", host: "127.0.0.1:4300", protocol: "http:", reload: function () {} },
  localStorage: { getItem: function () { return null; }, setItem: function () {} },
  addEventListener: function () {},
  fetch: function (url, init) {
    if (url === "/api/roles") {
      return Promise.resolve({ ok: true, status: 200, json: function () { return Promise.resolve({ roles: { factory: ["cursor"] } }); } });
    }
    if (url === "/api/state") {
      return Promise.resolve({ ok: true, status: 200, json: function () { return Promise.resolve({ nonce: "n1" }); } });
    }
    return postHandler(url, init);
  },
  Date: Date, Promise: Promise, Error: Error, JSON: JSON, Object: Object, String: String, Math: Math,
  HP: { views: { now: { render: function (r, ctx) { capturedApi = ctx.api; } } } }
};
sb.window = sb;
vm.createContext(sb);
vm.runInContext(fs.readFileSync(process.argv[1], "utf8"), sb, { filename: "app.js" });
vm.runInContext(fs.readFileSync(process.argv[2], "utf8"), sb, { filename: "composer.js" });

async function testStatus(status, errorBody) {
  var host = new Node("div");
  postHandler = function () {
    return Promise.resolve({
      ok: false,
      status: status,
      json: function () { return Promise.resolve(errorBody); }
    });
  };
  sb.HP.composer.mount(host, {
    api: capturedApi,
    rolesState: { nodes: [{ id: "b", label: "Builder", role: "factory" }] }
  });
  byAction(host, "submit-test-message").click();
  await flush(); await flush(); await flush(); await flush();
  var bad = walk(host, []).find(function (n) { return n.className && n.className.indexOf("bad") >= 0; });
  return {
    text: bad ? bad.textContent : "",
    hasReload: !!byAction(host, "reload-page")
  };
}

(async function () {
  await flush(); await flush(); await flush();
  if (typeof capturedApi !== "function") throw new Error("app.js api not captured");
  var zeroNodes = sb.HP.composer.roleOptions({ nodes: [], roles: {} });
  var zeroHost = new Node("div");
  var zeroCalls = 0;
  sb.HP.composer.mount(zeroHost, {
    api: function () { zeroCalls += 1; return Promise.resolve({}); },
    rolesState: { nodes: [], roles: {} }
  });
  var zeroSel = byId(zeroHost, "hp-compose-to");
  var zeroBtn = byAction(zeroHost, "submit-test-message");
  zeroBtn.click();
  await flush();

  var s403Nonce = await testStatus(403, { error: "nonce" });
  var s403Len = await testStatus(403, { error: "length" });
  var s403Orig = await testStatus(403, { error: "origin" });
  var s400 = await testStatus(400, { error: "role has no nodes" });

  var deliveredHost = new Node("div");
  sb.HP.composer.mount(deliveredHost, {
    api: capturedApi,
    rolesState: { nodes: [{ id: "b", label: "Builder", role: "factory" }] },
    delivered: { res: { id: "msg-delivered-1", ms: 42 }, target: { first: "Builder" }, totalMsgs: 3 }
  });
  var deliveredOk = walk(deliveredHost, []).find(function (n) { return n.className && n.className.indexOf("result ok") >= 0; });

  process.stdout.write(JSON.stringify({
    zeroNodes: zeroNodes,
    zeroOptionsCount: zeroSel.children.length,
    zeroSelDisabled: zeroSel.disabled,
    zeroBtnDisabled: zeroBtn.disabled,
    zeroCalls: zeroCalls,
    s403Nonce: s403Nonce,
    s403Len: s403Len,
    s403Orig: s403Orig,
    s400: s400,
    deliveredText: deliveredOk ? deliveredOk.textContent : "",
    fmt: [sb.HP.fmtMs(0), sb.HP.fmtMs(99), sb.HP.fmtMs(100), sb.HP.fmtMs(1500)]
  }));
})();
"""

_LEGACY_HARNESS = _DOM_STUB + r"""
async function bannerFor(present) {
  var root = new Node("div");
  var sb = {
    document: {
      title: "",
      createElement: function (t) { return new Node(t); },
      createTextNode: function (s) { var n = new Node("#text"); n._text = String(s); return n; },
      getElementById: function () { return null; },
      addEventListener: function () {},
      removeEventListener: function () {}
    },
    localStorage: { getItem: function () { return null; }, setItem: function () {} },
    setInterval: function () { return 1; },
    clearInterval: function () {},
    Date: Date, Intl: Intl, Promise: Promise, Math: Math, isNaN: isNaN, JSON: JSON, Object: Object,
    HP: {
      views: {},
      rolesState: {
        mode: "own",
        migration: { legacy: true, legacy_present: present }
      }
    }
  };
  sb.window = sb;
  vm.createContext(sb);
  vm.runInContext(fs.readFileSync(process.argv[1], "utf8"), sb, { filename: "now.js" });
  sb.HP.views.now.render(root, {
    api: function () {
      return Promise.resolve({
        generated: "2026-10-22T14:24:00Z",
        sentence: "",
        counts: { messages_today: 0, tools_connected: 0, repos: 0 },
        needs_you: [],
        seats: { hq: [], lab: [], factory: [] },
        moving: [],
        github: false
      });
    }
  });
  await flush();
  var banner = walk(root, []).find(function (n) { return n.className && n.className.indexOf("hp-legacy-banner") >= 0; });
  if (root._hpStop) root._hpStop();
  return banner ? banner.textContent : "";
}

(async function () {
  var onlyCfg = await bannerFor([".atlas"]);
  var onlyLab = await bannerFor(["atlas-lab"]);
  var both = await bannerFor([".atlas", "atlas-lab"]);
  process.stdout.write(JSON.stringify({ onlyCfg: onlyCfg, onlyLab: onlyLab, both: both }));
})();
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_composer_error_reasons_and_zero_node_fallback() -> None:
    proc = subprocess.run(
        ["node", "-e", _COMPOSER_HARNESS, str(APP_JS), str(COMPOSER_JS)],
        capture_output=True, text=True, timeout=20, check=True,
    )
    out = json.loads(proc.stdout)
    assert out["zeroNodes"] == []
    assert out["zeroOptionsCount"] == 0
    assert out["zeroSelDisabled"] is True
    assert out["zeroBtnDisabled"] is True
    assert out["zeroCalls"] == 0

    assert out["s403Nonce"]["hasReload"] is True
    assert "access key has expired" in out["s403Nonce"]["text"]

    assert out["s403Len"]["hasReload"] is False
    assert "access key" not in out["s403Len"]["text"]
    assert "length" in out["s403Len"]["text"]

    assert out["s403Orig"]["hasReload"] is False
    assert "access key" not in out["s403Orig"]["text"]
    assert "origin" in out["s403Orig"]["text"]

    assert out["s400"]["hasReload"] is False
    assert "role has no nodes" in out["s400"]["text"]

    assert "Delivered" in out["deliveredText"]
    assert "Builder" in out["deliveredText"]
    assert "42 ms" in out["deliveredText"]
    assert "msg-delivered-1" in out["deliveredText"]
    assert "3 messages today" in out["deliveredText"]

    assert out["fmt"] == ["0 ms", "99 ms", "0.1 s", "1.5 s"]


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_legacy_banner_names_only_present_folders_and_drops_zero_changes() -> None:
    proc = subprocess.run(
        ["node", "-e", _LEGACY_HARNESS, str(NOW_JS)],
        capture_output=True, text=True, timeout=20, check=True,
    )
    out = json.loads(proc.stdout)
    for text in out.values():
        assert "with zero changes" not in text
    assert "~/.atlas" in out["onlyCfg"] and "~/atlas-lab" not in out["onlyCfg"]
    assert "~/atlas-lab" in out["onlyLab"] and "~/.atlas" not in out["onlyLab"]
    assert "~/.atlas" in out["both"] and "~/atlas-lab" in out["both"]


def test_single_duration_formatter_and_explicit_null_checks() -> None:
    static_files = list((ROOT / "atlas" / "static").rglob("*.js"))
    formatter_defs = [
        p.relative_to(ROOT).as_posix()
        for p in static_files
        if re.search(r'(?:function\s+fmt|HP\.fmtMs\s*=(?!=)|\(\s*v\s*/\s*1000\s*\)\.toFixed\(1\))', p.read_text(encoding="utf-8"))
    ]
    assert formatter_defs == ["atlas/static/app.js"], formatter_defs

    html = APP_HTML.read_text(encoding="utf-8")
    assert html.index('src="/app.js"') < html.index('src="/views/composer.js"')

    composer_src = COMPOSER_JS.read_text(encoding="utf-8")
    assert re.search(r"(?<![=!])(?:!=|==)\s*null\b", composer_src) is None
    assert "fmtMs(" in composer_src
    assert "fmtMeasured" not in SETUP_JS.read_text(encoding="utf-8")
