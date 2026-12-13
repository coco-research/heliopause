/* First-run Welcome view and Sample Company startup error state. */
(function () {
  var HP = window.HP || (window.HP = {});
  HP.views = HP.views || {};

  function ensureCss(href) {
    if (typeof document === "undefined" || !document.querySelector || document.querySelector('link[href="' + href + '"]')) return;
    var link = document.createElement("link");
    link.rel = "stylesheet";
    link.href = href;
    (document.head || document.documentElement).appendChild(link);
  }
  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
  }
  function btn(label, cls, action, fn) {
    var b = el("button", cls, label);
    b.type = "button";
    b.setAttribute("data-action", action);
    b.addEventListener("click", fn);
    return b;
  }

  function render(root, ctx) {
    ensureCss("/views/setup.css");
    ensureCss("/views/welcome.css");
    var sampleError = "";
    var busy = false;
    var startCmd = "heliopause up";
    var startSpan = null;
    var dead = false;

    function shellQuote(arg) {
      var s = String(arg);
      return /^[A-Za-z0-9._\/~+-]+$/.test(s) ? s : "'" + s.replace(/'/g, "'\\''") + "'";
    }
    function formatStartCmd(data) {
      var isLauncher = !data || data.launcher === true;
      var cmd = isLauncher ? "heliopause up" : "python3 -B -m atlas up";
      var port = data && typeof data.port === "number" && data.port > 0 ? String(data.port) : "";
      if (port && port !== "4300") cmd += " --port " + port;
      if (data && typeof data.lab === "string" && data.lab) cmd += " --lab " + shellQuote(data.lab);
      return cmd;
    }

    function openSample() {
      if (busy) return;
      busy = true;
      sampleError = "";
      paint();
      var onFail = function (err) {
        busy = false;
        sampleError = (err && (err.code === "timeout" || err.message === "timeout")) ? "timeout" : "unavailable";
        paint();
      };
      if (HP && typeof HP.switchMode === "function") return HP.switchMode("sample", onFail);
      if (ctx && typeof ctx.api === "function") return ctx.api("/api/mode/sample", { method: "POST", body: {} }).then(function () { busy = false; }, onFail);
      onFail();
    }
    function startSetup() { location.hash = "#/setup"; }

    function paint() {
      root.textContent = "";
      root.className = "hp-setup hp-welcome";
      root.appendChild(el("p", "eyebrow", "Welcome"));
      root.appendChild(el("h1", "", "Heliopause runs your AI tools like a small company."));
      root.appendChild(el("p", "lead", "Look around a sample company first, or connect your own tools. You can switch at any time."));

      var cards = el("div", "cards two");
      var sample = el("section", "card");
      sample.appendChild(el("p", "tag", "Recommended · nothing to set up"));
      sample.appendChild(el("p", "verb", "Explore Sample Company"));
      sample.appendChild(el("p", "", "A made-up company, Acme Studio, with four roles and a morning of messages. It runs in a throwaway folder, so nothing in your home folder changes."));
      var openBtn = btn("Open Sample Company", "btn btn-accent", "open-sample", openSample);
      openBtn.disabled = busy;
      sample.appendChild(openBtn);
      cards.appendChild(sample);

      var own = el("section", "card");
      own.appendChild(el("p", "tag", "Your own setup"));
      own.appendChild(el("p", "verb", "Connect My Tools"));
      var ownDesc = el("p");
      ownDesc.appendChild(document.createTextNode("Scan for Claude Code, Codex or Cursor on this Mac and set up your own local company ("));
      // ponytail: ceiling = shows the default ~/heliopause-lab even under a custom --lab; upgrade path = read the active lab path from /api/now.
      ownDesc.appendChild(el("span", "mono", "~/heliopause-lab"));
      ownDesc.appendChild(document.createTextNode(")."));
      own.appendChild(ownDesc);
      own.appendChild(btn("Start Setup Wizard", "btn", "start-setup", startSetup));
      cards.appendChild(own);
      root.appendChild(cards);

      if (sampleError) {
        var box = el("div", "note-box hp-sample-err");
        box.setAttribute("role", "alert");
        var res = el("p", "result bad");
        var mk = el("span", "m", "▲");
        mk.setAttribute("aria-hidden", "true");
        res.appendChild(mk);
        var msg = el("span");
        if (sampleError === "timeout") {
          msg.appendChild(el("b", "", "The sample company didn't open in time."));
          msg.appendChild(document.createTextNode(" Heliopause took too long to restart. Your own setup is untouched. Try again or reload the page."));
        } else {
          msg.appendChild(el("b", "", "The sample company didn't open."));
          msg.appendChild(document.createTextNode(" Heliopause couldn't make its throwaway folder (the disk may be full). Your own setup is untouched. Free some space and try again."));
        }
        res.appendChild(msg);
        box.appendChild(res);
        var acts = el("div", "acts");
        acts.appendChild(btn("Try again", "btn btn-accent", "retry-sample", openSample));
        acts.appendChild(btn("Start Setup Wizard instead", "btn", "setup-instead", startSetup));
        box.appendChild(acts);
        root.appendChild(box);
      }

      var note = el("p", "note");
      note.appendChild(document.createTextNode("You started this with "));
      startSpan = el("span", "mono", startCmd);
      note.appendChild(startSpan);
      note.appendChild(document.createTextNode(". If you already use "));
      note.appendChild(el("span", "mono", "atlas"));
      note.appendChild(document.createTextNode(" and "));
      note.appendChild(el("span", "mono", "~/.atlas"));
      note.appendChild(document.createTextNode(", they keep working."));
      root.appendChild(note);
    }

    paint();
    root._hpStop = function () { dead = true; };
    if (ctx && typeof ctx.api === "function") {
      ctx.api("/api/now").then(function (data) {
        if (dead || !data) return;
        startCmd = formatStartCmd(data);
        if (startSpan) startSpan.textContent = startCmd;
      }, function () {});
    }
  }

  HP.views.welcome = { title: "Welcome", render: render };
  if (typeof module !== "undefined" && module.exports) module.exports = { render: render };
})();
