/* Filter for the home page's recent reports (spotter reports + NWS LSRs). The same
   filter drives the "Recent reports" list (htmx) and the map's report layer, and is kept
   in localStorage. window.sssReportFilter.query() gives the query string. */
(function () {
  "use strict";
  var form = document.getElementById("report-filter");
  var list = document.getElementById("recent-list");
  var summary = document.getElementById("report-filter-summary");
  if (!form) return;
  var KEY = "sss.reports.filter";

  function state() {
    var s = { hours: form.elements.hours.value };
    form.querySelectorAll("input[type=checkbox]").forEach(function (i) {
      s[i.name + ":" + i.value] = i.checked;
    });
    return s;
  }
  function restore() {
    var s;
    try { s = JSON.parse(localStorage.getItem(KEY) || "null"); } catch (e) { s = null; }
    if (!s) return;
    if (s.hours && form.querySelector('option[value="' + s.hours + '"]')) form.elements.hours.value = s.hours;
    form.querySelectorAll("input[type=checkbox]").forEach(function (i) {
      var k = i.name + ":" + i.value;
      if (k in s) i.checked = !!s[k];
    });
  }
  function save() {
    try { localStorage.setItem(KEY, JSON.stringify(state())); } catch (e) { /* ignore */ }
  }
  function checked(name) {
    return Array.prototype.filter.call(form.querySelectorAll('input[name="' + name + '"]'), function (i) { return i.checked; });
  }
  function describe() {
    var parts = ["last " + form.elements.hours.value + " h"];
    var sources = checked("source"), all = form.querySelectorAll('input[name="source"]').length;
    if (sources.length === 0) parts.push("nothing selected");
    else if (sources.length < all) parts.push(sources[0].value === "lsr" ? "NWS LSRs only" : "spotter reports only");
    var hazards = checked("hazard"), allH = form.querySelectorAll('input[name="hazard"]').length;
    if (hazards.length < allH) parts.push(hazards.length + " of " + allH + " hazards");
    if (form.elements.trained.checked) parts.push("trained spotters");
    if (!form.elements.tests.checked) parts.push("no tests");
    if (parts.length === 1) parts.push("everything");
    summary.textContent = parts.join(" · ");
  }
  function changed() {
    save();
    describe();
    if (list && window.htmx) window.htmx.trigger(list, "sss:filter-changed");
    document.dispatchEvent(new CustomEvent("sss:report-filter"));
  }

  window.sssReportFilter = {
    query: function () { return new URLSearchParams(new FormData(form)).toString(); },
  };

  restore();
  describe();
  form.addEventListener("change", changed);
  form.addEventListener("reset", function () { setTimeout(changed, 0); });
  form.addEventListener("submit", function (ev) { ev.preventDefault(); });
  // Load the list once htmx has wired up the element (it does so on DOMContentLoaded).
  function ready() {
    setTimeout(function () { if (list && window.htmx) window.htmx.trigger(list, "sss:filter-ready"); }, 0);
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", ready);
  else ready();
})();
