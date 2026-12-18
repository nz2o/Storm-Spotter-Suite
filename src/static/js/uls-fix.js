/* Config → Address problems → Fix (FR-25): a map showing where the licensee is now; click
   to pin, or look up a corrected address and see where it lands before saving. Also the
   "pin several to one place" page (cfg.lookupPins: a looked-up address places the pin). */
(function () {
  "use strict";
  var cfgEl = document.getElementById("uls-map-config");
  var el = document.getElementById("uls-map");
  if (!cfgEl || !el || !window.L) return;
  var cfg = JSON.parse(cfgEl.textContent);
  var csrf = "";
  try { csrf = JSON.parse(document.body.getAttribute("hx-headers") || "{}")["X-CSRFToken"] || ""; } catch (e) { /* none */ }

  var start = cfg.point || [39.5, -98.35];
  var zoom = cfg.point ? (cfg.precision === "address" || cfg.precision === "pinned" ? 16 : 12) : 4;
  var map = L.map(el).setView(start, zoom);
  window.sssBaseMaps.attach(map, cfg);
  L.control.scale({ position: "bottomright", metric: false }).addTo(map);

  function dot(colour) {
    return { radius: 7, weight: 2, color: colour, fillColor: colour, fillOpacity: 0.5 };
  }
  if (cfg.point) {
    L.circleMarker(cfg.point, dot("#94a3b8")).addTo(map)
      .bindTooltip(cfg.pointLabel || (cfg.precision === "zip" ? "Now: ZIP code centre" : "Now"), { direction: "top" });
  }

  var pin = null, found = null;
  var lat = document.querySelector("[data-lat]"), lon = document.querySelector("[data-lon]");
  var pinAt = document.querySelector("[data-pin-at]"), pinSave = document.querySelector("[data-pin-save]");
  function setPin(p) {
    if (pin) pin.setLatLng(p); else pin = L.circleMarker(p, dot("#f59e0b")).addTo(map);
    lat.value = p.lat.toFixed(6);
    lon.value = p.lng.toFixed(6);
    pinAt.textContent = "Pin at " + p.lat.toFixed(5) + ", " + p.lng.toFixed(5) + ".";
    pinSave.disabled = false;
  }
  map.on("click", function (ev) { setPin(ev.latlng); });

  var box = document.querySelector("[data-corrected]"), out = document.querySelector("[data-lookup-result]");
  var button = document.querySelector("[data-lookup]");
  if (button) button.addEventListener("click", function () {
    out.textContent = "Looking up…";
    var body = new URLSearchParams({ text: box.value });
    fetch(cfg.lookupUrl, { method: "POST", body: body, headers: { "X-CSRFToken": csrf, Accept: "application/json" } })
      .then(function (r) { return r.json(); })
      .then(function (data) {
        if (!data.found) { out.textContent = "Not found. Try another spelling, or pin it on the map."; return; }
        var p = [data.lat, data.lon];
        map.setView(p, 16);
        if (cfg.lookupPins) {
          // Several addresses to one place: the found spot is the pin (click to move it).
          setPin(L.latLng(p));
          out.textContent = "Found by " + data.provider + ". Click the map to move the pin if it's not quite right.";
          return;
        }
        if (found) found.setLatLng(p); else found = L.circleMarker(p, dot("#22c55e")).addTo(map);
        out.textContent = "Found by " + data.provider + " (green). Save it if that's the right place.";
      })
      .catch(function () { out.textContent = "Couldn't look it up just now."; });
  });
})();
