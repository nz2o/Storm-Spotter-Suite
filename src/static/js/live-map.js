/* Live map on the home page (FR-6/7/8/27/55/88): active alerts, spotter reports, CWA
   outlines, optional radar. One JSON request per refresh; preferences kept in localStorage. */
(function () {
  "use strict";
  var el = document.getElementById("live-map");
  var cfgEl = document.getElementById("map-config");
  if (!el || !cfgEl || !window.L) return;
  var cfg = JSON.parse(cfgEl.textContent);
  var statusEl = document.getElementById("map-status");
  var narrow = window.matchMedia("(max-width: 800px)").matches;  // phones start with panels folded
  var PREFS_KEY = "sss.map.prefs";

  var defaults = {
    alerts: true, reports: true, cwas: true, radar: false,
    refresh: 60,
  };
  var prefs = Object.assign({}, defaults);
  try { Object.assign(prefs, JSON.parse(localStorage.getItem(PREFS_KEY) || "{}")); } catch (e) { /* ignore */ }
  if (cfg.refreshSeconds.indexOf(prefs.refresh) < 0) prefs.refresh = 60;
  function savePrefs() {
    try { localStorage.setItem(PREFS_KEY, JSON.stringify(prefs)); } catch (e) { /* ignore */ }
  }

  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }
  function hhmmz(iso) { return iso ? iso.slice(11, 16) + "Z" : ""; }
  function dayHhmmz(iso) {
    if (!iso) return "";
    var today = new Date().toISOString().slice(0, 10);
    return (iso.slice(0, 10) === today ? "" : iso.slice(5, 10) + " ") + hhmmz(iso);
  }

  var map = L.map(el, { zoomControl: true, preferCanvas: false }).setView(cfg.center, 8);
  L.tileLayer(cfg.tileUrl, {
    maxZoom: 18,
    attribution: cfg.tileAttribution,
    referrerPolicy: "strict-origin-when-cross-origin",
  }).addTo(map);

  map.createPane("cwaPane").style.zIndex = 390;
  map.createPane("radarPane").style.zIndex = 395;
  map.createPane("alertPane").style.zIndex = 410;
  map.createPane("reportPane").style.zIndex = 620;

  function radarUrl() {
    // IEM refreshes its mosaic every 5 minutes; bust the browser cache on that cadence.
    var bucket = Math.floor(Date.now() / 300000);
    return cfg.radarUrl + "?t=" + bucket;
  }
  var radar = L.tileLayer(radarUrl(), {
    pane: "radarPane", opacity: cfg.radarOpacity, maxZoom: 18,
    attribution: "Radar: Iowa Environmental Mesonet / NWS NEXRAD",
  });

  var cwas = L.geoJSON(null, {
    pane: "cwaPane", interactive: false,
    style: function (f) {
      return { color: "#e5e7eb", weight: f.properties.primary ? 2 : 1.5, opacity: 0.7, fill: false, dashArray: "2 4" };
    },
  });

  var alertLayers = {};
  var alerts = L.geoJSON(null, {
    pane: "alertPane",
    style: function (f) {
      var p = f.properties;
      return {
        color: p.color, weight: p.weight, opacity: 0.95,
        fillColor: p.color, fillOpacity: p.fillOpacity,
        dashArray: p.dashed ? "8 6" : null,
      };
    },
    onEachFeature: function (f, layer) {
      var p = f.properties;
      alertLayers[p.id] = layer;
      layer.bindPopup(
        '<div class="map-popup">' +
          '<b>' + esc(p.emoji) + ' ' + esc(p.event) + '</b>' +
          '<div class="small">' + esc(p.area) + (p.office ? ' (' + esc(p.office) + ')' : '') + '</div>' +
          (p.headline ? '<div class="small muted">' + esc(p.headline) + '</div>' : '') +
          '<div class="small mono">' + (p.expires ? 'Until ' + esc(dayHhmmz(p.expires)) : 'No end time') + '</div>' +
          '<a class="btn small primary" href="' + esc(p.reportUrl) + '">📝 Report what you see</a>' +
        '</div>',
        { maxWidth: 300 }
      );
    },
  });

  var reportLayers = {};
  var reports = L.geoJSON(null, {
    pointToLayer: function (f, latlng) {
      if (f.properties.kind === "lsr") {
        // NWS Local Storm Reports: a diamond, so they read differently from spotter dots.
        return L.marker(latlng, {
          pane: "reportPane",
          icon: L.divIcon({
            className: "lsr-icon", iconSize: [14, 14],
            html: '<span style="background:' + esc(f.properties.color) + '"></span>',
          }),
        });
      }
      return L.circleMarker(latlng, {
        pane: "reportPane", radius: 7, color: f.properties.test ? "#c792ea" : "#0b0f17", weight: 2,
        dashArray: f.properties.test ? "3 3" : null,
        fillColor: f.properties.color, fillOpacity: 0.95,
      });
    },
    onEachFeature: function (f, layer) {
      var p = f.properties;
      reportLayers[p.id] = layer;
      var testTag = p.test ? "TEST " : p.kind === "lsr" ? "NWS LSR: " : "";
      layer.bindTooltip(testTag + esc(p.label) + (p.magnitude ? " " + esc(p.magnitude) : ""), { direction: "top" });
      layer.bindPopup(
        '<div class="map-popup">' +
          (p.test ? '<span class="chip test-chip">TEST</span> ' : '') +
          '<b>' + esc(p.label) + (p.magnitude ? ' ' + esc(p.magnitude) : '') + '</b>' +
          (p.place ? '<div class="small">' + esc(p.place) + '</div>' : '') +
          '<div class="small mono">' + esc(dayHhmmz(p.observed)) + (p.callsign ? ' · ' + esc(p.callsign) : '') + '</div>' +
          (p.kind === "lsr"
            ? '<div class="small"><span class="chip nws-chip">NWS Local Storm Report</span>' + (p.source ? ' <span class="muted">' + esc(p.source) + '</span>' : '') + '</div>'
            : (p.trained ? '<div class="small trained-badge">🎓 Trained spotter</div>' : '') +
              '<div class="small warn-text">' + (p.test ? 'TEST report (not real)' : 'UNCONFIRMED spotter report') + '</div>') +
        '</div>',
        { maxWidth: 260 }
      );
    },
  });

  function applyLayers() {
    [[alerts, prefs.alerts], [reports, prefs.reports], [cwas, prefs.cwas], [radar, prefs.radar]].forEach(function (pair) {
      if (pair[1] && !map.hasLayer(pair[0])) pair[0].addTo(map);
      if (!pair[1] && map.hasLayer(pair[0])) map.removeLayer(pair[0]);
    });
  }

  // --- Controls -----------------------------------------------------------------------
  var Controls = L.Control.extend({
    options: { position: "topright" },
    onAdd: function () {
      var div = L.DomUtil.create("div", "map-control");
      function check(key, label) {
        return '<label><input type="checkbox" data-pref="' + key + '"' + (prefs[key] ? " checked" : "") + "> " + label + "</label>";
      }
      function select(key, values, fmt) {
        return '<select data-pref="' + key + '">' + values.map(function (v) {
          return '<option value="' + v + '"' + (prefs[key] === v ? " selected" : "") + ">" + fmt(v) + "</option>";
        }).join("") + "</select>";
      }
      div.innerHTML =
        '<details' + (narrow ? "" : " open") + '><summary>Layers</summary>' +
        check("alerts", "Alerts") + check("reports", "Storm reports") +
        check("radar", "Radar") + check("cwas", "CWA outline") +
        '<div class="small muted">Which reports: Filter on Recent reports</div>' +
        '<label>Refresh ' + select("refresh", cfg.refreshSeconds, function (s) { return s < 60 ? s + " s" : s / 60 + " min"; }) + "</label>" +
        "</details>";
      L.DomEvent.disableClickPropagation(div);
      L.DomEvent.disableScrollPropagation(div);
      div.addEventListener("change", function (ev) {
        var key = ev.target.getAttribute("data-pref");
        if (!key) return;
        if (ev.target.type === "checkbox") {
          prefs[key] = ev.target.checked;
          applyLayers();
        } else {
          prefs[key] = parseInt(ev.target.value, 10);
          if (key === "refresh") schedule();
        }
        savePrefs();
      });
      return div;
    },
  });
  new Controls().addTo(map);

  var legend = L.control({ position: "bottomleft" });
  legend.onAdd = function () {
    this._div = L.DomUtil.create("div", "map-legend");
    L.DomEvent.disableClickPropagation(this._div);
    return this._div;
  };
  legend.update = function (data) {
    var seen = {}, rows = [];
    data.alerts.features.forEach(function (f) {
      var p = f.properties;
      if (seen["a" + p.event]) return;
      seen["a" + p.event] = 1;
      rows.push({ order: p.priority, html: '<span class="sw sw-area" style="border-color:' + esc(p.color) + ";background:" + esc(p.color) + '66"' + (p.dashed ? ' data-dashed' : '') + "></span>" + esc(p.event) });
    });
    rows.sort(function (a, b) { return a.order - b.order; });
    var hazards = [], lsrs = [];
    data.reports.features.forEach(function (f) {
      var p = f.properties, lsr = p.kind === "lsr", key = (lsr ? "l" : "r") + (lsr ? p.label : p.hazard);
      if (seen[key]) return;
      seen[key] = 1;
      (lsr ? lsrs : hazards).push(
        '<span class="sw ' + (lsr ? "sw-diamond" : "sw-dot") + '" style="background:' + esc(p.color) + '"></span>' + esc(p.label));
    });
    var html = rows.map(function (r) { return "<div>" + r.html + "</div>"; }).join("");
    if (hazards.length) html += '<div class="legend-sub">Spotter reports (unconfirmed)</div>' + hazards.map(function (h) { return "<div>" + h + "</div>"; }).join("");
    if (lsrs.length) html += '<div class="legend-sub">NWS storm reports (LSR)</div>' + lsrs.map(function (h) { return "<div>" + h + "</div>"; }).join("");
    var d = this._div.querySelector("details");
    var wasOpen = d ? d.open : !narrow;
    this._div.innerHTML = html ? '<details' + (wasOpen ? " open" : "") + '><summary>Legend</summary><div class="legend-rows">' + html + "</div></details>" : "";
    this._div.hidden = !html;
  };
  legend.addTo(map);

  // --- Data ---------------------------------------------------------------------------
  var fitted = false, timer = null, inflight = false;

  function render(data) {
    alertLayers = {}; reportLayers = {};
    alerts.clearLayers(); reports.clearLayers(); cwas.clearLayers();
    // Highest priority last, so it draws on top.
    var af = data.alerts.features.slice().sort(function (a, b) { return b.properties.priority - a.properties.priority; });
    alerts.addData({ type: "FeatureCollection", features: af });
    reports.addData(data.reports);
    cwas.addData(data.cwas);
    legend.update(data);
    if (!fitted) {
      fitted = true;
      var b = cwas.getBounds();
      if (b.isValid()) map.fitBounds(b, { padding: [10, 10] });
    }
    var n = data.alerts.features.length, r = data.reports.features.length;
    statusEl.textContent = n + " alert" + (n === 1 ? "" : "s") + " · " + r + " report" + (r === 1 ? "" : "s") +
      " · updated " + data.generated.slice(11, 19) + "Z";
  }

  var again = false;
  function refresh(force) {
    if (inflight) { if (force) again = true; return; }  // a filter change waits its turn
    inflight = true;
    if (map.hasLayer(radar)) radar.setUrl(radarUrl(), false);
    var query = window.sssReportFilter ? window.sssReportFilter.query() : "";
    fetch(cfg.dataUrl + (query ? "?" + query : ""), { credentials: "same-origin", headers: { Accept: "application/json" } })
      .then(function (r) { if (!r.ok) throw new Error("HTTP " + r.status); return r.json(); })
      .then(render)
      .catch(function () { statusEl.textContent = "Couldn't update the map; retrying."; })
      .then(function () { inflight = false; if (again) { again = false; refresh(); } });
  }
  function schedule() {
    if (timer) clearInterval(timer);
    timer = setInterval(function () { if (!document.hidden) refresh(); }, prefs.refresh * 1000);
  }
  document.addEventListener("sss:report-filter", function () { refresh(true); });
  document.addEventListener("visibilitychange", function () { if (!document.hidden) refresh(); });

  // Clicking an alert or report in the side panels shows it on the map.
  document.addEventListener("click", function (ev) {
    var a = ev.target.closest("[data-alert-id]");
    var r = ev.target.closest("[data-report-id]");
    var layer = a ? alertLayers[a.getAttribute("data-alert-id")] : r ? reportLayers[r.getAttribute("data-report-id")] : null;
    if (!layer) return;
    if (a && !prefs.alerts) { prefs.alerts = true; syncChecks(); applyLayers(); }
    if (r && !prefs.reports) { prefs.reports = true; syncChecks(); applyLayers(); }
    if (layer.getBounds) map.fitBounds(layer.getBounds(), { padding: [30, 30], maxZoom: 11 });
    else map.setView(layer.getLatLng(), Math.max(map.getZoom(), 11));
    layer.openPopup();
    el.scrollIntoView({ block: "nearest", behavior: "smooth" });
  });
  function syncChecks() {
    el.querySelectorAll("input[data-pref]").forEach(function (i) { i.checked = !!prefs[i.getAttribute("data-pref")]; });
  }

  // The grid can resize the map's box without a window resize.
  if (window.ResizeObserver) new ResizeObserver(function () { map.invalidateSize(); }).observe(el);

  applyLayers();
  refresh();
  schedule();
})();
