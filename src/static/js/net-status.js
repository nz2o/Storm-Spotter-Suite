/* The top bar's Net link follows the open net without a reload (owner report 2026-12-08:
   a net going active only showed after refreshing). Every 15 s (and when the tab comes
   back into view) it asks /net/status/; when the open net, its status or its NCS changes
   it updates the link, refreshes the home page's Net log panel, and reloads the Nets page
   (unless someone is filling in its form, which then says so). */
(function () {
  "use strict";
  var link = document.querySelector("[data-net-link]");
  if (!link || !link.dataset.statusUrl) return;
  var sig = link.dataset.netSig || "";
  var busy = false;
  var typed = false;
  document.addEventListener("input", function (e) {
    if (e.target.closest && e.target.closest("form[action$='/net/start/']")) typed = true;
  });

  function apply(net) {
    link.classList.toggle("live", !!net);
    link.classList.toggle("standby", !!net && net.status === "standby");
    link.classList.toggle("waiting", !!net && net.status === "waiting");
    link.href = net ? net.url : link.dataset.netsUrl;
    link.title = net
      ? "Net " + ({ standby: "on standby", waiting: "waiting for NCS" }[net.status] || "active") +
        ": " + net.name +
        (net.ncs ? " · NCS " + net.ncs : "")
      : "Nets";
    document.querySelectorAll("[data-net-panel]").forEach(function (el) {
      if (window.htmx) window.htmx.trigger(el, "sss:net-changed");
    });
    var index = document.querySelector("[data-nets-index]");
    if (index && index.dataset.netSig !== sig) {
      if (!typed) { window.location.reload(); return; }
      if (!index.textContent) {
        index.className = "result warn";
        index.innerHTML = 'The nets have changed since this page opened. <a href="">Reload</a>';
      }
    }
  }

  function check() {
    if (busy || document.hidden) return;
    busy = true;
    fetch(link.dataset.statusUrl, { credentials: "same-origin", headers: { Accept: "application/json" } })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (data) {
        if (!data) return;
        var net = data.net;
        var now = net ? net.id + ":" + net.status + ":" + net.ncs : "";
        if (now !== sig) { sig = now; apply(net); }
      })
      .catch(function () {})
      .finally(function () { busy = false; });
  }

  setInterval(check, 15000);
  document.addEventListener("visibilitychange", function () { if (!document.hidden) check(); });
})();
