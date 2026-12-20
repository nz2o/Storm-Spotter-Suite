/* Pop-up notices (owner request 2026-12-19): new My Alerts and APRS messages received, for
   those who chose them in Places → Location tracking. Asks /alerts/notices/ every 30 s;
   each notice shows once per browser (remembered here), for 20 s or until closed. */
(function () {
  "use strict";
  var root = document.querySelector("[data-notices-url]");
  if (!root) return;
  var URL_ = root.getAttribute("data-notices-url");
  var SEEN_KEY = "sss.notices.seen", SINCE_KEY = "sss.notices.since";
  var EVERY = 30000, SHOW_FOR = 20000, KEEP = 300;
  var hasDetail = !!document.querySelector('script[src*="report-detail.js"]');

  function load(key, fallback) {
    try { return JSON.parse(localStorage.getItem(key)) || fallback; } catch (e) { return fallback; }
  }
  function save(key, value) {
    try { localStorage.setItem(key, JSON.stringify(value)); } catch (e) { /* private mode */ }
  }
  var seen = load(SEEN_KEY, []);

  function close(el) {
    el.classList.add("leaving");
    setTimeout(function () { if (el.parentNode) el.parentNode.removeChild(el); }, 300);
  }
  function show(item) {
    var el = document.createElement("div");
    el.className = "toast toast-" + item.kind;
    el.setAttribute("role", "status");
    var icon = item.kind === "aprs" ? "📻" : item.kind === "outlook" ? "🌩️" : "⚠️";
    var title = document.createElement("b"), text = document.createElement("span");
    title.textContent = icon + " " + item.title;
    text.textContent = item.text || "";
    var body = document.createElement(item.detail && hasDetail ? "button" : "a");
    body.className = "toast-body";
    if (body.tagName === "BUTTON") {
      body.type = "button";
      body.setAttribute("data-report-detail", item.url);
    } else {
      body.href = item.detail ? "/" : item.url;
      if (/^https?:/.test(item.url)) { body.target = "_blank"; body.rel = "noopener"; }
    }
    body.appendChild(title); body.appendChild(text);
    var x = document.createElement("button");
    x.type = "button"; x.className = "toast-close"; x.setAttribute("aria-label", "Close"); x.textContent = "×";
    x.addEventListener("click", function () { close(el); });
    body.addEventListener("click", function () { setTimeout(function () { close(el); }, 50); });
    el.appendChild(body); el.appendChild(x);
    root.appendChild(el);
    setTimeout(function () { close(el); }, SHOW_FOR);
  }
  // Also as a system notification when this browser allowed them (Location tracking →
  // "Allow browser notifications"): seen even while this tab is in the background.
  function canNotify() { return "Notification" in window && Notification.permission === "granted"; }
  function notify(item) {
    try {
      var n = new Notification(item.title, { body: item.text || "", tag: item.id, icon: "/static/img/favicon-192.png" });
      n.onclick = function () { window.focus(); if (!item.detail) window.location.href = item.url; n.close(); };
    } catch (e) { /* not allowed here */ }
  }

  function check() {
    if (document.hidden && !canNotify()) return;
    var since = localStorage.getItem(SINCE_KEY);
    fetch(URL_ + (since ? "?since=" + encodeURIComponent(since) : ""), { credentials: "same-origin" })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (d) {
        if (!d) return;
        if (d.off) { clearInterval(timer); return; }
        (d.items || []).forEach(function (item) {
          if (seen.indexOf(item.id) !== -1) return;
          seen.push(item.id);
          show(item);
          if (canNotify() && (document.hidden || !document.hasFocus())) notify(item);
        });
        if (seen.length > KEEP) seen = seen.slice(-KEEP);
        save(SEEN_KEY, seen);
        if (d.now) localStorage.setItem(SINCE_KEY, d.now);
      })
      .catch(function () { /* next time */ });
  }
  var timer = setInterval(check, EVERY);
  document.addEventListener("visibilitychange", function () { if (!document.hidden) check(); });
  document.addEventListener("sss:notices-allowed", check);
  check();
})();
