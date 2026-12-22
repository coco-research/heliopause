/* Now. Reads GET /api/now. Posts answers to POST /api/approve.
   Waiting-on-you cards also post Useful / Not useful to POST /api/feedback. */
(function () {
  var HP = window.HP || (window.HP = {});
  HP.views = HP.views || {};

  var REASONS = [
    { label: "Wrong scope", reason: "wrong_scope" },
    { label: "Too big", reason: "too_big" },
    { label: "Not now", reason: "not_now" },
    { label: "Other", reason: "other" }
  ];
  var ROLE = { hq: "HQ", lab: "Lab", factory: "Factory" };
  var VERB = { hq: "decides", lab: "thinks", factory: "builds" };
  // The card is rebuilt on each poll. The press lives here, keyed by message id, so the new buttons can show it.
  var feedbackSaid = new Map();
  var feedbackBusy = new Set();

  function el(tag, cls) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    return node;
  }

  function parts(iso, opts) {
    var d = new Date(iso);
    if (isNaN(d.getTime())) return [];
    return new Intl.DateTimeFormat("en-US", opts).formatToParts(d);
  }

  function part(list, type) {
    for (var i = 0; i < list.length; i++) if (list[i].type === type) return list[i].value;
    return "";
  }

  function clock(iso) {
    var list = parts(iso, { hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
    var h = part(list, "hour");
    var m = part(list, "minute");
    if (!h || !m) return "";
    return h + ":" + m;
  }

  function weekday(iso) {
    return part(parts(iso, { weekday: "long" }), "weekday");
  }

  // Falls back to the id when the shell's map isn't loaded (node harness).
  function toolName(id) {
    if (id == null || id === "") return "";
    if (typeof HP.toolName === "function") return HP.toolName(id);
    return String(id);
  }

  function toolList(msg) {
    var out = [];
    function add(id) {
      var name = toolName(id);
      if (name && out.indexOf(name) < 0) out.push(name);
    }
    if (!msg) return "";
    if (msg.from) add(msg.from.tool);
    if (msg.to) add(msg.to.tool);
    add(msg.tool);
    return out.join(" · ");
  }

  function canon(data) {
    return JSON.stringify(data == null ? null : data, function (key, value) {
      if (key === "generated") return undefined;
      return value;
    });
  }

  function localHM() {
    var d = new Date();
    var h = d.getHours();
    var m = d.getMinutes();
    return (h < 10 ? "0" : "") + h + ":" + (m < 10 ? "0" : "") + m;
  }

  function age(ts, generated) {
    var fn = HP && HP.age;
    return typeof fn === "function" ? fn(ts, generated) : "";
  }

  function byTs(list, newest) {
    var copy = (list || []).slice();
    copy.sort(function (a, b) {
      var as = (a && a.ts) || "";
      var bs = (b && b.ts) || "";
      if (as < bs) return newest ? 1 : -1;
      if (as > bs) return newest ? -1 : 1;
      return 0;
    });
    return copy;
  }

  function roleWord(role) {
    return ROLE[role] || "";
  }

  function person(seats, ref) {
    if (ref && typeof ref.label === "string" && ref.label) return ref.label;
    var role = ref && ref.role;
    var tool = ref && ref.tool;
    var list = (seats && role && seats[role]) || [];
    var i;
    if (tool === "heliopause" || tool === "you") return "You";
    if (tool) {
      for (i = 0; i < list.length; i++) {
        if (list[i].tool === tool && list[i].name) return list[i].name;
        if (tool === "you" && list[i].name === "You") return "You";
      }
    }
    if (list.length === 1 && list[0].name) return list[0].name;
    return roleWord(role);
  }

  function firstNodeLabel(role) {
    var nodes = (HP.rolesState && HP.rolesState.nodes) || [];
    for (var i = 0; i < nodes.length; i++) {
      if (nodes[i] && nodes[i].role === role && nodes[i].label) return nodes[i].label;
    }
    return "";
  }

  function mark(shape, word, cls) {
    var wrap = el("span", "st " + cls);
    var glyph = el("span", "m");
    glyph.setAttribute("aria-hidden", "true");
    glyph.textContent = shape;
    var lab = el("span");
    lab.textContent = word;
    wrap.appendChild(glyph);
    wrap.appendChild(lab);
    return wrap;
  }

  function memberMark(state, n, isYou) {
    if (state === "no_checkin") return mark("○", "No check-in yet", "idle");
    if (state === "working") return mark("●", "Working", "work");
    if (state === "maybe_waiting") return mark("◇", "Maybe waiting", "wait");
    if (state === "needs_you") return mark("◇", n + " waiting", "wait");
    if (isYou) return mark("○", "Nothing waiting", "idle");
    return mark("○", "Idle", "idle");
  }

  function msgMark(m) {
    if (m.waiting_on_you || m.state === "waiting") return mark("◇", "Waiting on you", "wait");
    if (m.state === "failed") return mark("▲", "Failed", "fail");
    if (m.state === "done") return mark("●", "Done", "done");
    if (m.state === "picked_up") return mark("◐", "Picked up", "prog");
    return mark("○", "Sent", "sent");
  }

  function emptyDay(data) {
    var counts = data.counts || {};
    return (counts.messages_today || 0) === 0 && !(data.needs_you || []).length && !(data.moving || []).length;
  }

  function jobsMoving(list) {
    var n = 0;
    for (var i = 0; i < list.length; i++) {
      var m = list[i];
      if (m && m.kind === "job" && m.state !== "done" && m.state !== "failed") n += 1;
    }
    return n;
  }

  function messagesConnected(data) {
    if (!data) return false;
    if (typeof data.messages_connected === "boolean") return data.messages_connected;
    const counts = data.counts || {};
    return (counts.messages_today || 0) > 0 || (counts.tools_connected || 0) > 0 || (data.moving || []).length > 0;
  }

  function subLine(data, moving, blank) {
    var counts = data.counts || {};
    var msgs = counts.messages_today || 0;
    var repos = counts.repos || 0;
    var done = counts.jobs_done_today || 0;
    const head = messagesConnected(data) ? nWord(msgs, "message", "messages") + " today · " : "Messages not connected · ";
    var tail = done > 0 ? " · queue " + done + " done" : "";
    if (blank) return head + nWord(counts.tools_connected || 0, "tool", "tools") + " connected · " + nWord(repos, "repo", "repos") + tail;
    const mid = (counts.tools_connected === 0 && jobsMoving(moving) === 0)
      ? nWord(0, "tool", "tools") + " connected"
      : nWord(jobsMoving(moving), "job", "jobs") + " moving";
    return head + mid + " · " + nWord(repos, "repo", "repos") + tail;
  }

  function factoryWaiting(data) {
    var list = (data.seats && data.seats.factory) || [];
    var n = 0;
    for (var i = 0; i < list.length; i++) n += Number(list[i] && list[i].waiting) || 0;
    return n;
  }

  function tally(data) {
    var seen = {};
    var all = (data.needs_you || []).concat(data.moving || []);
    var asks = 0;
    var answers = 0;
    var failed = 0;
    for (var i = 0; i < all.length; i++) {
      var m = all[i];
      if (!m) continue;
      if (m.id && seen[m.id]) continue;
      if (m.id) seen[m.id] = 1;
      var from = (m.from && m.from.role) || "";
      var to = (m.to && m.to.role) || "";
      if (m.kind === "ask" && from === "lab" && to === "hq") asks += 1;
      else if (m.kind === "answer" && from === "hq" && to === "lab") answers += 1;
      if (m.state === "failed" && from === "factory" && to === "lab") failed += 1;
    }
    return { asks: asks, answers: answers, jobs: factoryWaiting(data), failed: failed };
  }

  function nWord(n, one, many) {
    return n + " " + (n === 1 ? one : many);
  }

  function wireEl(item) {
    var w = el("div", "wire " + item.dir);
    var lbl = el("span", "lbl" + (item.cls ? " " + item.cls : ""));
    lbl.textContent = item.lbl;
    var ln = el("span", "ln");
    var a = el("i");
    var b = el("i");
    b.className = "d2";
    ln.appendChild(a);
    ln.appendChild(b);
    w.appendChild(lbl);
    w.appendChild(ln);
    return w;
  }

  function laneEl(items) {
    var lane = el("div", "lane");
    for (var i = 0; i < items.length; i++) lane.appendChild(wireEl(items[i]));
    return lane;
  }

  function lanes(counts, blank) {
    var left = [];
    var right = [];
    if (blank) {
      left.push({ dir: "l", lbl: "No asks", cls: "" });
      right.push({ dir: "r", lbl: "No jobs", cls: "" });
      return [left, right];
    }
    if (counts.asks) left.push({ dir: "l", lbl: nWord(counts.asks, "ask", "asks"), cls: "hot" });
    if (counts.answers) left.push({ dir: "r", lbl: nWord(counts.answers, "answer", "answers"), cls: "" });
    if (counts.jobs) right.push({ dir: "r", lbl: nWord(counts.jobs, "job", "jobs"), cls: "" });
    if (counts.failed) right.push({ dir: "l", lbl: counts.failed + " failed", cls: "bad" });
    return [left, right];
  }

  function setBadge(n) {
    var ids = ["hp-now-badge", "hp-now-badge-tab"];
    for (var i = 0; i < ids.length; i++) {
      var b = document.getElementById(ids[i]);
      if (!b) continue;
      b.hidden = !(n > 0);
      b.textContent = n > 0 ? String(n) : "";
    }
  }

  function isNoLabError(err) {
    return !!(err && err.status === 404 && err.reason === "no lab");
  }

  function setLive(downAt, missingLab) {
    const text = missingLab ? "Nothing connected yet" : (downAt ? "Offline since " + downAt : "Live");
    const ids = ["hp-live", "hp-live-narrow"];
    for (let i = 0; i < ids.length; i++) {
      const node = document.getElementById(ids[i]);
      if (!node) continue;
      node.textContent = text;
      if (node.classList) node.classList.toggle("off", !!(downAt || missingLab));
    }
  }

  function buttons(scope) {
    if (!scope || !scope.querySelectorAll) return [];
    return scope.querySelectorAll("button");
  }

  HP.views.now = {
    title: "Now",
    render: function (root, ctx) {
      var stoppedAt = null;
      var noLab = false;
      var last = null;
      var appDir = "";
      var drawn = "";
      var sheet = false;
      var dirty = false;
      var composerOpen = false;
      var composerState = null;
      var composerBox = null;
      var lastSentId = "";
      var legacyDismissed = false;
      var untrap = null;
      var timer = null;
      var dead = false;

      function stop() {
        dead = true;
        if (composerState) composerState.live = null;
        composerBox = null;
        if (timer) clearInterval(timer);
        timer = null;
        if (untrap) untrap();
        untrap = null;
      }
      root._hpStop = stop;

      function findDecline(id) {
        var list = buttons(root);
        for (var i = 0; i < list.length; i++) {
          if (list[i].getAttribute("data-ask") === id) return list[i];
        }
        return null;
      }

      function viewKey(data, downAt) {
        return (noLab ? "no-lab" : (downAt || "")) + "\n" + canon(data);
      }

      function seatsChosen(rolesState) {
        const roles = rolesState && rolesState.roles;
        if (!roles) return false;
        return !!(roles.hq || roles.lab || (roles.factory && roles.factory.length));
      }

      function isLegacyHidden() {
        if (legacyDismissed) return true;
        if (seatsChosen(HP.rolesState)) return true;
        try { return typeof localStorage !== "undefined" && localStorage.getItem("heliopause.legacy-banner") === "hidden"; }
        catch (e) { return false; }
      }

      function legacyFolders(migration) {
        var raw = migration && migration.legacy_present;
        var out = [];
        if (raw && raw.length) {
          for (var i = 0; i < raw.length; i++) {
            if (raw[i] === ".atlas" && out.indexOf("~/.atlas") < 0) out.push("~/.atlas");
            else if (raw[i] === "atlas-lab" && out.indexOf("~/atlas-lab") < 0) out.push("~/atlas-lab");
          }
        }
        if (!out.length) out.push("~/.atlas");
        return out;
      }

      function legacyBanner(migration) {
        var folders = legacyFolders(migration);
        var primary = folders[0];
        var box = el("div", "note-box hp-legacy-banner");
        var p = el("p");
        var mk = el("span", "mk");
        mk.setAttribute("aria-hidden", "true");
        mk.textContent = "◇";
        p.appendChild(mk);
        var b = el("b");
        b.textContent = "Existing " + primary + " setup found.";
        p.appendChild(b);
        p.appendChild(document.createTextNode(" Heliopause 1.0 is reading your existing "));
        var c1 = el("span", "mono"); c1.textContent = folders[0]; p.appendChild(c1);
        if (folders.length > 1) {
          p.appendChild(document.createTextNode(" and "));
          var c2 = el("span", "mono"); c2.textContent = folders[1]; p.appendChild(c2);
        }
        p.appendChild(document.createTextNode(" data. Your "));
        var c3 = el("span", "mono"); c3.textContent = "atlas"; p.appendChild(c3);
        p.appendChild(document.createTextNode(" command still works as an alias. Run "));
        var cmd = el("code", "k"); cmd.textContent = "heliopause migrate"; p.appendChild(cmd);
        p.appendChild(document.createTextNode(" whenever you want to move to "));
        var c4 = el("span", "mono"); c4.textContent = "~/.heliopause"; p.appendChild(c4);
        p.appendChild(document.createTextNode("."));
        box.appendChild(p);
        var acts = el("div", "acts");
        var keep = el("button", "btn btn-accent");
        keep.type = "button";
        keep.setAttribute("data-action", "keep-legacy");
        keep.textContent = "Keep using " + primary;
        keep.addEventListener("click", function () {
          legacyDismissed = true;
          try { localStorage.setItem("heliopause.legacy-banner", "hidden"); } catch (e) {}
          if (box.parentNode) box.parentNode.removeChild(box);
        });
        var planBtn = el("button", "btn");
        planBtn.type = "button";
        planBtn.setAttribute("data-action", "view-migrate-plan");
        planBtn.textContent = "View migrate plan";
        var det = el("details", "migrate-details");
        var sum = el("summary");
        sum.textContent = "Migrate dry-run command";
        var dp = el("p");
        dp.appendChild(document.createTextNode("Run "));
        var dry = el("code", "k"); dry.textContent = "heliopause migrate --dry-run"; dp.appendChild(dry);
        dp.appendChild(document.createTextNode(" in a terminal to see the copy plan. Your old folders stay untouched and a backup is made first. Nothing runs from this page."));
        det.appendChild(sum);
        det.appendChild(dp);
        planBtn.addEventListener("click", function () { det.open = !det.open; });
        acts.appendChild(keep);
        acts.appendChild(planBtn);
        box.appendChild(acts);
        box.appendChild(det);
        return box;
      }

      function openComposer() {
        composerOpen = true;
        composerBox = null;
        composerState = {
          sending: false,
          delivered: null,
          error: null,
          text: undefined,
          role: undefined,
          focus: "msg",
          initialFocus: true,
          live: null
        };
        if (last) draw(last, stoppedAt);
      }

      function captureComposerFocus() {
        if (!composerOpen || !composerState || !composerState.live || typeof document === "undefined") return;
        var active = document.activeElement;
        if (!active || typeof root.contains !== "function") return;
        if (!root.contains(active)) {
          if (active !== document.body) composerState.focus = null;
          return;
        }
        if (active.id === "hp-compose-msg") {
          composerState.focus = "msg";
          composerState.selStart = active.selectionStart;
          composerState.selEnd = active.selectionEnd;
        } else if (active.id === "hp-compose-to") {
          composerState.focus = "to";
        } else if (active.getAttribute) {
          var act = active.getAttribute("data-action");
          if (act === "submit-test-message") composerState.focus = "submit";
          else if (act === "cancel-test-message") composerState.focus = "cancel";
          else if (act === "reload-page") composerState.focus = "reload";
          else composerState.focus = null;
        } else {
          composerState.focus = null;
        }
      }

      function draw(data, downAt) {
        if (dead) return;
        if (composerOpen && composerState && composerState.live && composerBox && typeof composerBox._hpDraft === "function") {
          var draft = composerBox._hpDraft();
          composerState.text = draft.text;
          composerState.role = draft.role;
          if (draft.active) {
            composerState.focus = draft.active;
            composerState.selStart = draft.start;
            composerState.selEnd = draft.end;
          } else {
            captureComposerFocus();
          }
        } else {
          captureComposerFocus();
        }
        composerBox = null;
        drawn = viewKey(data, downAt);
        while (root.firstChild) root.removeChild(root.firstChild);
        var rolesState = HP.rolesState || {};
        if (rolesState.mode === "sample") root.appendChild(modeBar(rolesState));
        else if (rolesState.migration && rolesState.migration.legacy && !isLegacyHidden()) root.appendChild(legacyBanner(rolesState.migration));
        var head = pageHead(data, downAt);
        root.appendChild(head);
        if (noLab) root.appendChild(noLabBanner());
        else if (downAt) root.appendChild(banner(downAt));
        var body = el("div", (downAt || noLab) ? "stale" : "");
        if (data) fill(body, data);
        root.appendChild(body);
        setLive(downAt, noLab);
        if (!data) return;
        var n = (data.needs_you || []).length;
        document.title = n ? "(" + n + ") Heliopause" : "Heliopause";
        setBadge(n);
        if (HP.setPrivacy) HP.setPrivacy(!!data.github);
      }

      function modeBar(rolesState) {
        var bar = el("div", "modebar");
        var what = el("div", "what");
        var b = el("b");
        b.textContent = "Sample company";
        var desc = el("span");
        var company = rolesState.company || "Acme Studio";
        desc.textContent = company + ", made-up data in a throwaway folder. Nothing here is yours.";
        what.appendChild(b);
        what.appendChild(desc);
        var acts = el("div", "acts");
        var sendBtn = el("button", "btn btn-accent");
        sendBtn.type = "button";
        sendBtn.setAttribute("data-action", "open-test-composer");
        sendBtn.textContent = "Send a test message";
        sendBtn.addEventListener("click", openComposer);
        var sw = el("button", "btn");
        sw.type = "button";
        sw.setAttribute("data-action", "switch-to-own");
        sw.textContent = "Switch to My Setup";
        sw.addEventListener("click", function () {
          if (sw.disabled) return;
          sw.disabled = true;
          if (HP && typeof HP.switchMode === "function") {
            HP.switchMode("own", function () { sw.disabled = false; });
          } else {
            sw.disabled = false;
          }
        });
        acts.appendChild(sendBtn);
        acts.appendChild(sw);
        bar.appendChild(what);
        bar.appendChild(acts);
        return bar;
      }

      function pull() {
        if (dead) return;
        ctx.api("/api/now").then(function (data) {
          if (dead) return;
          var next = data || {};
          if (next.mode && HP.rolesState && HP.rolesState.mode && next.mode !== HP.rolesState.mode) {
            location.reload();
            return;
          }
          if (next.app_dir) appDir = String(next.app_dir);
          // A good fetch always ends a stop or no-lab state, even when nothing else changed.
          var wasDown = stoppedAt || noLab;
          stoppedAt = null;
          noLab = false;
          // Same body (ignore generated): keep the sheet, focus and hover.
          if (viewKey(next, null) === drawn) {
            if (wasDown) setLive(null, false);
            return;
          }
          last = next;
          var composerIdle = composerOpen && composerState && !composerState.sending && !composerState.delivered && !composerState.error;
          if (sheet || composerIdle) {
            dirty = true;
            setLive(null, false);
            return;
          }
          draw(last, null);
        }, function (err) {
          if (dead) return;
          noLab = isNoLabError(err);
          stoppedAt = noLab ? null : (stoppedAt || localHM());
          if (viewKey(last, stoppedAt) === drawn) return;
          var composerIdle = composerOpen && composerState && !composerState.sending && !composerState.delivered && !composerState.error;
          if (sheet || composerIdle) {
            dirty = true;
            setLive(stoppedAt, noLab);
            return;
          }
          draw(last, stoppedAt);
        });
      }

      function pageHead(data, downAt) {
        var ph = el("div", "ph");
        var left = el("div");
        var eye = el("div", "eyebrow");
        eye.textContent = "Now";
        if (data && data.generated) {
          var day = weekday(data.generated);
          var hm = clock(data.generated);
          eye.textContent = "Now · " + day + (hm ? " " + hm : "");
        }
        left.appendChild(eye);
        if (data) {
          var blank = emptyDay(data);
          var sentence = data.sentence || (blank ? "Nothing yet. Your tools are connected and idle." : "");
          if (sentence) {
            var h1 = el("h1");
            h1.textContent = sentence;
            left.appendChild(h1);
          }
          var sub = el("div", "sub");
          sub.textContent = subLine(data, data.moving || [], blank);
          left.appendChild(sub);
        }
        ph.appendChild(left);
        const live = el("span", "live" + ((downAt || noLab) ? " off" : ""));
        live.id = "hp-live";
        live.textContent = noLab ? "Nothing connected yet" : (downAt ? "Offline since " + downAt : "Live");
        ph.appendChild(live);
        return ph;
      }

      function shellQuote(arg) {
        var s = String(arg);
        if (/^[A-Za-z0-9._\/~+-]+$/.test(s)) return s;
        return "'" + s.replace(/'/g, "'\\''") + "'";
      }

      function actionRow(chip, copyText) {
        var copy = el("button", "btn btn-sm");
        copy.type = "button";
        copy.textContent = "Copy command";
        copy.addEventListener("click", function () {
          var clip = navigator.clipboard;
          function selectChip() {
            var r = document.createRange();
            r.selectNodeContents(chip);
            var s = window.getSelection();
            s.removeAllRanges();
            s.addRange(r);
          }
          if (!clip || !clip.writeText) return selectChip();
          clip.writeText(copyText).then(function () { copy.textContent = "Copied"; }, selectChip);
        });
        var retry = el("button", "btn btn-sm");
        retry.type = "button";
        retry.textContent = "Retry";
        retry.addEventListener("click", function () { pull(); });
        var row = el("div", "cmd-row");
        row.appendChild(chip);
        row.appendChild(copy);
        row.appendChild(retry);
        return row;
      }

      function noLabBanner() {
        const port = (typeof location !== "undefined" && location && location.port) ? String(location.port) : "";
        const cmd = "python3 -B -m atlas up --lab /path/to/lab" + (port ? " --port " + port : "");
        const host = "127.0.0.1:" + (port || "4300");
        const box = el("section", "down no-lab");
        box.setAttribute("role", "alert");
        box.setAttribute("aria-labelledby", "hp-no-lab-title");

        const title = el("h1", "no-lab-title");
        title.id = "hp-no-lab-title";
        title.textContent = "Nothing connected yet";

        const text = el("p", "no-lab-text");
        text.textContent = "Connect one of your AI tools and its work shows up here.";

        const acts = el("div", "no-lab-acts");
        const connectBtn = el("button", "btn btn-accent");
        connectBtn.type = "button";
        connectBtn.setAttribute("data-action", "connect-tool");
        connectBtn.setAttribute("aria-expanded", "false");
        connectBtn.setAttribute("aria-controls", "hp-no-lab-steps");
        connectBtn.textContent = "Connect a tool";
        acts.appendChild(connectBtn);

        const steps = el("div", "no-lab-steps");
        steps.id = "hp-no-lab-steps";
        steps.hidden = true;
        const hint = el("p", "no-lab-hint");
        hint.textContent = "Start Heliopause with a lab folder:";
        const chip = el("code", "cmd");
        const run = el("span");
        run.textContent = cmd;
        chip.appendChild(run);
        const note = el("p", "repo");
        note.textContent = "Connected to " + host + ". Replace /path/to/lab with your lab folder.";
        steps.appendChild(hint);
        steps.appendChild(actionRow(chip, cmd));
        steps.appendChild(note);

        connectBtn.addEventListener("click", function () {
          steps.hidden = !steps.hidden;
          connectBtn.setAttribute("aria-expanded", steps.hidden ? "false" : "true");
        });

        box.appendChild(title);
        box.appendChild(text);
        box.appendChild(acts);
        box.appendChild(steps);
        return box;
      }

      function banner(time) {
        var dir = appDir || "~/Heliopause";
        var port = "";
        if (last && typeof last.port === "number" && last.port > 0) port = String(last.port);
        else if (typeof location !== "undefined" && location && location.port) port = String(location.port);
        var isLauncher = !!(last && last.launcher === true);
        var cmd = isLauncher ? "heliopause up" : "python3 -B -m atlas up";
        if (port && port !== "4300") cmd += " --port " + port;
        if (last && typeof last.lab === "string" && last.lab) cmd += " --lab " + shellQuote(last.lab);
        var up = isLauncher ? cmd : ("cd " + dir + " && " + cmd);
        var host = "127.0.0.1:" + (port || "4300");
        var down = el("div", "down");
        down.setAttribute("role", "alert");
        var lead = el("p");
        lead.textContent = "This page stopped updating. Start it again:";
        var chip = el("code", "cmd");
        if (!isLauncher) {
          var cd = el("span");
          cd.textContent = "cd " + dir + " &&";
          chip.appendChild(cd);
          chip.appendChild(document.createTextNode(" "));
        }
        var run = el("span");
        run.textContent = cmd;
        chip.appendChild(run);
        var reach = el("p", "repo");
        reach.textContent = "Could not reach Heliopause on " + host + ".";
        var note = el("p");
        note.textContent = "Reports sent while it was stopped may not arrive.";
        down.appendChild(mark("▲", "Heliopause stopped at " + time + ".", "fail"));
        down.appendChild(lead);
        down.appendChild(actionRow(chip, up));
        down.appendChild(reach);
        down.appendChild(note);
        return down;
      }

      function fill(body, data) {
        var blank = emptyDay(data);
        var asks = byTs(data.needs_you, false);
        var moving = byTs(data.moving, true);
        body.appendChild(waiting(asks, data));
        body.appendChild(company(data, blank));
        body.appendChild(movingSec(moving, data));
      }

      function waiting(asks, data) {
        var sec = el("section", "sec");
        var head = el("div", "sec-h");
        var h2 = el("h2");
        h2.appendChild(document.createTextNode("Waiting on you "));
        var c = el("span", "c");
        c.textContent = String(asks.length);
        h2.appendChild(c);
        head.appendChild(h2);
        if (asks.length) {
          var old = el("span", "repo");
          old.textContent = "Oldest first";
          head.appendChild(old);
        }
        sec.appendChild(head);
        if (!asks.length) {
          var p = el("p", "empty");
          p.textContent = "Nothing is waiting on you. Asks from Lab land here, with Approve and Decline.";
          sec.appendChild(p);
          return sec;
        }
        var grid = el("div", "asks");
        for (var i = 0; i < asks.length; i++) grid.appendChild(askCard(asks[i], data));
        sec.appendChild(grid);
        return sec;
      }

      function groupsFor(id) {
        var found = [];
        var all = root.querySelectorAll("[data-subject]");
        for (var i = 0; i < all.length; i++) {
          if (all[i].getAttribute("data-subject") === id) found.push(all[i]);
        }
        return found;
      }

      function paintSaid(id) {
        var said = feedbackSaid.get(id);
        var groups = groupsFor(id);
        for (var i = 0; i < groups.length; i++) {
          var btns = groups[i].querySelectorAll("button");
          for (var k = 0; k < btns.length; k++) {
            var on = btns[k].getAttribute("data-verdict") === said;
            btns[k].setAttribute("aria-pressed", on ? "true" : "false");
          }
        }
      }

      function feedbackNote(id, text) {
        var groups = groupsFor(id);
        for (var i = 0; i < groups.length; i++) {
          var nodes = groups[i].querySelectorAll("[role]");
          for (var k = 0; k < nodes.length; k++) {
            if (nodes[k].getAttribute("role") !== "status") continue;
            nodes[k].textContent = text;
            nodes[k].className = text ? "fb-status is-error" : "fb-status";
          }
        }
      }

      function sendFeedback(id, verdict) {
        // A press that is already showing sends nothing, and never approves or declines the card.
        if (typeof id !== "string" || !id || feedbackBusy.has(id) || feedbackSaid.get(id) === verdict) return;
        feedbackBusy.add(id);
        ctx.api("/api/feedback", {
          method: "POST",
          body: { kind: "ask", subject: id, verdict: verdict }
        }).then(function () {
          feedbackBusy.delete(id);
          feedbackSaid.set(id, verdict);
          feedbackNote(id, "");
          paintSaid(id);
        }, function () {
          feedbackBusy.delete(id);
          feedbackNote(id, "Couldn't save");
          paintSaid(id);
        });
      }

      function feedbackPair(id) {
        var group = el("span", "fb");
        var subject = typeof id === "string" ? id : "";
        group.setAttribute("data-subject", subject);
        var said = feedbackSaid.get(subject);
        var pairs = [["useful", "Useful"], ["not-useful", "Not useful"]];
        for (var i = 0; i < pairs.length; i++) {
          (function (verdict, label) {
            var btn = el("button", "fb-btn");
            btn.type = "button";
            btn.textContent = label;
            btn.setAttribute("data-verdict", verdict);
            btn.setAttribute("aria-pressed", said === verdict ? "true" : "false");
            btn.addEventListener("click", function () { sendFeedback(subject, verdict); });
            group.appendChild(btn);
          })(pairs[i][0], pairs[i][1]);
        }
        var note = el("span", "fb-status");
        note.setAttribute("role", "status");
        note.textContent = "";
        group.appendChild(note);
        return group;
      }

      function askCard(m, data) {
        var art = el("article", "ask");
        var top = el("div", "ask-top");
        var from = el("span", "ask-from");
        var b = el("b");
        b.textContent = person(data.seats, m.from);
        from.appendChild(b);
        from.appendChild(document.createTextNode(" asks HQ · " + roleWord(m.from && m.from.role)));
        var repo = el("span", "repo");
        var ageText = age(m.ts, data.generated);
        repo.textContent = (m.repo ? m.repo + " · " : "") + ageText;
        top.appendChild(from);
        top.appendChild(repo);
        var h3 = el("h3");
        h3.textContent = m.summary || "";
        var act = el("div", "ask-act");
        var approve = el("button", "btn btn-accent");
        approve.type = "button";
        approve.textContent = "Approve";
        approve.addEventListener("click", function () {
          if (approve.disabled) return;
          approve.disabled = true;
          ctx.api("/api/approve", { method: "POST", body: { id: m.id, answer: "approve" } }).then(function () {
            ctx.refresh();
          }, function () {
            approve.disabled = false;
            approve.textContent = "Couldn’t send. Approve again";
          });
        });
        var decline = el("button", "btn");
        decline.type = "button";
        decline.textContent = "Decline";
        decline.setAttribute("data-ask", m.id || "");
        decline.addEventListener("click", function () { openSheet(art, act, decline, m); });
        act.appendChild(approve);
        act.appendChild(decline);
        var plan = el("a", "link");
        plan.href = "#/messages?thread=" + encodeURIComponent(String(m.thread || m.id || ""));
        plan.textContent = "Show the plan";
        act.appendChild(plan);
        act.appendChild(feedbackPair(m.id));
        art.appendChild(top);
        art.appendChild(h3);
        art.appendChild(act);
        return art;
      }

      function openSheet(art, act, decline, m) {
        if (sheet || dead) return;
        sheet = true;
        act.hidden = true;
        var picked = "";
        var box = el("div", "why-box");
        box.setAttribute("role", "dialog");
        box.setAttribute("aria-modal", "true");
        box.setAttribute("aria-label", "Why decline?");
        var title = el("b");
        title.textContent = "Why decline?";
        var chips = el("div", "rchips");
        var note = el("span", "why-note");
        note.textContent = "Planner gets your reason as the answer.";
        var row = el("div", "why-act");
        var send = el("button", "btn btn-accent");
        send.type = "button";
        send.textContent = "Send decline";
        send.disabled = true;
        var cancel = el("button", "btn");
        cancel.type = "button";
        cancel.textContent = "Cancel";
        var first = null;
        for (var i = 0; i < REASONS.length; i++) {
          (function (reason) {
            var chip = el("button", "rchip");
            chip.type = "button";
            chip.textContent = reason.label;
            chip.setAttribute("aria-pressed", "false");
            chip.addEventListener("click", function () {
              picked = reason.reason;
              var all = buttons(chips);
              for (var k = 0; k < all.length; k++) {
                var on = all[k] === chip;
                all[k].setAttribute("aria-pressed", on ? "true" : "false");
                if (all[k].classList) all[k].classList.toggle("on", on);
              }
              send.disabled = false;
            });
            if (!first) first = chip;
            chips.appendChild(chip);
          })(REASONS[i]);
        }
        function doneTrap() {
          if (untrap) untrap();
          untrap = null;
        }
        function closeSheet() {
          var id = m.id;
          var redo = dirty;
          sheet = false;
          dirty = false;
          doneTrap();
          if (redo) {
            draw(last, stoppedAt);
            var again = findDecline(id);
            if (again && again.focus) again.focus();
            return;
          }
          if (box.parentNode) box.parentNode.removeChild(box);
          act.hidden = false;
          if (decline.focus) decline.focus();
        }
        function onKey(e) {
          if (!sheet) return;
          if (e.key === "Escape") {
            if (e.preventDefault) e.preventDefault();
            closeSheet();
            return;
          }
          if (e.key !== "Tab") return;
          var list = box.querySelectorAll("button, [href], input, select, textarea");
          var usable = [];
          for (var n = 0; n < list.length; n++) usable.push(list[n]);
          if (!usable.length) return;
          var start = usable[0];
          var end = usable[usable.length - 1];
          if (e.shiftKey && document.activeElement === start) {
            if (e.preventDefault) e.preventDefault();
            end.focus();
          } else if (!e.shiftKey && document.activeElement === end) {
            if (e.preventDefault) e.preventDefault();
            start.focus();
          }
        }
        document.addEventListener("keydown", onKey);
        untrap = function () { document.removeEventListener("keydown", onKey); };
        cancel.addEventListener("click", closeSheet);
        send.addEventListener("click", function () {
          if (send.disabled || !picked) return;
          var reason = picked;
          send.disabled = true;
          ctx.api("/api/approve", {
            method: "POST",
            body: { id: m.id, answer: "decline", reason: reason }
          }).then(function () {
            sheet = false;
            dirty = false;
            doneTrap();
            ctx.refresh();
          }, function () {
            // The sheet and the picked reason stay, so the user can send again.
            send.disabled = false;
            send.textContent = "Couldn’t send. Send decline again";
          });
        });
        row.appendChild(send);
        row.appendChild(cancel);
        box.appendChild(title);
        box.appendChild(chips);
        box.appendChild(note);
        box.appendChild(row);
        art.appendChild(box);
        if (first && first.focus) first.focus();
      }

      function company(data, blank) {
        var sec = el("section", "sec");
        var head = el("div", "sec-h");
        var h2 = el("h2");
        h2.textContent = "Your company";
        head.appendChild(h2);
        var rolesState = HP.rolesState || {};
        var seats = data.seats || {};
        if (rolesState.mode === "sample") {
          var total = ((seats.hq || []).length) + ((seats.lab || []).length) + ((seats.factory || []).length);
          var tag = el("span", "repo");
          tag.textContent = (rolesState.company || "Acme Studio") + " · " + nWord(total, "role", "roles");
          head.appendChild(tag);
        }
        sec.appendChild(head);
        var pair = lanes(tally(data), blank);
        var grid = el("div", "roles");
        grid.appendChild(column("hq", seats.hq, data, blank));
        grid.appendChild(laneEl(pair[0]));
        grid.appendChild(column("lab", seats.lab, data, blank));
        grid.appendChild(laneEl(pair[1]));
        grid.appendChild(column("factory", seats.factory, data, blank));
        sec.appendChild(grid);
        return sec;
      }

      function column(role, members, data, blank) {
        var col = el("div", "rcol");
        var h = el("div", "rcol-h");
        var b = el("b");
        b.textContent = roleWord(role);
        var verb = el("span");
        verb.textContent = VERB[role] || "";
        h.appendChild(b);
        h.appendChild(verb);
        col.appendChild(h);
        var list = members || [];
        for (var i = 0; i < list.length; i++) col.appendChild(memberCard(list[i], role, data, blank, i === 0));
        if (role === "hq") col.appendChild(teamsSlot());
        return col;
      }

      function memberCard(m, role, data, blank, first) {
        var card = el("div", "tool");
        var top = el("div", "tool-top");
        var id = el("div", "tool-id");
        var isYou = m.name === "You";
        var b = el("b");
        b.textContent = m.name || "";
        var tool = el("span");
        var rolesState = HP.rolesState || {};
        tool.textContent = isYou ? "In this page" : (!m.tool && rolesState.mode === "sample" ? "Sample person" : toolName(m.tool));
        id.appendChild(b);
        id.appendChild(tool);
        var waiting = m.waiting || 0;
        let state = m.state || "no_checkin";
        if (!isYou && !m.since && (state === "working" || state === "idle" || state === "maybe_waiting")) state = "no_checkin";
        var n = waiting;
        if (state === "needs_you" && !n) n = 1;
        top.appendChild(id);
        top.appendChild(memberMark(state, n, isYou && state !== "needs_you" && !waiting));
        card.appendChild(top);
        var taskText = "";
        if (isYou && (state === "needs_you" || waiting > 0)) taskText = "Final yes on every ask. Approve or decline in Waiting on you.";
        else if (isYou) taskText = "Asks from Lab appear here when they arrive.";
        else if (blank && first && (state === "idle" || state === "no_checkin") && role === "lab") taskText = "No job yet. Ask Planner for a plan in its chat.";
        else if (blank && first && (state === "idle" || state === "no_checkin") && role === "factory") taskText = "Waiting for its first job.";
        if (taskText) {
          var task = el("div", "task");
          task.textContent = taskText;
          card.appendChild(task);
        }
        var bits = [];
        if (!isYou && m.repo) bits.push(m.repo);
        if (!isYou && m.since) {
          var since = age(m.since, data.generated);
          if (since) bits.push(since);
        }
        if (!isYou && waiting > 0 && state !== "needs_you") bits.push(waiting === 1 ? "1 job waiting" : waiting + " jobs waiting");
        if (bits.length) {
          var meta = el("div", "meta");
          for (var i = 0; i < bits.length; i++) {
            var sp = el("span");
            sp.textContent = bits[i];
            meta.appendChild(sp);
          }
          card.appendChild(meta);
        }
        return card;
      }

      function teamsSlot() {
        var slot = el("div", "slot");
        var ring = el("span", "ring");
        ring.setAttribute("aria-hidden", "true");
        var span = el("span");
        var b = el("b");
        b.textContent = "Coco Teams";
        span.appendChild(b);
        span.appendChild(document.createTextNode(" can be your HQ from a browser or phone. Planned."));
        slot.appendChild(ring);
        slot.appendChild(span);
        return slot;
      }

      function movingSec(moving, data) {
        var sec = el("section", "sec");
        var head = el("div", "sec-h");
        var h2 = el("h2");
        h2.textContent = "Moving now";
        head.appendChild(h2);
        if (moving.length) {
          var acts = el("div", "acts");
          var cta = el("button", "btn btn-sm");
          cta.type = "button";
          cta.setAttribute("data-action", "open-test-composer");
          cta.textContent = "Send a test message";
          cta.addEventListener("click", openComposer);
          acts.appendChild(cta);
          var all = el("a", "link");
          all.href = "#/messages";
          all.textContent = "All messages";
          acts.appendChild(all);
          head.appendChild(acts);
        }
        sec.appendChild(head);
        if (composerOpen && HP.composer && typeof HP.composer.mount === "function") {
          composerBox = HP.composer.mount(sec, {
            api: ctx.api,
            rolesState: HP.rolesState || {},
            state: composerState,
            onCancel: function () {
              composerOpen = false;
              composerBox = null;
              if (composerState) {
                composerState.cancelled = true;
                composerState.live = null;
              }
              composerState = null;
              if (last) draw(last, stoppedAt);
            },
            onDelivered: function (res, target) {
              lastSentId = res && res.id ? res.id : "";
              return ctx.api("/api/now").then(function (fresh) {
                last = fresh || last;
                stoppedAt = null;
                noLab = false;
                var total = fresh && fresh.counts ? fresh.counts.messages_today : undefined;
                if (composerState && !composerState.cancelled) {
                  composerState.delivered = { res: res, target: target, totalMsgs: total };
                  composerState.error = null;
                }
                draw(last, null);
                return total;
              }, function () {
                if (composerState && !composerState.cancelled) {
                  composerState.delivered = { res: res, target: target, totalMsgs: undefined };
                  composerState.error = null;
                }
                return undefined;
              });
            }
          });
        }
        if (!moving.length) {
          var p = el("p", "empty");
          p.appendChild(document.createTextNode(
            messagesConnected(data)
              ? "No messages yet today. When Planner sends Builder a job, it shows here. "
              : "Messages are not connected yet. Connect a tool or read-only message log to see activity here. "
          ));
          var btn = el("button", "btn btn-sm");
          btn.type = "button";
          btn.setAttribute("data-action", "open-test-composer");
          btn.textContent = "Send a test message";
          btn.addEventListener("click", openComposer);
          p.appendChild(btn);
          sec.appendChild(p);
          return sec;
        }
        var list = el("div", "msgs");
        list.setAttribute("aria-live", "polite");
        for (var i = 0; i < moving.length; i++) list.appendChild(msgRow(moving[i], data));
        sec.appendChild(list);
        return sec;
      }

      function msgRow(m, data) {
        var isNew = lastSentId && m.id === lastSentId;
        var row = el("div", "msg" + (m.state === "failed" ? " fail" : "") + (isNew ? " new" : ""));
        var t = el("span", "t");
        t.textContent = clock(m.ts);
        var isTest = !!(m.from && m.from.tool === "heliopause");
        var flow = el("span", "ft");
        var from = el("b");
        from.textContent = isTest ? "You" : person(data.seats, m.from);
        var ar = el("span", "ar");
        ar.textContent = "→";
        var to = el("b");
        to.textContent = isTest ? (firstNodeLabel(m.to && m.to.role) || person(data.seats, m.to)) : person(data.seats, m.to);
        flow.appendChild(from);
        flow.appendChild(ar);
        flow.appendChild(to);
        var sum = el("span", "sum");
        var s = el("span");
        s.textContent = m.summary || "";
        var repo = el("span", "repo");
        repo.textContent = isTest ? "local" : (m.repo || "");
        sum.appendChild(s);
        sum.appendChild(repo);
        var via = isTest ? "test message" : toolList(m);
        if (via) {
          var chip = el("span", "repo");
          chip.textContent = via;
          sum.appendChild(chip);
        }
        row.appendChild(t);
        row.appendChild(flow);
        row.appendChild(sum);
        row.appendChild(msgMark(m));
        return row;
      }

      // ponytail: polling every 5s, SSE later if it matters
      timer = setInterval(pull, 5000);
      pull();
    }
  };
})();
