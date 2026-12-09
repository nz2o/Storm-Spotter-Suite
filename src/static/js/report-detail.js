/* The whole storm report in a popup: any [data-report-detail="URL"] button (map popups,
   net control's report queue) loads the report from the server and shows it in a dialog.
   What it contains (injuries / fatalities or not) is decided by the server. */
(function () {
  "use strict";
  var dialog = null, body = null, seq = 0, current = "";

  function ensure() {
    if (dialog) return;
    dialog = document.createElement("dialog");
    dialog.className = "report-dialog";
    dialog.setAttribute("aria-label", "Storm report");
    dialog.innerHTML = '<form method="dialog" class="report-dialog-close"><button class="btn small" aria-label="Close">Close ✕</button></form><div class="report-dialog-body"></div>';
    body = dialog.querySelector(".report-dialog-body");
    // A click on the backdrop closes it.
    dialog.addEventListener("click", function (ev) { if (ev.target === dialog) dialog.close(); });
    document.body.appendChild(dialog);
  }

  function open(url) {
    ensure();
    current = url;
    var mine = ++seq;
    body.innerHTML = '<p class="muted">Loading…</p>';
    if (!dialog.open) dialog.showModal();
    fetch(url, { credentials: "same-origin", headers: { Accept: "text/html" } })
      .then(function (r) {
        if (r.status === 403) throw new Error("Sign in with an approved account to see report details.");
        if (!r.ok) throw new Error("Couldn't load the report (HTTP " + r.status + ").");
        return r.text();
      })
      .then(function (html) {
        if (mine !== seq) return;
        body.innerHTML = html;
        // An LSR's whole product text: bring the highlighted report into view.
        var mark = body.querySelector(".lsr-this");
        if (mark) mark.scrollIntoView({ block: "center" });
      })
      .catch(function (e) {
        if (mine !== seq) return;
        body.innerHTML = "";
        var p = document.createElement("p"); p.className = "err"; p.textContent = e.message; body.appendChild(p);
      });
  }

  // Share link (FR-117): ask the server for this person's link, then offer to copy it.
  function share(box) {
    var out = box.querySelector(".report-share-out"), note = box.querySelector("[data-share-note]");
    var token = box.querySelector("input[name=csrfmiddlewaretoken]");
    fetch(box.getAttribute("data-share-url"), {
      method: "POST", credentials: "same-origin",
      headers: { "X-CSRFToken": token ? token.value : "", Accept: "application/json" },
    }).then(function (r) { return r.json().then(function (b) { return { ok: r.ok, body: b }; }); })
      .then(function (res) {
        out.hidden = false;
        if (!res.ok || !res.body.ok) { note.textContent = (res.body && res.body.error) || "Couldn't make a link."; return; }
        var input = out.querySelector("input[type=text]");
        input.value = res.body.url;
        input.select();
        note.textContent = "Anyone with this link can see this report and its photos without signing in" +
          (res.body.expires ? ", until " + res.body.expires : "") + ". The sender, moderators and administrators can revoke it.";
      })
      .catch(function () { out.hidden = false; note.textContent = "Couldn't reach the server."; });
  }

  // Moderator actions in the popup (owner request 2026-12-08): sent in the background; the
  // popup reloads to show the new state, and the map and report list refresh.
  document.addEventListener("submit", function (ev) {
    var form = ev.target.closest && ev.target.closest("form[data-moderate]");
    if (!form || !body || !body.contains(form)) return;
    ev.preventDefault();
    if (form.dataset.confirm && !window.confirm(form.dataset.confirm)) return;
    var note = body.querySelector("[data-moderate-error]");
    fetch(form.action, {
      method: "POST", credentials: "same-origin", body: new FormData(form),
      headers: { Accept: "application/json" },
    }).then(function (r) { return r.json().then(function (b) { return { ok: r.ok, body: b }; }); })
      .then(function (res) {
        if (!res.ok || !res.body.ok) throw new Error((res.body && res.body.error) || "That didn't work.");
        document.dispatchEvent(new CustomEvent("sss:report-moderated"));
        if (res.body.deleted) {
          body.innerHTML = "";
          var p = document.createElement("p"); p.className = "result"; p.textContent = res.body.message; body.appendChild(p);
        } else {
          open(current);
        }
      })
      .catch(function (e) { if (note) { note.hidden = false; note.textContent = e.message; } });
  });

  document.addEventListener("click", function (ev) {
    var make = ev.target.closest && ev.target.closest("[data-share-make]");
    if (make) { ev.preventDefault(); share(make.closest("[data-share-url]")); return; }
    var copy = ev.target.closest && ev.target.closest("[data-share-copy]");
    if (copy) {
      var input = copy.parentNode.querySelector("input[type=text]");
      if (navigator.clipboard && input.value) {
        navigator.clipboard.writeText(input.value).then(function () { copy.textContent = "Copied ✓"; }, function () { input.select(); });
      } else { input.select(); document.execCommand && document.execCommand("copy"); }
      return;
    }
    var btn = ev.target.closest && ev.target.closest("[data-report-detail]");
    if (!btn) return;
    ev.preventDefault();
    open(btn.getAttribute("data-report-detail"));
  });
})();
