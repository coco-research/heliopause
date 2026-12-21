"""Version mismatch regression tests for old server serving new page assets.

The first test is intentionally red on main until the server exposes a version
and the page distinguishes an outdated server (HTTP 404 on /api/now) from a
stopped server (unreachable socket).
"""

from __future__ import annotations

import json
import shutil
import subprocess
import threading
from http.client import HTTPConnection
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from atlas.__main__ import Handler, _Server

_HARNESS = r"""
const vm = require("vm");

function Node(tag) {
  this.tag = tag || "#text";
  this.children = [];
  this.parentNode = null;
  this.attrs = {};
  this._text = "";
  this.className = "";
  this.style = {};
  this.hidden = false;
  this.disabled = false;
  this.type = "";
  this.id = "";
  this.src = "";
  this.href = "";
  this.listeners = {};
}
Node.prototype.appendChild = function (child) {
  child.parentNode = this;
  this.children.push(child);
  if (typeof this._onAppend === "function") this._onAppend(child);
  return child;
};
Node.prototype.removeChild = function (child) {
  var i = this.children.indexOf(child);
  if (i >= 0) this.children.splice(i, 1);
  child.parentNode = null;
  return child;
};
Object.defineProperty(Node.prototype, "firstChild", {
  get: function () { return this.children[0] || null; }
});
Object.defineProperty(Node.prototype, "textContent", {
  get: function () {
    if (this.tag === "#text") return this._text;
    if (this.children.length) return this.children.map(function (c) { return c.textContent; }).join("");
    return this._text;
  },
  set: function (v) {
    this.children = [];
    this._text = String(v);
  }
});
Node.prototype.setAttribute = function (k, v) { this.attrs[k] = String(v); };
Node.prototype.getAttribute = function (k) {
  return Object.prototype.hasOwnProperty.call(this.attrs, k) ? this.attrs[k] : null;
};
Node.prototype.removeAttribute = function (k) { delete this.attrs[k]; };
Node.prototype.addEventListener = function (type, fn) {
  (this.listeners[type] = this.listeners[type] || []).push(fn);
};
Node.prototype.removeEventListener = function (type, fn) {
  var list = this.listeners[type] || [];
  var i = list.indexOf(fn);
  if (i >= 0) list.splice(i, 1);
};
Node.prototype.querySelectorAll = function () { return []; };

function findById(root, id) {
  var found = null;
  function walk(node) {
    if (found) return;
    if (node.id === id) { found = node; return; }
    for (var i = 0; i < node.children.length; i++) walk(node.children[i]);
  }
  walk(root);
  return found;
}

function hasAlert(node) {
  if (node.getAttribute("role") === "alert") return true;
  for (var i = 0; i < node.children.length; i++) {
    if (hasAlert(node.children[i])) return true;
  }
  return false;
}

function sleep(ms) { return new Promise(function (r) { setTimeout(r, ms); }); }

(async function () {
  var cfg = JSON.parse(process.argv[1]);
  var origin = cfg.origin;
  var assets = cfg.assets || {};
  var docEl = new Node("html");
  var body = new Node("body");
  var view = new Node("div");
  view.id = "hp-view";
  var liveNarrow = new Node("span");
  liveNarrow.id = "hp-live-narrow";
  liveNarrow.textContent = "Live";
  var badge = new Node("span");
  badge.id = "hp-now-badge";
  badge.hidden = true;
  var priv = new Node("span");
  priv.id = "hp-priv";
  var addr = new Node("span");
  addr.id = "hp-addr";
  var midPriv = new Node("p");
  midPriv.id = "hp-mid-priv";
  [view, liveNarrow, badge, priv, addr, midPriv].forEach(function (n) { body.appendChild(n); });

  var intervals = [];
  var sandbox;
  var reqs = [];
  function fetchFromOrigin(rawUrl, init) {
    var target = new URL(String(rawUrl), origin).toString();
    reqs.push(new URL(target).pathname);
    return fetch(target, init);
  }

  var document = {
    title: "Heliopause",
    documentElement: docEl,
    body: body,
    activeElement: null,
    createElement: function (tag) { return new Node(tag); },
    createTextNode: function (text) {
      var n = new Node("#text");
      n._text = String(text);
      return n;
    },
    getElementById: function (id) { return findById(body, id); },
    querySelectorAll: function () { return []; },
    addEventListener: function () {},
    removeEventListener: function () {}
  };

  body._onAppend = function (child) {
    if (child.tag !== "script" || !child.src) return;
    var path = child.src;
    var load = Object.prototype.hasOwnProperty.call(assets, path)
      ? Promise.resolve(assets[path])
      : fetchFromOrigin(path).then(function (r) {
          if (!r.ok) throw new Error("HTTP " + r.status + " for " + path);
          return r.text();
        });
    load.then(function (code) {
      vm.runInContext(code, sandbox, { filename: path });
      if (typeof child.onload === "function") child.onload();
    }, function () {
      if (typeof child.onerror === "function") child.onerror();
    });
  };

  var url = new URL(origin);
  sandbox = {
    document: document,
    location: { protocol: url.protocol, host: url.host, port: url.port, hash: "#/now", reload: function () {} },
    localStorage: { getItem: function () { return null; }, setItem: function () {} },
    navigator: { clipboard: { writeText: function () { return Promise.resolve(); } } },
    matchMedia: function () { return { matches: false, addEventListener: function () {}, removeEventListener: function () {} }; },
    addEventListener: function () {},
    removeEventListener: function () {},
    fetch: fetchFromOrigin,
    setInterval: function (fn, ms) { var id = setInterval(fn, ms); intervals.push(id); return id; },
    clearInterval: clearInterval,
    setTimeout: setTimeout,
    clearTimeout: clearTimeout,
    Date: Date, Intl: Intl, Promise: Promise, Error: Error, JSON: JSON,
    Object: Object, String: String, Math: Math, Map: Map, Set: Set, isNaN: isNaN, console: console
  };
  sandbox.window = sandbox;
  vm.createContext(sandbox);

  var appCode = Object.prototype.hasOwnProperty.call(assets, "/app.js")
    ? assets["/app.js"]
    : await fetchFromOrigin("/app.js").then(function (r) { return r.text(); });
  vm.runInContext(appCode, sandbox, { filename: "/app.js" });

  var deadline = Date.now() + 5000;
  while (Date.now() < deadline && !hasAlert(view)) {
    await sleep(25);
  }
  var out = {
    text: view.textContent,
    live: liveNarrow.textContent,
    hasAlert: hasAlert(view),
    requests: reqs
  };
  if (typeof view._hpStop === "function") view._hpStop();
  intervals.forEach(clearInterval);
  process.stdout.write(JSON.stringify(out));
  process.exit(0);
})().catch(function (err) {
  console.error(err && err.stack ? err.stack : err);
  process.exit(1);
});
"""


def _start_old_server(root: Path):
    """Serve current static files while returning 404 on newer /api/now and /api/roles routes."""

    class OldServerHandler(Handler):
        def _respond(self, head: bool):
            if not self._host_ok():
                return
            if urlsplit(self.path).path in ("/api/now", "/api/roles"):
                self._send(404, b"", "text/plain", head=head)
                return
            super()._respond(head)

    server = _Server(("127.0.0.1", 0), OldServerHandler)
    server.root = root
    server.owner_name = "Owner"
    server.token = "test-token"
    server.ui_nonce = "test-nonce"
    server.demo = False
    server.sample_dir = None
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread


def _get(port: int, path: str) -> tuple[int, bytes]:
    conn = HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.request("GET", path, headers={"Host": f"127.0.0.1:{port}"})
        resp = conn.getresponse()
        return resp.status, resp.read()
    finally:
        conn.close()


def _run_page(origin: str, assets: dict[str, str] | None = None) -> dict:
    payload = json.dumps({"origin": origin, "assets": assets or {}})
    proc = subprocess.run(
        ["node", "-e", _HARNESS, payload],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0, proc.stderr + proc.stdout
    return json.loads(proc.stdout)


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_old_server_new_page_shows_update_message(tmp_path: Path) -> None:
    server, thread = _start_old_server(tmp_path)
    try:
        port = server.server_address[1]
        page_status, page_body = _get(port, "/")
        api_status, _api_body = _get(port, "/api/now")
        assert page_status == 200
        assert "/app.js" in page_body.decode("utf-8")
        assert api_status == 404

        out = _run_page(f"http://127.0.0.1:{port}")
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)

    assert out["hasAlert"] is True
    assert "/api/now" in out["requests"]
    assert "Heliopause was updated. Restart it to finish" in out["text"], (
        f"Expected update message when live old server returned 404 on /api/now, "
        f"got: {out['text']!r}"
    )
    assert "Heliopause stopped" not in out["text"]


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_stopped_server_shows_stopped_message(tmp_path: Path) -> None:
    server, thread = _start_old_server(tmp_path)
    try:
        port = server.server_address[1]
        app_status, app_js = _get(port, "/app.js")
        now_status, now_js = _get(port, "/views/now.js")
        assert app_status == 200
        assert now_status == 200
        assets = {
            "/app.js": app_js.decode("utf-8"),
            "/views/now.js": now_js.decode("utf-8"),
        }
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)

    out = _run_page(f"http://127.0.0.1:{port}", assets=assets)
    assert out["hasAlert"] is True
    assert "/api/now" in out["requests"]
    assert "Heliopause stopped at" in out["text"]
    assert "Heliopause was updated" not in out["text"]
