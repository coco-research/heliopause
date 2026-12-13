/* Inline test-message composer and expired-key error state. */
(function () {
  var HP = window.HP || (window.HP = {});
  var DEFAULT_TEXT = "Hello from Now. This is a test message.";
  var ORDER = ["factory", "lab", "hq"];
  var ROLE_WORD = { hq: "HQ", lab: "Lab", factory: "Factory" };

  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== null && text !== undefined) n.textContent = text;
    return n;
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
    return opts;
  }

  function errorDetail(err) {
    var status = err && err.status;
    var reason = "";
    if (err && typeof err.reason === "string" && err.reason) reason = err.reason;
    else if (err && typeof err.message === "string" && err.message) reason = err.message;
    if (status === 403 && reason === "nonce") {
      return { expired: true, text: "" };
    }
    return { expired: false, text: reason || "Could not send test message." };
  }

  function mount(host, opts) {
    var api = opts.api;
    var rolesState = opts.rolesState || {};
    var onCancel = opts.onCancel || function () {};
    var onDelivered = opts.onDelivered || function () {};
    var choices = roleOptions(rolesState);
    var state = opts.state || {
      sending: false,
      delivered: opts.delivered || null,
      error: null,
      text: opts.initialText,
      role: undefined,
      focus: opts.delivered ? null : "msg",
      initialFocus: !opts.delivered,
      live: null
    };
    if (!opts.state && opts.delivered) state.delivered = opts.delivered;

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
    if (choices.length) {
      var wantRole = state.role;
      if (wantRole === undefined && opts.initialRole !== null && opts.initialRole !== undefined) wantRole = opts.initialRole;
      var hasSavedRole = false;
      for (var j = 0; j < choices.length; j++) {
        if (choices[j].role === wantRole) { hasSavedRole = true; break; }
      }
      if (hasSavedRole) sel.value = wantRole;
      else sel.value = choices[0].role;
    } else {
      sel.disabled = true;
    }
    toLab.appendChild(sel);

    var msgLab = el("label");
    msgLab.setAttribute("for", "hp-compose-msg");
    msgLab.appendChild(document.createTextNode("Message"));
    var inp = el("input", "field");
    inp.id = "hp-compose-msg";
    inp.type = "text";
    inp.setAttribute("maxlength", "200");
    if (state.text !== null && state.text !== undefined) inp.value = state.text;
    else inp.value = DEFAULT_TEXT;
    msgLab.appendChild(inp);

    fields.appendChild(toLab);
    fields.appendChild(msgLab);
    box.appendChild(fields);

    var cfoot = el("div", "cfoot");
    var acts = el("div", "acts");
    var sendBtn = el("button", "btn btn-accent", "Send test message");
    sendBtn.type = "button";
    sendBtn.setAttribute("data-action", "submit-test-message");
    sendBtn.disabled = !!(state.sending || !choices.length);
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
      return choices[0] || null;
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
      var dur = typeof HP.fmtMs === "function" ? HP.fmtMs(res.ms) : "";
      sp.appendChild(document.createTextNode(" · saved as a done message for " + target.first + " in " + dur + " (measured) · message "));
      sp.appendChild(el("span", "mono", res.id || ""));
      if (typeof totalMsgs === "number") {
        var unit = totalMsgs === 1 ? "message" : "messages";
        sp.appendChild(document.createTextNode(" · Now shows " + totalMsgs + " " + unit + " today"));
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
      var detail = "";
      if (expired) {
        detail = "This page's access key has expired. Reload the page and send it again. Nothing was written.";
      } else if (text) {
        detail = text;
      } else {
        detail = "Could not send test message.";
      }
      sp.appendChild(document.createTextNode(" " + detail));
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

    state.live = {
      setSending: function (v) { sendBtn.disabled = !!(v || !choices.length); },
      clearFeedback: function () { feedback.textContent = ""; },
      showOk: function (res, target, totalMsgs) { showOk(res, target, totalMsgs); },
      showError: function (expired, text) { showError(expired, text); }
    };

    function submit() {
      if (state.sending || sendBtn.disabled || !choices.length) return;
      var text = inp.value;
      state.text = text;
      state.role = sel.value;
      if (!text.trim() || text.length > 200 || /[\r\n]/.test(text)) {
        state.delivered = null;
        state.error = { expired: false, text: "Enter 1 to 200 characters on one line." };
        if (state.live) state.live.showError(state.error.expired, state.error.text);
        return;
      }
      var target = currentTarget();
      if (!target) return;
      state.sending = true;
      state.delivered = null;
      state.error = null;
      if (state.live) {
        state.live.setSending(true);
        state.live.clearFeedback();
      }
      api("/api/test-message", { method: "POST", body: { to: target.role, text: text } }).then(function (res) {
        state.sending = false;
        if (state.live) state.live.setSending(false);
        Promise.resolve(onDelivered(res, target)).then(function (totalMsgs) {
          if (state.cancelled) return;
          state.delivered = { res: res, target: target, totalMsgs: totalMsgs };
          state.error = null;
          if (state.live) state.live.showOk(res, target, totalMsgs);
        });
      }, function (err) {
        state.sending = false;
        if (state.cancelled) return;
        state.delivered = null;
        state.error = errorDetail(err);
        if (state.live) {
          state.live.setSending(false);
          state.live.showError(state.error.expired, state.error.text);
        }
      });
    }

    if (state.delivered) showOk(state.delivered.res, state.delivered.target, state.delivered.totalMsgs);
    else if (state.error) showError(state.error.expired, state.error.text);

    sel.addEventListener("change", function () { state.role = sel.value; });
    inp.addEventListener("input", function () { state.text = inp.value; paintCount(); });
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
    var hadInitial = !!state.initialFocus;
    state.initialFocus = false;
    var restoreFocus = state.focus;
    var selStart = state.selStart;
    var selEnd = state.selEnd;
    if (!opts.state && opts.focusRestore) {
      restoreFocus = opts.focusRestore.active || null;
      selStart = opts.focusRestore.start;
      selEnd = opts.focusRestore.end;
    }
    if (restoreFocus === "to" && sel.focus) {
      sel.focus();
    } else if (restoreFocus === "cancel" && cancelBtn.focus) {
      cancelBtn.focus();
    } else if (restoreFocus === "submit" && !sendBtn.disabled && sendBtn.focus) {
      sendBtn.focus();
    } else if (restoreFocus === "msg" && inp.focus) {
      inp.focus();
      if (typeof selStart === "number" && typeof selEnd === "number" && typeof inp.setSelectionRange === "function") {
        try { inp.setSelectionRange(selStart, selEnd); } catch (e) {}
      }
      if (hadInitial && typeof setTimeout === "function") {
        setTimeout(function () { if (inp.focus) inp.focus(); }, 0);
      }
    }
    box._hpDraft = function () {
      var active = null;
      if (document.activeElement === inp) active = "msg";
      else if (document.activeElement === sel) active = "to";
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
