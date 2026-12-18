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

  // Coordinates pasted from Google Maps (owner request 2026-12-17): "39.15804, -75.52317",
  // 39°09'28.9"N 75°31'23.4"W, or a link with "@lat,lon". The same rules as apps/uls/coords.py.
  function ok(lat, lon) {
    return isFinite(lat) && isFinite(lon) && Math.abs(lat) <= 90 && Math.abs(lon) <= 180 ? [lat, lon] : null;
  }
  function parseCoords(text) {
    text = (text || "").trim();
    if (!text) return null;
    var dms = /(\d+(?:\.\d+)?)\s*°\s*(?:(\d+(?:\.\d+)?)\s*['′]\s*)?(?:(\d+(?:\.\d+)?)\s*["″]\s*)?([NSEW])/gi;
    var parts = {}, m, count = 0;
    while ((m = dms.exec(text)) !== null) {
      count++;
      var v = parseFloat(m[1]) + (parseFloat(m[2]) || 0) / 60 + (parseFloat(m[3]) || 0) / 3600;
      var h = m[4].toUpperCase();
      parts[h === "N" || h === "S" ? "lat" : "lon"] = h === "S" || h === "W" ? -v : v;
    }
    if (count === 2 && "lat" in parts && "lon" in parts) return ok(parts.lat, parts.lon);
    var at = /[@=](-?\d+(?:\.\d+)?),\s*(-?\d+(?:\.\d+)?)/.exec(text);
    if (at) return ok(parseFloat(at[1]), parseFloat(at[2]));
    var pair = /^\s*\(?\s*(-?\d+(?:\.\d+)?)\s*[,\s]\s*(-?\d+(?:\.\d+)?)\s*\)?\s*$/.exec(text);
    return pair ? ok(parseFloat(pair[1]), parseFloat(pair[2])) : null;
  }
  var coordsBox = document.querySelector("[data-coords]");
  if (coordsBox) {
    var place = function () {
      var p = parseCoords(coordsBox.value);
      if (!p) {
        if (coordsBox.value.trim()) pinAt.textContent = "Those aren't coordinates I recognise (e.g. 39.15804, -75.52317).";
        return;
      }
      setPin(L.latLng(p));
      map.setView(p, Math.max(map.getZoom(), 16));
    };
    coordsBox.addEventListener("input", place);
    coordsBox.addEventListener("change", place);
    // Enter in the box shouldn't submit before the pin has moved.
    coordsBox.addEventListener("keydown", function (ev) { if (ev.key === "Enter") { ev.preventDefault(); place(); } });
  }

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
