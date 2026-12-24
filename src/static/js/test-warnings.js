/* Config → Slack Streams → Test warnings (owner request 2026-12-19): centre the map on an
   address, callsign or latitude and longitude, then click to draw the warning's corners.
   The corners go in the form's hidden "shape" field ([[lat, lon], ...]); with none, the
   server draws a storm shape around the typed place. Active test warnings are shown too. */
(function () {
  "use strict";
  var cfgEl = document.getElementById("tw-config");
  var el = document.getElementById("tw-map");
  var form = document.getElementById("tw-form");
  if (!cfgEl || !el || !form || !window.L) return;
  var cfg = JSON.parse(cfgEl.textContent);
  function $(sel) { return document.querySelector(sel); }

  var map = L.map(el).setView(cfg.center, 8);
  window.sssBaseMaps.attach(map, cfg);  // basemap-picker.js: Roads, Satellite, Topographic
  L.control.scale({ position: "bottomright", metric: false }).addTo(map);

  // Leaflet can't size a map inside a closed <details>: redo it when the section opens.
  var fold = el.closest("details");
  if (fold) fold.addEventListener("toggle", function () { if (fold.open) map.invalidateSize(); });

  var active = L.layerGroup().addTo(map), people = L.layerGroup().addTo(map);
  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }
  function showActive() {
    active.clearLayers(); people.clearLayers();
    var data = document.getElementById("tw-active");
    if (!data) return;
    var d = JSON.parse(data.textContent);
    (d.shapes || []).forEach(function (a) {
      L.polygon(a.rings, { color: a.color, weight: 2, fillOpacity: 0.12, interactive: false })
        .bindTooltip("TEST " + a.name).addTo(active);
    });
    // Everyone People positions places now: where to draw to catch someone.
    (d.people || []).forEach(function (p) {
      L.circleMarker([p.lat, p.lon], { radius: 6, color: "#fff", weight: 1.5, fillColor: "#22c55e", fillOpacity: 0.9 })
        .bindTooltip(esc(p.name) + (p.calls ? " · " + esc(p.calls) : "") + "<br><span class=\"muted\">" + esc(p.source) + "</span>")
        .addTo(people);
    });
  }
  showActive();

  var corners = [], sketch = L.layerGroup().addTo(map), found = L.layerGroup().addTo(map);
  var hint = $("[data-tw-hint]"), hintText = hint.textContent;
  function redraw() {
    sketch.clearLayers();
    if (corners.length > 2) sketch.addLayer(L.polygon(corners, { color: "#ff4040", weight: 2, dashArray: "6 4", fillOpacity: 0.15 }));
    else if (corners.length) sketch.addLayer(L.polyline(corners, { color: "#ff4040", weight: 2, dashArray: "6 4" }));
    corners.forEach(function (c) { sketch.addLayer(L.circleMarker(c, { radius: 4, color: "#ff4040", fillOpacity: 1 })); });
    var n = corners.length;
    $("[data-tw-count]").textContent = n ? n + " corner" + (n === 1 ? "" : "s") + (n < 3 ? " (need 3)" : "") : "No corners yet";
    form.elements.shape.value = n > 2 ? JSON.stringify(corners) : "";
  }
  map.on("click", function (e) {
    if (corners.length >= 60) { hint.textContent = "That's the most corners a test warning can have."; return; }
    corners.push([+e.latlng.lat.toFixed(5), +e.latlng.lng.toFixed(5)]);
    redraw();
  });
  $("[data-tw-undo]").addEventListener("click", function () { corners.pop(); redraw(); });
  $("[data-tw-clear]").addEventListener("click", function () { corners = []; redraw(); hint.textContent = hintText; });

  var find = document.getElementById("tw-find");
  function lookup() {
    var q = find.value.trim();
    if (!q) return;
    hint.textContent = "Looking it up…";
    fetch(cfg.lookupUrl + "?q=" + encodeURIComponent(q), { credentials: "same-origin" })
      .then(function (r) { return r.json(); })
      .then(function (b) {
        if (!b.ok) { hint.textContent = b.error || "Not found."; return; }
        found.clearLayers();
        L.circleMarker([b.lat, b.lon], { radius: 7, color: "#fff", weight: 2, fillColor: "#ff4040", fillOpacity: 1 })
          .bindTooltip(b.label).addTo(found);
        map.setView([b.lat, b.lon], Math.max(map.getZoom(), 11));
        if (!form.elements.where.value) form.elements.where.value = q;
        hint.textContent = "Found " + b.label + ". Click the map to place each corner, or make it now for a storm shape around this spot.";
      })
      .catch(function () { hint.textContent = "Couldn't reach the server."; });
  }
  $("[data-tw-find]").addEventListener("click", lookup);
  find.addEventListener("keydown", function (ev) { if (ev.key === "Enter") { ev.preventDefault(); lookup(); } });

  // After a test warning is made: clear the drawing and show it with the other active ones.
  document.body.addEventListener("htmx:afterSwap", function (ev) {
    var id = ev.detail && ev.detail.target && ev.detail.target.id;
    if (id !== "tw-side" && id !== "tw-list") return;
    showActive();
    if (ev.detail.target.querySelector('[data-tw-result="ok"]')) { corners = []; redraw(); hint.textContent = hintText; }
  });
})();
