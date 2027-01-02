"""Now stopped banner and Welcome footer share HP.startCommand and HP.shellQuote."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from atlas import init, screens
from node_run import node_run

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "atlas" / "static"
APP_JS, APP_HTML, NOW_JS, WELCOME_JS = STATIC / "app.js", STATIC / "app.html", STATIC / "views" / "now.js", STATIC / "views" / "welcome.js"

_HARNESS = r"""
const fs = require("fs"), vm = require("vm");
function N(t) { this.tag = t || "#text"; this.children = []; this.attrs = {}; this._t = ""; this.className = ""; this.ev = {}; }
N.prototype.appendChild = function (c) { this.children.push(c); return c; };
N.prototype.removeChild = function (c) { var i = this.children.indexOf(c); if (i >= 0) this.children.splice(i, 1); return c; };
Object.defineProperty(N.prototype, "firstChild", { get: function () { return this.children[0] || null; } });
Object.defineProperty(N.prototype, "textContent", { get: function () { return this.children.length ? this.children.map((c) => c.textContent).join("") : this._t; }, set: function (v) { this.children = []; this._t = String(v); } });
N.prototype.setAttribute = function (k, v) { this.attrs[k] = String(v); };
N.prototype.getAttribute = function (k) { return Object.prototype.hasOwnProperty.call(this.attrs, k) ? this.attrs[k] : null; };
N.prototype.addEventListener = function (t, f) { (this.ev[t] = this.ev[t] || []).push(f); }; N.prototype.click = function () { (this.ev.click || []).slice().forEach((f) => f({})); };
const walk = (n, a) => (a.push(n), n.children.forEach((c) => walk(c, a)), a), flush = () => new Promise((r) => setImmediate(r));
function env(port) {
  var st = { tick: null, copied: [] }, noop = function () {}, nil = function () { return null; };
  var sb = {
    document: { title: "", head: new N("head"), createElement: (t) => new N(t), createRange: () => ({ selectNodeContents: noop }),
      createTextNode: (s) => { var n = new N("#text"); n._t = String(s); return n; },
      querySelector: nil, querySelectorAll: () => [], getElementById: nil, addEventListener: noop, removeEventListener: noop },
    location: { port: port || "", protocol: "http:", hash: "" },
    navigator: { clipboard: { writeText: (v) => (st.copied.push(String(v)), Promise.resolve()) } },
    getSelection: () => ({ removeAllRanges: noop, addRange: noop }),
    setInterval: (f) => ((st.tick = f), 1), clearInterval: () => { st.tick = null; },
    Date, Intl, Promise, console, Math, isNaN, JSON, Object
  };
  sb.window = sb; vm.createContext(sb);
  ["app.js", "now.js", "welcome.js"].forEach((f, i) => vm.runInContext(fs.readFileSync(process.argv[i + 1], "utf8"), sb, { filename: f }));
  return { sb, st };
}
const payload = (x) => Object.assign({ generated: "2026-10-22T14:24:00Z", counts: {}, needs_you: [], seats: { hq: [], lab: [], factory: [] }, moving: [] }, x);
async function run(cfg) {
  var e = env(cfg.locPort), sb = e.sb, r = new N("div"), wr = new N("div"), step = 0;
  sb.HP.views.now.render(r, { api: () => cfg.data !== null && ++step === 1 ? Promise.resolve(cfg.data) : Promise.reject(new Error("down")) });
  await flush(); if (cfg.data !== null && e.st.tick) { e.st.tick(); await flush(); }
  var all = walk(r, []), chip = all.find((n) => n.tag === "code" && n.className === "cmd"), btn = all.find((n) => n.tag === "button" && n.textContent === "Copy command");
  if (btn) { btn.click(); await flush(); } if (r._hpStop) r._hpStop();
  sb.location.hash = "#/welcome"; sb.HP.views.welcome.render(wr, { api: () => cfg.data !== null ? Promise.resolve(cfg.data) : Promise.reject(new Error("down")) });
  await flush(); var m = wr.textContent.match(/You started this with ([^.]+)\./); if (wr._hpStop) wr._hpStop();
  return { nowChip: chip ? chip.textContent : "", nowCopied: e.st.copied[0] || "", welcomeCmd: m ? m[1] : "",
    helper: typeof sb.HP.startCommand === "function" ? sb.HP.startCommand(cfg.data, { port: cfg.locPort || "" }) : null };
}
(async function () {
  var b = env("").sb, hasHelper = typeof b.HP.startCommand === "function", hasQuote = typeof b.HP.shellQuote === "function";
  var quoted = hasQuote ? { safe: b.HP.shellQuote("/tmp/a_b-c.d~+1"), spacedQuote: b.HP.shellQuote("/tmp/my's lab") } : null;
  var quotedTilde = typeof b.HP.shellQuoteDir === "function" ? b.HP.shellQuoteDir("~") : null;
  var cases = JSON.parse(process.argv[4]), results = {};
  for (var i = 0; i < cases.length; i++) results[cases[i][0]] = await run({ locPort: cases[i][1], data: cases[i][2] === null ? null : payload(cases[i][2]) });
  process.stdout.write(JSON.stringify({ hasHelper, hasQuote, quoted, quotedTilde, results }));
})().catch((err) => { console.error(err && err.stack ? err.stack : err); process.exit(1); });
"""


def test_views_delegate_to_shared_start_command_helper() -> None:
    app_src, html_src = APP_JS.read_text(encoding="utf-8"), APP_HTML.read_text(encoding="utf-8")
    now_src, welcome_src = NOW_JS.read_text(encoding="utf-8"), WELCOME_JS.read_text(encoding="utf-8")
    assert 'src="/app.js"' in html_src and "HP.shellQuote =" in app_src and "HP.startCommand =" in app_src
    for src in (now_src, welcome_src):
        assert "HP.startCommand(" in src and not any(d in src for d in ("function shellQuote", "function formatStartCmd", "heliopause up"))


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_shared_start_command_matches_in_helper_now_and_welcome() -> None:
    cases = [
        ("noDataDefault", "", None, "heliopause up", "heliopause up"), ("noDataPort", "4311", None, "heliopause up --port 4311", "heliopause up --port 4311"),
        ("launcherDefault", "", {"launcher": True, "port": 4300, "app_dir": "~/Heliopause"}, "heliopause up", "heliopause up"), ("launcherCustom", "", {"launcher": True, "port": 4311, "lab": "X"}, "heliopause up --port 4311 --lab X", "heliopause up --port 4311 --lab X"),
        ("launcherQuotedLab", "", {"launcher": True, "port": 4300, "lab": "/tmp/my's lab"}, "heliopause up --lab '/tmp/my'\\''s lab'", "heliopause up --lab '/tmp/my'\\''s lab'"),
        ("cloneDefault", "", {"port": 4300, "app_dir": "~/Heliopause"}, "python3 -B -m atlas up", "cd ~/Heliopause && python3 -B -m atlas up"), ("cloneOnlyLab", "", {"port": 4300, "lab": "X", "app_dir": "~/Heliopause"}, "python3 -B -m atlas up --lab X", "cd ~/Heliopause && python3 -B -m atlas up --lab X"),
        ("cloneSpacedAbsDir", "", {"port": 4300, "app_dir": "/tmp/my app/Heliopause"}, "python3 -B -m atlas up", "cd '/tmp/my app/Heliopause' && python3 -B -m atlas up"),
        ("cloneSpacedHomeDir", "", {"port": 4300, "app_dir": "~/My Folder/Heliopause"}, "python3 -B -m atlas up", "cd ~/'My Folder/Heliopause' && python3 -B -m atlas up"),
        ("cloneQuotedHomeDir", "", {"port": 4300, "app_dir": "~/O'Brien Labs/Heliopause"}, "python3 -B -m atlas up", "cd ~/'O'\\''Brien Labs/Heliopause' && python3 -B -m atlas up"),
        ("cloneCustomQuoted", "", {"port": 4311, "lab": "/tmp/my's lab", "app_dir": "/opt/hp"}, "python3 -B -m atlas up --port 4311 --lab '/tmp/my'\\''s lab'", "cd /opt/hp && python3 -B -m atlas up --port 4311 --lab '/tmp/my'\\''s lab'"),
        ("portZeroFallback", "4312", {"launcher": True, "port": 0}, "heliopause up --port 4312", "heliopause up --port 4312"), ("portNegFallback", "4312", {"launcher": True, "port": -1}, "heliopause up --port 4312", "heliopause up --port 4312"),
    ]
    spec = json.dumps([[n, p, d] for n, p, d, _, _ in cases])
    proc = node_run(_HARNESS, str(APP_JS), str(NOW_JS), str(WELCOME_JS), spec, capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, proc.stderr + proc.stdout
    out = json.loads(proc.stdout)
    assert out["hasHelper"] is True and out["hasQuote"] is True
    assert out["quoted"] == {"safe": "/tmp/a_b-c.d~+1", "spacedQuote": "'/tmp/my'\\''s lab'"}
    for name, _p, _d, cmd, full in cases:
        got = out["results"][name]
        assert (got["helper"]["cmd"], got["helper"]["full"], got["welcomeCmd"], got["nowChip"], got["nowCopied"]) == (cmd, full, cmd, full, full), name
    for name, _p, data, _cmd, full in cases:
        if data and "app_dir" in data:
            got = out["results"][name]
            assert got["helper"]["dir"] == data["app_dir"], name
            if name in ("cloneDefault", "cloneSpacedAbsDir", "cloneSpacedHomeDir", "cloneQuotedHomeDir"):
                assert got["helper"]["quotedDir"] == full.split(" && ")[0][3:], name
                if data["app_dir"].startswith("~/"):
                    assert got["helper"]["quotedDir"].startswith("~/"), name
    assert out["quotedTilde"] == "~"


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_screens_now_app_dir_to_start_command_ends_in_real_spaced_folder(monkeypatch, tmp_path: Path) -> None:
    home = (tmp_path / "home").resolve()
    app = home / "My Folder" / "Heliopause"
    screens_file = app / "atlas" / "screens.py"
    screens_file.parent.mkdir(parents=True)
    lab = tmp_path / "lab"
    init.ensure(lab)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    monkeypatch.setattr(screens, "__file__", str(screens_file))

    now_payload = screens.now(lab)
    spec = json.dumps([["e2eSpacedHome", "", now_payload]])
    proc = node_run(_HARNESS, str(APP_JS), str(NOW_JS), str(WELCOME_JS), spec, capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, proc.stderr + proc.stdout
    got = json.loads(proc.stdout)["results"]["e2eSpacedHome"]
    expected = "cd ~/'My Folder/Heliopause' && python3 -B -m atlas up"
    assert (got["helper"]["full"], got["nowChip"], got["nowCopied"]) == (expected, expected, expected)
    assert now_payload["app_dir"] == "~/My Folder/Heliopause"

    env = dict(os.environ, HOME=str(home))
    sh_proc = subprocess.run(["/bin/sh", "-c", got["helper"]["prefix"] + "pwd"], env=env, capture_output=True, text=True, timeout=10)
    assert sh_proc.returncode == 0, sh_proc.stderr
    assert Path(sh_proc.stdout.strip()).resolve() == app
