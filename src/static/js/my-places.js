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
  var own = !!cfg.tileUrlDark;
  L.tileLayer(own ? cfg.tileUrlDark : cfg.tileUrl, {
    maxZoom: 18,
    attribution: own ? cfg.tileAttributionDark : cfg.tileAttribution,
    referrerPolicy: "strict-origin-when-cross-origin",
    className: own ? "" : "basemap-darkened",
  }).addTo(map);
  var markers = {};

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
    put(kind, p.lat, p.lon, p.address ? "Set: " + p.address : "Set on the map");
  });
  var pts = Object.keys(markers).map(function (k) { return markers[k].getLatLng(); });
  if (pts.length === 1) map.setView(pts[0], 13);
  else if (pts.length > 1) map.fitBounds(L.latLngBounds(pts).pad(0.3));

  map.on("click", function (e) {
    var kind = placing();
    put(kind, e.latlng.lat, e.latlng.lng, "Placed on the map — save to keep it");
  });

  form.addEventListener("click", function (ev) {
    var fs = ev.target.closest && ev.target.closest("[data-place]");
    if (!fs) return;
    var kind = fs.getAttribute("data-place");
    if (ev.target.closest("[data-find]")) {
      var q = field(kind, "address").value.trim();
      if (!q) { status(kind, "Type an address first.", true); return; }
      status(kind, "Looking it up…");
      fetch(cfg.lookupUrl + "?q=" + encodeURIComponent(q), { credentials: "same-origin" })
        .then(function (r) { return r.json(); })
        .then(function (b) {
          if (b.ok) put(kind, b.lat, b.lon, "Found — check the pin, then save", true);
          else status(kind, b.error || "Not found.", true);
        })
        .catch(function () { status(kind, "Couldn't reach the server.", true); });
    }
    if (ev.target.closest("[data-here]")) {
      if (!navigator.geolocation) { status(kind, "This browser can't share its location.", true); return; }
      status(kind, "Getting your location…");
      navigator.geolocation.getCurrentPosition(function (pos) {
        put(kind, pos.coords.latitude, pos.coords.longitude, "Your current location — save to keep it", true);
      }, function () { status(kind, "Location not available (permission denied?).", true); },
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
