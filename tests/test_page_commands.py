"""User-visible commands match the INSTALL runbook: python3 -B -m atlas, never a bare heliopause."""

from __future__ import annotations

import ast
import json
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from atlas.job_report import job_prompt
from atlas.roles import new_message, send

ROOT = Path(__file__).resolve().parents[1]
FIX = ROOT / "tests" / "fixtures" / "copy" / "install-commands.md"
NOW = ROOT / "atlas" / "static" / "views" / "now.js"
WELCOME = ROOT / "atlas" / "static" / "views" / "welcome.js"
BARE = re.compile(r"\bheliopause (up|report|doctor|approve)\b")
BARE_NO_UP = re.compile(r"\bheliopause (report|doctor|approve)\b")
_LAUNCHER_UP_FILES = {"atlas/static/views/now.js", "atlas/static/views/welcome.js"}
_INSTALL = (
    "cd ~/Heliopause && python3 -B -m atlas up",
    "cd ~/Heliopause && python3 -B -m atlas doctor",
    "cd ~/Heliopause && python3 -B -m atlas report",
)

_BANNER = r"""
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

var tick = null;
var written = [];
var selected = [];
var document = {
  title: "",
  createElement: function (tag) { return new Node(tag); },
  createTextNode: function (text) {
    var node = new Node("#text");
    node._text = String(text);
    return node;
  },
  createRange: function () {
    return {
      selectNodeContents: function (node) { selected.push(node); }
    };
  },
  getElementById: function () { return null; },
  addEventListener: function () {},
  removeEventListener: function () {}
};
function clipOk(value) {
  written.push(String(value));
  return Promise.resolve();
}
var sandbox = {
  document: document,
  navigator: { clipboard: { writeText: clipOk } },
  getSelection: function () {
    return { removeAllRanges: function () {}, addRange: function () {} };
  },
  setInterval: function (fn) { tick = fn; return 1; },
  clearInterval: function () { tick = null; },
  Date: Date,
  Intl: Intl,
  Promise: Promise,
  console: console,
  Math: Math,
  isNaN: isNaN,
  JSON: JSON,
  Object: Object
};
sandbox.HP = { views: {} };
sandbox.window = sandbox;
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(process.argv[1], "utf8"), sandbox, { filename: "now.js" });

function flush() {
  return new Promise(function (resolve) { setImmediate(resolve); });
}
function payload(dir, port, lab, launcher) {
  var p = {
    app_dir: dir,
    generated: "2026-10-22T14:24:00Z",
    sentence: "",
    counts: { messages_today: 0, tools_connected: 0, repos: 0 },
    needs_you: [],
    seats: { hq: [], lab: [], factory: [] },
    moving: [],
    github: false
  };
  if (port !== undefined && port !== null) p.port = port;
  if (lab !== undefined && lab !== null) p.lab = lab;
  if (launcher) p.launcher = true;
  return p;
}
function copyButton(root) {
  var all = walk(root, []);
  for (var i = 0; i < all.length; i++) {
    if (all[i].tag === "button" && all[i].textContent === "Copy command") return all[i];
  }
  return null;
}
function chipOf(root) {
  var all = walk(root, []);
  for (var i = 0; i < all.length; i++) {
    if (all[i].tag === "code" && all[i].className === "cmd") return all[i];
  }
  return null;
}
function setClipboard(mode) {
  if (mode === "missing") {
    sandbox.navigator.clipboard = undefined;
    return;
  }
  if (mode === "reject") {
    sandbox.navigator.clipboard = {
      writeText: function () { return Promise.reject(new Error("denied")); }
    };
    return;
  }
  sandbox.navigator.clipboard = { writeText: clipOk };
}
async function bannerFor(dir, mode, port, lab, launcher) {
  var step = 0;
  var root = new Node("div");
  written = [];
  selected = [];
  setClipboard(mode || "ok");
  sandbox.HP.views.now.render(root, {
    api: function () {
      step += 1;
      if (step === 1) return Promise.resolve(payload(dir, port, lab, launcher));
      return Promise.reject(new Error("down"));
    }
  });
  await flush();
  tick();
  await flush();
  var chip = chipOf(root);
  var button = copyButton(root);
  if (!chip) throw new Error("no chip for " + dir);
  if (!button) throw new Error("no copy button for " + dir);
  var text = root.textContent;
  var parts = chip.children.map(function (node) { return { tag: node.tag, text: node.textContent }; });
  button.click();
  await flush();
  var out = {
    text: text,
    chip: chip.textContent,
    parts: parts,
    clipboard: written[0] || "",
    label: button.textContent,
    selected: selected.length === 1 && selected[0] === chip
  };
  if (root._hpStop) root._hpStop();
  return out;
}

(async function () {
  var home = await bannerFor("~/Heliopause", "ok");
  var opt = await bannerFor("/opt/hp", "ok");
  var missing = await bannerFor("~/Heliopause", "missing");
  var rejected = await bannerFor("/opt/hp", "reject");
  var custom = await bannerFor("~/Heliopause", "ok", 4311, "X");
  var spaced = await bannerFor("~/Heliopause", "ok", 4311, "/tmp/my lab");
  var onlyLab = await bannerFor("~/Heliopause", "ok", 4300, "X");
  var launcherHome = await bannerFor("~/Heliopause", "ok", 4300, null, true);
  var launcherCustom = await bannerFor("~/Heliopause", "ok", 4311, "X", true);
  var launcherSpaced = await bannerFor("~/Heliopause", "ok", 4311, "/tmp/my lab", true);
  var launcherOnlyLab = await bannerFor("~/Heliopause", "ok", 4300, "X", true);
  process.stdout.write(JSON.stringify({
    home: home, opt: opt, missing: missing, rejected: rejected,
    custom: custom, spaced: spaced, onlyLab: onlyLab,
    launcherHome: launcherHome, launcherCustom: launcherCustom,
    launcherSpaced: launcherSpaced, launcherOnlyLab: launcherOnlyLab
  }));
})().catch(function (err) {
  console.error(err && err.stack ? err.stack : err);
  process.exit(1);
});
"""


def _lines() -> list[str]:
    return FIX.read_text(encoding="utf-8").splitlines()


def _code_only(src: str) -> str:
    """Drop docstrings and full-line comments so a bare command may live only there."""
    tree = ast.parse(src)
    docs: set[int] = set()
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        if not node.body:
            continue
        first = node.body[0]
        value = getattr(first, "value", None)
        if isinstance(first, ast.Expr) and isinstance(value, ast.Constant) and isinstance(value.value, str):
            docs.update(range(first.lineno, (first.end_lineno or first.lineno) + 1))
    kept = []
    for number, line in enumerate(src.splitlines(), 1):
        if number in docs or line.lstrip().startswith("#"):
            kept.append("")
        else:
            kept.append(line)
    return "\n".join(kept)


def test_install_fixture_is_the_three_runbook_lines() -> None:
    assert _lines() == list(_INSTALL)


def test_sources_pin_install_commands() -> None:
    lines = _lines()
    doctor, report = lines[1], lines[2]
    messages = (ROOT / "atlas" / "static" / "views" / "messages.js").read_text(encoding="utf-8")
    today = (ROOT / "atlas" / "static" / "views" / "today.js").read_text(encoding="utf-8")
    setup = (ROOT / "atlas" / "static" / "views" / "setup.js").read_text(encoding="utf-8")
    brief = (ROOT / "atlas" / "role_brief.py").read_text(encoding="utf-8")
    job = new_message("lab", "board", "factory", "job", "Fix the gate", repo="atlas")
    assert report in messages
    assert report in job_prompt(job)
    assert report in brief
    assert report in today
    assert doctor in setup


def test_no_bare_heliopause_command() -> None:
    paths = sorted((ROOT / "atlas" / "static" / "views").glob("*.js"))
    paths += [
        ROOT / "atlas" / "static" / "app.js",
        ROOT / "atlas" / "static" / "app.html",
        ROOT / "atlas" / "role_brief.py",
    ]
    hits = [
        f"{path.relative_to(ROOT)}:{number}"
        for path in paths
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if (BARE_NO_UP if str(path.relative_to(ROOT)) in _LAUNCHER_UP_FILES else BARE).search(line)
    ]
    assert hits == []
    code = _code_only((ROOT / "atlas" / "job_report.py").read_text(encoding="utf-8"))
    assert BARE.search(code) is None


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_offline_banner_copies_the_shown_up_line() -> None:
    up = _lines()[0]
    proc = subprocess.run(
        ["node", "-e", _BANNER, str(NOW)],
        capture_output=True, text=True, timeout=30,
    )
    assert proc.returncode == 0, proc.stderr + proc.stdout
    out = json.loads(proc.stdout)
    home = out["home"]
    assert home["chip"] == up
    assert home["clipboard"] == home["chip"]
    assert home["label"] == "Copied"
    assert home["parts"] == [
        {"tag": "span", "text": "cd ~/Heliopause &&"},
        {"tag": "#text", "text": " "},
        {"tag": "span", "text": "python3 -B -m atlas up"},
    ]
    assert "Heliopause stopped at" in home["text"]
    assert "This page stopped updating. Start it again:" in home["text"]
    assert "Could not reach Heliopause on 127.0.0.1:" in home["text"]
    assert "Retry" in home["text"]
    assert "Reports sent while it was stopped may not arrive." in home["text"]
    assert "after it starts" not in home["text"]
    assert "doctor" not in home["text"]
    assert "Type:" not in home["text"]
    opt_up = "cd /opt/hp && python3 -B -m atlas up"
    opt = out["opt"]
    assert opt["chip"] == opt_up
    assert opt["clipboard"] == opt["chip"]
    assert "doctor" not in opt["text"]
    assert "Type:" not in opt["text"]
    for key in ("missing", "rejected"):
        row = out[key]
        assert row["selected"] is True
        assert row["label"] == "Copy command"
        assert row["clipboard"] == ""
        assert "doctor" not in row["text"]
        assert "Type:" not in row["text"]


def test_shown_path_under_home(monkeypatch, tmp_path: Path) -> None:
    from atlas.screens import _shown_path

    home = tmp_path / "h"
    home.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    assert _shown_path(home / "x") == "~/x"


def test_shown_path_outside_home(monkeypatch, tmp_path: Path) -> None:
    from atlas.screens import _shown_path

    home = tmp_path / "h"
    home.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    outside = tmp_path / "opt" / "hp"
    outside.mkdir(parents=True)
    assert _shown_path(outside) == str(outside.absolute())


def test_shown_path_space_is_quoted_absolute(monkeypatch, tmp_path: Path) -> None:
    from atlas.screens import _shown_path

    home = tmp_path / "h"
    home.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    spaced = home / "my lab"
    quoted = _shown_path(spaced)
    assert quoted == shlex.quote(str(spaced.absolute()))
    assert "~" not in quoted


def test_report_command_marks_the_job_done(tmp_path: Path) -> None:
    lab = tmp_path / "lab"
    job = new_message("lab", "board", "factory", "job", "Fix the gate")
    send(lab, job)
    proc = subprocess.run(
        [sys.executable, "-B", "-m", "atlas", "report", job["id"], "done", "--tests", "pass", "--lab", str(lab)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0, proc.stderr
    saved = json.loads((lab / ".heliopause" / "inbox" / "factory" / f"{job['id']}.json").read_text(encoding="utf-8"))
    assert saved["state"] == "done"


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_offline_banner_keeps_non_default_port_and_lab() -> None:
    proc = subprocess.run(["node", "-e", _BANNER, str(NOW)], capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, proc.stderr + proc.stdout
    out = json.loads(proc.stdout)
    assert out["custom"]["chip"] == "cd ~/Heliopause && python3 -B -m atlas up --port 4311 --lab X"
    assert out["custom"]["clipboard"] == out["custom"]["chip"]
    assert "127.0.0.1:4311" in out["custom"]["text"]
    assert out["spaced"]["chip"] == "cd ~/Heliopause && python3 -B -m atlas up --port 4311 --lab '/tmp/my lab'"
    assert out["spaced"]["clipboard"] == out["spaced"]["chip"]
    assert out["onlyLab"]["chip"] == "cd ~/Heliopause && python3 -B -m atlas up --lab X"
    assert out["launcherHome"]["chip"] == "heliopause up"
    assert out["launcherHome"]["clipboard"] == "heliopause up"
    assert "cd " not in out["launcherHome"]["chip"]
    assert out["launcherCustom"]["chip"] == "heliopause up --port 4311 --lab X"
    assert out["launcherCustom"]["clipboard"] == out["launcherCustom"]["chip"]
    assert out["launcherSpaced"]["chip"] == "heliopause up --port 4311 --lab '/tmp/my lab'"
    assert out["launcherOnlyLab"]["chip"] == "heliopause up --lab X"


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_welcome_footer_matches_start_route_and_defaults_to_launcher() -> None:
    script = r"""
const fs = require("fs"), vm = require("vm");
function N(t){this.tag=t||"#text";this.children=[];this.attrs={};this._t="";this.className="";this.listeners={};}
N.prototype.appendChild=function(c){this.children.push(c);return c;};
Object.defineProperty(N.prototype,"textContent",{get:function(){return this.children.length?this.children.map(function(c){return c.textContent;}).join(""):this._t;},set:function(v){this.children=[];this._t=String(v);}});
N.prototype.setAttribute=function(k,v){this.attrs[k]=String(v);};
N.prototype.addEventListener=function(t,f){(this.listeners[t]=this.listeners[t]||[]).push(f);};
var sb={document:{createElement:function(t){return new N(t);},createTextNode:function(t){var n=new N("#text");n._t=String(t);return n;},querySelector:function(){return null;},head:new N("head")},location:{hash:"#/welcome"},HP:{views:{}},Promise:Promise};
sb.window=sb; vm.createContext(sb);
vm.runInContext(fs.readFileSync(process.argv[1],"utf8"),sb,{filename:"welcome.js"});
function flush(){return new Promise(function(r){setImmediate(r);});}
async function run(nowResp){var r=new N("div");sb.HP.views.welcome.render(r,nowResp===undefined?{}:{api:function(){return Promise.resolve(nowResp);}});await flush();return r.textContent;}
(async function(){
  process.stdout.write(JSON.stringify({
    noData: await run(undefined),
    launcher: await run({launcher:true,port:4311}),
    clone: await run({app_dir:"~/Heliopause",port:4300})
  }));
})();
"""
    proc = subprocess.run(["node", "-e", script, str(WELCOME)], capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, proc.stderr + proc.stdout
    out = json.loads(proc.stdout)
    assert "You started this with heliopause up." in out["noData"]
    assert "You started this with heliopause up --port 4311." in out["launcher"]
    assert "You started this with python3 -B -m atlas up." in out["clone"]


def test_screens_now_and_live_server_expose_non_default_port_and_lab(tmp_path: Path) -> None:
    import os, socket, time, urllib.request
    from atlas import init, screens

    lab = tmp_path / "custom-lab"
    init.ensure(lab)
    plain = screens.now(lab)
    assert "port" not in plain and "lab" not in plain
    custom = screens.now(lab, port=4311, lab_arg="X")
    assert custom["port"] == 4311 and custom["lab"] == "X"

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    home = tmp_path / "home"
    home.mkdir()
    env = {k: v for k, v in os.environ.items() if not k.startswith(("ATLAS_", "HELIOPAUSE_"))}
    env.update(HOME=str(home), TMPDIR=str(tmp_path), PYTHONPATH=str(ROOT),
               PYTHONDONTWRITEBYTECODE="1", NO_PROXY="127.0.0.1,localhost", no_proxy="127.0.0.1,localhost")
    proc = subprocess.Popen(
        [sys.executable, "-B", "-m", "heliopause", "up", "--port", str(port), "--lab", str(lab)],
        cwd=ROOT, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
    )
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        deadline = time.monotonic() + 12.0
        body = None
        while time.monotonic() < deadline:
            try:
                with opener.open(f"http://127.0.0.1:{port}/api/now", timeout=1.0) as res:
                    if res.status == 200:
                        body = json.loads(res.read().decode("utf-8"))
                        break
            except Exception:
                time.sleep(0.1)
        assert body is not None, "server did not respond on /api/now"
        assert body.get("port") == port
        assert body.get("lab") == str(lab)
        assert body.get("launcher") is True
    finally:
        proc.terminate()
        proc.wait(timeout=10)


def _free_port() -> int:
    import socket

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _raw_get_now(port: int, host_header: str) -> tuple[int, bytes]:
    import http.client

    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5.0)
    try:
        conn.putrequest("GET", "/api/now", skip_host=True)
        conn.putheader("Host", host_header)
        conn.endheaders()
        resp = conn.getresponse()
        return resp.status, resp.read()
    finally:
        conn.close()


def _wait_now_json(port: int, deadline_s: float = 12.0) -> dict:
    import time

    deadline = time.monotonic() + deadline_s
    while time.monotonic() < deadline:
        try:
            code, raw = _raw_get_now(port, f"127.0.0.1:{port}")
            if code == 200:
                return json.loads(raw.decode("utf-8"))
        except Exception:
            pass
        time.sleep(0.1)
    raise AssertionError(f"server on 127.0.0.1:{port} did not answer 200 on /api/now")


def _clean_env(tmp_path: Path, home: Path, extra: dict[str, str] | None = None) -> dict[str, str]:
    import os

    env = {k: v for k, v in os.environ.items() if not k.startswith(("ATLAS_", "HELIOPAUSE_"))}
    env.update(
        HOME=str(home),
        TMPDIR=str(tmp_path),
        PYTHONPATH=str(ROOT),
        PYTHONDONTWRITEBYTECODE="1",
        NO_PROXY="127.0.0.1,localhost",
        no_proxy="127.0.0.1,localhost",
    )
    if extra:
        env.update(extra)
    return env


def test_api_now_omits_lab_for_default_lab(tmp_path: Path) -> None:
    from atlas import init

    home = tmp_path / "home"
    home.mkdir()
    init.ensure(home / "heliopause-lab")
    port = _free_port()
    proc = subprocess.Popen(
        [sys.executable, "-B", "-m", "heliopause", "up", "--port", str(port)],
        cwd=ROOT,
        env=_clean_env(tmp_path, home),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    try:
        body = _wait_now_json(port)
        assert body.get("port") == port
        assert body.get("mode") == "own"
        assert "lab" not in body
    finally:
        proc.terminate()
        proc.wait(timeout=10)


def test_api_now_omits_lab_in_sample_and_demo_modes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace
    from atlas import __main__ as atlas_main, init, lifecycle

    home = tmp_path / "home"
    home.mkdir()
    custom_lab = tmp_path / "non-default-lab"
    init.ensure(custom_lab)

    # Sample mode (heliopause up --demo) omits lab even when HELIOPAUSE_LAB is set in the environment.
    sample_port = _free_port()
    sample_proc = subprocess.Popen(
        [sys.executable, "-B", "-m", "heliopause", "up", "--demo", "--port", str(sample_port)],
        cwd=ROOT,
        env=_clean_env(tmp_path, home, {"HELIOPAUSE_LAB": str(custom_lab)}),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    try:
        sample_body = _wait_now_json(sample_port)
        assert sample_body.get("mode") == "sample"
        assert "lab" not in sample_body
    finally:
        sample_proc.terminate()
        sample_proc.wait(timeout=10)

    # Demo mode (python -m atlas --demo) omits lab even with ATLAS_LAB / HELIOPAUSE_LAB pointing to a custom lab.
    demo_port = _free_port()
    demo_proc = subprocess.Popen(
        [sys.executable, "-B", "-m", "atlas", "--demo", "--no-ring", "--root", str(custom_lab), "--port", str(demo_port)],
        cwd=ROOT,
        env=_clean_env(tmp_path, home, {"ATLAS_LAB": str(custom_lab), "HELIOPAUSE_LAB": str(custom_lab)}),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    try:
        demo_body = _wait_now_json(demo_port)
        assert demo_body.get("mode") == "own"
        assert "lab" not in demo_body
    finally:
        demo_proc.terminate()
        demo_proc.wait(timeout=10)

    # Pin each branch of _non_default_lab independently: sample_dir alone, demo alone, default lab, and custom lab.
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("HELIOPAUSE_LAB", str(custom_lab))
    monkeypatch.setattr(lifecycle, "get_orig_exec", lambda: None)
    assert atlas_main._non_default_lab(SimpleNamespace(sample_dir=custom_lab, demo=False), custom_lab) is None
    assert atlas_main._non_default_lab(SimpleNamespace(sample_dir=None, demo=True), custom_lab) is None
    assert atlas_main._non_default_lab(SimpleNamespace(sample_dir=None, demo=False), home / "heliopause-lab") is None
    assert atlas_main._non_default_lab(SimpleNamespace(sample_dir=None, demo=False), custom_lab) == str(custom_lab)


def test_api_now_refuses_non_loopback_host_header(tmp_path: Path) -> None:
    from atlas import init

    home = tmp_path / "home"
    home.mkdir()
    custom_lab = tmp_path / "custom-lab"
    init.ensure(custom_lab)
    port = _free_port()
    proc = subprocess.Popen(
        [sys.executable, "-B", "-m", "heliopause", "up", "--port", str(port), "--lab", str(custom_lab)],
        cwd=ROOT,
        env=_clean_env(tmp_path, home),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    try:
        body = _wait_now_json(port)
        assert body.get("lab") == str(custom_lab)

        code_lh, raw_lh = _raw_get_now(port, f"localhost:{port}")
        assert code_lh == 200 and json.loads(raw_lh.decode("utf-8")).get("lab") == str(custom_lab)

        for bad_host in (f"evil.example:{port}", f"127.0.0.1.evil.example:{port}", f"127.0.0.1:{port + 1}"):
            code, raw = _raw_get_now(port, bad_host)
            assert code == 403, f"expected 403 for Host={bad_host!r}, got {code}"
            assert raw == b"", f"expected empty body for Host={bad_host!r}, got {raw!r}"
    finally:
        proc.terminate()
        proc.wait(timeout=10)
