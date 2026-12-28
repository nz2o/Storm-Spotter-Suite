// Drop-down menus built from <details> (the Config groups, the user menu): one open at a
// time, closed by a click elsewhere or Escape.
(function () {
  var SEL = "details.navgroup, details.usermenu";
  document.addEventListener("click", function (ev) {
    document.querySelectorAll(SEL + "[open]").forEach(function (d) {
      if (!d.contains(ev.target)) d.removeAttribute("open");
    });
  });
  document.addEventListener("toggle", function (ev) {
    var d = ev.target;
    if (!d.open || !d.matches || !d.matches(SEL)) return;
    document.querySelectorAll(SEL + "[open]").forEach(function (o) { if (o !== d) o.removeAttribute("open"); });
  }, true);
  document.addEventListener("keydown", function (ev) {
    if (ev.key !== "Escape") return;
    document.querySelectorAll(SEL + "[open]").forEach(function (d) { d.removeAttribute("open"); });
  });
})();

// A link to a section (#id) opens it when it's a collapsed <details>, or inside one, so the
// setup wizard's deep links land on an open section.
(function () {
  function openHash() {
    var id = decodeURIComponent((location.hash || "").slice(1));
    if (!id) return;
    var el = document.getElementById(id);
    if (!el) return;
    for (var d = el; d; d = d.parentElement) {
      if (d.tagName === "DETAILS" && !d.matches("details.navgroup, details.usermenu")) d.open = true;
    }
    el.scrollIntoView();
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", openHash);
  else openHash();
  window.addEventListener("hashchange", openHash);
})();
