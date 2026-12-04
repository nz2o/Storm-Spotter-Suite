/* The whole storm report in a popup: any [data-report-detail="URL"] button (map popups,
   net control's report queue) loads the report from the server and shows it in a dialog.
   What it contains (injuries / fatalities or not) is decided by the server. */
(function () {
  "use strict";
  var dialog = null, body = null, seq = 0;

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

  document.addEventListener("click", function (ev) {
    var btn = ev.target.closest && ev.target.closest("[data-report-detail]");
    if (!btn) return;
    ev.preventDefault();
    open(btn.getAttribute("data-report-detail"));
  });
})();
