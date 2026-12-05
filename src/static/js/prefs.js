/* Display settings (FR-84): window.sssPrefs.get(name) / .set(name, value).
   A copy is always kept in this browser (localStorage) so pages draw at once. When signed
   in with "keep with my account" on, the account's copy (embedded in the page as
   #user-prefs) wins on load, and changes are sent to the server a moment later, so they
   follow the person to other devices. A setting the account doesn't hold yet is sent up
   from this browser; after a reset each browser drops its copies once. */
(function () {
  "use strict";
  var el = document.getElementById("user-prefs");
  var acct = null;
  try { acct = el ? JSON.parse(el.textContent) : null; } catch (e) { acct = null; }
  var syncing = !!(acct && acct.sync && acct.url);
  var pending = {}, timer = null;

  function local(name) {
    try { var raw = localStorage.getItem(name); return raw == null ? null : JSON.parse(raw); } catch (e) { return null; }
  }
  function keep(name, value) {
    try {
      if (value == null) localStorage.removeItem(name);
      else localStorage.setItem(name, JSON.stringify(value));
    } catch (e) { /* private mode or full: fine */ }
  }
  function csrf() {
    try { return JSON.parse(document.body.getAttribute("hx-headers") || "{}")["X-CSRFToken"] || ""; } catch (e) { return ""; }
  }
  function flush(leaving) {
    if (timer) { clearTimeout(timer); timer = null; }
    var names = Object.keys(pending);
    if (!syncing || !names.length) return;
    var changes = pending; pending = {};
    fetch(acct.url, {
      method: "POST", credentials: "same-origin", keepalive: !!leaving,
      headers: { "Content-Type": "application/json", "X-CSRFToken": csrf() },
      body: JSON.stringify({ changes: changes }),
    }).catch(function () {
      // Offline: try again with the next change (newer values win).
      Object.keys(changes).forEach(function (k) { if (!(k in pending)) pending[k] = changes[k]; });
    });
  }
  function queue(name, value) {
    if (!syncing) return;
    pending[name] = value;
    if (timer) clearTimeout(timer);
    timer = setTimeout(flush, 1500);
  }

  var data = (acct && acct.data) || {};
  var KNOWN = ["sss.map.prefs", "sss.netmap", "sss.reports.filter", "sss.panes.home", "sss.panes.net"];
  // "Reset display settings" (on any device): drop this browser's copies once.
  if (acct && acct.reset && local("sss.prefs.reset") !== acct.reset) {
    KNOWN.forEach(function (k) { keep(k, null); });
    keep("sss.prefs.reset", acct.reset);
  }
  window.sssPrefs = {
    synced: syncing,
    get: function (name) {
      if (syncing && Object.prototype.hasOwnProperty.call(data, name)) {
        keep(name, data[name]);
        return data[name];
      }
      var mine = local(name);
      if (syncing && mine != null) {
        queue(name, mine);  // not on the account yet: start it from this browser
        data[name] = mine;
      }
      return mine;
    },
    set: function (name, value) {
      data[name] = value;
      keep(name, value);
      queue(name, value);
    },
  };
  window.addEventListener("pagehide", function () { flush(true); });
  document.addEventListener("visibilitychange", function () { if (document.visibilityState === "hidden") flush(true); });
})();
