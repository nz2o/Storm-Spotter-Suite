/* Countdown to the next automatic refresh of an htmx-polled panel.

   <span class="refresh-in" data-countdown-for="alerts-list"></span> shows "↻ 0:42" for the
   element with id="alerts-list", whose hx-trigger has "every 60s". The count restarts each
   time that element sends its request. */
(function () {
  "use strict";
  var last = {};

  function every(target) {
    var m = /every\s+(\d+(?:\.\d+)?)(ms|s|m)?/.exec(target.getAttribute("hx-trigger") || "");
    if (!m) return 0;
    var n = parseFloat(m[1]);
    return m[2] === "ms" ? n / 1000 : m[2] === "m" ? n * 60 : n;
  }

  function tick() {
    var now = Date.now();
    document.querySelectorAll("[data-countdown-for]").forEach(function (el) {
      var target = document.getElementById(el.getAttribute("data-countdown-for"));
      var secs = target ? every(target) : 0;
      if (!secs) { el.textContent = ""; return; }
      var start = last[target.id] || now;
      if (!last[target.id]) last[target.id] = now;
      var left = Math.max(0, secs - (now - start) / 1000);
      el.textContent = "↻ " + window.sssTime.left(left);
      el.title = "Updates every " + (secs < 60 ? secs + " s" : secs / 60 + " min") + "; next in " + Math.round(left) + " s";
    });
  }

  document.addEventListener("htmx:beforeRequest", function (ev) {
    var elt = ev.detail && ev.detail.elt;
    if (elt && elt.id) { last[elt.id] = Date.now(); tick(); }
  });
  tick();
  setInterval(tick, 1000);
})();
