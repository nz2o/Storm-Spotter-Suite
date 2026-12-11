/* The top bar's Net link follows the open nets without a reload (owner report 2026-12-08:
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

  function apply(data) {
    // Several nets can be open, one per organization: the link goes to the net when
    // there's one, else to the Nets page with a count.
    var nets = data.nets || [], one = data.net;
    var has = function (st) { return nets.some(function (n) { return n.status === st; }); };
    var status = has("active") ? "active" : has("standby") ? "standby" : has("waiting") ? "waiting" : "";
    link.classList.toggle("live", nets.length > 0);
    link.classList.toggle("standby", status === "standby");
    link.classList.toggle("waiting", status === "waiting");
    link.href = one ? one.url : link.dataset.netsUrl;
    link.title = one
      ? "Net " + ({ standby: "on standby", waiting: "waiting for NCS" }[one.status] || "active") +
        ": " + one.name + (one.ncs ? " · NCS " + one.ncs : "")
      : nets.length ? nets.length + " nets open: " + nets.map(function (n) { return n.name; }).join("; ") : "Nets";
    link.textContent = "Net";
    if (nets.length > 1) {
      var count = document.createElement("span");
      count.className = "net-count";
      count.textContent = String(nets.length);
      link.appendChild(document.createTextNode(" "));
      link.appendChild(count);
    }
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
        var now = data.sig || "";
        if (now !== sig) { sig = now; apply(data); }
      })
      .catch(function () {})
      .finally(function () { busy = false; });
  }

  setInterval(check, 15000);
  document.addEventListener("visibilitychange", function () { if (!document.hidden) check(); });
})();
