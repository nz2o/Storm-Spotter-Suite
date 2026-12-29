/* Places → Home & Work: put Home and Work on a small map (owner request 2026-12-04).
   Find an address (the site's geocoders, nothing cached), use the device location, or tap
   the map for the place chosen; pins can be dragged. Saved with the form. */
(function () {
  "use strict";
  var cfgEl = document.getElementById("places-config");
  var el = document.getElementById("places-map");
  if (!cfgEl || !el || !window.L) return;
  var cfg = JSON.parse(cfgEl.textContent);
  var form = document.getElementById("places-form");
  L.Icon.Default.mergeOptions(cfg.markerIcon);
  var map = L.map(el).setView(cfg.center, 9);
  // The site's Referrer-Policy is same-origin, which strips the Referer from cross-site tile
  // requests; OSM's tile policy blocks browser requests without one (403 "Blocked" tiles).
  // Send just our origin (no path), like the other maps. Dark like the rest of the site:
  // the dark tile server if there is one, else the light tiles darkened.
  // Roads (dark), Satellite or Topographic, as the site offers them (basemap-picker.js).
  window.sssBaseMaps.attach(map, cfg);
  var markers = {};
  // A late lookup or device fix must not replace a newer pin or undo Clear.
  var pending = {};
  function removePin(kind) {
    delete pending[kind];
    if (markers[kind]) map.removeLayer(markers[kind]);
    delete markers[kind];
  }

  function row(kind) { return form.querySelector('[data-place="' + kind + '"]'); }
  function field(kind, name) { return form.querySelector('[name="' + kind + "_" + name + '"]'); }
  function placing() { var r = form.querySelector('input[name="placing"]:checked'); return r ? r.value : "home"; }
  function status(kind, text, bad) {
    var s = row(kind).querySelector("[data-status]");
    s.textContent = text; s.classList.toggle("err", !!bad);
  }
  function icon(kind) {
    return L.divIcon({ className: "place-icon", iconSize: [28, 28], html: "<span>" + (cfg.icons[kind] || "📍") + "</span>" });
  }
  function put(kind, lat, lon, how, zoom) {
    delete pending[kind];
    field(kind, "lat").disabled = field(kind, "lon").disabled = false;
    field(kind, "lat").value = lat.toFixed(6);
    field(kind, "lon").value = lon.toFixed(6);
    var clear = field(kind, "clear"); if (clear) clear.checked = false;
    if (markers[kind]) markers[kind].setLatLng([lat, lon]);
    else {
      markers[kind] = L.marker([lat, lon], { draggable: true, icon: icon(kind), title: kind }).addTo(map);
      markers[kind].on("dragend", function () {
        var p = markers[kind].getLatLng();
        put(kind, p.lat, p.lng, "Moved on the map — save to keep it");
      });
    }
    if (zoom) map.setView([lat, lon], Math.max(map.getZoom(), 14));
    status(kind, how);
  }

  Object.keys(cfg.places).forEach(function (kind) {
    var p = cfg.places[kind];
    if (p.cleared || p.lat == null || p.lon == null) return;
    put(kind, p.lat, p.lon, p.address ? "Set: " + p.address : "Set on the map");
  });
  var pts = Object.keys(markers).map(function (k) { return markers[k].getLatLng(); });
  if (pts.length === 1) map.setView(pts[0], 13);
  else if (pts.length > 1) map.fitBounds(L.latLngBounds(pts).pad(0.3));

  map.on("click", function (e) {
    var kind = placing();
    put(kind, e.latlng.lat, e.latlng.lng, "Placed on the map — save to keep it");
  });

  form.addEventListener("input", function (ev) {
    var fs = ev.target.closest("[data-place]");
    if (!fs) return;
    var kind = fs.dataset.place;
    if (ev.target === field(kind, "address")) {
      removePin(kind);
      field(kind, "clear").checked = false;
      field(kind, "lat").disabled = field(kind, "lon").disabled = false;
      field(kind, "lat").value = field(kind, "lon").value = "";
      status(kind, "Find the address or tap the map to place a pin.");
    }
    if (ev.target === field(kind, "lat") || ev.target === field(kind, "lon")) {
      removePin(kind);
      field(kind, "clear").checked = false;
      status(kind, "Enter both coordinates to place the pin.");
    }
    if (ev.target === field(kind, "clear")) {
      removePin(kind);
      var lat = field(kind, "lat").value, lon = field(kind, "lon").value;
      field(kind, "lat").disabled = field(kind, "lon").disabled = ev.target.checked;
      if (ev.target.checked) status(kind, "Will clear when saved.");
      else if (lat && lon) put(kind, Number(lat), Number(lon), "Pin restored.");
      else status(kind, "Not set");
    }
  });

  form.addEventListener("change", function (ev) {
    if (!/_(lat|lon)$/.test(ev.target.name)) return;
    var kind = ev.target.closest("[data-place]").dataset.place;
    var lat = field(kind, "lat"), lon = field(kind, "lon");
    if (lat.value && lon.value && lat.validity.valid && lon.validity.valid) {
      put(kind, Number(lat.value), Number(lon.value), "Pin set from coordinates.", true);
    }
  });

  form.addEventListener("submit", function (ev) {
    if (ev.submitter && ev.submitter.formNoValidate) return;
    var kind = Object.keys(pending)[0];
    if (kind) {
      ev.preventDefault();
      status(kind, "Wait for the lookup to finish or tap the map.", true);
    }
  });

  form.addEventListener("click", function (ev) {
    var fs = ev.target.closest && ev.target.closest("[data-place]");
    if (!fs) return;
    var kind = fs.getAttribute("data-place");
    var token = {};
    function failed(message) {
      if (pending[kind] !== token) return;
      delete pending[kind];
      status(kind, message, true);
    }
    if (ev.target.closest("[data-find]")) {
      var q = field(kind, "address").value.trim();
      if (!q) { status(kind, "Type an address first.", true); return; }
      pending[kind] = token;
      status(kind, "Looking it up…");
      fetch(cfg.lookupUrl + "?q=" + encodeURIComponent(q), { credentials: "same-origin" })
        .then(function (r) { return r.json(); })
        .then(function (b) {
          if (pending[kind] !== token) return;
          if (b.ok) put(kind, b.lat, b.lon, "Found — check the pin, then save", true);
          else failed(b.error || "Not found.");
        })
        .catch(function () { failed("Couldn't reach the server."); });
    }
    if (ev.target.closest("[data-here]")) {
      if (!navigator.geolocation) { status(kind, "This browser can't share its location.", true); return; }
      pending[kind] = token;
      status(kind, "Getting your location…");
      navigator.geolocation.getCurrentPosition(function (pos) {
        if (pending[kind] !== token) return;
        field(kind, "address").value = "";
        put(kind, pos.coords.latitude, pos.coords.longitude, "Your current location — save to keep it", true);
      }, function () { failed("Location not available (permission denied?)."); },
      { enableHighAccuracy: true, timeout: 15000 });
    }
  });
  // Typing in an address chooses that place for map taps too.
  form.addEventListener("focusin", function (ev) {
    var fs = ev.target.closest && ev.target.closest("[data-place]");
    if (!fs || ev.target.name === "placing") return;
    var r = fs.querySelector('input[name="placing"]'); if (r) r.checked = true;
  });
  form.addEventListener("keydown", function (ev) {
    if (ev.key === "Enter" && ev.target.name && /_address$/.test(ev.target.name)) {
      ev.preventDefault();
      ev.target.closest("[data-place]").querySelector("[data-find]").click();
    }
  });
})();
