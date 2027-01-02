"""Now stopped banner and Welcome footer share HP.startCommand and HP.shellQuote."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from node_run import node_run

ROOT = Path(__file__).resolve().parents[1]
APP_JS = ROOT / "atlas" / "static" / "app.js"
APP_HTML = ROOT / "atlas" / "static" / "app.html"
NOW_JS = ROOT / "atlas" / "static" / "views" / "now.js"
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
  this.listeners = {};
}
Node.prototype.appendChild = function (child) {
  this.children.push(child);
  return child;
};
Node.prototype.removeChild = function (child) {
  var i = this.children.indexOf(child);
  if (i >= 0) this.children.splice(i, 1);
  return child;
};
Object.defineProperty(Node.prototype, "firstChild", {
  get: function () { return this.children[0] || null; }
});
Object.defineProperty(Node.prototype, "textContent", {
  get: function () {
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
Node.prototype.addEventListener = function (type, fn) {
  (this.listeners[type] = this.listeners[type] || []).push(fn);
};
Node.prototype.click = function () {
  var list = (this.listeners.click || []).slice();
  for (var i = 0; i < list.length; i++) list[i]({});
};

function walk(node, acc) {
  acc.push(node);
  for (var i = 0; i < node.children.length; i++) walk(node.children[i], acc);
  return acc;
}
function flush() {
  return new Promise(function (resolve) { setImmediate(resolve); });
}

function makeSandbox(locPort) {
  var state = { tick: null, copied: [] };
  var doc = {
    title: "",
    head: new Node("head"),
    createElement: function (tag) { return new Node(tag); },
    createTextNode: function (text) {
      var n = new Node("#text");
      n._text = String(text);
      return n;
    },
    createRange: function () { return { selectNodeContents: function () {} }; },
    querySelector: function () { return null; },
    querySelectorAll: function () { return []; },
    getElementById: function () { return null; },
    addEventListener: function () {},
    removeEventListener: function () {}
  };
  var sb = {
    document: doc,
    location: { port: locPort || "", protocol: "http:", hash: "" },
    navigator: {
      clipboard: {
        writeText: function (v) { state.copied.push(String(v)); return Promise.resolve(); }
      }
    },
    getSelection: function () { return { removeAllRanges: function () {}, addRange: function () {} }; },
    setInterval: function (fn) { state.tick = fn; return 1; },
    clearInterval: function () { state.tick = null; },
    Date: Date,
    Intl: Intl,
    Promise: Promise,
    console: console,
    Math: Math,
    isNaN: isNaN,
    JSON: JSON,
    Object: Object
  };
  sb.window = sb;
  vm.createContext(sb);
  vm.runInContext(fs.readFileSync(process.argv[1], "utf8"), sb, { filename: "app.js" });
  vm.runInContext(fs.readFileSync(process.argv[2], "utf8"), sb, { filename: "now.js" });
  vm.runInContext(fs.readFileSync(process.argv[3], "utf8"), sb, { filename: "welcome.js" });
  return { sb: sb, state: state };
}

async function runCase(cfg) {
  var env = makeSandbox(cfg.locPort);
  var sb = env.sb;
  var state = env.state;
  var root = new Node("div");
  var step = 0;
  sb.HP.views.now.render(root, {
    api: function () {
      step += 1;
      if (cfg.data !== null && step === 1) return Promise.resolve(cfg.data);
      return Promise.reject(new Error("down"));
    }
  });
  await flush();
  if (cfg.data !== null && state.tick) {
    state.tick();
    await flush();
  }
  var nowAll = walk(root, []);
  var chip = nowAll.find(function (n) { return n.tag === "code" && n.className === "cmd"; });
  var copyBtn = nowAll.find(function (n) { return n.tag === "button" && n.textContent === "Copy command"; });
  if (copyBtn) {
    copyBtn.click();
    await flush();
  }
  if (root._hpStop) root._hpStop();

  var wroot = new Node("div");
  sb.location.hash = "#/welcome";
  sb.HP.views.welcome.render(wroot, {
    api: function () {
      if (cfg.data !== null) return Promise.resolve(cfg.data);
      return Promise.reject(new Error("down"));
    }
  });
  await flush();
  var wText = wroot.textContent;
  var m = wText.match(/You started this with ([^.]+)\./);
  if (wroot._hpStop) wroot._hpStop();

  var helper = typeof sb.HP.startCommand === "function"
    ? sb.HP.startCommand(cfg.data, { port: cfg.locPort || "" })
    : null;
  return {
    nowChip: chip ? chip.textContent : "",
    nowCopied: state.copied[0] || "",
    nowText: root.textContent,
    welcomeCmd: m ? m[1] : "",
    helper: helper
  };
}

(async function () {
  var baseEnv = makeSandbox("");
  var hasHelper = typeof baseEnv.sb.HP.startCommand === "function";
  var hasQuote = typeof baseEnv.sb.HP.shellQuote === "function";
  var quoted = hasQuote ? {
    safe: baseEnv.sb.HP.shellQuote("/tmp/a_b-c.d~+1"),
    spacedQuote: baseEnv.sb.HP.shellQuote("/tmp/my's lab")
  } : null;

  var cases = [
    { name: "noDataDefault", locPort: "", data: null },
    { name: "noDataPort", locPort: "4311", data: null },
    {
      name: "launcherDefault",
      locPort: "",
      data: { launcher: true, port: 4300, app_dir: "~/Heliopause", generated: "2026-10-22T14:24:00Z", counts: {}, needs_you: [], seats: { hq: [], lab: [], factory: [] }, moving: [] }
    },
    {
      name: "launcherCustom",
      locPort: "",
      data: { launcher: true, port: 4311, lab: "X", app_dir: "~/Heliopause", generated: "2026-10-22T14:24:00Z", counts: {}, needs_you: [], seats: { hq: [], lab: [], factory: [] }, moving: [] }
    },
    {
      name: "launcherQuotedLab",
      locPort: "",
      data: { launcher: true, port: 4300, lab: "/tmp/my's lab", app_dir: "~/Heliopause", generated: "2026-10-22T14:24:00Z", counts: {}, needs_you: [], seats: { hq: [], lab: [], factory: [] }, moving: [] }
    },
    {
      name: "cloneDefault",
      locPort: "",
      data: { port: 4300, app_dir: "~/Heliopause", generated: "2026-10-22T14:24:00Z", counts: {}, needs_you: [], seats: { hq: [], lab: [], factory: [] }, moving: [] }
    },
    {
      name: "cloneCustomQuoted",
      locPort: "",
      data: { port: 4311, lab: "/tmp/my's lab", app_dir: "/opt/hp", generated: "2026-10-22T14:24:00Z", counts: {}, needs_you: [], seats: { hq: [], lab: [], factory: [] }, moving: [] }
    },
    {
      name: "cloneOnlyLab",
      locPort: "",
      data: { port: 4300, lab: "X", app_dir: "~/Heliopause", generated: "2026-10-22T14:24:00Z", counts: {}, needs_you: [], seats: { hq: [], lab: [], factory: [] }, moving: [] }
    }
  ];
  var results = {};
  for (var i = 0; i < cases.length; i++) {
    results[cases[i].name] = await runCase(cases[i]);
  }
  process.stdout.write(JSON.stringify({
    hasHelper: hasHelper,
    hasQuote: hasQuote,
    quoted: quoted,
    results: results
  }));
})().catch(function (err) {
  console.error(err && err.stack ? err.stack : err);
  process.exit(1);
});
"""


def test_views_delegate_to_shared_start_command_helper() -> None:
    app_src = APP_JS.read_text(encoding="utf-8")
    now_src = NOW_JS.read_text(encoding="utf-8")
    welcome_src = WELCOME_JS.read_text(encoding="utf-8")
    html_src = APP_HTML.read_text(encoding="utf-8")

    assert 'src="/app.js"' in html_src
    assert "HP.shellQuote =" in app_src
    assert "HP.startCommand =" in app_src
    assert "HP.startCommand(" in now_src
    assert "HP.startCommand(" in welcome_src
    for src in (now_src, welcome_src):
        assert "function shellQuote" not in src
        assert "function formatStartCmd" not in src
        assert "heliopause up" not in src


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_shared_start_command_matches_in_helper_now_and_welcome() -> None:
    proc = node_run(
        _HARNESS, str(APP_JS), str(NOW_JS), str(WELCOME_JS),
        capture_output=True, text=True, timeout=30,
    )
    assert proc.returncode == 0, proc.stderr + proc.stdout
    out = json.loads(proc.stdout)
    assert out["hasHelper"] is True
    assert out["hasQuote"] is True
    assert out["quoted"] == {
        "safe": "/tmp/a_b-c.d~+1",
        "spacedQuote": "'/tmp/my'\\''s lab'",
    }

    expected = {
        "noDataDefault": ("heliopause up", "heliopause up"),
        "noDataPort": ("heliopause up --port 4311", "heliopause up --port 4311"),
        "launcherDefault": ("heliopause up", "heliopause up"),
        "launcherCustom": ("heliopause up --port 4311 --lab X", "heliopause up --port 4311 --lab X"),
        "launcherQuotedLab": ("heliopause up --lab '/tmp/my'\\''s lab'", "heliopause up --lab '/tmp/my'\\''s lab'"),
        "cloneDefault": ("python3 -B -m atlas up", "cd ~/Heliopause && python3 -B -m atlas up"),
        "cloneCustomQuoted": (
            "python3 -B -m atlas up --port 4311 --lab '/tmp/my'\\''s lab'",
            "cd /opt/hp && python3 -B -m atlas up --port 4311 --lab '/tmp/my'\\''s lab'",
        ),
        "cloneOnlyLab": ("python3 -B -m atlas up --lab X", "cd ~/Heliopause && python3 -B -m atlas up --lab X"),
    }
    for name, (cmd, full) in expected.items():
        got = out["results"][name]
        assert got["helper"]["cmd"] == cmd, name
        assert got["helper"]["full"] == full, name
        assert got["welcomeCmd"] == cmd, name
        assert got["nowChip"] == full, name
        assert got["nowCopied"] == full, name
