/* Page shell. Views register on window.HP.views from /views/<name>.js. */
(function () {
  var VIEWS = ["now", "messages", "today", "repos", "setup", "welcome"];
  var OFF_MACHINE = "Heliopause sends nothing off this machine.";
  var GITHUB_ON = "Heliopause sends only PR and CI lookups to GitHub.";
  var THEME_KEY = "atlas.theme";
  var WEEKDAYS = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"];
  var HP = window.HP || (window.HP = {});
  HP.views = HP.views || {};

  function storedTheme() {
    try {
      var v = localStorage.getItem(THEME_KEY) || "";
      if (v === "light" || v === "dark" || v === "system") return v;
    } catch (e) {}
    return "";
  }

  function systemDark() {
    try {
      return !!window.matchMedia("(prefers-color-scheme: dark)").matches;
    } catch (e) {
      return false;
    }
  }

  // Nothing stored, or System: follow the OS. Never stamp data-theme="light" for that case.
  function applyTheme(mode) {
    var root = document.documentElement;
    if (!root || !root.setAttribute) return;
    var pick = mode === "light" || mode === "dark" ? mode : "";
    if (!pick) pick = systemDark() ? "dark" : "";
    if (pick) root.setAttribute("data-theme", pick);
    else if (root.removeAttribute) root.removeAttribute("data-theme");
  }

  function markTheme() {
    if (!document.querySelectorAll) return;
    var mode = storedTheme();
    if (mode !== "light" && mode !== "dark") mode = "system";
    var buttons = document.querySelectorAll(".hp .theme button");
    for (var i = 0; i < buttons.length; i++) {
      var on = buttons[i].getAttribute("data-theme-mode") === mode;
      buttons[i].setAttribute("aria-pressed", on ? "true" : "false");
    }
  }

  function chooseTheme(mode) {
    try { localStorage.setItem(THEME_KEY, mode); } catch (e) {}
    applyTheme(mode);
    markTheme();
  }
  HP.chooseTheme = chooseTheme;

  function watchSystem() {
    var mq;
    try { mq = window.matchMedia("(prefers-color-scheme: dark)"); } catch (e) { return; }
    if (!mq) return;
    var onChange = function () {
      var mode = storedTheme();
      if (mode === "light" || mode === "dark") return;
      applyTheme("");
    };
    if (mq.addEventListener) mq.addEventListener("change", onChange);
    else if (mq.addListener) mq.addListener(onChange);
  }

  function ymd(d) {
    return d.getFullYear() * 10000 + (d.getMonth() + 1) * 100 + d.getDate();
  }

  // One clock for Now and Messages. Same local day: "{n} min" under 60, else "{n} h".
  // The previous local calendar day is "yesterday" even when that is under 24 hours.
  HP.age = function (ts, nowIso) {
    var a = new Date(ts || "");
    var b = new Date(nowIso || "");
    if (isNaN(a.getTime()) || isNaN(b.getTime())) return "";
    if (ymd(a) === ymd(b)) {
      var mins = Math.floor((b.getTime() - a.getTime()) / 60000);
      if (mins < 0) mins = 0;
      if (mins < 60) return mins + " min";
      return Math.floor(mins / 60) + " h";
    }
    var prev = new Date(b.getFullYear(), b.getMonth(), b.getDate() - 1);
    if (ymd(a) === ymd(prev)) return "yesterday";
    return WEEKDAYS[a.getDay()];
  };

  applyTheme(storedTheme());

  var TOOL_NAMES = {
    "antigravity": "Antigravity",
    "claude-code": "Claude Code",
    "cursor": "Cursor",
    "codex": "Codex",
    "grok": "Grok",
    "you": "You"
  };

  // One map for every screen. Unknown ids stay as they are.
  HP.toolName = function (id) {
    if (id == null || id === "") return "";
    var key = String(id);
    if (Object.prototype.hasOwnProperty.call(TOOL_NAMES, key)) return TOOL_NAMES[key];
    return key;
  };

  // One duration formatter shared by composer and setup.
  HP.fmtMs = function (ms) {
    var v = typeof ms === "number" && isFinite(ms) && ms >= 0 ? ms : 0;
    return v >= 100 ? (v / 1000).toFixed(1) + " s" : v + " ms";
  };

  function shellQuote(arg) {
    var s = String(arg);
    return /^[A-Za-z0-9._\/~+-]+$/.test(s) ? s : "'" + s.replace(/'/g, "'\\''") + "'";
  }
  HP.shellQuote = shellQuote;

  // Keep ~/ outside quotes so POSIX tilde expansion still runs.
  function shellQuoteDir(dir) {
    var s = String(dir);
    if (s === "~") return "~";
    if (s.slice(0, 2) === "~/") return "~/" + shellQuote(s.slice(2));
    return shellQuote(s);
  }
  HP.shellQuoteDir = shellQuoteDir;

  // One start-command builder for Now and Welcome.
  // Defaults to the launcher form when /api/now has not returned yet.
  HP.startCommand = function (data, opts) {
    var o = opts || {};
    var isLauncher = !data || data.launcher === true;
    var port = "";
    if (data && typeof data.port === "number" && data.port > 0) port = String(data.port);
    else if (o.port) port = String(o.port);
    var cmd = isLauncher ? "heliopause up" : "python3 -B -m atlas up";
    if (port && port !== "4300") cmd += " --port " + port;
    if (data && typeof data.lab === "string" && data.lab) cmd += " --lab " + shellQuote(data.lab);
    var dir = o.dir || (data && data.app_dir ? String(data.app_dir) : "") || "~/Heliopause";
    var quotedDir = shellQuoteDir(dir);
    var prefix = isLauncher ? "" : ("cd " + quotedDir + " && ");
    return {
      isLauncher: isLauncher,
      port: port || "4300",
      dir: dir,
      quotedDir: quotedDir,
      prefix: prefix,
      cmd: cmd,
      full: prefix + cmd
    };
  };

  function listenAddr() {
    var p = location.port;
    if (!p) p = location.protocol === "https:" ? "443" : "80";
    return "127.0.0.1:" + p;
  }

  HP.setPrivacy = function (github) {
    var line = github ? GITHUB_ON : OFF_MACHINE;
    var addr = listenAddr();
    var priv = document.getElementById("hp-priv");
    var ad = document.getElementById("hp-addr");
    var mid = document.getElementById("hp-mid-priv");
    if (priv) priv.textContent = line;
    if (ad) ad.textContent = addr;
    if (mid) mid.textContent = line + " · " + addr;
  };

  var nonce = "";

  function api(path, opts) {
    opts = opts || {};
    var method = String(opts.method || "GET").toUpperCase();
    function send(token) {
      var headers = {};
      var init = {
        method: method,
        credentials: "same-origin",
        cache: "no-store",
        headers: headers
      };
      if (method !== "GET" && method !== "HEAD") {
        headers["Content-Type"] = "application/json";
        headers["X-Atlas-UI"] = token || "";
        init.body = JSON.stringify(opts.body === undefined ? {} : opts.body);
      }
      return fetch(path, init).then(function (res) {
        if (!res.ok) {
          var parse = typeof res.json === "function"
            ? Promise.resolve(res.json()).catch(function () { return null; })
            : Promise.resolve(null);
          return parse.then(function (body) {
            var reason = body && typeof body.error === "string" ? body.error : "";
            var err = new Error(reason || ("HTTP " + res.status));
            err.status = res.status;
            if (reason) err.reason = reason;
            throw err;
          });
        }
        return res.json();
      });
    }
    var writing = method !== "GET" && method !== "HEAD";
    if (!writing || nonce) return send(nonce);
    return fetch("/api/state", { credentials: "same-origin", cache: "no-store" }).then(function (res) {
      if (!res.ok) return {};
      return res.json();
    }).then(function (data) {
      if (data && typeof data.nonce === "string") nonce = data.nonce;
      return send(nonce);
    });
  }

  function viewFromHash() {
    var raw = location.hash || "";
    var path = raw.replace(/^#\/?/, "").split("?")[0];
    var name = path.split("/")[0] || "now";
    if (VIEWS.indexOf(name) < 0) name = "now";
    return name;
  }
  HP.viewFromHash = viewFromHash;

  var current = "now";
  var loading = {};

  function markNav(name) {
    var links = document.querySelectorAll(".hp .nav a[data-view]");
    for (var i = 0; i < links.length; i++) {
      if (links[i].getAttribute("data-view") === name) links[i].setAttribute("aria-current", "page");
      else links[i].removeAttribute("aria-current");
    }
  }

  function paint(name) {
    current = name;
    markNav(name);
    var root = document.getElementById("hp-view");
    if (!root) return;
    if (typeof root._hpStop === "function") {
      root._hpStop();
      root._hpStop = null;
    }
    root.className = "";
    while (root.firstChild) root.removeChild(root.firstChild);
    var view = HP.views[name];
    if (!view || typeof view.render !== "function") {
      var p = document.createElement("p");
      p.className = "empty";
      p.textContent = "Not built yet.";
      root.appendChild(p);
      return;
    }
    view.render(root, {
      api: api,
      refresh: function () { paint(current); }
    });
  }

  function ensure(name) {
    if (HP.views[name]) return Promise.resolve();
    if (loading[name]) return loading[name];
    loading[name] = new Promise(function (resolve) {
      var s = document.createElement("script");
      s.src = "/views/" + name + ".js";
      s.onload = function () { resolve(); };
      s.onerror = function () { resolve(); };
      document.body.appendChild(s);
    });
    return loading[name];
  }

  function route() {
    var name = viewFromHash();
    ensure(name).then(function () {
      if (viewFromHash() !== name) return;
      paint(name);
    });
  }

  function seatsChosen(data) {
    var roles = data && data.roles;
    if (!roles) return false;
    if (roles.hq) return true;
    if (roles.lab) return true;
    return !!(roles.factory && roles.factory.length);
  }

  function openingNow(hash) {
    return hash === "" || hash === "#" || hash === "#/" || hash === "#/now";
  }

  function mk(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
  }
  function skel(w, h) {
    var s = mk("span", "skel");
    if (w) s.style.width = w;
    if (h) s.style.height = h;
    return s;
  }
  function skelSec(title, cls, items) {
    var sec = mk("section", "sec");
    var hd = mk("div", "sec-h");
    hd.appendChild(mk("h2", "", title));
    sec.appendChild(hd);
    var box = mk("div", cls);
    for (var i = 0; i < items.length; i++) box.appendChild(items[i]);
    sec.appendChild(box);
    return sec;
  }

  HP.renderLoading = function (root) {
    if (!root) return;
    if (typeof root._hpStop === "function") { root._hpStop(); root._hpStop = null; }
    root.className = "";
    while (root.firstChild) root.removeChild(root.firstChild);
    var wrap = mk("div", "hp-loading");
    wrap.setAttribute("aria-busy", "true");
    var ph = mk("div", "ph");
    var left = mk("div");
    left.appendChild(mk("div", "eyebrow", "Now"));
    left.appendChild(mk("h1", "", "Loading…"));
    left.appendChild(mk("div", "sub", "Loading local company state from " + listenAddr() + "…"));
    ph.appendChild(left);
    ph.appendChild(mk("span", "live off", "Connecting"));
    wrap.appendChild(ph);
    var body = mk("div");
    body.setAttribute("aria-hidden", "true");
    body.appendChild(skelSec("Waiting on you", "skel-stack", [skel("46%"), skel("30%")]));
    var cols = [];
    for (var i = 0; i < 3; i++) {
      var col = mk("div", "skel-col");
      col.appendChild(skel("40%"));
      col.appendChild(skel("100%", "72px"));
      cols.push(col);
    }
    body.appendChild(skelSec("Your company", "skel-cols", cols));
    body.appendChild(skelSec("Moving now", "skel-rows", [skel("90%"), skel("84%"), skel("88%")]));
    wrap.appendChild(body);
    root.appendChild(wrap);
  };

  function renderSwitchTimeout(root, target, onFail) {
    if (!root) return;
    while (root.firstChild) root.removeChild(root.firstChild);
    var box = mk("div", "note-box hp-switch-timeout");
    box.setAttribute("role", "alert");
    var p = mk("p", "result bad");
    var mark = mk("span", "m", "▲");
    mark.setAttribute("aria-hidden", "true");
    p.appendChild(mark);
    var msg = mk("span");
    msg.appendChild(mk("b", "", "Mode switch timed out."));
    msg.appendChild(document.createTextNode(" Heliopause took too long to restart. Your own setup is untouched. Try again or return to the previous view."));
    p.appendChild(msg);
    box.appendChild(p);
    var acts = mk("div", "acts");
    var retryBtn = mk("button", "btn btn-accent", "Try again");
    retryBtn.type = "button";
    retryBtn.setAttribute("data-action", "retry-mode-switch");
    retryBtn.addEventListener("click", function () { HP.switchMode(target, onFail); });
    var backBtn = mk("button", "btn", "Return to previous view");
    backBtn.type = "button";
    backBtn.setAttribute("data-action", "restore-view");
    backBtn.addEventListener("click", function () { route(); });
    acts.appendChild(retryBtn);
    acts.appendChild(backBtn);
    box.appendChild(acts);
    root.appendChild(box);
  }

  HP.switchMode = function (target, onFail) {
    api("/api/mode/" + (target === "sample" ? "sample" : "own"), { method: "POST", body: {} }).then(function (res) {
      if (res && res.mode === target && !res.restarting) {
        location.hash = "#/now";
        location.reload();
        return;
      }
      HP.renderLoading(document.getElementById("hp-view"));
      var started = Date.now();
      var limit = typeof HP.modeTimeoutMs === "number" && HP.modeTimeoutMs > 0 ? HP.modeTimeoutMs : 10000;
      function retry() {
        if (Date.now() - started >= limit) {
          var err = new Error("timeout");
          err.code = "timeout";
          if (typeof onFail === "function") onFail(err);
          var view = document.getElementById("hp-view");
          if (view && view.firstChild && view.firstChild.className === "hp-loading") renderSwitchTimeout(view, target, onFail);
          return;
        }
        setTimeout(poll, 300);
      }
      function poll() {
        fetch("/api/roles", { credentials: "same-origin", cache: "no-store" })
          .then(function (r) { if (!r.ok) throw new Error("HTTP " + r.status); return r.json(); })
          .then(function (data) {
            if (data && data.mode === target) { location.hash = target === "sample" ? "#/now" : ""; location.reload(); return; }
            retry();
          }, retry);
      }
      setTimeout(poll, 300);
    }, function (err) { if (typeof onFail === "function") onFail(err); });
  };

  // First paint only. A later click on Now stays on Now. No lab: stay on Now.
  function openFirst() {
    var hash = location.hash || "";
    if (typeof fetch !== "function") { route(); return; }
    api("/api/roles").then(function (data) {
      HP.rolesState = data || null;
      var still = location.hash || "";
      var legacy = !!(data && data.migration && data.migration.legacy);
      if (openingNow(still) && !seatsChosen(data) && !legacy) {
        location.hash = "#/welcome";
        return;
      }
      route();
    }).catch(function () { route(); });
  }

  function boot() {
    if (HP._shell) return;
    HP._shell = 1;
    markTheme();
    if (document.querySelectorAll) {
      var buttons = document.querySelectorAll(".hp .theme button");
      for (var i = 0; i < buttons.length; i++) {
        buttons[i].addEventListener("click", function () {
          chooseTheme(this.getAttribute("data-theme-mode"));
        });
      }
    }
    watchSystem();
    window.addEventListener("hashchange", route);
    HP.setPrivacy(false);
    if (document.getElementById && document.getElementById("hp-view")) openFirst();
  }

  if (document.body) boot();
  else if (document.addEventListener) document.addEventListener("DOMContentLoaded", boot);
})();
