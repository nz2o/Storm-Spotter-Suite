/* Net control page (FR-125-130): elapsed timer, map layer tabs, quick-entry forms that
   clear after a successful send, and the panel refresh (htmx polls #net-poll; the server
   answers 204 when nothing changed). */
(function () {
  "use strict";

  // Elapsed net time, HH:MM:SS, from the header's data-since (re-read after each refresh).
  function pad(n) { return (n < 10 ? "0" : "") + n; }
  function tick() {
    var el = document.querySelector(".net-elapsed[data-since]");
    if (!el) return;
    var since = Date.parse(el.getAttribute("data-since"));
    if (isNaN(since)) return;
    var s = Math.max(0, Math.floor((Date.now() - since) / 1000));
    el.textContent = pad(Math.floor(s / 3600)) + ":" + pad(Math.floor(s / 60) % 60) + ":" + pad(s % 60);
  }
  tick();
  setInterval(tick, 1000);

  // Hold the refresh while someone is choosing a "not relayed" reason or ticking inside a
  // panel that is about to be replaced; it resumes on the next poll.
  document.body.addEventListener("htmx:beforeRequest", function (ev) {
    if (!ev.detail.elt || ev.detail.elt.id !== "net-poll") return;
    var active = document.activeElement;
    var busy = document.querySelector(".net-not-relayed[open]") ||
      (active && active.closest && active.closest("#net-queue form, #net-stations form"));
    if (busy) ev.preventDefault();
  });

  var errorTimer = null;
  // After a successful action: clear the quick-entry form and put the cursor back.
  document.body.addEventListener("htmx:afterRequest", function (ev) {
    var form = ev.detail.elt;
    var xhr = ev.detail.xhr;
    if (!xhr) return;
    var result = xhr.getResponseHeader("X-Net-Result");
    if (result === "ok" && form && form.matches && form.matches("form[data-reset]")) {
      form.reset();
      var first = form.querySelector("input[type=text]");
      if (first) first.focus();
      var box = form.closest("details");
      if (box) box.open = false;
    }
    if (result === "error") {
      clearTimeout(errorTimer);
      errorTimer = setTimeout(function () {
        var e = document.getElementById("net-error");
        if (e) e.textContent = "";
      }, 8000);
    }
    if (result === "ok" || (ev.detail.elt && ev.detail.elt.id === "net-poll" && xhr.status === 200)) {
      if (window.sssNetMap) window.sssNetMap.refresh();
      tick();
    }
  });

  // Panels arrive by out-of-band swap: restart the timer text at once, and if this person
  // just gained or lost control of the net (NCS taken over, net secured), reload so the
  // entry forms match.
  var operate = (document.getElementById("net-poll") || {}).dataset;
  operate = operate ? operate.operate : null;
  document.body.addEventListener("htmx:oobAfterSwap", function (ev) {
    tick();
    var el = ev.target;  // the new element (detail.target is the one it replaced)
    if (el && el.id === "net-poll" && operate !== null && el.dataset.operate !== operate) {
      window.location.reload();
    }
  });

  // Map tabs: Warnings / Reports / Stations.
  function wireTabs() {
    document.querySelectorAll("[data-net-layer]").forEach(function (btn) {
      var name = btn.getAttribute("data-net-layer");
      function show(on) { btn.classList.toggle("on", on); btn.setAttribute("aria-pressed", on ? "true" : "false"); }
      show(window.sssNetMap.layer(name));
      btn.addEventListener("click", function () { show(window.sssNetMap.layer(name, !window.sssNetMap.layer(name))); });
    });
  }
  if (window.sssNetMap) wireTabs();
  else document.addEventListener("sss:netmap-ready", wireTabs, { once: true });
})();
