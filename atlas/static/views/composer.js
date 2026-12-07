/* Inline test-message composer and expired-key error state. */
(function () {
  var HP = window.HP || (window.HP = {});
  var DEFAULT_TEXT = "Hello from Now. Checking the local queue round trip.";
  var ORDER = ["factory", "lab", "hq"];
  var ROLE_WORD = { hq: "HQ", lab: "Lab", factory: "Factory" };

  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
  }

  function fmtMs(ms) {
    var v = typeof ms === "number" && isFinite(ms) && ms >= 0 ? ms : 0;
    return v >= 100 ? (v / 1000).toFixed(1) + " s" : v + " ms";
  }

  function roleOptions(rolesState) {
    var nodes = (rolesState && rolesState.nodes) || [];
    var byRole = { factory: [], lab: [], hq: [] };
    for (var i = 0; i < nodes.length; i++) {
      var n = nodes[i];
      if (n && byRole[n.role] && n.label) byRole[n.role].push(n.label);
    }
    var opts = [];
    for (var r = 0; r < ORDER.length; r++) {
      var role = ORDER[r];
      var labels = byRole[role];
      if (!labels.length && role === "hq" && rolesState && rolesState.roles && rolesState.roles.hq) labels = ["You"];
      if (!labels.length) continue;
      opts.push({ role: role, first: labels[0], label: labels.join(", ") + " (" + ROLE_WORD[role] + ")" });
    }
    if (!opts.length) opts.push({ role: "factory", first: "Builder", label: "Builder (Factory)" });
    return opts;
  }

  function mount(host, opts) {
    var api = opts.api;
    var rolesState = opts.rolesState || {};
    var onCancel = opts.onCancel || function () {};
    var onDelivered = opts.onDelivered || function () {};
    var choices = roleOptions(rolesState);

    var box = el("div", "compose");
    var fields = el("div", "fields");

    var toLab = el("label");
    toLab.setAttribute("for", "hp-compose-to");
    toLab.appendChild(document.createTextNode("To role"));
    var sel = el("select", "field");
    sel.id = "hp-compose-to";
    for (var i = 0; i < choices.length; i++) {
      var o = el("option", "", choices[i].label);
      o.value = choices[i].role;
      sel.appendChild(o);
    }
    sel.value = choices[0].role;
    if (opts.initialRole != null) {
      for (var j = 0; j < choices.length; j++) {
        if (choices[j].role === opts.initialRole) { sel.value = opts.initialRole; break; }
      }
    }
    toLab.appendChild(sel);

    var msgLab = el("label");
    msgLab.setAttribute("for", "hp-compose-msg");
    msgLab.appendChild(document.createTextNode("Message"));
    var inp = el("input", "field");
    inp.id = "hp-compose-msg";
    inp.type = "text";
    inp.setAttribute("maxlength", "200");
    inp.value = opts.initialText != null ? opts.initialText : DEFAULT_TEXT;
    msgLab.appendChild(inp);

    fields.appendChild(toLab);
    fields.appendChild(msgLab);
    box.appendChild(fields);

    var cfoot = el("div", "cfoot");
    var acts = el("div", "acts");
    var sendBtn = el("button", "btn btn-accent", "Send test message");
    sendBtn.type = "button";
    sendBtn.setAttribute("data-action", "submit-test-message");
    var cancelBtn = el("button", "btn", "Cancel");
    cancelBtn.type = "button";
    cancelBtn.setAttribute("data-action", "cancel-test-message");
    acts.appendChild(sendBtn);
    acts.appendChild(cancelBtn);
    var count = el("span", "count");
    cfoot.appendChild(acts);
    cfoot.appendChild(count);
    box.appendChild(cfoot);

    var feedback = el("div", "compose-feedback");
    box.appendChild(feedback);

    function paintCount() {
      count.textContent = inp.value.length + " / 200 · one line";
    }
    paintCount();

    function currentTarget() {
      for (var k = 0; k < choices.length; k++) if (choices[k].role === sel.value) return choices[k];
      return choices[0];
    }

    function showOk(res, target, totalMsgs) {
      feedback.textContent = "";
      var p = el("p", "result ok");
      p.setAttribute("role", "status");
      var m = el("span", "m", "●");
      m.setAttribute("aria-hidden", "true");
      p.appendChild(m);
      var sp = el("span");
      sp.appendChild(el("b", "", "Delivered"));
      sp.appendChild(document.createTextNode(" · went through " + target.first + "'s queue in " + fmtMs(res.ms) + " (measured) · saved as message "));
      sp.appendChild(el("span", "mono", res.id || ""));
      if (typeof totalMsgs === "number") {
        sp.appendChild(document.createTextNode(" · Now shows " + totalMsgs + " " + (totalMsgs === 1 ? "message" : "messages") + " today"));
      }
      p.appendChild(sp);
      feedback.appendChild(p);
    }

    function showError(expired, text) {
      feedback.textContent = "";
      var p = el("p", "result bad");
      p.setAttribute("role", "alert");
      var m = el("span", "m", "▲");
      m.setAttribute("aria-hidden", "true");
      p.appendChild(m);
      var sp = el("span");
      sp.appendChild(el("b", "", "Not sent."));
      sp.appendChild(document.createTextNode(" " + (expired
        ? "This page's access key has expired. Reload the page and send it again. Nothing was written."
        : (text || "Could not send test message."))));
      p.appendChild(sp);
      feedback.appendChild(p);
      if (expired) {
        var row = el("div", "acts");
        var reload = el("button", "btn btn-accent", "Reload page");
        reload.type = "button";
        reload.setAttribute("data-action", "reload-page");
        reload.addEventListener("click", function () { location.reload(); });
        row.appendChild(reload);
        feedback.appendChild(row);
      }
    }

    function submit() {
      if (sendBtn.disabled) return;
      var text = inp.value;
      if (!text.trim() || text.length > 200 || /[\r\n]/.test(text)) {
        showError(false, "Enter 1 to 200 characters on one line.");
        return;
      }
      var target = currentTarget();
      sendBtn.disabled = true;
      api("/api/test-message", { method: "POST", body: { to: target.role, text: text } }).then(function (res) {
        sendBtn.disabled = false;
        Promise.resolve(onDelivered(res, target)).then(function (totalMsgs) {
          showOk(res, target, totalMsgs);
        });
      }, function (err) {
        sendBtn.disabled = false;
        showError(err && err.status === 403, err && err.message);
      });
    }

    if (opts.delivered) showOk(opts.delivered.res, opts.delivered.target, opts.delivered.totalMsgs);
    inp.addEventListener("input", paintCount);
    inp.addEventListener("keydown", function (e) {
      if (e.key === "Enter") { if (e.preventDefault) e.preventDefault(); submit(); }
      else if (e.key === "Escape") { if (e.preventDefault) e.preventDefault(); onCancel(); }
    });
    box.addEventListener("keydown", function (e) {
      if (e.key === "Escape") { if (e.preventDefault) e.preventDefault(); onCancel(); }
    });
    sendBtn.addEventListener("click", submit);
    cancelBtn.addEventListener("click", onCancel);
    host.appendChild(box);
    if (opts.focusRestore) {
      var focusEl = opts.focusRestore.active === "to" ? sel : (opts.focusRestore.active === "msg" ? inp : null);
      if (focusEl && focusEl.focus) {
        focusEl.focus();
        if (focusEl === inp && typeof inp.setSelectionRange === "function" &&
            typeof opts.focusRestore.start === "number" && typeof opts.focusRestore.end === "number") {
          try { inp.setSelectionRange(opts.focusRestore.start, opts.focusRestore.end); } catch (e) {}
        }
      }
    } else if (!opts.delivered && inp.focus) {
      inp.focus();
      if (typeof setTimeout === "function") setTimeout(function () { if (inp.focus) inp.focus(); }, 0);
    }
    box._hpDraft = function () {
      var active = document.activeElement === inp ? "msg" : (document.activeElement === sel ? "to" : null);
      return {
        text: inp.value,
        role: sel.value,
        active: active,
        start: typeof inp.selectionStart === "number" ? inp.selectionStart : null,
        end: typeof inp.selectionEnd === "number" ? inp.selectionEnd : null
      };
    };
    return box;
  }

  HP.composer = { mount: mount, roleOptions: roleOptions };
  if (typeof module !== "undefined" && module.exports) module.exports = HP.composer;
})();
