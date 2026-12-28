/* Live map on the home page (FR-6/7/8/27/55/88): active alerts, spotter reports, CWA
   outlines, repeaters, optional radar. One JSON request per refresh; preferences kept with
   the account (prefs.js, FR-84). On the net control page (cfg.net) it also draws the net's own storm reports
   (circles) and checked-in stations (squares), FR-130, and exposes window.sssNetMap. */
(function () {
  "use strict";
  var el = document.getElementById("live-map");
  var cfgEl = document.getElementById("map-config");
  if (!el || !cfgEl || !window.L) return;
  var cfg = JSON.parse(cfgEl.textContent);
  var statusEl = document.getElementById("map-status");
  var narrow = window.matchMedia("(max-width: 800px)").matches;  // phones start with panels folded
  var PREFS_KEY = cfg.prefsKey || "sss.map.prefs";
  var netMode = !!cfg.net;

  var defaults = {
    alerts: true, reports: !netMode, cwas: true, grid: false, radar: false, repeaters: true, outlooks: true, gauges: true, obs: false, nwr: false, aprs: !!cfg.aprsDefaultOn, aprsWx: !!cfg.aprsWxDefaultOn, aprsPower: !!cfg.aprsPowerDefaultOn, uls: !!cfg.ulsDefaultOn, people: false,
    netReports: true, stations: true, netNotes: true, netKeyPoints: true, myPlaces: true,
    spc: false, spcView: "D1:cat", mds: false,
    refresh: 60, theme: "dark", basemap: "roads", radarProduct: "mosaic", radarSite: "", radarSiteMode: "auto", radarSource: "auto",
  };
  var prefs = Object.assign({}, defaults);
  var savedPrefs = window.sssPrefs.get(PREFS_KEY);
  if (savedPrefs && typeof savedPrefs === "object") Object.assign(prefs, savedPrefs);
  if (cfg.refreshSeconds.indexOf(prefs.refresh) < 0) prefs.refresh = 60;
  // Types hidden from the legend ("a:Tornado Warning", "r:hail", "l:Hail"), kept like the
  // other layer choices.
  if (!prefs.hidden || typeof prefs.hidden !== "object") prefs.hidden = {};
  // Layer filters (FR-12): alert kinds switched off ("W", "A", "Y", "S"); APRS stations
  // heard within N minutes (0 = all) and RF only.
  if (!prefs.alertSigOff || typeof prefs.alertSigOff !== "object") prefs.alertSigOff = {};
  if (!prefs.ulsHide || typeof prefs.ulsHide !== "object") prefs.ulsHide = {};
  var ALERT_SIGS = [["W", "Warnings"], ["A", "Watches"], ["Y", "Advisories"], ["S", "Statements & other"]];
  var APRS_AGES = [[0, "any time shown"], [15, "15 min"], [30, "30 min"], [60, "1 hour"], [120, "2 hours"]];
  if (!APRS_AGES.some(function (a) { return a[0] === prefs.aprsAge; })) prefs.aprsAge = 0;
  function sigShown(f) { return !f.properties.sig || !prefs.alertSigOff[f.properties.sig]; }
  if (prefs.theme !== "light") prefs.theme = "dark";
  // Base maps (FR-93): Roads, and Satellite / Topographic where the site offers them.
  var basemaps = cfg.basemaps || [];
  function basemapInfo(key) {
    for (var i = 0; i < basemaps.length; i++) if (basemaps[i].key === key) return basemaps[i];
    return null;
  }
  if (!basemapInfo(prefs.basemap)) prefs.basemap = "roads";
  function productInfo(id) {
    for (var i = 0; i < cfg.radarProducts.length; i++) if (cfg.radarProducts[i].id === id) return cfg.radarProducts[i];
    return null;
  }
  if (!productInfo(prefs.radarProduct)) prefs.radarProduct = cfg.radarProducts[0].id;
  var radarSources = cfg.radarSources || [["auto", "Best available"]];
  if (!radarSources.some(function (s) { return s[0] === prefs.radarSource; })) prefs.radarSource = "auto";
  // Radar colour tables (FR-89): per moment, the person's pick, else the site default.
  var radarPal = cfg.radarPalettes || null;
  function paletteMoment(productId) {
    return radarPal ? radarPal.moments[productId || prefs.radarProduct] || "" : "";
  }
  function paletteChoice(moment) {
    if (!moment) return null;
    var choices = radarPal.choices[moment] || [], want = (prefs.radarPalettes || {})[moment];
    var found = choices.filter(function (c) { return c[0] === want; })[0];
    return found || choices.filter(function (c) { return c[0] === radarPal.defaults[moment]; })[0] || choices[0] || null;
  }
  function paletteQuery(moment) {
    var c = paletteChoice(moment);
    return c ? "?p=" + encodeURIComponent(c[0]) + (c[2] ? "&v=" + encodeURIComponent(c[2]) : "") : "";
  }
  // Radar opacity, 10–100 % (the slider under Radar); the site default until changed.
  function radarOpacity() {
    var v = Number(prefs.radarOpacity);
    return v >= 0.1 && v <= 1 ? v : cfg.radarOpacity;
  }
  var spcViews = cfg.spcViews || [];
  if (!spcViews.some(function (v) { return v[0] === prefs.spcView; })) prefs.spcView = spcViews.length ? spcViews[0][0] : "";
  function savePrefs() {
    window.sssPrefs.set(PREFS_KEY, prefs);
  }

  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }
  // A callsign in a pop-up; its FCC license mark (✅ ❌ ‼️, apps.uls.verify) is added after
  // it when the pop-up opens (fillChecks).
  function csSpan(call, cls) {
    return '<span class="' + (cls || "mono") + '" data-cs="' + esc(call) + '">' + esc(call) + "</span>";
  }
  // A ❌ / ‼️ badge on a map marker whose callsign isn't licensed (the feeds add "cs" only
  // for those; apps.uls.verify.flag_bad).
  function csBadge(cs) {
    return cs && cs.mark ? '<span class="map-cs map-cs-' + esc(cs.state) + '" title="' + esc(cs.title) + '">' + esc(cs.mark) + "</span>" : "";
  }
  var csCache = {};
  function fillChecks(root) {
    if (!cfg.csCheckUrl || !root) return;
    var els = Array.prototype.slice.call(root.querySelectorAll("[data-cs]:not([data-cs-done])"));
    if (!els.length) return;
    var need = [];
    els.forEach(function (el) {
      var c = el.getAttribute("data-cs");
      if (!(c in csCache) && need.indexOf(c) < 0) need.push(c);
    });
    function apply() {
      els.forEach(function (el) {
        if (el.hasAttribute("data-cs-done")) return;
        el.setAttribute("data-cs-done", "1");
        var v = csCache[el.getAttribute("data-cs")];
        if (!v || !v.mark) return;
        var mark = document.createElement("span");
        mark.className = "cs-check cs-" + v.state;
        mark.title = v.title;
        mark.setAttribute("aria-label", v.title);
        mark.textContent = v.mark;
        el.after(" ", mark);
      });
    }
    if (!need.length) return apply();
    fetch(cfg.csCheckUrl + "?c=" + encodeURIComponent(need.slice(0, 100).join(",")), { credentials: "same-origin" })
      .then(function (r) { return r.ok ? r.json() : {}; })
      .then(function (d) { need.forEach(function (c) { csCache[c] = d[c] || null; }); apply(); })
      .catch(function () {});
  }
  // Times in the viewer's zone (base.html's sssTime): "14:05Z" or "09:05 CDT".
  function hhmmz(iso) { return window.sssTime.hm(iso); }
  function dayHhmmz(iso) { return window.sssTime.dayHm(iso); }

  // Who sent a spotter report (only in the data for signed-in, approved viewers).
  function reporterHtml(r) {
    if (!r) return "";
    var ids = [];
    if (r.callsign) ids.push(csSpan(r.callsign));
    if (r.gmrs) ids.push("GMRS " + csSpan(r.gmrs));
    if (r.dmr_id) ids.push('DMR <span class="mono">' + esc(r.dmr_id) + "</span>");
    if (r.radio_id) ids.push('Radio ID <span class="mono">' + esc(r.radio_id) + "</span>");
    return '<div class="small popup-reporter">' + (r.name ? esc(r.name) : "") +
      (ids.length ? (r.name ? " · " : "") + ids.join(" · ") : "") + "</div>";
  }
  // An LSR's point in Google Maps, in a new window.
  function googleMapsLink(f) {
    var c = f.geometry && f.geometry.coordinates;
    if (!c) return "";
    var url = "https://www.google.com/maps/search/?api=1&query=" + c[1].toFixed(5) + "," + c[0].toFixed(5);
    return '<div class="small"><a href="' + esc(url) + '" target="_blank" rel="noopener">📍 Open in Google Maps</a></div>';
  }
  // "Full report" opens the whole report in a popup (report-detail.js).
  function detailButton(p) {
    if (p.kind === "lsr" && cfg.lsrDetailUrl) {
      var lsrUrl = cfg.lsrDetailUrl.replace("/0/", "/" + encodeURIComponent(String(p.id).replace(/^lsr-/, "")) + "/");
      return '<div class="popup-actions"><button type="button" class="btn small" data-report-detail="' + esc(lsrUrl) + '">Full LSR text…</button></div>';
    }
    if (p.kind !== "spotter" || !cfg.reportDetailUrl) return "";
    var url = cfg.reportDetailUrl.replace("00000000-0000-0000-0000-000000000000", encodeURIComponent(p.id));
    return '<div class="popup-actions"><button type="button" class="btn small" data-report-detail="' + esc(url) + '">Full report…</button></div>';
  }

  var map = L.map(el, { zoomControl: true, preferCanvas: false }).setView(cfg.center, 8);
  map.on("popupopen", function (ev) { fillChecks(ev.popup.getElement()); });
  // Placefiles (placefiles.js): the viewer's site-wide and own GR-style placefiles.
  var placefiles = window.sssPlacefiles
    ? window.sssPlacefiles.create(map, cfg.placefiles, prefs, savePrefs, { manageUrl: cfg.placefilesManageUrl })
    : null;
  // Place lists (place-layers.js; FR-90/91): the viewer's own lists and the public ones.
  var placeLists = window.sssPlaceLists
    ? window.sssPlaceLists.create(map, cfg.placeLists, prefs, savePrefs, { manageUrl: cfg.placeListsUrl })
    : null;
  var plCatalog = cfg.placeLists || [];
  // Coordination districts (set up further down; the Layers panel needs the list first).
  var districtCatalog = cfg.districts || [], districtLayers = {};
  var DISTRICT_LEVELS = [["org", "Organization area"], ["district", "Districts"], ["county", "Counties"]];

  // --- Base map: roads (dark or light), satellite or topographic -----------------------
  // Roads in dark uses MAP_TILE_URL_DARK when the site has one, otherwise darkens the light
  // tiles. Satellite and topographic are shown as they are; when the preferred source
  // won't load (its first tiles all fail), the map switches to the site's fallback.
  // The hybrids ("… with roads") draw road and place-name tiles over the base, in their own
  // pane: above the base map, under every data layer (those start at 340, applyOrder).
  var base = null, baseFailed = {}, baseOverlays = [];
  map.createPane("baseLabelPane").style.zIndex = 330;
  map.getPane("baseLabelPane").style.pointerEvents = "none";
  function setBase() {
    var dark = prefs.theme === "dark", info = basemapInfo(prefs.basemap);
    var src, className = "";
    if (!info || info.key === "roads") {
      var own = dark && cfg.tileUrlDark;
      src = own ? { url: cfg.tileUrlDark, attribution: cfg.tileAttributionDark, native: 18 }
                : { url: cfg.tileUrl, attribution: cfg.tileAttribution, native: 18 };
      className = dark && !own ? "basemap-darkened" : "";
      info = null;
    } else {
      src = baseFailed[info.key] && info.fallback ? info.fallback : info;
    }
    if (base) map.removeLayer(base);
    baseOverlays.forEach(function (o) { map.removeLayer(o); });
    baseOverlays = ((info && info.overlays) || []).map(function (url, i) {
      return L.tileLayer(url, {
        pane: "baseLabelPane", maxZoom: 18, maxNativeZoom: 18,
        attribution: i === 0 ? info.overlayAttribution : "",
        referrerPolicy: "strict-origin-when-cross-origin",
      }).addTo(map);
    });
    var layer = base = L.tileLayer(src.url, {
      maxZoom: 18,
      maxNativeZoom: Math.min(src.native || 18, 18),
      attribution: src.attribution,
      referrerPolicy: "strict-origin-when-cross-origin",
      className: className,
    }).addTo(map);
    if (info && info.fallback && !baseFailed[info.key]) {
      var errors = 0, loaded = false;
      layer.on("tileload", function () { loaded = true; });
      layer.on("tileerror", function () {
        if (loaded || base !== layer || ++errors < 4) return;
        baseFailed[info.key] = true;
        setBase();
      });
    }
    base.bringToBack();
    el.classList.toggle("map-dark", dark);
    el.classList.toggle("map-light", !dark);
  }
  setBase();

  // One pane per layer; their z-index comes from the drawing order (applyOrder below).
  var LAYER_PANES = {
    myPlaces: "myPlacePane", netKeyPoints: "keyPointPane", netNotes: "netNotePane", stations: "stationPane", netReports: "netReportPane",
    reports: "reportPane", repeaters: "repeaterPane", outlooks: "outlookPane", gauges: "gaugePane", obs: "obsPane", alerts: "alertPane", mds: "mdPane",
    spc: "spcPane", nwr: "nwrPane", districts: "districtPane", aprs: "aprsPane", aprsWx: "aprsWxPane", aprsPower: "aprsPowerPane", uls: "ulsPane", people: "peoplePane", radar: "radarPane", cwas: "cwaPane", grid: "gridPane",
  };
  Object.keys(LAYER_PANES).forEach(function (k) { map.createPane(LAYER_PANES[k]); });
  map.createPane("pickPane").style.zIndex = 650;
  // You (me.js, FR-85/86/87): your status, where you are, and distances to what's on the map.
  map.createPane("mePane").style.zIndex = 645;
  var me = window.sssMe && cfg.me ? window.sssMe.create(map, cfg.me, cfg.myPlaces, { pane: "mePane" }) : null;

  // --- Radar: product + site ----------------------------------------------------------
  // The server says what to draw (/map/radar/): IEM tiles for reflectivity and velocity,
  // or one image for correlation coefficient. Per-site products need a radar site, picked
  // on the map (default: the one nearest the map's centre).
  var radar = L.layerGroup(), radarSig = "", radarSeq = 0, radarScan = null;
  // When the source should have its next scan (from the radar's mode), the mode's name,
  // and a timer that fetches the radar again then, apart from the map's own refresh.
  var radarNext = null, radarMode = "", radarTimer = null;
  function scheduleRadar() {
    if (radarTimer) clearTimeout(radarTimer);
    radarTimer = null;
    if (!prefs.radar || !radarNext) return;
    // At the expected time (+5 s); while it's late, check again every 20 s.
    var wait = Math.max(radarNext + 5000 - Date.now(), 20000);
    radarTimer = setTimeout(function () { radarTimer = null; loadRadar(); }, wait);
  }
  var RADAR_OLD_MS = 5 * 60 * 1000;  // scan older than this: the radar line turns red
  // Map scale, bottom right under the radar caption (owner request 2026-12-16): statute
  // miles (feet when close in) and nautical miles, the unit distances use elsewhere.
  var Scale = L.Control.Scale.extend({
    _addScales: function (options, className, container) {
      L.Control.Scale.prototype._addScales.call(this, options, className, container);
      this._nScale = L.DomUtil.create("div", className, container);
    },
    _updateScales: function (maxMeters) {
      L.Control.Scale.prototype._updateScales.call(this, maxMeters);
      if (!maxMeters) return;
      var maxNm = maxMeters / 1852, n;
      if (maxNm >= 1) n = this._getRoundNum(maxNm);
      else n = [0.5, 0.2, 0.1, 0.05].filter(function (v) { return v <= maxNm; })[0] || 0.05;
      this._updateScale(this._nScale, n + " nm", n / maxNm);
    },
  });
  new Scale({ position: "bottomright", metric: false, imperial: true, maxWidth: 120 }).addTo(map);
  var caption = L.control({ position: "bottomright" });
  caption.onAdd = function () { this._div = L.DomUtil.create("div", "radar-caption"); this._div.hidden = true; return this._div; };
  caption.addTo(map);
  function setCaption(text, problem, scale, scan, source, next, mode) {
    var due = next ? Date.parse(next) : NaN;
    radarNext = isNaN(due) ? null : due;
    radarMode = mode || "";
    scheduleRadar();
    var div = caption._div;
    var when = scan ? Date.parse(scan) : NaN;
    radarScan = isNaN(when) ? null : when;
    div.hidden = !text;
    div.classList.toggle("problem", !!problem);
    var html = esc(text || "");
    // Which feed the picture comes from (Level II / Level III, and whose).
    if (text && source) html += '<div class="radar-source-line">Source: ' + esc(source) + "</div>";
    if (text && !problem && radarAutoWhy && autoSite() && productInfo(prefs.radarProduct).site && !pb) {
      html += '<div class="radar-source-line">Automatic: ' + esc(radarAutoWhy) + "</div>";
    }
    if (scale && scale.length) {
      var stops = scale.map(function (s) {
        var pct = (s[0] - scale[0][0]) / (scale[scale.length - 1][0] - scale[0][0]) * 100;
        return s[1] + " " + pct.toFixed(1) + "%";
      }).join(", ");
      html += '<div class="colorbar" style="background: linear-gradient(to right, ' + stops + ')"></div>' +
        '<div class="colorbar-labels">' + scale.filter(function (s) { return s[2]; }).map(function (s) {
          var pct = (s[0] - scale[0][0]) / (scale[scale.length - 1][0] - scale[0][0]) * 100;
          return '<span style="left:' + pct.toFixed(1) + '%">' + esc(s[2]) + "</span>";
        }).join("") + "</div>";
    }
    // When the next scan should arrive (from the radar's scan mode), and this one's age.
    if (text && !problem && prefs.radar && !pb) html += '<div class="radar-next mono" data-radar-next></div>';
    div.innerHTML = html;
    countdown();
  }

  var sitesPromise = null;
  function loadSites() {
    if (!sitesPromise) {
      sitesPromise = fetch(cfg.radarSitesUrl, { headers: { Accept: "application/json" } })
        .then(function (r) { return r.json(); })
        .then(function (d) { if (!d.sites || !d.sites.length) sitesPromise = null; return d.sites || []; })
        .catch(function () { sitesPromise = null; return []; });
    }
    return sitesPromise;
  }
  // Four-letter radar names: K in the lower 48, P/T/R elsewhere (cfg.radarIcaoPrefixes).
  function siteName(id) { return id ? ((cfg.radarIcaoPrefixes || {})[id] || "K") + id : "none"; }
  // Automatic radar site (owner request 2026-12-24): the server picks it per request from
  // the person's Home radar, else where they are, Home place, primary CWA, the site's CWA
  // (apps.alerts.auto_radar). "Pick on map" fixes a site until Automatic is chosen again.
  function autoSite() { return prefs.radarSiteMode !== "pick"; }
  var radarAutoSite = "", radarAutoWhy = "", radarAutoHome = false;
  function shownSite() { return autoSite() ? radarAutoSite : prefs.radarSite; }
  function nearestSite(sites) {
    var c = map.getCenter(), best = null, bestD = Infinity;
    sites.forEach(function (s) {
      var d = map.distance(c, [s.lat, s.lon]);
      if (d < bestD) { bestD = d; best = s; }
    });
    return best;
  }

  function loadRadar(siteOverride) {
    if (!prefs.radar || pb) return;  // playback draws its own radar frames
    var product = productInfo(prefs.radarProduct);
    if (product.site && !autoSite() && !prefs.radarSite) {
      loadSites().then(function (sites) {
        var s = nearestSite(sites);
        if (!s) { setCaption("Radar sites unavailable just now.", true); return; }
        prefs.radarSite = s.id; savePrefs(); syncControls(); loadRadar();
      });
      return;
    }
    var seq = ++radarSeq;
    var site = autoSite() ? (siteOverride || "auto") : prefs.radarSite;
    var url = cfg.radarInfoUrl + "?product=" + encodeURIComponent(product.id) +
      (product.site ? "&site=" + encodeURIComponent(site) : "") +
      "&source=" + encodeURIComponent(prefs.radarSource);
    var pal = paletteChoice(paletteMoment(product.id));
    if (pal) url += "&palette=" + encodeURIComponent(pal[0]);
    fetch(url, { headers: { Accept: "application/json" } })
      .then(function (r) { return r.json(); })
      .then(function (info) {
        if (seq !== radarSeq || !prefs.radar) return;  // a newer request, or radar turned off
        if (info.autoNone) {
          // Nothing to go on (signed out, no CWA yet): the radar nearest the middle of the map.
          loadSites().then(function (sites) {
            var near = nearestSite(sites);
            if (!near) { setCaption("Radar sites unavailable just now.", true); return; }
            radarAutoSite = near.id; radarAutoWhy = "nearest the middle of the map";
            syncControls(); loadRadar(near.id);
          });
          return;
        }
        if (product.site && autoSite()) {
          if (info.site) radarAutoSite = info.site;
          if (info.autoWhy) radarAutoWhy = info.autoWhy;
          radarAutoHome = !!info.autoHome;
          syncControls();
        }
        if (info.error) { radar.clearLayers(); radarSig = ""; setCaption(info.error, true); return; }
        var sig = info.kind + " " + info.url + " " + (info.layers || "") + " " + (info.time || "");
        if (sig !== radarSig) {
          var opts = { pane: "radarPane", opacity: radarOpacity(), attribution: info.attribution };
          var layer;
          if (info.kind === "image") layer = L.imageOverlay(info.url, info.bounds, opts);
          else if (info.kind === "wms") {
            // NOAA's GeoServer (Level III / MRMS): a WMS layer at the newest image time.
            layer = L.tileLayer.wms(info.url, Object.assign({
              layers: info.layers, format: "image/png", transparent: true, version: "1.3.0",
              time: info.time, maxZoom: 18,
            }, opts));
          } else {
            layer = L.tileLayer(info.url, Object.assign(
              { maxZoom: 18 }, info.maxNativeZoom ? { maxNativeZoom: info.maxNativeZoom } : {}, opts));
          }
          var old = radar.getLayers();
          radar.addLayer(layer);
          // Swap once the new picture is in, so the radar doesn't blink on each update.
          var drop = function () { old.forEach(function (l) { radar.removeLayer(l); }); };
          layer.once("load", drop);
          setTimeout(drop, 8000);
          radarSig = sig;
        }
        setCaption(info.caption, false, info.scale, info.scan, info.sourceLabel, info.nextScan, info.mode);
      })
      .catch(function () { if (seq === radarSeq) setCaption("Radar unavailable just now; retrying.", true); });
  }

  // "Pick a radar": show every NEXRAD site; clicking one selects it.
  var picker = null;
  function stopPick() {
    if (picker) { map.removeLayer(picker); picker = null; }
    el.classList.remove("picking");
    syncControls();
  }
  function startPick() {
    if (picker) { stopPick(); return; }
    loadSites().then(function (sites) {
      if (!sites.length) { setCaption("Radar sites unavailable just now.", true); return; }
      picker = L.layerGroup(sites.map(function (s) {
        var on = s.id === shownSite();
        var m = L.circleMarker([s.lat, s.lon], {
          pane: "pickPane", radius: on ? 8 : 6, color: "#ffffff", weight: 2,
          fillColor: on ? "#f0a830" : "#3b82f6", fillOpacity: 1,
        });
        m.bindTooltip(esc(siteName(s.id)) + " · " + esc(s.name), { direction: "top" });
        m.on("click", function () {
          prefs.radarSite = s.id; prefs.radarSiteMode = "pick";
          if (!productInfo(prefs.radarProduct).site) prefs.radarProduct = "N0B";
          prefs.radar = true;
          savePrefs(); stopPick(); applyLayers(); radarSig = ""; loadRadar();
        });
        return m;
      })).addTo(map);
      el.classList.add("picking");
      syncControls();
      setCaption("Click a radar site (Esc to cancel).");
    });
  }
  document.addEventListener("keydown", function (ev) { if (ev.key === "Escape" && picker) { stopPick(); loadRadar(); } });

  // Net control pins a spot (a station's location): the next click on the map, Esc cancels.
  var pointPick = null;
  function stopPoint(cancelled) {
    if (!pointPick) return;
    var done = pointPick; pointPick = null;
    map.off("click", done.onClick);
    el.classList.remove("picking", "pinning");
    if (pickHint) { pickHint.remove(); pickHint = null; }
    if (cancelled && done.cancel) done.cancel();
  }
  var pickHint = null;
  function pickPoint(message, cb, cancel) {
    stopPoint(true);
    if (picker) stopPick();
    var onClick = function (ev) {
      stopPoint(false);
      cb(Math.round(ev.latlng.lat * 1e6) / 1e6, Math.round(ev.latlng.lng * 1e6) / 1e6);
    };
    pointPick = { onClick: onClick, cancel: cancel };
    map.on("click", onClick);
    map.closePopup();
    el.classList.add("picking", "pinning");
    pickHint = L.DomUtil.create("div", "map-pick-hint", el);
    pickHint.textContent = (message || "Click the map") + " (Esc to cancel)";
    el.scrollIntoView({ block: "nearest", behavior: "smooth" });
  }
  document.addEventListener("keydown", function (ev) { if (ev.key === "Escape" && pointPick) stopPoint(true); });

  // Net control draws an area (a key point, FR-17): click the corners, then Finish (or
  // double-click); Undo takes the last corner back; Esc cancels. cb gets GeoJSON Polygon.
  var drawing = null;
  function stopDraw(cancelled) {
    if (!drawing) return;
    var d = drawing; drawing = null;
    map.off("click", d.onClick); map.off("dblclick", d.onDbl);
    map.doubleClickZoom.enable();
    map.removeLayer(d.layer);
    el.classList.remove("picking", "pinning");
    if (d.hint) d.hint.remove();
    if (cancelled && d.cancel) d.cancel();
  }
  function drawArea(message, cb, cancel) {
    stopPoint(true); stopDraw(true);
    var corners = [], layer = L.layerGroup().addTo(map);
    var hint = L.DomUtil.create("div", "map-pick-hint map-draw-hint", el);
    L.DomEvent.disableClickPropagation(hint);
    var redraw = function () {
      layer.clearLayers();
      if (corners.length > 1) {
        layer.addLayer((corners.length > 2 ? L.polygon : L.polyline)(corners,
          { pane: "pickPane", color: "#fde047", weight: 2, dashArray: "4 4", fillOpacity: 0.12 }));
      }
      corners.forEach(function (c) { layer.addLayer(L.circleMarker(c, { pane: "pickPane", radius: 4, color: "#fde047", fillOpacity: 1 })); });
      hint.innerHTML = esc(message || "Click the corners") + " · " + corners.length + " corner" + (corners.length === 1 ? "" : "s") +
        ' <button type="button" class="btn small" data-draw-undo>Undo</button>' +
        ' <button type="button" class="btn small primary" data-draw-done>Finish</button>' +
        ' <button type="button" class="btn small" data-draw-cancel>Cancel</button>';
    };
    var finish = function () {
      if (corners.length < 3) { hint.querySelector("[data-draw-done]").textContent = "Finish (3+ corners)"; return; }
      var ring = corners.map(function (c) { return [Math.round(c[1] * 1e6) / 1e6, Math.round(c[0] * 1e6) / 1e6]; });
      ring.push(ring[0]);
      stopDraw(false);
      cb({ type: "Polygon", coordinates: [ring] });
    };
    hint.addEventListener("click", function (ev) {
      if (ev.target.closest("[data-draw-undo]")) { corners.pop(); redraw(); }
      if (ev.target.closest("[data-draw-done]")) finish();
      if (ev.target.closest("[data-draw-cancel]")) stopDraw(true);
    });
    var onClick = function (ev) { corners.push([ev.latlng.lat, ev.latlng.lng]); redraw(); };
    var onDbl = function () { finish(); };
    drawing = { onClick: onClick, onDbl: onDbl, layer: layer, hint: hint, cancel: cancel };
    map.doubleClickZoom.disable();
    map.on("click", onClick); map.on("dblclick", onDbl);
    map.closePopup();
    el.classList.add("picking", "pinning");
    redraw();
    el.scrollIntoView({ block: "nearest", behavior: "smooth" });
  }
  document.addEventListener("keydown", function (ev) { if (ev.key === "Escape" && drawing) stopDraw(true); });

  var cwas = L.geoJSON(null, {
    pane: "cwaPane", interactive: false,
    style: function (f) {
      return { color: "#e5e7eb", weight: f.properties.primary ? 2 : 1.5, opacity: 0.7, fill: false, dashArray: "2 4" };
    },
  });

  // --- Maidenhead grid squares (owner request 2026-12-25) ---------------------------------
  // Drawn here from the view, nothing fetched. The zoom picks the size: fields (20° × 10°,
  // "EM"), squares (2° × 1°, "EM63"), subsquares (5' × 2.5', "EM63fj") or extended squares
  // (30" × 15", "EM63fj42"), each labelled; the next size up is drawn bolder.
  var GRID_LEVELS = [
    { lon: 20, lat: 10, minZoom: 0 },
    { lon: 2, lat: 1, minZoom: 6 },
    { lon: 2 / 24, lat: 1 / 24, minZoom: 11 },
    { lon: 2 / 240, lat: 1 / 240, minZoom: 15 },
  ];
  function maidenhead(lat, lon, pairs) {
    var x = Math.min(Math.max(lon + 180, 0), 359.999999), y = Math.min(Math.max(lat + 90, 0), 179.999999);
    var out = String.fromCharCode(65 + Math.floor(x / 20)) + String.fromCharCode(65 + Math.floor(y / 10));
    if (pairs > 1) { x %= 20; y %= 10; out += Math.floor(x / 2) + "" + Math.floor(y); }
    if (pairs > 2) { x %= 2; y %= 1; out += String.fromCharCode(97 + Math.floor(x * 12)) + String.fromCharCode(97 + Math.floor(y * 24)); }
    if (pairs > 3) { x = (x * 12) % 1; y = (y * 24) % 1; out += Math.floor(x * 10) + "" + Math.floor(y * 10); }
    return out;
  }
  window.sssMaidenhead = maidenhead;
  var gridLayer = L.layerGroup();
  function drawGrid() {
    gridLayer.clearLayers();
    if (!map.hasLayer(gridLayer)) return;
    var zoom = map.getZoom(), level = 0;
    while (level + 1 < GRID_LEVELS.length && zoom >= GRID_LEVELS[level + 1].minZoom) level++;
    var g = GRID_LEVELS[level], b = map.getBounds();
    var west = Math.max(-180, b.getWest()), east = Math.min(180, b.getEast());
    var south = Math.max(-90, b.getSouth()), north = Math.min(90, b.getNorth());
    var x0 = Math.floor((west + 180) / g.lon), x1 = Math.ceil((east + 180) / g.lon);
    var y0 = Math.floor((south + 90) / g.lat), y1 = Math.ceil((north + 90) / g.lat);
    if (x1 - x0 + y1 - y0 > 400) return;  // far too many lines to be of use: skip
    var up = level ? GRID_LEVELS[level - 1] : null, eps = 1e-9;
    function bold(v, step) { return up && Math.abs(v / step - Math.round(v / step)) < eps; }
    var line = { pane: "gridPane", interactive: false, color: "#f59e0b", opacity: 0.8 };
    for (var i = x0; i <= x1; i++) {
      var lon = i * g.lon - 180;
      L.polyline([[south, lon], [north, lon]], Object.assign({ weight: bold(lon + 180, up && up.lon) || !up ? 2 : 1 }, line)).addTo(gridLayer);
    }
    for (var j = y0; j <= y1; j++) {
      var lat = j * g.lat - 90;
      L.polyline([[lat, west], [lat, east]], Object.assign({ weight: bold(lat + 90, up && up.lat) || !up ? 2 : 1 }, line)).addTo(gridLayer);
    }
    if ((x1 - x0) * (y1 - y0) > 1500) return;  // lines only when labels would crowd
    for (i = x0; i < x1; i++) {
      for (j = y0; j < y1; j++) {
        var cLat = (j + 0.5) * g.lat - 90, cLon = (i + 0.5) * g.lon - 180;
        if (cLat < -90 || cLat > 90 || cLon < -180 || cLon > 180) continue;
        L.marker([cLat, cLon], {
          pane: "gridPane", interactive: false, keyboard: false,
          icon: L.divIcon({ className: "grid-label", html: maidenhead(cLat, cLon, level + 1), iconSize: null }),
        }).addTo(gridLayer);
      }
    }
  }
  map.on("moveend", function () { if (map.hasLayer(gridLayer)) drawGrid(); });

  // --- SPC outlook and Mesoscale Discussions (fetched only while turned on) ---------------
  var spcData = null, spcSeq = 0, mdSeq = 0;
  var spc = L.geoJSON(null, {
    pane: "spcPane",
    style: function (f) {
      var p = f.properties;
      if (p.hatched) return { color: p.stroke === "#000000" ? "#f8fafc" : p.stroke, weight: 2, dashArray: "2 5", fill: false };
      return { color: p.stroke, weight: 1.5, opacity: 0.9, fillColor: p.fill, fillOpacity: 0.3 };
    },
    onEachFeature: function (f, layer) {
      var p = f.properties, d = spcData && spcData.product;
      layer.bindPopup('<div class="map-popup"><b>SPC ' + esc(spcData ? spcData.label : "") + '</b>' +
        '<div>' + esc(p.name) + '</div>' +
        (d ? '<div class="small mono">Issued ' + esc(dayHhmmz(d.issued)) + (d.validTo ? ' · until ' + esc(dayHhmmz(d.validTo)) : '') + '</div>' +
          (d.url ? '<a class="small" href="' + esc(d.url) + '" target="_blank" rel="noopener">SPC page ↗</a>' : '') : '') +
        '</div>', { maxWidth: 280 });
    },
  });
  function loadSpc() {
    if (!cfg.spcUrl || !prefs.spc) return;
    var seq = ++spcSeq;
    fetch(cfg.spcUrl + "?view=" + encodeURIComponent(prefs.spcView), { headers: { Accept: "application/json" } })
      .then(function (r) { if (!r.ok) throw new Error("HTTP " + r.status); return r.json(); })
      .then(function (data) {
        if (seq !== spcSeq) return;
        spcData = data;
        spc.clearLayers();
        spc.addData({ type: "FeatureCollection", features: data.features });
        if (lastData) legend.update(lastData);
      })
      .catch(function () { /* next refresh tries again */ });
  }
  var mds = L.geoJSON(null, {
    pane: "mdPane",
    style: function () { return { color: "#60a5fa", weight: 2.5, dashArray: "6 4", fillColor: "#60a5fa", fillOpacity: 0.08 }; },
    onEachFeature: function (f, layer) {
      var p = f.properties;
      layer.bindPopup('<div class="map-popup"><b>SPC Mesoscale Discussion #' + esc(p.number) + '</b>' +
        (p.concerning ? '<div class="small">' + esc(p.concerning) + '</div>' : '') +
        (p.areas ? '<div class="small muted">' + esc(p.areas) + '</div>' : '') +
        (p.watch !== null && p.watch !== undefined ? '<div class="small">Watch issuance: ' + esc(p.watch) + '%</div>' : '') +
        '<div class="small mono">Until ' + esc(dayHhmmz(p.validTo)) + '</div>' +
        (p.url ? '<a class="small" href="' + esc(p.url) + '" target="_blank" rel="noopener">SPC page ↗</a>' : '') +
        '</div>', { maxWidth: 300 });
    },
  });
  // --- Outlooks (FR-121, FR-122): each office's HWO and the flood discussions naming it ----
  var outlooks = L.layerGroup(), outlookSeq = 0;
  function outlookPopup(o) {
    var html = '<div class="map-popup outlook-popup"><b>' + esc(o.name || o.office) + "</b>";
    if (o.ghwo || o.hwo) {
      var g = o.ghwo, h = o.hwo;
      html += '<div class="outlook-part"><span class="chip outlook-chip">HWO</span> <span class="small mono">' +
        esc(dayHhmmz(g ? g.generated : h.issued)) + "</span>";
      if (g) {
        html += g.notable.length
          ? "<ul class=\"small ghwo-notable\">" + g.notable.map(function (n) {
              return "<li><b>" + esc(n.label) + " · " + esc(n.hazard) + " " + esc(n.level) + "</b>" + (n.definition ? ": " + esc(n.definition) : "") + "</li>";
            }).join("") + "</ul>"
          : '<div class="small">No hazards expected in the next 3 days.</div>';
      }
      if (h) {
        html += (h.headline ? '<div class="small"><b>' + esc(h.headline) + "</b></div>" : "") +
          (h.spotter ? '<div class="small">' + esc(h.spotter) + "</div>" : "");
      }
      html += '<div class="popup-actions"><button type="button" class="btn small" data-report-detail="' + esc(o.url) + '">Full outlook…</button></div></div>';
    }
    (o.ahds || []).forEach(function (a) {
      html += '<div class="outlook-part"><span class="chip outlook-chip ahd-chip">AHD' + (a.number ? " #" + esc(a.number) : "") + '</span> <span class="small mono">' + esc(dayHhmmz(a.issued)) + "</span>" +
        (a.impacts ? '<div class="small"><b>' + esc(a.impacts) + "</b></div>" : "") +
        (a.where ? '<div class="small">' + esc(a.where) + (a.when ? " · " + esc(a.when) : "") + "</div>" : "") +
        '<div class="popup-actions"><button type="button" class="btn small" data-report-detail="' + esc(a.url) + '">Full discussion…</button></div></div>';
    });
    return html + "</div>";
  }
  function loadOutlooks() {
    if (!cfg.outlooksUrl || !prefs.outlooks) return;
    var seq = ++outlookSeq;
    fetch(cfg.outlooksUrl, { headers: { Accept: "application/json" } })
      .then(function (r) { if (!r.ok) throw new Error("HTTP " + r.status); return r.json(); })
      .then(function (data) {
        if (seq !== outlookSeq) return;
        outlooks.clearLayers();
        (data.offices || []).forEach(function (o) {
          // Coloured by the highest risk in the next 3 days; grey when there's none.
          var top = o.ghwo ? (o.ghwo.top ? o.ghwo.color : "#cbd5e1") : "";
          var badge = (o.ghwo || o.hwo ? '<span class="ob-hwo"' + (top ? ' style="background:' + esc(top) + '"' : "") +
            ">HWO" + (o.ghwo && o.ghwo.top ? " " + esc(o.ghwo.top) : "") + "</span>" : "") +
            (o.ahds && o.ahds.length ? '<span class="ob-ahd">AHD</span>' : "");
          var marker = L.marker([o.lat, o.lon], {
            pane: "outlookPane",
            icon: L.divIcon({ className: "outlook-badge", html: badge, iconSize: null }),
            keyboard: true,
            title: (o.ghwo || o.hwo ? "Hazardous Weather Outlook" : "") + ((o.ghwo || o.hwo) && o.ahds.length ? " and " : "") +
              (o.ahds.length ? "flood discussion" : "") + " · " + o.office,
          });
          marker.bindPopup(outlookPopup(o), { maxWidth: 320 });
          outlooks.addLayer(marker);
        });
      })
      .catch(function () { /* next refresh tries again */ });
  }
  // --- Surface observations (FR-58) and river gauges (FR-59) -------------------------
  var obsLayer = L.layerGroup(), gaugeLayer = L.layerGroup(), obsSeq = 0, gaugeSeq = 0;
  // They're fetched only while someone has the layer on: turning it on may start a fetch,
  // and the server says "pending"; ask again shortly (a few times) instead of waiting for
  // the next refresh.
  var retries = { obs: 0, gauges: 0, nwr: 0 };
  function retryIfPending(kind, data, load) {
    if (data.pending && retries[kind] < 3) {
      retries[kind]++;
      setTimeout(load, 7000);
    } else if (!data.pending) {
      retries[kind] = 0;
    }
  }
  var COMPASS = ["N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE", "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW"];
  function num(v) { return v === null || v === undefined ? "" : String(Math.round(v)); }
  function windText(o) {
    if (o.kt === null || o.kt === undefined) return "";
    if (o.kt === 0) return "Calm";
    var from = o.dir === null || o.dir === undefined ? "Variable" : COMPASS[Math.round(o.dir / 22.5) % 16];
    return from + " " + o.kt + " kt" + (o.gust ? ", gusts " + o.gust + " kt" : "");
  }
  function obsPopup(o) {
    return '<div class="map-popup"><b>' + esc(o.name || o.id) + '</b> <span class="mono small">' + esc(o.id) + "</span>" +
      '<div class="small mono">' + esc(dayHhmmz(o.at)) + "</div>" +
      (o.t !== null ? '<div>Temperature <b>' + num(o.t) + '°F</b>' + (o.td !== null ? ", dew point <b>" + num(o.td) + "°F</b>" : "") + "</div>" : "") +
      (windText(o) ? "<div>Wind " + esc(windText(o)) + "</div>" : "") +
      (o.vis !== null ? "<div>Visibility " + esc(o.vis) + " mi</div>" : "") +
      (o.wx ? "<div>Weather " + esc(o.wx) + "</div>" : "") +
      (o.sky ? '<div class="small">Sky ' + esc(o.sky) + "</div>" : "") +
      (o.raw ? '<div class="small mono obs-raw">' + esc(o.raw) + "</div>" : "") + "</div>";
  }
  function loadObs() {
    if (!cfg.obsUrl || !prefs.obs) return;
    var seq = ++obsSeq;
    fetch(cfg.obsUrl, { headers: { Accept: "application/json" } })
      .then(function (r) { if (!r.ok) throw new Error("HTTP " + r.status); return r.json(); })
      .then(function (data) {
        if (seq !== obsSeq) return;
        retryIfPending("obs", data, loadObs);
        obsLayer.clearLayers();
        (data.stations || []).forEach(function (o) {
          var arrow = o.kt && o.dir !== null ? '<span class="obs-wind" style="transform:rotate(' + ((o.dir + 180) % 360) + 'deg)">↑</span>' : "";
          var html = '<div class="obs-plot"><span class="obs-t">' + num(o.t) + '</span><span class="obs-td">' + num(o.td) + "</span>" +
            '<span class="obs-w">' + arrow + (o.kt ? o.kt + (o.gust ? "G" + o.gust : "") : (o.kt === 0 ? "0" : "")) + "</span></div>";
          var m = L.marker([o.lat, o.lon], { pane: "obsPane", icon: L.divIcon({ className: "obs-icon", html: html, iconSize: null }),
            title: (o.name || o.id) + " observation" });
          m.bindPopup(obsPopup(o), { maxWidth: 300 });
          obsLayer.addLayer(m);
        });
      })
      .catch(function () { /* next refresh tries again */ });
  }
  function gaugePopup(g) {
    return '<div class="map-popup"><b>' + esc(g.name) + '</b> <span class="mono small">' + esc(g.id) + "</span>" +
      "<div>" + (g.stage !== null ? "<b>" + esc(g.stage) + " " + esc(g.unit) + "</b> " : "") +
      '<span class="chip gauge-chip" style="border-color:' + esc(g.color) + ";color:" + esc(g.color) + '">' + esc(g.label) + "</span></div>" +
      (g.at ? '<div class="small mono">' + esc(dayHhmmz(g.at)) + "</div>" : "") +
      (g.fStage !== null ? '<div class="small">Forecast ' + esc(g.fStage) + " " + esc(g.unit) + (g.fAt ? " by " + esc(dayHhmmz(g.fAt)) : "") +
        ' <span class="chip gauge-chip" style="border-color:' + esc(g.fColor) + ";color:" + esc(g.fColor) + '">' + esc(g.fLabel) + "</span></div>" : "") +
      '<div class="popup-actions"><button type="button" class="btn small" data-report-detail="' + esc(g.url) + '">Hydrograph and flood stages…</button></div></div>';
  }
  function loadGauges() {
    if (!cfg.gaugesUrl || !prefs.gauges) return;
    var seq = ++gaugeSeq;
    fetch(cfg.gaugesUrl, { headers: { Accept: "application/json" } })
      .then(function (r) { if (!r.ok) throw new Error("HTTP " + r.status); return r.json(); })
      .then(function (data) {
        if (seq !== gaugeSeq) return;
        retryIfPending("gauges", data, loadGauges);
        gaugeLayer.clearLayers();
        (data.gauges || []).forEach(function (g) {
          var flooding = g.size >= 2;
          var m = L.circleMarker([g.lat, g.lon], {
            // Normal gauges stay small and quiet; at or above action stage they stand out.
            pane: "gaugePane", radius: [3, 3.5, 7, 9][g.size] || 3, color: flooding ? "#111" : "#1f2937", weight: flooding ? 2 : 1,
            fillColor: g.color, fillOpacity: flooding ? 0.95 : 0.55,
          });
          m.bindTooltip(esc(g.name) + (g.stage !== null ? " · " + esc(g.stage) + " " + esc(g.unit) : "") + " · " + esc(g.label), { direction: "top" });
          m.bindPopup(gaugePopup(g), { maxWidth: 300 });
          gaugeLayer.addLayer(m);
        });
      })
      .catch(function () { /* next refresh tries again */ });
  }
  // --- NOAA Weather Radio coverage by county (FR-54) ----------------------------------
  // Each county in the selected CWAs, coloured by the best NWR coverage listed for it, with
  // the transmitters that broadcast for it (frequency, site, status, which part) and its
  // SAME code for programming a radio; and the transmitter sites. Off by default.
  var nwrLayer = L.layerGroup(), nwrSeq = 0, nwrLevels = null;
  function nwrCountyPopup(p) {
    var rows = (p.transmitters || []).map(function (t) {
      return '<li><b class="mono">' + esc(t.freq) + "</b> " + esc(t.callsign) + " · " + esc(t.site) +
        (t.watts ? ' <span class="small muted">' + esc(t.watts) + " W</span>" : "") +
        (t.status !== "normal" ? ' <span class="chip nwr-chip nwr-' + esc(t.status) + '">' + esc(t.statusLabel) + "</span>" : "") +
        (t.part ? '<div class="small muted">' + esc(t.part) + " only</div>" : "") + "</li>";
    }).join("");
    return '<div class="map-popup"><b>' + esc(p.name) + " County, " + esc(p.state) + "</b>" +
      '<div><span class="chip nwr-chip" style="border-color:' + esc(p.color) + ";color:" + esc(p.color) + '">' + esc(p.label) + "</span></div>" +
      (p.same ? '<div class="small">SAME code for your weather radio: <b class="mono">' + esc(p.same) + "</b></div>" : "") +
      (rows ? '<div class="small">NOAA Weather Radio here:</div><ul class="nwr-list">' + rows + "</ul>" : "") + "</div>";
  }
  function nwrSitePopup(t) {
    return '<div class="map-popup"><b class="mono">' + esc(t.freq) + " MHz</b> " + esc(t.callsign) +
      "<div>" + esc(t.site) + (t.where && t.where !== t.site ? " (" + esc(t.where) + ")" : "") + (t.state ? ", " + esc(t.state) : "") + "</div>" +
      '<div class="small">' + (t.watts ? esc(t.watts) + " W · " : "") + esc(t.statusLabel) + (t.office ? " · NWS " + esc(t.office) : "") + "</div>" +
      (t.counties.length ? '<div class="small muted">Broadcasts for: ' + t.counties.map(esc).join("; ") + "</div>" : "") + "</div>";
  }
  function loadNwr() {
    if (!cfg.nwrUrl || !prefs.nwr) return;
    var seq = ++nwrSeq;
    fetch(cfg.nwrUrl, { headers: { Accept: "application/json" } })
      .then(function (r) { if (!r.ok) throw new Error("HTTP " + r.status); return r.json(); })
      .then(function (data) {
        if (seq !== nwrSeq) return;
        retryIfPending("nwr", data, loadNwr);
        nwrLayer.clearLayers();
        nwrLevels = data.levels || null;
        nwrLayer.addLayer(L.geoJSON(data.counties, {
          pane: "nwrPane",
          style: function (f) {
            return { color: f.properties.color, weight: 1, opacity: 0.7, fillColor: f.properties.color, fillOpacity: 0.18 };
          },
          onEachFeature: function (f, layer) {
            var p = f.properties;
            layer.bindTooltip(esc(p.name) + ", " + esc(p.state) + " · " + esc(p.label), { sticky: true });
            layer.bindPopup(nwrCountyPopup(p), { maxWidth: 320 });
          },
        }));
        (data.transmitters || []).forEach(function (t) {
          var m = L.circleMarker([t.lat, t.lon], {
            pane: "nwrPane", radius: 5, color: "#111", weight: 1.5, fillColor: t.color, fillOpacity: 0.95,
          });
          m.bindTooltip("📻 " + esc(t.freq) + " " + esc(t.callsign) + " · " + esc(t.site) + (t.status !== "normal" ? " · " + esc(t.statusLabel) : ""), { direction: "top" });
          m.bindPopup(nwrSitePopup(t), { maxWidth: 300 });
          nwrLayer.addLayer(m);
        });
        if (lastData) legend.update(lastData);
      })
      .catch(function () { /* next refresh tries again */ });
  }
  // --- APRS stations (FR-173) -----------------------------------------------------------
  // From the site's APRS monitor, for the area in view, filtered by Config → APRS → Who
  // shows. APRS is public and unauthenticated: everything says "via APRS", and positions
  // that only came over the internet say so.
  var aprsLayer = L.layerGroup(), aprsTrail = L.layerGroup().addTo(aprsLayer), aprsSeq = 0, aprsMarkers = {};
  var APRS_KINDS = {
    moving: "Moving station", fixed: "Fixed station", weather: "Weather station",
    digipeater: "Digipeater", igate: "iGate / gateway", object: "Object / item", other: "Other station",
  };
  var APRS_GLYPHS = { moving: "🚗", fixed: "🏠", weather: "🌡", digipeater: "📶", igate: "📡", object: "🔷", other: "•" };
  function aprsFreq(s) {
    if (!s.freq) return "";
    var tone = s.tone === "off" ? "no tone" : s.tone;
    var off = s.offset === null || s.offset === undefined ? "" : (s.offset > 0 ? "+" : "−") + Math.abs(s.offset) + " kHz";
    return "📻 " + esc(s.freq) + " MHz" + (tone ? " " + esc(tone) : "") + (off ? " " + off : "");
  }
  function aprsPopup(s) {
    var head = (s.owner ? '<b class="mono">' + esc(s.call) + "</b>" : "<b>" + csSpan(s.call) + "</b>") +
      (s.symbol ? " · " + esc(s.symbol) : "");
    var lines = [];
    if (s.owner) lines.push("Object sent by " + esc(s.owner));
    if (s.emergency) lines.push('<span class="aprs-alarm">⚠ Mic-E ' + (s.emergency === "emergency" ? "EMERGENCY" : "Priority") + "</span>");
    else if (s.mice) lines.push("Mic-E status: " + esc(s.mice));
    var f = aprsFreq(s);
    if (f) lines.push(f);
    if (s.speed) lines.push(Math.round(s.speed) + " kt" + (s.course ? " heading " + s.course + "°" : ""));
    if (s.alt !== null && s.alt !== undefined) lines.push("Altitude " + s.alt.toLocaleString() + " ft");
    if (s.comment) lines.push(esc(s.comment));
    if (s.status) lines.push('<span class="muted">Status:</span> ' + esc(s.status));
    if (s.ambiguity) lines.push('<span class="muted">Position approximate (blurred by the sender)</span>');
    var heard = "Heard " + esc(dayHhmmz(s.heard)) + " · " +
      (s.rf ? "on RF" + (s.igate ? " via " + esc(s.igate) : "") : "internet only");
    var links = '<a href="https://aprs.fi/#!call=a%2F' + encodeURIComponent(s.call) + '" target="_blank" rel="noopener">aprs.fi</a>' +
      (s.kind !== "object" && cfg.aprsStationUrl ? ' · <a href="#" data-aprs-trail="' + esc(s.call) + '">Trail</a>' : "");
    return '<div class="aprs-pop"><div>' + head + "</div>" +
      lines.map(function (l) { return "<div>" + l + "</div>"; }).join("") +
      '<div class="small">' + heard + (s.device ? " · " + esc(s.device) : "") + "</div>" +
      '<div class="small muted">via APRS · ' + links + "</div></div>";
  }
  function aprsIcon(s) {
    var cls = "aprs-icon aprs-" + esc(s.kind) + (s.emergency ? " aprs-" + s.emergency : "") + (s.rf ? "" : " aprs-net");
    // A registered person's station shows their profile photo (when they share it with you).
    var glyph = s.photo ? '<span class="aprs-glyph aprs-photo"><img src="' + esc(s.photo) + '" alt=""></span>'
      : '<span class="aprs-glyph">' + esc(s.icon || "•") + "</span>";
    return L.divIcon({
      className: cls, iconSize: null, iconAnchor: s.photo ? [13, 13] : [9, 9],
      html: glyph + csBadge(s.cs) + '<span class="aprs-label mono">' + esc(s.call) + "</span>",
    });
  }
  function aprsLabels() {
    var el = map.getContainer();
    el.classList.toggle("aprs-labels", map.getZoom() >= 10);
  }
  map.on("zoomend", aprsLabels);
  aprsLabels();
  // Kinds hidden from the legend ("aprs:<kind>") come off the map; the markers are kept.
  function aprsPasses(m) {
    // Emergencies always show; otherwise the age and RF filters (FR-12).
    if (m.aprsAlarm) return true;
    if (prefs.aprsRfOnly && !m.aprsRf) return false;
    return !prefs.aprsAge || !m.aprsHeard || Date.now() - m.aprsHeard <= prefs.aprsAge * 60e3;
  }
  function applyAprsHidden() {
    Object.keys(aprsMarkers).forEach(function (call) {
      var m = aprsMarkers[call];
      var hide = (!!prefs.hidden["aprs:" + m.aprsKind] || !aprsPasses(m)) && !m.isPopupOpen();
      if (hide && aprsLayer.hasLayer(m)) aprsLayer.removeLayer(m);
      else if (!hide && !aprsLayer.hasLayer(m)) aprsLayer.addLayer(m);
    });
  }
  function loadAprs() {
    if (!cfg.aprsUrl || !prefs.aprs) return;
    var seq = ++aprsSeq;
    var v = map.getBounds().pad(0.3);
    var box = [v.getWest(), v.getSouth(), v.getEast(), v.getNorth()].map(function (n, i) {
      var lim = i % 2 ? 90 : 180;
      return Math.max(-lim, Math.min(lim, n)).toFixed(2);
    }).join(",");
    fetch(cfg.aprsUrl + "?bbox=" + box, { headers: { Accept: "application/json" } })
      .then(function (r) { if (!r.ok) throw new Error("HTTP " + r.status); return r.json(); })
      .then(function (data) {
        if (seq !== aprsSeq) return;
        // Why the layer may be empty (Measure only on, the monitor down): said under it.
        document.querySelectorAll("[data-aprs-note]").forEach(function (el) {
          el.textContent = data.note || data.error || "";
          el.hidden = !(data.note || data.error);
        });
        // Update markers in place (not clear and redraw), so an open popup stays open.
        var seen = {};
        (data.stations || []).forEach(function (s) {
          seen[s.call] = true;
          var sig = [s.lat, s.lon, s.icon, s.kind, s.emergency, s.rf, s.photo || "", s.cs ? s.cs.state : ""].join("|");
          var m = aprsMarkers[s.call];
          if (!m) {
            m = aprsMarkers[s.call] = L.marker([s.lat, s.lon], { pane: "aprsPane", icon: aprsIcon(s), keyboard: false });
            m.bindPopup("", { maxWidth: 300 });
            m.bindTooltip("", { direction: "top", offset: [0, -8] });
            aprsLayer.addLayer(m);
          } else if (m.aprsSig !== sig) {
            m.setLatLng([s.lat, s.lon]);
            m.setIcon(aprsIcon(s));
          }
          m.aprsSig = sig;
          m.setZIndexOffset(s.emergency ? 1000 : 0);
          if (!m.isPopupOpen()) m.setPopupContent(aprsPopup(s));
          m.setTooltipContent(esc(s.call) + (s.symbol ? " · " + esc(s.symbol) : ""));
          m.aprsKind = s.kind;
          m.aprsAlarm = !!s.emergency;
          m.aprsRf = !!s.rf;
          m.aprsHeard = s.heard ? Date.parse(s.heard) : 0;
        });
        Object.keys(aprsMarkers).forEach(function (call) {
          if (!seen[call] && !aprsMarkers[call].isPopupOpen()) {
            aprsLayer.removeLayer(aprsMarkers[call]);
            delete aprsMarkers[call];
          }
        });
        applyAprsHidden();
        if (lastData) legend.update(lastData);
      })
      .catch(function () { /* next refresh tries again */ });
  }
  document.addEventListener("click", function (ev) {
    var a = ev.target.closest && ev.target.closest("[data-aprs-trail]");
    if (!a || !cfg.aprsStationUrl) return;
    ev.preventDefault();
    var call = a.getAttribute("data-aprs-trail");
    fetch(cfg.aprsStationUrl + encodeURIComponent(call) + "/", { headers: { Accept: "application/json" } })
      .then(function (r) { if (!r.ok) throw new Error("HTTP " + r.status); return r.json(); })
      .then(function (data) {
        aprsTrail.clearLayers();
        var pts = (data.track || []).map(function (p) { return [p[0], p[1]]; });
        if (pts.length < 2) { a.textContent = "No trail yet"; aprsTelemetry(a, data); return; }
        aprsTrail.addLayer(L.polyline(pts, { pane: "aprsPane", color: "#38bdf8", weight: 3, opacity: 0.85, dashArray: "6 4" })
          .bindTooltip(esc(call) + " trail: " + pts.length + " points since " + esc(dayHhmmz(data.track[0][2]))));
        a.textContent = "Trail shown";
        aprsTelemetry(a, data);
      })
      .catch(function () { a.textContent = "Trail unavailable"; });
  });
  // --- APRS weather (FR-178): CWOP and other APRS weather stations, latest reading each --------
  var aprsWxLayer = L.layerGroup(), aprsWxSeq = 0, aprsWxMarkers = {};
  var COMPASS = ["N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE", "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW"];
  function wxNum(v, digits) { return v === null || v === undefined ? null : Number(v).toFixed(digits || 0); }
  function aprsWxIcon(w) {
    var temp = wxNum(w.temp_f);
    // The arrow points where the wind blows to (APRS gives where it comes from).
    var wind = w.wind_mph ? '<span class="wx-arrow" style="transform:rotate(' + ((w.wind_dir || 0) + 180) + 'deg)">↑</span>' : "";
    return L.divIcon({
      className: "aprs-wx-icon" + (w.via_rf ? "" : " aprs-net"), iconSize: null, iconAnchor: [14, 10],
      html: '<span class="wx-temp">' + (temp === null ? "–" : esc(temp) + "°") + "</span>" + wind,
    });
  }
  function aprsWxPopup(w) {
    var rows = [];
    if (w.temp_f !== null && w.temp_f !== undefined) rows.push("Temperature " + esc(wxNum(w.temp_f)) + " °F");
    if (w.wind_mph !== null && w.wind_mph !== undefined) {
      rows.push("Wind " + (w.wind_mph ? (w.wind_dir !== null ? COMPASS[Math.round(w.wind_dir / 22.5) % 16] + " " : "") + esc(wxNum(w.wind_mph)) + " mph" : "calm") +
        (w.gust_mph ? ", gusts " + esc(wxNum(w.gust_mph)) + " mph" : ""));
    }
    if (w.humidity !== null && w.humidity !== undefined) rows.push("Humidity " + esc(w.humidity) + "%");
    if (w.pressure_mb) rows.push("Pressure " + esc(wxNum(w.pressure_mb, 1)) + " mb");
    var rain = [["rain_1h", "last hour"], ["rain_24h", "24 h"], ["rain_midnight", "since midnight"]].filter(function (r) {
      return w[r[0]] !== null && w[r[0]] !== undefined;
    }).map(function (r) { return esc(wxNum(w[r[0]], 2)) + '" ' + r[1]; });
    if (rain.length) rows.push("Rain " + rain.join(" · "));
    var chart = cfg.aprsWxHistoryUrl ? '<div class="wx-chart" data-wx-history="' + esc(w.callsign) + '"><a href="#">24-hour chart</a></div>' : "";
    return '<div class="aprs-pop"><div><b class="mono">' + esc(w.callsign) + "</b> · weather</div>" +
      rows.map(function (r) { return "<div>" + r + "</div>"; }).join("") + chart +
      '<div class="small">Reported ' + esc(dayHhmmz(w.heard_at)) + " · " + (w.via_rf ? "on RF" : "internet only") + "</div>" +
      '<div class="small muted">via APRS · <a href="https://aprs.fi/weather/a/' + encodeURIComponent(w.callsign) + '" target="_blank" rel="noopener">aprs.fi</a></div></div>';
  }
  function loadAprsWx() {
    if (!cfg.aprsWxUrl || !prefs.aprsWx) return;
    var seq = ++aprsWxSeq;
    var v = map.getBounds().pad(0.3);
    var box = [v.getWest(), v.getSouth(), v.getEast(), v.getNorth()].map(function (n, i) {
      var lim = i % 2 ? 90 : 180;
      return Math.max(-lim, Math.min(lim, n)).toFixed(2);
    }).join(",");
    fetch(cfg.aprsWxUrl + "?bbox=" + box, { headers: { Accept: "application/json" } })
      .then(function (r) { if (!r.ok) throw new Error("HTTP " + r.status); return r.json(); })
      .then(function (data) {
        if (seq !== aprsWxSeq) return;
        var seen = {};
        (data.weather || []).forEach(function (w) {
          seen[w.callsign] = true;
          var sig = [w.lat, w.lon, w.temp_f, w.wind_mph, w.wind_dir, w.via_rf].join("|");
          var m = aprsWxMarkers[w.callsign];
          if (!m) {
            m = aprsWxMarkers[w.callsign] = L.marker([w.lat, w.lon], { pane: "aprsWxPane", icon: aprsWxIcon(w), keyboard: false });
            m.bindPopup("", { maxWidth: 280 });
            aprsWxLayer.addLayer(m);
          } else if (m.wxSig !== sig) {
            m.setLatLng([w.lat, w.lon]);
            m.setIcon(aprsWxIcon(w));
          }
          m.wxSig = sig;
          if (!m.isPopupOpen()) m.setPopupContent(aprsWxPopup(w));
        });
        Object.keys(aprsWxMarkers).forEach(function (call) {
          if (!seen[call] && !aprsWxMarkers[call].isPopupOpen()) {
            aprsWxLayer.removeLayer(aprsWxMarkers[call]);
            delete aprsWxMarkers[call];
          }
        });
      })
      .catch(function () { /* next refresh tries again */ });
  }
  function wxSparkline(points, key, colour) {
    var vals = points.map(function (p) { return p[key]; }).filter(function (v) { return v !== null && v !== undefined; });
    if (vals.length < 2) return "";
    var lo = Math.min.apply(null, vals), hi = Math.max.apply(null, vals), span = (hi - lo) || 1, n = vals.length;
    var d = vals.map(function (v, i) { return (i ? "L" : "M") + (i * 200 / (n - 1)).toFixed(1) + "," + (36 - (v - lo) * 32 / span).toFixed(1); }).join(" ");
    return '<svg class="wx-spark" viewBox="0 0 200 40" width="200" height="40" role="img" aria-label="' + (key === "temp_f" ? "Temperature" : "Wind") +
      ', last 24 hours"><path d="' + d + '" fill="none" stroke="' + colour + '" stroke-width="1.5"/></svg><div class="small muted">' +
      (key === "temp_f" ? "Temperature " : "Wind ") + esc(lo.toFixed(0)) + " – " + esc(hi.toFixed(0)) + (key === "temp_f" ? " °F" : " mph") + "</div>";
  }
  document.addEventListener("click", function (ev) {
    var box = ev.target.closest && ev.target.closest("[data-wx-history]");
    if (!box || !cfg.aprsWxHistoryUrl) return;
    ev.preventDefault();
    var call = box.getAttribute("data-wx-history");
    box.innerHTML = '<span class="small muted">Loading…</span>';
    fetch(cfg.aprsWxHistoryUrl + encodeURIComponent(call) + "/", { headers: { Accept: "application/json" } })
      .then(function (r) { return r.json(); })
      .then(function (data) {
        var pts = data.history || [];
        var html = wxSparkline(pts, "temp_f", "#f97316") + wxSparkline(pts, "wind_mph", "#38bdf8");
        box.innerHTML = html || '<span class="small muted">Not enough history yet</span>';
      })
      .catch(function () { box.innerHTML = '<span class="small muted">History unavailable</span>'; });
  });
  // Telemetry (FR-178), decoded by the monitor, under the station's popup once Trail is asked for.
  function aprsTelemetry(link, data) {
    if (!data.telemetry || !data.telemetry.length || !link.parentNode) return;
    var div = document.createElement("div");
    div.className = "small aprs-telemetry";
    div.innerHTML = '<span class="muted">Telemetry ' + esc(dayHhmmz(data.telemetryAt)) + ":</span> " +
      data.telemetry.map(function (t) { return esc(t.name) + " " + esc(t.value) + (t.unit ? " " + esc(t.unit) : ""); }).join(" · ");
    link.parentNode.parentNode.appendChild(div);
  }
  // --- Amateur operators (FR-10): FCC licensees' mailing addresses (ULS), zoomed in only --------
  var ulsLayer = L.layerGroup(), ulsSeq = 0, ulsNote = "";
  // Single operators on a canvas: an administrator's "Show as" can bring tens of thousands.
  var ulsCanvas = L.canvas({ pane: "ulsPane", padding: 0.2 });
  // An administrator's "Show as" (owner request 2026-12-18): counties, ZIP codes or single
  // operators whatever the zoom; "" is Config's zoom rules.
  var ULS_VIEWS = [["", "Automatic (by zoom)"], ["county", "Counties"], ["zip", "ZIP codes"], ["points", "Single operators"]];
  function ulsView() {
    var v = cfg.ulsAdmin ? prefs.ulsView || "" : "";
    return ULS_VIEWS.some(function (x) { return x[0] === v; }) ? v : "";
  }
  var ULS_SHOWN = 20;
  function ulsPopup(g) {
    var ops = g.ops.slice(0, ULS_SHOWN).map(function (o) {
      var what = o.club ? "Club station" + (o.trustee ? ", trustee " + esc(o.trustee) : "") : esc(o.class || (o.service === "gmrs" ? "GMRS" : "Amateur"));
      return '<div class="uls-op"><div><b class="mono">' + esc(o.call) + "</b> · " + what + "</div>" +
        (o.name ? "<div>" + esc(o.name) + "</div>" : "") +
        (o.address ? '<div class="small">' + esc(o.address) +
          (o.maps ? ' · <a href="' + esc(o.maps) + '" target="_blank" rel="noopener">' + esc(o.maps_label || "Google Maps") + "</a>" : "") + "</div>" : "") +
        (o.po_box ? '<div class="small muted">PO box: never counted in warning areas</div>' : "") +
        '<div class="small muted">' + esc([o.city, o.state].filter(Boolean).join(", ")) +
        (o.expires ? " · expires " + esc(o.expires) : "") +
        ' · <a href="https://wireless2.fcc.gov/UlsApp/UlsSearch/license.jsp?licKey=' + encodeURIComponent(o.usi) +
        '" target="_blank" rel="noopener">FCC license</a></div></div>';
    }).join("");
    var more = g.ops.length > ULS_SHOWN ? '<div class="small muted">and ' + (g.ops.length - ULS_SHOWN) + " more here</div>" : "";
    return '<div class="aprs-pop uls-pop">' + (g.approx ? '<div class="small muted">Approximate: ZIP code centre</div>' : "") +
      ops + more + '<div class="small muted">FCC mailing address' + (g.ops.length > 1 ? "es" : "") + " (public ULS data)" +
      (g.fix ? ' · <a href="' + esc(g.fix) + '" target="_blank" rel="noopener">Correct location</a>' : "") + "</div>" +
      (g.credit === "geoapify" ? '<div class="small muted">Location: <a href="https://www.geoapify.com/" target="_blank" rel="noopener">Powered by Geoapify</a> · © OpenStreetMap contributors</div>' : "") + "</div>";
  }
  function showUlsNote(text) {
    ulsNote = text || "";
    document.querySelectorAll("[data-uls-note]").forEach(function (el) {
      el.textContent = prefs.uls ? ulsNote : "";
      el.hidden = !prefs.uls || !ulsNote;
    });
  }
  // Shaded counties / ZIP codes (owner request 2026-12-17): darker for more operators, on a
  // log scale so a big city doesn't wash out the rest.
  function drawUlsAreas(data, wanted) {
    var gmrs = wanted.length === 1 && wanted[0] === "gmrs";
    var colour = gmrs ? "#14b8a6" : "#f59e0b";
    var top = Math.log(Math.max(2, data.max || 2));
    data.areas.forEach(function (a) {
      var share = Math.log(1 + a.n) / top;
      L.geoJSON(a.geometry, {
        pane: "ulsPane",
        style: { color: colour, weight: 0.8, opacity: 0.7, fillColor: colour, fillOpacity: 0.1 + 0.55 * Math.min(1, share) },
      }).bindTooltip(esc(a.name) + ": " + a.n.toLocaleString() + " operator" + (a.n === 1 ? "" : "s"), { sticky: true })
        .on("click", function (ev) {
          var b = ev.target.getBounds();
          if (b.isValid()) map.fitBounds(b, { maxZoom: Math.max(map.getZoom() + 1, (cfg.ulsMarkerZoom || 10)) });
        })
        .addTo(ulsLayer);
    });
  }
  function loadUls() {
    if (!cfg.ulsUrl || !prefs.uls) { showUlsNote(""); return; }
    var seq = ++ulsSeq;
    // Config's zoom (0: any zoom; zoomed out, operators come grouped into count bubbles).
    var view = ulsView();
    if (!view && cfg.ulsMinZoom && map.getZoom() < cfg.ulsMinZoom) {
      ulsLayer.clearLayers();
      showUlsNote("Zoom in to see them");
      return;
    }
    var hide = prefs.ulsHide || {};
    var wanted = (cfg.ulsServices || []).map(function (x) { return x[0]; }).filter(function (k) { return !hide[k]; });
    if (cfg.ulsServices && cfg.ulsServices.length && !wanted.length) { ulsLayer.clearLayers(); showUlsNote(""); return; }
    var v = map.getBounds().pad(0.2);
    var box = [v.getWest(), v.getSouth(), v.getEast(), v.getNorth()].map(function (n, i) {
      var lim = i % 2 ? 90 : 180;
      return Math.max(-lim, Math.min(lim, n)).toFixed(3);
    }).join(",");
    fetch(cfg.ulsUrl + "?bbox=" + box + "&z=" + map.getZoom() + (wanted.length ? "&svc=" + encodeURIComponent(wanted.join(",")) : "") +
      (view ? "&view=" + view : ""),
      { headers: { Accept: "application/json" } })
      .then(function (r) { if (!r.ok) throw new Error("HTTP " + r.status); return r.json(); })
      .then(function (data) {
        if (seq !== ulsSeq) return;
        ulsLayer.clearLayers();
        var count = (data.groups || []).reduce(function (n, g) { return n + g.ops.length; }, 0);
        showUlsNote(data.noAreas ? "The county and ZIP code boundaries aren't loaded (Config → FCC ULS Data)" :
          data.forced ? (data.level === "county" ? "Counties" : "ZIP codes") + " shaded by operators, at every zoom (Show as)" :
          view === "points" ? (data.truncated ? "Showing the first " + data.limit.toLocaleString() + " here: zoom in for the rest" :
            count.toLocaleString() + " operator" + (count === 1 ? "" : "s") + " here") :
          data.zoomIn ? "Zoom in to see them" : data.clusters ? "Grouped into counts: zoom in (or click one) for single operators" :
          data.areas ? (data.level === "county" ? "Counties shaded by operators: zoom in (or click one) for ZIP codes" :
            "ZIP codes shaded by operators: zoom in (or click one) for single operators") :
          data.truncated ? "Showing the first 3,000 here: zoom in for the rest" : "");
        if (data.areas) drawUlsAreas(data, wanted);
        (data.clusters || []).forEach(function (c) {
          var size = c.n >= 10000 ? 46 : c.n >= 1000 ? 40 : c.n >= 100 ? 34 : 28;
          var label = c.n >= 10000 ? Math.round(c.n / 1000) + "k" : c.n >= 1000 ? (c.n / 1000).toFixed(1) + "k" : String(c.n);
          L.marker([c.lat, c.lon], {
            pane: "ulsPane", keyboard: false,
            icon: L.divIcon({ className: "uls-cluster" + (c.gmrs ? " uls-cluster-gmrs" : ""), iconSize: [size, size], html: "<span>" + label + "</span>" }),
          }).bindTooltip(c.n.toLocaleString() + " operator" + (c.n === 1 ? "" : "s") + " · click to zoom in", { direction: "top" })
            .on("click", function () { map.setView([c.lat, c.lon], Math.min(map.getZoom() + 2, 18)); })
            .addTo(ulsLayer);
        });
        (data.groups || []).forEach(function (all) {
          // The Amateur / GMRS filters under the layer (when both are kept).
          var g = Object.assign({}, all, { ops: all.ops.filter(function (o) { return !hide[o.service]; }) });
          if (!g.ops.length) return;
          var gmrs = g.ops.every(function (o) { return o.service === "gmrs"; });
          var many = g.ops.length > 1;
          L.circleMarker([g.lat, g.lon], {
            pane: "ulsPane", renderer: ulsCanvas, radius: many ? 7 : 5, weight: many ? 2 : 1.5,
            color: gmrs ? "#14b8a6" : "#f59e0b", fillColor: g.approx ? (gmrs ? "#134e4a" : "#78350f") : (gmrs ? "#5eead4" : "#fbbf24"),
            fillOpacity: g.approx ? 0.35 : 0.8,
            dashArray: g.approx ? "3 3" : null,
          }).bindPopup(ulsPopup(g), { maxWidth: 300 })
            .bindTooltip(esc(g.ops[0].call) + (many ? " +" + (g.ops.length - 1) : ""), { direction: "top", offset: [0, -4] })
            .addTo(ulsLayer);
        });
      })
      .catch(function () { /* next move tries again */ });
  }
  // --- People positions (owner request 2026-12-18): where people probably are ---------------
  // One position per person by the server's rules (apps.whereabouts): the newest APRS,
  // Spotter Network or app position, else Home (if they allow it), else their FCC address.
  var peopleLayer = L.layerGroup(), peopleSeq = 0;
  var peopleCanvas = L.canvas({ pane: "peoplePane", padding: 0.2 });
  var PEOPLE_COLORS = { aprs: "#60a5fa", sn: "#c084fc", app: "#4ade80", home: "#e5e7eb", zip: "#9ca3af", uls: "#f59e0b", ulszip: "#b45309", place: "#86efac" };
  var PEOPLE_FALLBACK = { home: 1, zip: 1, uls: 1, ulszip: 1 }, PEOPLE_LIST_MAX = 60;
  function peopleShow() {
    var v = prefs.peopleShow || "everyone";
    return (cfg.peopleShows || []).some(function (x) { return x[0] === v; }) ? v : "everyone";
  }
  function showPeopleNote(text) {
    document.querySelectorAll("[data-people-note]").forEach(function (el) {
      el.textContent = prefs.people ? text || "" : "";
      el.hidden = !prefs.people || !text;
    });
  }
  function peopleLine(p) {
    var calls = [p.amateur, p.gmrs].filter(Boolean);
    var src = (cfg.peopleSources || {})[p.source] || p.source;
    var who = p.url ? '<a href="' + esc(p.url) + '">' + esc(p.name || calls[0] || "Unknown") + "</a>" : esc(p.name || calls[0] || "Unknown");
    return "<div><b>" + who + "</b>" + (calls.length ? " " + calls.map(function (c) { return csSpan(c); }).join(" · ") : "") + "</div>" +
      '<div class="small"><span class="age-dot" style="background:' + (PEOPLE_COLORS[p.source] || "#e5e7eb") + '"></span> ' + esc(src) +
      (p.at ? ", " + esc(dayHhmmz(p.at)) : "") + "</div>";
  }
  function peoplePopup(group) {
    // Everyone at one spot (a household, or many licensees at one ZIP code centre).
    var shown = group.slice(0, PEOPLE_LIST_MAX);
    var head = group.length > 1 ? '<div><b>' + group.length.toLocaleString() + " people here</b></div>" : "";
    return '<div class="aprs-pop uls-pop">' + head +
      (group.length > 1 ? '<div class="people-list" style="max-height:16rem;overflow:auto">' : "") +
      shown.map(peopleLine).join(group.length > 1 ? '<hr style="border:0;border-top:1px solid rgba(128,128,128,.3);margin:.3rem 0">' : "") +
      (group.length > 1 ? "</div>" : "") +
      (group.length > shown.length ? '<div class="small muted">and ' + (group.length - shown.length).toLocaleString() + " more</div>" : "") +
      '<div class="small muted">Where they probably are: some of this is guesswork.</div></div>';
  }
  function loadPeople() {
    if (!cfg.peopleUrl || !prefs.people) { showPeopleNote(""); return; }
    var seq = ++peopleSeq;
    var v = map.getBounds().pad(0.2);
    var box = [v.getWest(), v.getSouth(), v.getEast(), v.getNorth()].map(function (n, i) {
      var lim = i % 2 ? 90 : 180;
      return Math.max(-lim, Math.min(lim, n)).toFixed(3);
    }).join(",");
    fetch(cfg.peopleUrl + "?bbox=" + box + "&show=" + peopleShow(), { headers: { Accept: "application/json" } })
      .then(function (r) { if (!r.ok) throw new Error("HTTP " + r.status); return r.json(); })
      .then(function (data) {
        if (seq !== peopleSeq) return;
        peopleLayer.clearLayers();
        var people = data.people || [];
        // One marker per spot; current positions first in each list, and drawn on top.
        var spots = {}, order = [];
        people.forEach(function (p) {
          var k = p.lat + "," + p.lon;
          if (!spots[k]) { spots[k] = []; order.push(k); }
          spots[k].push(p);
        });
        var groups = order.map(function (k) {
          var g = spots[k];
          g.sort(function (a, b) { return (PEOPLE_FALLBACK[a.source] ? 1 : 0) - (PEOPLE_FALLBACK[b.source] ? 1 : 0); });
          return g;
        });
        groups.sort(function (a, b) { return (PEOPLE_FALLBACK[b[0].source] ? 1 : 0) - (PEOPLE_FALLBACK[a[0].source] ? 1 : 0); });
        groups.forEach(function (g) {
          var p = g[0], fallback = !!PEOPLE_FALLBACK[p.source];
          var many = g.length > 1;
          L.circleMarker([p.lat, p.lon], {
            pane: "peoplePane", renderer: peopleCanvas,
            radius: (fallback ? 4 : 6) + (many ? Math.min(6, Math.round(Math.log(g.length) * 1.5)) : 0),
            weight: fallback ? 1 : 2,
            color: fallback ? "#111827" : "#0b0f17", fillColor: PEOPLE_COLORS[p.source] || "#e5e7eb",
            fillOpacity: p.source === "uls" || p.source === "ulszip" ? 0.55 : 0.9,
          }).bindPopup(function () { return peoplePopup(g); }, { maxWidth: 320 })
            .bindTooltip(many ? esc(g.length.toLocaleString() + " people") : esc(p.amateur || p.gmrs || p.name || "?"), { direction: "top", offset: [0, -4] })
            .addTo(peopleLayer);
        });
        var current = people.filter(function (p) { return !PEOPLE_FALLBACK[p.source]; }).length;
        var minutes = peopleShow() === "recent" ? (cfg.peopleRecent || 1440) : (cfg.peopleWindow || 120);
        var span = minutes >= 120 && minutes % 60 === 0 ? minutes / 60 + " h" : minutes + " min";
        showPeopleNote(current.toLocaleString() + " with a current position (last " + span + ") · " +
          people.length.toLocaleString() + " shown" + (data.note ? " · " + data.note : ""));
      })
      .catch(function () { /* next move tries again */ });
  }
  // --- APRS power and coverage (FR-179): possible outages, never confirmed ---------------------
  var aprsPowerLayer = L.layerGroup(), aprsPowerSeq = 0;
  var POWER_ICONS = { on_battery: "🔋", low_voltage: "🪫", silent: "⏸", igate_silent: "📡" };
  var POWER_TEXT = {
    on_battery: "Possibly on battery", low_voltage: "Low voltage", silent: "Went silent",
    igate_silent: "iGate went silent (possible lost coverage)",
  };
  function powerPopup(s) {
    var d = s.detail || {}, rows = [];
    var when = s.kind === "silent" || s.kind === "igate_silent" ? " at " : " since ";
    rows.push("<b>" + esc(POWER_TEXT[s.kind] || s.kind) + "</b>" + (s.since ? when + esc(dayHhmmz(s.since)) : ""));
    if (s.kind === "low_voltage") {
      rows.push(esc(d.voltage) + " V (usually " + esc(d.normal) + " V)");
      if (d.trend && d.trend.length > 1) rows.push('<span class="muted">Recent: ' + d.trend.map(function (t) { return esc(t[1]); }).join(" → ") + " V</span>");
    }
    if (s.kind === "on_battery" && d.said) rows.push("Reported: " + esc(d.said));
    if (s.kind === "silent" && d.usual_interval_s) rows.push("Usually heard every " + esc(Math.max(1, Math.round(d.usual_interval_s / 60))) + " min" + (d.station_kind ? " · " + esc(d.station_kind) : ""));
    if (s.kind === "igate_silent") rows.push(esc(d.rf_stations) + " RF stations it passed on in the last day" + (d.examples && d.examples.length ? ': <span class="mono">' + d.examples.map(esc).join(", ") + "</span>" : ""));
    return '<div class="aprs-pop"><div><b class="mono">' + esc(s.callsign) + "</b></div>" +
      rows.map(function (r) { return "<div>" + r + "</div>"; }).join("") +
      '<div class="small muted">Possible, not confirmed · via APRS</div></div>';
  }
  function loadAprsPower() {
    if (!cfg.aprsPowerUrl || !prefs.aprsPower) return;
    var seq = ++aprsPowerSeq;
    fetch(cfg.aprsPowerUrl, { headers: { Accept: "application/json" } })
      .then(function (r) { if (!r.ok) throw new Error("HTTP " + r.status); return r.json(); })
      .then(function (data) {
        if (seq !== aprsPowerSeq) return;
        aprsPowerLayer.clearLayers();
        (data.signals || []).forEach(function (s) {
          if (s.kind === "feed_problem") return;  // our feed, not an outage (Status says so)
          if (s.kind === "outage") {
            var d = s.detail || {};
            if (s.area) {
              L.geoJSON(s.area, { pane: "aprsPowerPane", style: { color: "#f59e0b", weight: 2, dashArray: "5 4", fillColor: "#f59e0b", fillOpacity: 0.15 } })
                .bindPopup('<div class="aprs-pop"><div><b>Possible power outage</b>' + (s.since ? " since " + esc(dayHhmmz(s.since)) : "") + "</div>" +
                  "<div>" + esc((d.silent || []).length) + " APRS stations went silent: <span class=\"mono\">" + (d.silent || []).map(esc).join(", ") + "</span></div>" +
                  "<div>" + esc(d.heard_pct) + "% of usual stations heard in the last 30 min (" + esc(d.heard) + " of " + esc(d.usual) + ")</div>" +
                  '<div class="small muted">Possible, not confirmed · via APRS</div></div>')
                .addTo(aprsPowerLayer);
            }
            return;
          }
          if (s.lat === null || s.lat === undefined) return;
          var label = s.kind === "silent" && s.since ? "silent " + window.sssTime.hm(s.since) : "";
          L.marker([s.lat, s.lon], {
            pane: "aprsPowerPane", keyboard: false,
            icon: L.divIcon({ className: "aprs-power-icon aprs-power-" + esc(s.kind), iconSize: null, iconAnchor: [10, 10],
              html: '<span class="pw-glyph">' + (POWER_ICONS[s.kind] || "!") + "</span>" + (label ? '<span class="pw-label">' + esc(label) + "</span>" : "") }),
          }).bindPopup(powerPopup(s), { maxWidth: 300 }).addTo(aprsPowerLayer);
        });
      })
      .catch(function () { /* next refresh tries again */ });
  }
  function loadMds() {
    if (!cfg.spcUrl || !prefs.mds) return;
    var seq = ++mdSeq;
    fetch(cfg.spcUrl + "?view=md", { headers: { Accept: "application/json" } })
      .then(function (r) { if (!r.ok) throw new Error("HTTP " + r.status); return r.json(); })
      .then(function (data) {
        if (seq !== mdSeq) return;
        mds.clearLayers();
        mds.addData(data);
        if (lastData) legend.update(lastData);
      })
      .catch(function () { /* next refresh tries again */ });
  }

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
          (p.past ? '<div class="small pb-note">▶ Playback: in effect at ' + esc(dayHhmmz(p.past)) + '</div>' +
            (cfg.alertDetailUrl ? '<div class="popup-actions"><button type="button" class="btn small" data-report-detail="' +
              esc(cfg.alertDetailUrl.replace("/0/", "/" + encodeURIComponent(p.id) + "/")) + '">Full text…</button></div>' : '') :
          p.wide ? '<div class="small muted">Outside your CWAs: shown for context, not posted to Slack</div>' :
            '<div class="popup-actions"><a class="btn small primary" href="' + esc(p.reportUrl) + '">📝 Report what you see</a>' +
            (cfg.alertDetailUrl ? ' <button type="button" class="btn small" data-report-detail="' +
              esc(cfg.alertDetailUrl.replace("/0/", "/" + encodeURIComponent(p.id) + "/")) + '">Full text…</button>' : '') +
            '</div>') +
        '</div>',
        { maxWidth: 300 }
      );
    },
  });

  // A spotter report's icon (Config → Report icons): its emoji or picture on a white disc,
  // ringed in the hazard colour.
  function iconInner(ic) {
    return ic.img ? '<img src="' + esc(ic.img) + '" alt="">' : "<span>" + esc(ic.emoji || "") + "</span>";
  }
  function reportIcon(p, extra) {
    return L.divIcon({
      className: "report-icon" + (extra || ""), iconSize: [26, 26],
      html: '<b style="border-color:' + esc(p.color) + '">' + iconInner(p.icon) + "</b>" + csBadge(p.cs),
    });
  }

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
      if (f.properties.icon) {
        return L.marker(latlng, { pane: "reportPane", icon: reportIcon(f.properties, f.properties.test ? " report-test" : "") });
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
          (p.place ? '<div class="small">' + esc(p.place) + (p.approximate ? ' <span class="muted">(approx. location)</span>' : '') + '</div>' : '') +
          (p.kind !== "lsr" && p.source ? '<div class="small muted">' + esc(p.source) + '</div>' : '') +
          '<div class="small mono">' + esc(dayHhmmz(p.observed)) + (p.callsign && !p.reporter ? ' · ' + csSpan(p.callsign, "") : '') + '</div>' +
          reporterHtml(p.reporter) +
          (p.kind === "lsr"
            ? '<div class="small"><span class="chip nws-chip">NWS Local Storm Report</span>' + (p.source ? ' <span class="muted">' + esc(p.source) + '</span>' : '') + '</div>' +
              googleMapsLink(f)
            : (p.trained ? '<div class="small trained-badge">🎓 Trained spotter</div>' : '') +
              (p.test ? '<div class="small warn-text">TEST report (not real)</div>'
                : p.relayed ? '<div class="small"><span class="chip relayed-chip">✓ Relayed to NWS by net control</span></div>'
                : '<div class="small muted">Spotter report, not an official NWS report</div>')) +
          detailButton(p) +
        '</div>',
        { maxWidth: 280 }
      );
    },
  });

  // Repeaters (FR-11): a small tower glyph; popup with frequency, offset and tone.
  var repeaters = L.geoJSON(null, {
    pointToLayer: function (f, latlng) {
      return L.marker(latlng, {
        pane: "repeaterPane",
        icon: L.divIcon({ className: "repeater-icon", iconSize: [16, 16], html: "<span>R</span>" }),
      });
    },
    onEachFeature: function (f, layer) {
      var p = f.properties;
      layer.bindTooltip(esc(p.callsign) + " " + esc(p.frequency), { direction: "top" });
      layer.bindPopup(
        '<div class="map-popup"><b class="mono">' + esc(p.callsign) + '</b> repeater' +
          '<div class="small mono">' + esc(p.summary) + '</div>' +
          (p.place ? '<div class="small">' + esc(p.place) + '</div>' : '') +
          (p.organization ? '<div class="small muted">' + esc(p.organization) + '</div>' : '') +
          (p.last_used ? '<div class="small">Last used ' + esc(dayHhmmz(p.last_used)) +
            (p.last_used_via ? ' <span class="muted">(' + esc(p.last_used_via) + ')</span>' : '') + '</div>' : '') +
        '</div>', { maxWidth: 260 });
    },
  });

  // The viewer's own Home / Work (profile → My places): private, only in their own page.
  var myPlaces = L.geoJSON(cfg.myPlaces || null, {
    pointToLayer: function (f, latlng) {
      return L.marker(latlng, {
        pane: "myPlacePane", keyboard: false,
        icon: L.divIcon({ className: "place-icon", iconSize: [26, 26], html: "<span>" + esc(f.properties.icon) + "</span>" }),
      });
    },
    onEachFeature: function (f, layer) {
      var p = f.properties;
      layer.bindTooltip(esc(p.label), { direction: "top" });
      layer.bindPopup('<div class="map-popup"><b>' + esc(p.icon) + " " + esc(p.label) + "</b>" +
        (p.address ? '<div class="small">' + esc(p.address) + "</div>" : "") +
        '<div class="small muted">Only you see this. ' +
        (cfg.myPlacesUrl ? '<a href="' + esc(cfg.myPlacesUrl) + '">Change</a>' : "") + "</div></div>");
    },
  });
  var hasPlaces = !!(cfg.myPlaces && cfg.myPlaces.features && cfg.myPlaces.features.length);

  // Net control page only: the net's queue (circles) and stations (squares).
  var STATE_TEXT = { "new": "NEW", relayed: "RELAYED TO NWS", not_relayed: "NOT RELAYED", rejected: "REJECTED" };
  var netReports = L.geoJSON(null, {
    pointToLayer: function (f, latlng) {
      var p = f.properties, done = p.state === "relayed" || p.state === "not_relayed";
      if (p.icon) {
        return L.marker(latlng, { pane: "netReportPane",
          icon: reportIcon(p, " report-state-" + esc(p.state || "") + (done ? " report-done" : "")) });
      }
      return L.circleMarker(latlng, {
        pane: "netReportPane", radius: 8, weight: p.state === "new" ? 3 : 2,
        color: p.state === "new" ? "#f0a830" : p.state === "relayed" ? "#4ade80" : "#0b0f17",
        fillColor: p.color, fillOpacity: done ? 0.55 : 0.95,
      });
    },
    onEachFeature: function (f, layer) {
      var p = f.properties;
      reportLayers[p.id] = layer;
      layer.bindTooltip((p.test ? "TEST " : "") + esc(p.label) + (p.magnitude ? " " + esc(p.magnitude) : "") +
        " · " + (STATE_TEXT[p.state] || ""), { direction: "top" });
      layer.bindPopup(
        '<div class="map-popup"><b>' + esc(p.label) + (p.magnitude ? ' ' + esc(p.magnitude) : '') + '</b>' +
          (p.place ? '<div class="small">' + esc(p.place) + (p.approximate ? ' <span class="muted">(approx. location)</span>' : '') + '</div>' : '') +
          '<div class="small mono">' + esc(dayHhmmz(p.observed)) + (p.callsign && !p.reporter ? ' · ' + csSpan(p.callsign, "") : '') + '</div>' +
          reporterHtml(p.reporter) +
          '<div class="small"><span class="chip">' + esc(STATE_TEXT[p.state] || "") + '</span></div>' +
          detailButton(p) +
        '</div>', { maxWidth: 280 });
    },
  });
  var STATUS_COLOR = { mobile: "#7cc4fa", fixed: "#e5e7eb", standby: "#f0a830", portable: "#c4a5fa", short: "#86efac" };
  var stations = L.geoJSON(null, {
    pointToLayer: function (f, latlng) {
      var p = f.properties;
      return L.marker(latlng, {
        pane: "stationPane",
        // The person's profile photo, when they share it with this viewer, ringed in the
        // station's status colour; otherwise the status square.
        icon: p.photo ? L.divIcon({
          className: "station-icon station-photo" + (p.age ? " live-age age-ring-" + p.age : ""), iconSize: [30, 30],
          html: '<span style="border-color:' + (STATUS_COLOR[p.status] || "#e5e7eb") + '"><img src="' + esc(p.photo) + '" alt=""></span>' + csBadge(p.cs),
        }) : L.divIcon({
          className: "station-icon" + (p.age ? " live-age age-ring-" + p.age : ""), iconSize: [14, 14],
          html: '<span style="background:' + (STATUS_COLOR[p.status] || "#e5e7eb") + '"></span>' + csBadge(p.cs),
        }),
      });
    },
    onEachFeature: function (f, layer) {
      var p = f.properties;
      var kind = p.kind || p.status;
      layer.bindTooltip(esc(p.callsign) + " · " + esc(kind), { direction: "top", permanent: false });
      layer.bindPopup('<div class="map-popup"><b>' + csSpan(p.callsign) + '</b> <span class="chip">' + esc(kind) + '</span>' +
        (p.place ? '<div class="small">' + esc(p.place) + (p.located === "geocoded" ? ' <span class="muted">(approx.)</span>' : '') + '</div>' : '') +
        (p.self ? '<div class="small">Status: <b>' + esc(p.self) + '</b></div>' : '') +
        (p.enRoute ? '<div class="small">→ On the way to <b>' + esc(p.enRoute) + '</b>' + (p.eta ? ', ETA ' + esc(hhmmz(p.eta)) : '') + '</div>' : '') +
        (p.located === "live" ? '<div class="small muted"><span class="age-dot age-' + esc(p.age) + '"></span> Live tracking, ' + esc(hhmmz(p.locatedAt)) +
            (p.accuracy ? ' (±' + esc(p.accuracy) + ' m)' : '') + (p.via === "aprs" ? ' · via APRS' : p.tracking ? '' : ' · tracking stopped') + '</div>'
          : p.located === "static" ? '<div class="small muted"><span class="age-dot age-static"></span> At their saved ' + esc(p.self) + ' place</div>'
          : p.located === "pinned" ? '<div class="small muted">Pinned on the map</div>' : p.located === "previous" ? '<div class="small muted">Last known location</div>' : '') +
        '<div class="small mono">in since ' + esc(hhmmz(p.since)) + '</div>' +
        (p.trailUrl ? '<div class="small"><a href="' + esc(p.trailUrl + (cfg.net && cfg.net.id ? "?net=" + cfg.net.id : "")) +
          '" data-trail-toggle data-trail-name="' + esc(p.callsign) + '" data-trail-label="Show trail|Hide trail">Show trail</a></div>' : '') + '</div>');
    },
  });

  // Net log notes net control put on the map (owner request 2026-12-10).
  var noteLayers = {};
  // Net control page only: the net's key points (FR-17): ICS posts, staging areas and other
  // sites, a badge in the type's colour (an area: its outline, with the badge in the middle).
  var KP_PANE = "keyPointPane";
  var keyPoints = L.geoJSON(null, {
    pane: KP_PANE,
    style: function (f) {
      return { color: f.properties.color, weight: 2.5, dashArray: "6 4", fillColor: f.properties.color, fillOpacity: 0.12 };
    },
    pointToLayer: function (f, latlng) { return kpBadge(f, latlng); },
    onEachFeature: function (f, layer) {
      var p = f.properties;
      layer.bindTooltip(esc(p.kindLabel) + ": " + esc(p.name), { direction: "top" });
      layer.bindPopup('<div class="map-popup"><b>' + esc(p.name) + '</b><div class="small">' + esc(p.kindLabel) + "</div>" +
        (p.address ? '<div class="small">' + esc(p.address) + "</div>" : "") +
        (p.notes ? "<div>" + esc(p.notes) + "</div>" : "") +
        '<div class="small mono">Set ' + esc(dayHhmmz(p.set)) + "</div></div>", { maxWidth: 280 });
      if (f.geometry.type === "Polygon") {
        layer.once("add", function () {
          var badge = kpBadge(f, layer.getBounds().getCenter());
          badge.bindPopup(layer.getPopup());
          keyPoints.addLayer(badge);
        });
      }
    },
  });
  function kpBadge(f, latlng) {
    var p = f.properties;
    return L.marker(latlng, {
      pane: KP_PANE, keyboard: false, title: p.name,
      icon: L.divIcon({ className: "kp-icon", iconSize: [34, 22], iconAnchor: [17, 11],
        html: '<span style="background:' + esc(p.color) + '">' + esc(p.badge) + "</span>" }),
    });
  }

  var netNotes = L.geoJSON(null, {
    pointToLayer: function (f, latlng) {
      return L.marker(latlng, {
        pane: "netNotePane",
        icon: L.divIcon({ className: "note-icon" + (f.properties.kind === "traffic" ? " note-traffic" : ""), iconSize: [20, 20], html: "<span>✎</span>" }),
      });
    },
    onEachFeature: function (f, layer) {
      var p = f.properties;
      noteLayers[p.id] = layer;
      var who = (p.callsign ? esc(p.callsign) : "") + (p.to ? " → " + esc(p.to) : "");
      layer.bindTooltip((p.kind === "traffic" ? "Traffic" : "Note") + (who ? " · " + who : "") + " · " + esc(hhmmz(p.at)), { direction: "top" });
      layer.bindPopup('<div class="map-popup"><b>' + (p.kind === "traffic" ? "Traffic" : "Net log note") + '</b>' +
        (who ? ' <span class="mono">' + who + '</span>' : '') +
        '<div>' + esc(p.text) + '</div>' +
        (p.place ? '<div class="small">' + esc(p.place) + '</div>' : '') +
        '<div class="small mono">' + esc(hhmmz(p.at)) + '</div></div>', { maxWidth: 280 });
    },
  });

  function applyLayers() {
    var pairs = [[alerts, prefs.alerts], [reports, prefs.reports], [cwas, prefs.cwas], [gridLayer, prefs.grid], [radar, prefs.radar && !pb], [repeaters, prefs.repeaters]];
    if (cfg.spcUrl) pairs.push([spc, prefs.spc], [mds, prefs.mds]);
    if (cfg.outlooksUrl) pairs.push([outlooks, prefs.outlooks]);
    if (cfg.gaugesUrl) pairs.push([gaugeLayer, prefs.gauges]);
    if (cfg.obsUrl) pairs.push([obsLayer, prefs.obs]);
    if (cfg.nwrUrl) pairs.push([nwrLayer, prefs.nwr]);
    if (cfg.aprsUrl) pairs.push([aprsLayer, prefs.aprs]);
    if (cfg.aprsWxUrl) pairs.push([aprsWxLayer, prefs.aprsWx]);
    if (cfg.aprsPowerUrl) pairs.push([aprsPowerLayer, prefs.aprsPower]);
    if (cfg.ulsUrl) pairs.push([ulsLayer, prefs.uls]);
    if (cfg.peopleUrl) pairs.push([peopleLayer, prefs.people]);
    if (netMode) pairs.push([netReports, prefs.netReports], [stations, prefs.stations], [netNotes, prefs.netNotes], [keyPoints, prefs.netKeyPoints]);
    if (hasPlaces) pairs.push([myPlaces, prefs.myPlaces]);
    pairs.forEach(function (pair) {
      if (pair[1] && !map.hasLayer(pair[0])) {
        pair[0].addTo(map);
        if (pair[0] === radar) loadRadar();
        if (pair[0] === gridLayer) drawGrid();
        if (pair[0] === spc) loadSpc();
        if (pair[0] === mds) loadMds();
        if (pair[0] === outlooks) loadOutlooks();
        if (pair[0] === gaugeLayer) loadGauges();
        if (pair[0] === obsLayer) loadObs();
        if (pair[0] === nwrLayer) loadNwr();
        if (pair[0] === aprsLayer) loadAprs();
        if (pair[0] === aprsWxLayer) loadAprsWx();
        if (pair[0] === aprsPowerLayer) loadAprsPower();
        if (pair[0] === ulsLayer) loadUls();
        if (pair[0] === peopleLayer) loadPeople();
      }
      if (!pair[1] && map.hasLayer(pair[0])) map.removeLayer(pair[0]);
    });
    if (cfg.ulsUrl && !prefs.uls) showUlsNote("");
    if (cfg.peopleUrl && !prefs.people) showPeopleNote("");
    if (!prefs.radar) { radarSeq++; setCaption(""); }
    if (lastData) legend.update(lastData);
  }

  // --- Drawing order (owner request 2026-12-07) ----------------------------------------
  // Top of the list draws on top. The site order (Config → Map → Map layers, cfg.layerOrder) is
  // the default; a viewer's own (prefs.layerOrder) wins for the layers it places, and a
  // layer it doesn't place goes where the site order has it. "pf:*" = every placefile not
  // placed on its own.
  var ORDER_LABELS = {
    myPlaces: "My places", netKeyPoints: "Net key points", netNotes: "Net log notes", stations: "Net stations", aprs: "APRS stations", aprsWx: "APRS weather", aprsPower: "APRS power and coverage", uls: "Radio operators (FCC)", people: "People positions", netReports: "The net's reports",
    reports: "Storm reports", repeaters: "Repeaters", outlooks: "Outlooks (HWO / AHD)", gauges: "River gauges", obs: "Surface observations", alerts: "Alerts",
    mds: "SPC mesoscale discussions", spc: "SPC outlook", nwr: "NOAA Weather Radio coverage", radar: "Radar", cwas: "NWS office areas",
    grid: "Maidenhead grid squares", districts: "Coordination districts",
  };
  var DEFAULT_ORDER = ["myPlaces", "pl:*", "netKeyPoints", "netNotes", "stations", "people", "aprs", "aprsWx", "aprsPower", "netReports", "reports", "repeaters", "uls", "outlooks", "gauges", "obs", "pf:*",
    "alerts", "mds", "spc", "nwr", "radar", "grid", "cwas", "districts"];
  var pfCatalog = cfg.placefiles || [];
  function availableKey(k) {
    if (k.indexOf("pf:") === 0) return pfCatalog.some(function (p) { return "pf:" + p.id === k; });
    if (k.indexOf("pl:") === 0) return plCatalog.some(function (p) { return "pl:" + p.id === k; });
    if (k === "myPlaces") return hasPlaces;
    if (k === "stations" || k === "netReports" || k === "netNotes" || k === "netKeyPoints") return netMode;
    if (k === "spc" || k === "mds") return !!cfg.spcUrl;
    if (k === "nwr") return !!cfg.nwrUrl;
    if (k === "districts") return !!(cfg.districts && cfg.districts.length);
    if (k === "aprs") return !!cfg.aprsUrl;
    if (k === "aprsWx") return !!cfg.aprsWxUrl;
    if (k === "aprsPower") return !!cfg.aprsPowerUrl;
    if (k === "uls") return !!cfg.ulsUrl;
    if (k === "people") return !!cfg.peopleUrl;
    return !!LAYER_PANES[k];
  }
  function siteOrder() {
    var base = (cfg.layerOrder && cfg.layerOrder.length) ? cfg.layerOrder : DEFAULT_ORDER;
    var placed = {};
    base.forEach(function (k) { placed[k] = true; });
    var out = [];
    base.forEach(function (k) {
      if (k === "pf:*") {
        pfCatalog.forEach(function (p) { if (!placed["pf:" + p.id]) out.push("pf:" + p.id); });
      } else if (k === "pl:*") {
        plCatalog.forEach(function (p) { if (!placed["pl:" + p.id]) out.push("pl:" + p.id); });
      } else out.push(k);
    });
    plCatalog.forEach(function (p) { if (out.indexOf("pl:" + p.id) < 0) out.unshift("pl:" + p.id); });
    // A placefile the site order doesn't mention, with no "pf:*" either: on top.
    pfCatalog.forEach(function (p) { if (out.indexOf("pf:" + p.id) < 0) out.unshift("pf:" + p.id); });
    return out.filter(availableKey);
  }
  function layerOrder() {
    var site = siteOrder();
    var mine = Array.isArray(prefs.layerOrder) ? prefs.layerOrder : null;
    if (!mine) return site;
    var out = [];
    mine.forEach(function (k) { if (availableKey(k) && out.indexOf(k) < 0) out.push(k); });
    // A layer the viewer hasn't placed: after the nearest one above it in the site order
    // that they have, else before the nearest one below it.
    site.forEach(function (k, i) {
      if (out.indexOf(k) >= 0) return;
      var at = -1, j;
      for (j = i - 1; j >= 0 && at < 0; j--) if (out.indexOf(site[j]) >= 0) at = out.indexOf(site[j]) + 1;
      for (j = i + 1; j < site.length && at < 0; j++) if (out.indexOf(site[j]) >= 0) at = out.indexOf(site[j]);
      out.splice(at < 0 ? out.length : at, 0, k);
    });
    return out;
  }
  function paneOf(k) {
    if (k.indexOf("pf:") === 0) return placefiles ? placefiles.paneName(k.slice(3)) : null;
    if (k.indexOf("pl:") === 0) return placeLists ? placeLists.paneName(k.slice(3)) : null;
    return LAYER_PANES[k];
  }
  function applyOrder() {
    var order = layerOrder(), n = order.length;
    // Top layer 640 down to 340: under tooltips (650) and popups (700).
    order.forEach(function (k, i) {
      var name = paneOf(k), pane = name && map.getPane(name);
      if (pane) pane.style.zIndex = String(640 - Math.round(i * 300 / Math.max(1, n - 1)));
    });
    Object.keys(LAYER_PANES).forEach(function (k) {
      var pane = map.getPane(LAYER_PANES[k]);
      if (pane && !pane.style.zIndex) pane.style.zIndex = "400";  // not on this map
    });
  }
  function orderLabel(k) {
    if (k.indexOf("pf:") === 0) {
      var p = pfCatalog.filter(function (x) { return "pf:" + x.id === k; })[0];
      return p ? "📌 " + p.name + (p.mine ? " (mine)" : "") : k;
    }
    if (k.indexOf("pl:") === 0) {
      var q = plCatalog.filter(function (x) { return "pl:" + x.id === k; })[0];
      return q ? "📍 " + q.name + (q.mine ? " (mine)" : "") : k;
    }
    return ORDER_LABELS[k] || k;
  }
  function orderHtml() {
    return '<details class="layer-order"><summary>Drawing order</summary>' +
      '<div class="small muted">Top draws on top.</div><ol class="order-list">' +
      layerOrder().map(function (k) {
        return '<li data-key="' + esc(k) + '"><span class="order-name">' + esc(orderLabel(k)) + "</span>" +
          '<span class="order-buttons"><button type="button" class="btn small" data-order-move="-1" aria-label="Move up">▲</button>' +
          '<button type="button" class="btn small" data-order-move="1" aria-label="Move down">▼</button></span></li>';
      }).join("") + "</ol>" +
      '<button type="button" class="btn small" data-order-reset' + (Array.isArray(prefs.layerOrder) ? "" : " hidden") +
      ">Reset to site order</button></details>";
  }
  function moveLayer(li, dir) {
    var other = dir < 0 ? li.previousElementSibling : li.nextElementSibling;
    if (!other) return;
    if (dir < 0) li.parentNode.insertBefore(li, other); else li.parentNode.insertBefore(other, li);
    prefs.layerOrder = Array.prototype.map.call(li.parentNode.children, function (x) { return x.getAttribute("data-key"); });
    savePrefs();
    applyOrder();
    var reset = li.closest(".layer-order").querySelector("[data-order-reset]");
    if (reset) reset.hidden = false;
  }

  // --- Controls -----------------------------------------------------------------------
  // The Layers tool. On the home page and net control it lives in its own panel in the right
  // column ([data-layers-slot]; minimize / restore like the other panels), so it never sits
  // over the radar caption or legend (owner request 2026-12-16). Without a slot it's a
  // collapsed button on the map (glowing briefly on load) whose list scrolls inside the map.
  var controlBox = null;
  var layersSlot = document.querySelector("[data-layers-slot]");
  function fitControls() {
    if (!controlBox || layersSlot) return;
    var body = controlBox.querySelector(".layers-body");
    if (body) body.style.maxHeight = Math.max(120, el.clientHeight - 110) + "px";
  }
  var Controls = L.Control.extend({
    options: { position: "topright" },
    onAdd: function () { return buildControls(L.DomUtil.create("div", "map-control")); },
  });
  function buildControls(div) {
    function check(key, label) {
      return '<label><input type="checkbox" data-pref="' + key + '"' + (prefs[key] ? " checked" : "") + "> " + label + "</label>";
    }
    function select(key, values, fmt) {
      return '<select data-pref="' + key + '">' + values.map(function (v) {
        return '<option value="' + v + '"' + (prefs[key] === v ? " selected" : "") + ">" + fmt(v) + "</option>";
      }).join("") + "</select>";
    }
    function choose(key, pairs) {
      return '<select data-pref="' + key + '" data-text>' + pairs.map(function (p) {
        return '<option value="' + esc(p[0]) + '"' + (prefs[key] === p[0] ? " selected" : "") + ">" + esc(p[1]) + "</option>";
      }).join("") + "</select>";
    }
    div.innerHTML = (layersSlot ? '<div class="layers-body">' :
      '<details class="layers"><summary class="layers-toggle" title="Map layers, radar and display">' +
        '<span class="layers-icon" aria-hidden="true">☰</span> Layers</summary><div class="layers-body">') +
      '<label>Map ' + choose("theme", [["dark", "Dark"], ["light", "Light"]]) + "</label>" +
      (basemaps.length > 1 ? '<label>Base ' + choose("basemap", basemaps.map(function (b) { return [b.key, b.label]; })) + "</label>" : "") +
      check("alerts", "Alerts") +
      '<div class="layer-filter" data-alert-sigs>' + ALERT_SIGS.map(function (s) {
        return '<label><input type="checkbox" data-alert-sig="' + s[0] + '"' + (prefs.alertSigOff[s[0]] ? "" : " checked") + "> " + s[1] + "</label>";
      }).join("") + "</div>" +
      check("reports", netMode ? "All storm reports" : "Storm reports") +
      check("cwas", "NWS office areas (CWA)") + check("grid", "Maidenhead grid squares") + check("repeaters", "Repeaters") +
      (cfg.ulsUrl ? check("uls", cfg.ulsLabel || "Amateur operators (FCC)") +
        ((cfg.ulsServices || []).length > 1 ? '<div class="layer-filter" data-uls-filters>' + cfg.ulsServices.map(function (s) {
          return '<label><input type="checkbox" data-uls-service="' + esc(s[0]) + '"' + ((prefs.ulsHide || {})[s[0]] ? "" : " checked") + "> " + esc(s[1]) + "</label>";
        }).join("") + "</div>" : "") +
        (cfg.ulsAdmin ? '<div class="layer-filter" data-uls-view-box><label>Show as <select data-uls-view>' + ULS_VIEWS.map(function (v) {
          return '<option value="' + v[0] + '"' + (v[0] === ulsView() ? " selected" : "") + ">" + v[1] + "</option>";
        }).join("") + '</select></label> <span class="small muted">(admin)</span></div>' : "") +
        '<div class="layer-filter small muted" data-uls-note></div>' : "") +
      (cfg.peopleUrl ? check("people", "People positions (best known)") +
        '<div class="layer-filter" data-people-box><label>Show <select data-people-show>' + (cfg.peopleShows || []).map(function (s) {
          return '<option value="' + esc(s[0]) + '"' + (s[0] === peopleShow() ? " selected" : "") + ">" + esc(s[1]) + "</option>";
        }).join("") + '</select></label><div class="small muted">Blue APRS · purple Spotter Network · green app · white Home · amber FCC address</div></div>' +
        '<div class="layer-filter small muted" data-people-note></div>' : "") +
      (cfg.outlooksUrl ? check("outlooks", "Outlooks (HWO / flood AHD)") : "") +
      (cfg.gaugesUrl ? check("gauges", "River gauges") : "") +
      (cfg.obsUrl ? check("obs", "Surface observations") : "") +
      (cfg.nwrUrl ? check("nwr", "NOAA Weather Radio coverage") : "") +
      (cfg.aprsUrl ? check("aprs", "APRS stations") +
        '<div class="layer-filter" data-aprs-filters><label>Heard within <select data-aprs-age>' + APRS_AGES.map(function (a) {
          return '<option value="' + a[0] + '"' + (prefs.aprsAge === a[0] ? " selected" : "") + ">" + a[1] + "</option>";
        }).join("") + '</select></label><label><input type="checkbox" data-aprs-rf' + (prefs.aprsRfOnly ? " checked" : "") +
        "> Heard on RF only</label></div>" +
        '<div class="layer-filter small muted" data-aprs-note hidden></div>' : "") +
      (cfg.aprsWxUrl ? check("aprsWx", "APRS weather (CWOP)") : "") +
      (cfg.aprsPowerUrl ? check("aprsPower", "APRS power and coverage (possible outages)") : "") +
      (hasPlaces ? check("myPlaces", "My places (Home / Work)") :
        cfg.myPlacesUrl ? '<div class="small"><a href="' + esc(cfg.myPlacesUrl) + '">Add Home / Work</a></div>' : "") +
      (cfg.spcUrl ?
        check("spc", "SPC outlook") +
        '<label class="spc-opts">' + choose("spcView", spcViews) + "</label>" +
        check("mds", "SPC mesoscale discussions") : "") +
      check("radar", "Radar") +
      '<div class="radar-opts">' +
        '<label>' + choose("radarProduct", cfg.radarProducts.map(function (p) { return [p.id, p.label]; })) + "</label>" +
        '<label class="radar-source">Source ' + choose("radarSource", radarSources) + "</label>" +
        (radarPal ? '<label class="radar-source" data-radar-colours>Colours <select data-radar-palette aria-label="Radar colours"></select></label>' : "") +
        '<div class="radar-site">Site <b data-site-label>' + siteName(shownSite()) + '</b> ' +
          '<span class="small muted" data-site-mode></span> ' +
          '<button type="button" class="btn small" data-action="pick-site">Pick on map</button> ' +
          '<button type="button" class="btn small" data-action="auto-site" title="Choose the radar automatically again">Automatic</button></div>' +
        '<label class="radar-opacity">Opacity <input type="range" min="10" max="100" step="5" data-radar-opacity aria-label="Radar opacity">' +
          ' <span class="mono" data-radar-opacity-label></span></label>' +
      "</div>" +
      (placeLists ? placeLists.controlsHtml() : "") +
      districtControlsHtml() +
      (placefiles ? placefiles.controlsHtml() : "") +
      orderHtml() +
      (netMode ? "" : '<div class="small muted">Which reports: Filter on Recent reports</div>') +
      '<label>Refresh ' + select("refresh", cfg.refreshSeconds, function (s) { return s < 60 ? s + " s" : s / 60 + " min"; }) + "</label>" +
      (layersSlot ? "</div>" : "</div></details>");
    if (!layersSlot) {
      // Point it out once on load.
      div.classList.add("layers-flash");
      setTimeout(function () { div.classList.remove("layers-flash"); }, 1600);
      div.querySelector("details").addEventListener("toggle", fitControls);
    }
    L.DomEvent.disableClickPropagation(div);
    L.DomEvent.disableScrollPropagation(div);
    controlBox = div;
    fitControls();
    // Radar opacity: redraw live while dragging, save when let go.
    div.addEventListener("input", function (ev) {
      if (!ev.target.hasAttribute("data-radar-opacity")) return;
      prefs.radarOpacity = parseInt(ev.target.value, 10) / 100;
      radar.eachLayer(function (l) { l.setOpacity(prefs.radarOpacity); });
      syncControls();
    });
    div.addEventListener("change", function (ev) {
      if (placefiles && placefiles.handle(ev.target)) return;
      if (placeLists && placeLists.handle(ev.target)) return;
      if (ev.target.hasAttribute("data-district")) {
        prefs.districts = Object.assign({}, prefs.districts || {});
        prefs.districts[ev.target.getAttribute("data-district")] = ev.target.checked;
        savePrefs(); applyDistricts(); return;
      }
      if (ev.target.hasAttribute("data-district-level")) {
        prefs.districtLevels = Object.assign({}, prefs.districtLevels || {});
        prefs.districtLevels[ev.target.getAttribute("data-district-level")] = ev.target.checked;
        savePrefs(); applyDistricts(); return;
      }
      if (ev.target.hasAttribute("data-radar-opacity")) { savePrefs(); return; }
      if (ev.target.hasAttribute("data-alert-sig")) {
        prefs.alertSigOff = Object.assign({}, prefs.alertSigOff);
        var sig = ev.target.getAttribute("data-alert-sig");
        if (ev.target.checked) delete prefs.alertSigOff[sig]; else prefs.alertSigOff[sig] = 1;
        savePrefs(); if (lastData) render(lastData); return;
      }
      if (ev.target.hasAttribute("data-people-show")) {
        prefs.peopleShow = ev.target.value;
        savePrefs(); loadPeople(); return;
      }
      if (ev.target.hasAttribute("data-uls-view")) {
        prefs.ulsView = ev.target.value;
        savePrefs(); loadUls(); return;
      }
      if (ev.target.hasAttribute("data-uls-service")) {
        prefs.ulsHide = Object.assign({}, prefs.ulsHide);
        var svc = ev.target.getAttribute("data-uls-service");
        if (ev.target.checked) delete prefs.ulsHide[svc]; else prefs.ulsHide[svc] = 1;
        savePrefs(); loadUls(); return;
      }
      if (ev.target.hasAttribute("data-aprs-age") || ev.target.hasAttribute("data-aprs-rf")) {
        var box = ev.target.closest("[data-aprs-filters]");
        prefs.aprsAge = parseInt(box.querySelector("[data-aprs-age]").value, 10) || 0;
        prefs.aprsRfOnly = box.querySelector("[data-aprs-rf]").checked;
        savePrefs(); applyAprsHidden(); if (lastData) legend.update(lastData); return;
      }
      if (ev.target.hasAttribute("data-radar-palette")) {
        var moment = paletteMoment();
        prefs.radarPalettes = Object.assign({}, prefs.radarPalettes || {});
        prefs.radarPalettes[moment] = ev.target.value;
        savePrefs(); radarSig = ""; loadRadar(); return;
      }
      var key = ev.target.getAttribute("data-pref");
      if (!key) return;
      if (ev.target.type === "checkbox") {
        prefs[key] = ev.target.checked;
        applyLayers();
      } else if (ev.target.hasAttribute("data-text")) {
        prefs[key] = ev.target.value;
        if (key === "theme" || key === "basemap") setBase();
        if (key === "radarProduct" || key === "radarSource") {
          prefs.radar = true; applyLayers(); radarSig = ""; loadRadar();
        }
        if (key === "spcView") {
          var was = prefs.spc;
          prefs.spc = true; applyLayers();
          if (was) loadSpc();
        }
      } else {
        prefs[key] = parseInt(ev.target.value, 10);
        if (key === "refresh") schedule();
      }
      savePrefs();
      syncControls();
    });
    div.addEventListener("click", function (ev) {
      var mv = ev.target.closest("[data-order-move]");
      if (mv) { moveLayer(mv.closest("li"), +mv.getAttribute("data-order-move")); mv.focus(); return; }
      var rs = ev.target.closest("[data-order-reset]");
      if (rs) {
        delete prefs.layerOrder;
        savePrefs();
        applyOrder();
        rs.closest(".layer-order").outerHTML = orderHtml().replace("<details", "<details open");
        return;
      }
      if (ev.target.closest("[data-action=pick-site]")) startPick();
      if (ev.target.closest("[data-action=auto-site]")) {
        prefs.radarSiteMode = "auto"; savePrefs(); radarSig = ""; syncControls(); loadRadar();
      }
    });
    return div;
  }
  if (layersSlot) {
    var side = document.createElement("div");
    side.className = "map-control layers-side";
    layersSlot.appendChild(buildControls(side));
  } else {
    new Controls().addTo(map);
  }

  // --- You and distances (FR-85/86/87) -------------------------------------------------
  // Your status (top right of the page, left of your name; on the map if there's no slot)
  // and, once you're placed, how far things are: in map popups, the alerts and recent
  // reports lists, and the net's queue and roster.
  if (me) {
    var wire = function (div) {
      div.addEventListener("change", function (ev) { me.handle(ev.target); me.syncControls(div); });
      div.addEventListener("click", function (ev) {
        var b = ev.target.closest("[data-me-track], [data-me-track-here], [data-me-depart], [data-me-arrive]");
        if (b) { me.handle(b); me.syncControls(div); }
      });
      me.onChange(function () { me.syncControls(div); });
      me.syncControls(div);
    };
    var slot = document.querySelector("[data-me-slot]");
    if (slot) {
      var labels = {};
      (cfg.me.statuses || []).forEach(function (s) { labels[s[0]] = s[1]; });
      slot.innerHTML = '<details class="usermenu me-menu"><summary title="My status and live tracking">' +
        '<span class="me-led" data-me-led></span><span data-me-label></span></summary>' +
        '<div class="menu me-box"></div></details>';
      var menu = slot.querySelector(".me-box"), details = slot.querySelector("details");
      menu.innerHTML = me.controlsHtml();
      var summary = function () {
        var led = slot.querySelector("[data-me-led]");
        var st = me.status();
        led.className = "me-led" + (st === "home" || st === "work" ? " on age-static"
          : me.tracking() ? " on age-" + (me.age() || "green") : "");
        slot.querySelector("[data-me-label]").textContent =
          (labels[me.status()] || "Offline") + (me.tracking() ? " · tracking" : "");
      };
      wire(menu);
      me.onChange(summary);
      summary();
      setInterval(summary, 30000);
      document.addEventListener("click", function (ev) {
        if (details.open && !details.contains(ev.target)) details.open = false;
      });
    } else {
      var MeControl = L.Control.extend({
        options: { position: "topleft" },
        onAdd: function () {
          var div = L.DomUtil.create("div", "map-control me-box");
          div.innerHTML = me.controlsHtml();
          L.DomEvent.disableClickPropagation(div);
          L.DomEvent.disableScrollPropagation(div);
          wire(div);
          return div;
        },
      });
      new MeControl().addTo(map);
    }
    me.onChange(annotateDistances);
    map.on("popupopen", function (ev) {
      var src = ev.popup._source, box = ev.popup.getElement();
      if (!src || !box || !me.here()) return;
      var content = box.querySelector(".leaflet-popup-content");
      if (!content || content.querySelector(".popup-dist")) return;
      var text = me.describe(src);
      if (!text || text === "Here") return;
      var div = document.createElement("div");
      div.className = "small popup-dist";
      div.textContent = "📏 " + (text === "You're inside" ? "You're inside this" : text + " of you");
      (content.querySelector(".map-popup") || content).appendChild(div);
    });
  }
  function targetFor(node) {
    var a = node.closest("[data-alert-id]");
    if (a) return alertLayers[a.getAttribute("data-alert-id")] || null;
    var p = node.closest("[data-lat]");
    if (p) return L.latLng(parseFloat(p.getAttribute("data-lat")), parseFloat(p.getAttribute("data-lon")));
    var r = node.closest("[data-report-id]");
    if (r && reportLayers[r.getAttribute("data-report-id")]) return reportLayers[r.getAttribute("data-report-id")];
    return null;
  }
  function annotateDistances() {
    if (!me) return;
    var here = me.here();
    document.querySelectorAll("[data-dist]").forEach(function (slot) {
      var t = here ? targetFor(slot) : null;
      var text = t ? me.describe(t) : "";
      slot.textContent = text ? " · " + (text === "You're inside" ? "📍 you're inside" : text) : "";
      var row = slot.closest("[data-lat], [data-report-id], [data-alert-id]");
      var metres = t ? me.metresTo(t) : null;
      if (row) row.setAttribute("data-dist-m", metres === null ? "" : String(metres));
    });
    sortNearest();
  }
  // Recent reports: "Nearest first" (kept with the display settings).
  function sortNearest() {
    var box = document.querySelector("[data-nearest]"), list = document.getElementById("recent-list");
    if (!box || !list) return;
    box.closest("label").hidden = !(me && me.here());
    box.checked = !!prefs.nearestFirst;
    var rows = Array.prototype.slice.call(list.querySelectorAll(".recent-report"));
    if (!rows.length) return;
    rows.forEach(function (r, i) { if (!r.hasAttribute("data-order")) r.setAttribute("data-order", i); });
    var near = prefs.nearestFirst && me && me.here();
    rows.sort(function (a, b) {
      if (near) {
        var da = parseFloat(a.getAttribute("data-dist-m")), db = parseFloat(b.getAttribute("data-dist-m"));
        da = isNaN(da) ? Infinity : da; db = isNaN(db) ? Infinity : db;
        if (da !== db) return da - db;
      }
      return a.getAttribute("data-order") - b.getAttribute("data-order");
    });
    rows.forEach(function (r) { list.appendChild(r); });
  }
  document.addEventListener("change", function (ev) {
    if (!ev.target.matches || !ev.target.matches("[data-nearest]")) return;
    prefs.nearestFirst = ev.target.checked; savePrefs(); sortNearest();
  });
  document.body.addEventListener("htmx:afterSwap", function () { annotateDistances(); markTrails(); });

  // --- Trails on the map (owner request 2026-12-08) -----------------------------------
  // A "trail" link (the net roster, a station's popup, or Show my trail in My status)
  // draws that person's location history on this map and hides it again; the server
  // decides who may see whose (apps.accounts.trail). Ctrl/⌘-click still opens the page.
  map.createPane("trailPane").style.zIndex = 590;
  var trails = {}, trailColours = ["#f472b6", "#a78bfa", "#fbbf24", "#34d399", "#fb923c", "#22d3ee"], trailN = 0;
  function trailKey(href) { return (href || "").split("?")[0]; }
  function trailFetchUrl(href) {
    var url = href + (href.indexOf("?") < 0 ? "?" : "&") + "format=json";
    return /[?&](net|hours)=/.test(href) ? url + (/[?&]hours=/.test(href) ? "" : "&hours=all") : url + "&hours=24";
  }
  function drawTrail(t, data, first) {
    t.layer.clearLayers();
    var pts = data.points || [];
    if (!pts.length) {
      if (first) L.popup().setLatLng(map.getCenter()).setContent("No recorded positions for " + esc(t.name) + " in this time.").openOn(map);
      return;
    }
    var latlngs = pts.map(function (p) { return [p.lat, p.lon]; });
    L.polyline(latlngs, { pane: "trailPane", color: t.colour, weight: 3, opacity: 0.85, interactive: false }).addTo(t.layer);
    pts.forEach(function (p, i) {
      var last = i === pts.length - 1;
      L.circleMarker([p.lat, p.lon], {
        pane: "trailPane", radius: last ? 6 : 3, color: last ? "#0b0f17" : t.colour, weight: last ? 2 : 1,
        fillColor: t.colour, fillOpacity: 0.9,
      }).bindTooltip(esc(t.name) + " · " + esc(window.sssTime.dayHm(p.at)) + (p.status ? " · " + esc(p.status.replace("_", " ")) : "") +
        (p.acc ? " · ±" + esc(p.acc) + " m" : "") + (p.ncs ? " · pinned by net control" : "") + (p.aprs ? " · via APRS" : ""), { direction: "top" }).addTo(t.layer);
    });
    if (first) {
      var b = L.latLngBounds(latlngs);
      if (!map.getBounds().contains(b)) map.fitBounds(b.extend(map.getBounds()).pad(0.05), { maxZoom: 14 });
    }
  }
  function loadTrail(key, first) {
    var t = trails[key];
    if (!t) return;
    fetch(trailFetchUrl(t.href), { credentials: "same-origin", headers: { Accept: "application/json" } })
      .then(function (r) { return r.json().then(function (d) { return { ok: r.ok, d: d }; }); })
      .then(function (res) {
        if (!trails[key]) return;
        if (!res.ok) { toggleTrail(t.href); L.popup().setLatLng(map.getCenter()).setContent(esc(res.d.error || "Can't show that trail.")).openOn(map); return; }
        drawTrail(t, res.d, first);
      })
      .catch(function () { /* the next refresh tries again */ });
  }
  function toggleTrail(href, name) {
    var key = trailKey(href);
    if (trails[key]) {
      clearInterval(trails[key].timer);
      map.removeLayer(trails[key].layer);
      delete trails[key];
    } else {
      trails[key] = { href: href, name: name || "Trail", colour: trailColours[trailN++ % trailColours.length], layer: L.layerGroup().addTo(map) };
      trails[key].timer = setInterval(function () { loadTrail(key, false); }, 60000);
      loadTrail(key, true);
    }
    markTrails();
  }
  function markTrails() {
    document.querySelectorAll("[data-trail-toggle]").forEach(function (el) {
      var t = trails[trailKey(el.getAttribute("href"))], on = !!t;
      el.classList.toggle("trail-on", on);
      el.setAttribute("aria-pressed", on ? "true" : "false");
      el.style.setProperty("--trail-colour", on ? t.colour : "");
      var labels = (el.getAttribute("data-trail-label") || "").split("|");
      if (labels.length === 2) el.textContent = on ? labels[1] : labels[0];
    });
  }
  document.addEventListener("click", function (ev) {
    var a = ev.target.closest("[data-trail-toggle]");
    if (!a || ev.ctrlKey || ev.metaKey || ev.shiftKey || ev.altKey || ev.button) return;
    ev.preventDefault();
    toggleTrail(a.getAttribute("href"), a.getAttribute("data-trail-name"));
  });
  map.on("popupopen", markTrails);
  window.sssTrails = { mark: markTrails };

  var legend = L.control({ position: "bottomleft" });
  legend.onAdd = function () {
    this._div = L.DomUtil.create("div", "map-legend");
    L.DomEvent.disableClickPropagation(this._div);
    return this._div;
  };
  // Each row is a button: click a type to hide it on the map, click again to show it.
  function row(key, swatch, label) {
    var off = !!prefs.hidden[key];
    return '<button type="button" class="legend-row' + (off ? " off" : "") + '" data-legend-key="' + esc(key) +
      '" aria-pressed="' + (off ? "false" : "true") + '" title="' + (off ? "Show " : "Hide ") + esc(label) + '">' +
      swatch + '<span class="legend-label">' + esc(label) + "</span></button>";
  }
  // The legend lists only what's in the visible part of the map (owner request 2026-12-06).
  function fbounds(f) {
    if (f._bb) return f._bb;
    var minx = 180, miny = 90, maxx = -180, maxy = -90;
    (function walk(c) {
      if (typeof c[0] === "number") {
        if (c[0] < minx) minx = c[0]; if (c[0] > maxx) maxx = c[0];
        if (c[1] < miny) miny = c[1]; if (c[1] > maxy) maxy = c[1];
      } else c.forEach(walk);
    })(f.geometry.coordinates);
    f._bb = L.latLngBounds([miny, minx], [maxy, maxx]);
    return f._bb;
  }
  function inView(f) { return f.geometry && map.getBounds().intersects(fbounds(f)); }
  function allAlerts(data) {
    return data.alerts.features.concat(data.wideAlerts ? data.wideAlerts.features : []);
  }
  legend.update = function (data) {
    var seen = {}, rows = [];
    allAlerts(data).filter(inView).filter(sigShown).forEach(function (f) {
      var p = f.properties, key = keyOf(f);
      if (seen[key]) return;
      seen[key] = 1;
      rows.push({ order: p.priority, html: row(key, '<span class="sw sw-area" style="border-color:' + esc(p.color) + ";background:" + esc(p.color) + '66"' + (p.dashed ? ' data-dashed' : '') + "></span>", p.event) });
    });
    rows.sort(function (a, b) { return a.order - b.order; });
    var hazards = [], lsrs = [];
    data.reports.features.filter(inView).forEach(function (f) {
      var p = f.properties, lsr = p.kind === "lsr", key = keyOf(f);
      if (seen[key]) return;
      seen[key] = 1;
      (lsr ? lsrs : hazards).push(row(key, lsr || !p.icon
        ? '<span class="sw ' + (lsr ? "sw-diamond" : "sw-dot") + '" style="background:' + esc(p.color) + '"></span>'
        : '<span class="sw sw-icon" style="border-color:' + esc(p.color) + '">' + iconInner(p.icon) + "</span>",
        lsr ? p.label : p.icon ? p.icon.label : p.group || p.label));
    });
    var html = rows.map(function (r) { return r.html; }).join("");
    if (hazards.length) html += '<div class="legend-sub">Spotter reports</div>' + hazards.join("");
    if (lsrs.length) html += '<div class="legend-sub">NWS storm reports (LSR)</div>' + lsrs.join("");
    if (map.hasLayer(spc) && spcData) {
      var cats = {}, spcRows = [];
      spc.eachLayer(function (l) {
        var p = l.feature.properties;
        if (cats[p.name] || !map.getBounds().intersects(l.getBounds())) return;
        cats[p.name] = 1;
        spcRows.push({ rank: (p.hatched ? 1000 : 0) + p.rank, html: '<div class="legend-static"><span class="sw sw-area" style="border-color:' +
          esc(p.hatched ? "#f8fafc" : p.stroke) + ";background:" + (p.hatched ? "transparent" : esc(p.fill) + "99") + '"' +
          (p.hatched ? " data-dashed" : "") + '></span><span class="legend-label">' + esc(p.name) + "</span></div>" });
      });
      spcRows.sort(function (a, b) { return a.rank - b.rank; });
      html += '<div class="legend-sub">SPC ' + esc(spcData.label) + "</div>" +
        (spcRows.length ? spcRows.map(function (r) { return r.html; }).join("") : '<div class="legend-static small muted">Nothing in view</div>');
    }
    if (map.hasLayer(mds)) {
      var anyMd = false;
      mds.eachLayer(function (l) { if (map.getBounds().intersects(l.getBounds())) anyMd = true; });
      if (anyMd) html += '<div class="legend-static"><span class="sw sw-area" style="border-color:#60a5fa;background:#60a5fa22" data-dashed></span><span class="legend-label">SPC mesoscale discussion</span></div>';
    }
    if (map.hasLayer(nwrLayer) && nwrLevels) {
      var nwrSeen = {};
      nwrLayer.eachLayer(function (g) {
        if (!g.eachLayer) return;
        g.eachLayer(function (l) { if (map.getBounds().intersects(l.getBounds())) nwrSeen[l.feature.properties.level] = 1; });
      });
      var nwrRows = nwrLevels.filter(function (lv) { return nwrSeen[lv.key]; }).map(function (lv) {
        return '<div class="legend-static"><span class="sw sw-area" style="border-color:' + esc(lv.color) + ";background:" + esc(lv.color) + '33"></span><span class="legend-label">' + esc(lv.label) + "</span></div>";
      });
      if (nwrRows.length) html += '<div class="legend-sub">NOAA Weather Radio</div>' + nwrRows.join("");
    }
    if (map.hasLayer(aprsLayer)) {
      // Every station in view, shown or hidden, so a hidden kind keeps its row to show again.
      var aprsSeenKinds = {}, aprsAlarm = false;
      Object.keys(aprsMarkers).forEach(function (call) {
        var l = aprsMarkers[call];
        if (l.aprsKind && aprsPasses(l) && map.getBounds().contains(l.getLatLng())) {
          aprsSeenKinds[l.aprsKind] = APRS_GLYPHS[l.aprsKind] || "•";
          if (l.aprsAlarm) aprsAlarm = true;
        }
      });
      var aprsRows = Object.keys(APRS_KINDS).filter(function (k) { return aprsSeenKinds[k]; }).map(function (k) {
        seen["aprs:" + k] = 1;
        return row("aprs:" + k, '<span class="sw">' + aprsSeenKinds[k] + "</span>", APRS_KINDS[k]);
      });
      if (aprsAlarm) aprsRows.unshift('<div class="legend-static"><span class="sw aprs-alarm">⚠</span><span class="legend-label">Mic-E emergency / priority</span></div>');
      if (aprsRows.length) html += '<div class="legend-sub">APRS (via APRS-IS)</div>' + aprsRows.join("");
    }
    var hidden = Object.keys(prefs.hidden).filter(function (k) { return seen[k]; }).length;
    if (hidden) html += '<button type="button" class="linkish small legend-all" data-legend-all>Show all (' + hidden + " hidden)</button>";
    var d = this._div.querySelector("details");
    var wasOpen = d ? d.open : !narrow;
    this._div.innerHTML = html ? '<details' + (wasOpen ? " open" : "") + '><summary>Legend</summary>' +
      '<div class="legend-hint small muted">Click a type to hide or show it</div><div class="legend-rows">' + html + "</div></details>" : "";
    this._div.hidden = !html;
  };
  legend.onAdd = (function (orig) {
    return function () {
      var div = orig.call(this);
      div.addEventListener("click", function (ev) {
        var b = ev.target.closest("[data-legend-key]");
        if (b) {
          var key = b.getAttribute("data-legend-key");
          if (prefs.hidden[key]) delete prefs.hidden[key]; else prefs.hidden[key] = 1;
        } else if (ev.target.closest("[data-legend-all]")) {
          prefs.hidden = {};
        } else return;
        savePrefs();
        applyAprsHidden();
        if (lastData) render(lastData);
      });
      return div;
    };
  })(legend.onAdd);
  legend.addTo(map);

  // --- Data ---------------------------------------------------------------------------
  var fitted = false, timer = null, inflight = false;

  var lastData = null;
  function keyOf(f) {
    var p = f.properties;
    if (p.event !== undefined) return "a:" + p.event;  // alerts carry the event name; reports don't
    if (p.kind === "lsr") return "l:" + p.label;
    return p.icon ? "i:" + p.icon.key : "r:" + p.hazard;  // the legend has a row per icon
  }
  function shown(f) { return !prefs.hidden[keyOf(f)]; }

  // An alert or report popup left open stays open when the data is redrawn (a refresh, or
  // the wider alerts re-fetched after the map moves to a clicked item).
  var openItem = null, redrawing = false;
  map.on("popupopen", function (ev) {
    var f = ev.popup._source && ev.popup._source.feature;
    openItem = f && f.properties && f.properties.id !== undefined
      ? { id: String(f.properties.id), alert: !!alertLayers[f.properties.id] && alertLayers[f.properties.id] === ev.popup._source }
      : null;
  });
  map.on("popupclose", function () { if (!redrawing) openItem = null; });
  function reopen() {
    if (!openItem) return;
    var layer = openItem.alert ? alertLayers[openItem.id] : reportLayers[openItem.id];
    if (layer && !layer.isPopupOpen()) layer.openPopup();
  }

  function render(data) {
    lastData = data;
    redrawing = true;
    alertLayers = {}; reportLayers = {};
    alerts.clearLayers(); reports.clearLayers(); cwas.clearLayers(); repeaters.clearLayers();
    // Highest priority last, so it draws on top. Types hidden in the legend are left out.
    var af = allAlerts(data).filter(shown).filter(sigShown).sort(function (a, b) { return b.properties.priority - a.properties.priority; });
    alerts.addData({ type: "FeatureCollection", features: af });
    reports.addData({ type: "FeatureCollection", features: data.reports.features.filter(shown) });
    cwas.addData(data.cwas);
    if (data.repeaters) repeaters.addData(data.repeaters);
    netReports.eachLayer(function (l) { reportLayers[l.feature.properties.id] = l; });
    redrawing = false;
    reopen();
    legend.update(data);
    if (!fitted) {
      fitted = true;
      var b = cwas.getBounds();
      if (b.isValid()) map.fitBounds(b, { padding: [10, 10] });
    }
    showLinked();
    var n = data.alerts.features.length, r = data.reports.features.length;
    var w = data.wideAlerts ? data.wideAlerts.features.length : 0;
    annotateDistances();
    statusBase = n + " alert" + (n === 1 ? "" : "s") + (w ? " (+" + w + " beyond your CWAs in view)" : "") +
      " · " + r + " report" + (r === 1 ? "" : "s") +
      " · updated " + window.sssTime.hms(data.generated);
    countdown();
  }

  // Countdown to the next refresh (alerts, reports and radar all update together).
  var statusBase = "", nextAt = 0;
  function countdown() {
    var left = nextAt ? (nextAt - Date.now()) / 1000 : 0;
    var txt = nextAt && !pb ? "next in " + window.sssTime.left(left) : "";
    if (statusBase) statusEl.textContent = statusBase + (txt ? " · " + txt : "");
    var r = el.querySelector("[data-radar-next]");
    if (r) {
      // The scan's age, red once it's over 5 minutes: the radar isn't keeping up.
      var age = radarScan ? Math.max(0, Date.now() - radarScan) : null;
      var ageTxt = age === null ? "" : "scan " + Math.floor(age / 60000) + " min old";
      var nextTxt = "";
      if (radarNext) {
        var dueIn = (radarNext - Date.now()) / 1000;
        nextTxt = dueIn > 0 ? "↻ next scan ~" + window.sssTime.left(dueIn) : "↻ next scan due, checking";
      }
      r.textContent = [nextTxt, ageTxt, radarMode].filter(Boolean).join(" · ");
      r.classList.toggle("radar-old", age !== null && age > RADAR_OLD_MS);
      r.title = age !== null && age > RADAR_OLD_MS ? "No radar scan newer than 5 minutes from this source" : "";
    }
  }
  setInterval(countdown, 1000);

  // A moderator hid, unhid or deleted a report from its popup: redraw now.
  document.addEventListener("sss:report-moderated", function () {
    refresh(true);
    refreshNet();
    var list = document.getElementById("recent-list");
    if (list && window.htmx) window.htmx.trigger(list, "sss:filter-changed");
  });

  var again = false;
  function refresh(force) {
    if (inflight) { if (force) again = true; return; }  // a filter change waits its turn
    inflight = true;
    if (map.hasLayer(radar) && !pb) loadRadar();
    if (map.hasLayer(spc)) loadSpc();
    if (map.hasLayer(mds)) loadMds();
    if (map.hasLayer(outlooks)) loadOutlooks();
    if (map.hasLayer(gaugeLayer)) loadGauges();
    if (map.hasLayer(obsLayer)) loadObs();
    if (map.hasLayer(nwrLayer)) loadNwr();
    if (map.hasLayer(aprsLayer)) loadAprs();
    if (map.hasLayer(aprsWxLayer)) loadAprsWx();
    if (map.hasLayer(aprsPowerLayer)) loadAprsPower();
    if (map.hasLayer(ulsLayer)) loadUls();
    if (map.hasLayer(peopleLayer)) loadPeople();
    var query = window.sssReportFilter ? window.sssReportFilter.query() : "";
    // Alerts beyond your CWAs (Config → CWAs "map reach") come only for the area in view.
    var v = map.getBounds().pad(0.5);
    var box = [v.getWest(), v.getSouth(), v.getEast(), v.getNorth()].map(function (n, i) {
      var lim = i % 2 ? 90 : 180;
      return Math.max(-lim, Math.min(lim, n)).toFixed(2);
    }).join(",");
    query = (query ? query + "&" : "") + "bbox=" + box;
    if (pb) { inflight = false; return; }  // playback: alerts and reports come from its window
    fetch(cfg.dataUrl + (query ? "?" + query : ""), { credentials: "same-origin", headers: { Accept: "application/json" } })
      .then(function (r) { if (!r.ok) throw new Error("HTTP " + r.status); return r.json(); })
      .then(render)
      .catch(function () { statusBase = "Couldn't update the map; retrying"; countdown(); })
      .then(function () { inflight = false; if (again) { again = false; refresh(); } });
  }
  function renderNet(data) {
    redrawing = true;
    netReports.clearLayers(); stations.clearLayers(); netNotes.clearLayers(); noteLayers = {};
    keyPoints.clearLayers();
    if (data.keyPoints) keyPoints.addData(data.keyPoints);
    netReports.addData(data.reports);
    stations.addData(data.stations);
    if (data.notes) netNotes.addData(data.notes);
    netReports.eachLayer(function (l) { reportLayers[l.feature.properties.id] = l; });
    redrawing = false;
    reopen();
    annotateDistances();
  }
  function refreshNet() {
    if (!netMode) return;
    fetch(cfg.net.dataUrl, { credentials: "same-origin", headers: { Accept: "application/json" } })
      .then(function (r) { if (!r.ok) throw new Error("HTTP " + r.status); return r.json(); })
      .then(renderNet)
      .catch(function () { /* the next refresh tries again */ });
  }
  function schedule() {
    if (timer) clearInterval(timer);
    nextAt = Date.now() + prefs.refresh * 1000;
    timer = setInterval(function () {
      nextAt = Date.now() + prefs.refresh * 1000;
      if (!document.hidden) { refresh(); refreshNet(); }
    }, prefs.refresh * 1000);
    countdown();
  }
  document.addEventListener("sss:report-filter", function () { refresh(true); });
  var moved = null;
  map.on("moveend", function () {
    if (moved) clearTimeout(moved);
    moved = setTimeout(function () {
      if (map.hasLayer(aprsLayer)) loadAprs();
      if (map.hasLayer(aprsWxLayer)) loadAprsWx();
      if (map.hasLayer(ulsLayer)) loadUls();
      if (map.hasLayer(peopleLayer)) loadPeople();
      if (!lastData) return;
      legend.update(lastData);
      if (lastData.alertReach && lastData.alertReach !== "cwas") refresh(true);
    }, 600);
  });
  document.addEventListener("visibilitychange", function () { if (!document.hidden) refresh(); });

  // Clicking an alert or report in the side panels shows it on the map.
  document.addEventListener("click", function (ev) {
    var a = ev.target.closest("[data-alert-id]");
    var r = ev.target.closest("[data-report-id]");
    var id = a ? a.getAttribute("data-alert-id") : r ? r.getAttribute("data-report-id") : null;
    if (id === null) return;
    showOnMap(!!a, id);
  });
  // A link to one alert (Slack's "Open on map" / "Who's inside" buttons): /?alert=ID, and
  // &detail=1 to open its full pop-up too (owner request 2026-12-19).
  var linked = (function () {
    try {
      var q = new URLSearchParams(window.location.search);
      return q.get("alert") ? { id: q.get("alert"), detail: q.get("detail") === "1" } : null;
    } catch (e) { return null; }
  })();
  function showLinked() {
    if (!linked || !lastData) return;
    var want = linked; linked = null;
    showOnMap(true, want.id);
    if (want.detail && cfg.alertDetailUrl) {
      var b = document.createElement("button");
      b.type = "button"; b.hidden = true;
      b.setAttribute("data-report-detail", cfg.alertDetailUrl.replace("/0/", "/" + encodeURIComponent(want.id) + "/"));
      document.body.appendChild(b); b.click(); b.remove();
    }
  }
  function showOnMap(isAlert, id) {
    var a = isAlert, r = !isAlert;
    var layer = a ? alertLayers[id] : reportLayers[id];
    if (!layer && lastData) {
      // Its type is hidden in the legend: show that type again.
      var all = a ? allAlerts(lastData) : lastData.reports.features;
      for (var i = 0; i < all.length; i++) {
        if (String(all[i].properties.id) === String(id) && prefs.hidden[keyOf(all[i])]) {
          delete prefs.hidden[keyOf(all[i])]; savePrefs(); render(lastData);
          layer = a ? alertLayers[id] : reportLayers[id];
          break;
        }
      }
    }
    if (!layer) return;
    if (a && !prefs.alerts) { prefs.alerts = true; syncControls(); applyLayers(); }
    if (r && !prefs.reports) { prefs.reports = true; syncControls(); applyLayers(); }
    if (layer.getBounds) map.fitBounds(layer.getBounds(), { padding: [30, 30], maxZoom: 16 });
    else map.setView(layer.getLatLng(), Math.max(map.getZoom(), 11));
    layer.openPopup();
    el.scrollIntoView({ block: "nearest", behavior: "smooth" });
  }
  function syncControls() {
    var root = controlBox || el;
    root.querySelectorAll("input[data-pref]").forEach(function (i) { i.checked = !!prefs[i.getAttribute("data-pref")]; });
    root.querySelectorAll("select[data-text]").forEach(function (sel) { sel.value = prefs[sel.getAttribute("data-pref")]; });
    var label = root.querySelector("[data-site-label]");
    // With the mosaic every site is shown; picking a site switches to that site's radar.
    var single = productInfo(prefs.radarProduct).site;
    if (label) label.textContent = single ? (shownSite() ? siteName(shownSite()) : "choosing…") : "all (mosaic)";
    var mode = root.querySelector("[data-site-mode]");
    if (mode) {
      mode.textContent = !single ? "" : !autoSite() ? "(picked)" :
        radarAutoHome ? "(your Home radar, set in your profile)" : "(automatic)";
      mode.title = single && autoSite() ? radarAutoWhy : "";
    }
    var autoBtn = root.querySelector("[data-action=auto-site]");
    if (autoBtn) autoBtn.hidden = autoSite();
    var pct = Math.round(radarOpacity() * 100);
    var slider = root.querySelector("[data-radar-opacity]");
    if (slider && document.activeElement !== slider) slider.value = pct;
    var pctLabel = root.querySelector("[data-radar-opacity-label]");
    if (pctLabel) pctLabel.textContent = pct + "%";
    var pick = root.querySelector("[data-action=pick-site]");
    if (pick) pick.textContent = picker ? "Cancel" : "Pick on map";
    root.querySelectorAll("[data-alert-sig]").forEach(function (c) { c.checked = !prefs.alertSigOff[c.getAttribute("data-alert-sig")]; });
    var aprsAge = root.querySelector("[data-aprs-age]");
    if (aprsAge) aprsAge.value = String(prefs.aprsAge || 0);
    var aprsRf = root.querySelector("[data-aprs-rf]");
    if (aprsRf) aprsRf.checked = !!prefs.aprsRfOnly;
    // Filters show under their layer while it's on.
    var sigBox = root.querySelector("[data-alert-sigs]");
    if (sigBox) sigBox.hidden = !prefs.alerts;
    var aprsBox = root.querySelector("[data-aprs-filters]");
    if (aprsBox) aprsBox.hidden = !prefs.aprs;
    root.querySelectorAll("[data-uls-service]").forEach(function (c) { c.checked = !prefs.ulsHide[c.getAttribute("data-uls-service")]; });
    var ulsBox = root.querySelector("[data-uls-filters]");
    if (ulsBox) ulsBox.hidden = !prefs.uls;
    var peopleBox = root.querySelector("[data-people-box]");
    if (peopleBox) {
      peopleBox.hidden = !prefs.people;
      peopleBox.querySelector("[data-people-show]").value = peopleShow();
    }
    var viewBox = root.querySelector("[data-uls-view-box]");
    if (viewBox) {
      viewBox.hidden = !prefs.uls;
      viewBox.querySelector("[data-uls-view]").value = ulsView();
    }
    var colours = root.querySelector("[data-radar-colours]");
    if (colours) {
      // Only for radar drawn here (single-site products); the mosaic comes coloured.
      var moment = paletteMoment(), sel = colours.querySelector("select");
      colours.hidden = !moment;
      if (moment && document.activeElement !== sel) {
        var current = paletteChoice(moment);
        sel.innerHTML = (radarPal.choices[moment] || []).map(function (c) {
          return '<option value="' + esc(c[0]) + '"' + (current && c[0] === current[0] ? " selected" : "") + ">" + esc(c[1]) + "</option>";
        }).join("");
      }
    }
  }

  // --- Coordination districts (FR-76 to FR-78) ---------------------------------------------
  // One layer per organization (Layers → Districts; off until turned on): outlines in each
  // district's colour, its name in the middle, coordinators in the popup (their phone and
  // email only for signed-in, approved people: the server leaves them out otherwise).
  // Three levels, each its own layer per organization (Layers → Districts → Show): the
  // organization's area, its districts, and each district county (county coordinators).
  function contactLines(rows) {
    return (rows || []).map(function (c) {
      return '<div class="small">' + (c.county ? '<span class="muted">' + esc(c.county) + " · </span>" : "") + "<b>" + esc(c.title) + ":</b> " +
        (c.vacant ? "<i>Vacant</i>" + (c.name ? ", contact " + esc(c.name) : "") : esc(c.name)) +
        (c.phone ? ' · <a href="tel:' + esc(c.phone) + '">' + esc(c.phone) + "</a>" : "") +
        (c.email ? ' · <a href="mailto:' + esc(c.email) + '">' + esc(c.email) + "</a>" : "") + "</div>";
    }).join("");
  }
  function districtLayer(level) {
    return L.geoJSON(null, {
      pane: "districtPane",
      style: function (f) {
        var p = f.properties;
        if (level === "org") return { color: "#f8fafc", weight: 4, opacity: 0.9, dashArray: "10 6", fill: false };
        if (level === "county") return { color: p.color, weight: 1.5, opacity: 0.9, dashArray: "3 4", fillColor: p.color, fillOpacity: 0.04 };
        return { color: p.color, weight: 2.5, opacity: 0.9, fillColor: p.color, fillOpacity: 0.06 };
      },
      onEachFeature: function (f, layer) {
        var p = f.properties, label = level === "district" ? (p.code || p.name) : p.label;
        layer.bindTooltip(esc(label), { permanent: true, direction: "center", className: "district-label district-label-" + level });
        var head = level === "org"
          ? "<b>" + esc(p.name) + '</b><div class="small muted">' + p.districts + " district" + (p.districts === 1 ? "" : "s") + "</div>" + contactLines(p.roles)
          : level === "county"
            ? "<b>" + esc(p.name) + '</b><div class="small muted">' + esc(p.district) + " · " + esc(p.organization) + "</div>" +
              (p.fallback ? '<div class="small muted">No county coordinator; the district\'s:</div>' : "") + contactLines(p.coordinators)
            : "<b>" + esc(p.name) + "</b>" + (p.code ? ' <span class="mono small">' + esc(p.code) + "</span>" : "") +
              '<div class="small muted">' + esc(p.organization) + " · " + p.counties + " count" + (p.counties === 1 ? "y" : "ies") + "</div>" + contactLines(p.coordinators);
        layer.bindPopup('<div class="map-popup">' + head + "</div>", { maxWidth: 320 });
      },
    });
  }
  districtCatalog.forEach(function (o) {
    districtLayers[o.id] = {};
    DISTRICT_LEVELS.forEach(function (lv) { districtLayers[o.id][lv[0]] = { loaded: false, layer: districtLayer(lv[0]) }; });
  });
  function districtOn(o) { return !!(prefs.districts || {})[o.id]; }
  function levelOn(level) {
    var lv = prefs.districtLevels || {};
    return lv[level] === undefined ? level === "district" : !!lv[level];
  }
  function applyDistricts() {
    districtCatalog.forEach(function (o) {
      DISTRICT_LEVELS.forEach(function (lv) {
        var d = districtLayers[o.id][lv[0]];
        if (districtOn(o) && levelOn(lv[0])) {
          if (!map.hasLayer(d.layer)) d.layer.addTo(map);
          if (!d.loaded) {
            d.loaded = true;
            fetch(o.url + "?level=" + lv[0], { credentials: "same-origin" }).then(function (r) { return r.json(); })
              .then(function (data) { d.layer.clearLayers(); d.layer.addData(data); })
              .catch(function () { d.loaded = false; });
          }
        } else if (map.hasLayer(d.layer)) map.removeLayer(d.layer);
      });
    });
    var c = map.getContainer();
    c.classList.toggle("county-labels", map.getZoom() >= 9);
  }
  map.on("zoomend", function () { map.getContainer().classList.toggle("county-labels", map.getZoom() >= 9); });
  function districtControlsHtml() {
    if (!districtCatalog.length) return "";
    return '<details class="pf-group"' + (districtCatalog.some(districtOn) ? " open" : "") + "><summary>Districts</summary>" +
      districtCatalog.map(function (o) {
        return '<label><input type="checkbox" data-district="' + o.id + '"' + (districtOn(o) ? " checked" : "") + "> " + esc(o.name) + "</label>";
      }).join("") +
      '<div class="small muted">Show</div>' +
      DISTRICT_LEVELS.map(function (lv) {
        return '<label class="small"><input type="checkbox" data-district-level="' + lv[0] + '"' + (levelOn(lv[0]) ? " checked" : "") + "> " + lv[1] + "</label>";
      }).join("") +
      (cfg.districtsPage ? '<div class="small"><a href="' + esc(cfg.districtsPage) + '">Districts and coordinators…</a></div>' : "") +
      "</details>";
  }

  // --- Distress calls (FR-164) --------------------------------------------------------------
  // Open PAN-PAN / MAYDAY calls, above every other layer (under popups), refreshed every 30 s
  // and with the map, whatever the Layers settings. Only for viewers allowed to see them.
  if (cfg.distressUrl) {
    map.createPane("distressPane").style.zIndex = 690;
    var distressLayer = L.layerGroup().addTo(map);
    var loadDistress = function () {
      fetch(cfg.distressUrl, { credentials: "same-origin", headers: { Accept: "application/json" } })
        .then(function (r) { return r.ok ? r.json() : null; })
        .then(function (d) {
          if (!d) return;
          var open = null;
          distressLayer.eachLayer(function (l) { if (l.isPopupOpen()) open = l._distressId; });
          distressLayer.clearLayers();
          d.features.forEach(function (f) {
            var p = f.properties, c = f.geometry.coordinates;
            var marker = L.marker([c[1], c[0]], {
              pane: "distressPane", zIndexOffset: 10000, keyboard: true, title: p.label + " " + p.name,
              icon: L.divIcon({ className: "distress-icon " + p.kind, iconSize: [40, 40], iconAnchor: [20, 20],
                html: "<span>" + (p.kind === "mayday" ? "SOS" : "PAN") + "</span>" }),
            });
            marker._distressId = p.id;
            var updates = (p.updates || []).map(function (u) {
              return '<div class="small">' + esc(dayHhmmz(u.at)) + ": " + esc(u.text) + "</div>";
            }).join("");
            marker.bindTooltip(esc(p.label) + ": " + esc(p.name), { direction: "top" });
            marker.bindPopup('<div class="map-popup"><b class="' + (p.kind === "mayday" ? "warn-text" : "") + '">🆘 ' + esc(p.label) + "</b>" +
              "<div><b>" + esc(p.name) + "</b>" + (p.callsign && p.name.indexOf(p.callsign) < 0 ? " " + csSpan(p.callsign) : "") + "</div>" +
              (p.reason ? "<div>" + esc(p.reason) + "</div>" : "") +
              '<div class="small mono">Raised ' + esc(dayHhmmz(p.raised)) + "</div>" +
              '<div class="small">Position: ' + esc(p.source) + (p.located ? " · " + esc(dayHhmmz(p.located)) : "") + "</div>" +
              updates +
              (p.mine ? '<div class="small muted">This is you. Close it from 🆘 in the top bar when you\'re OK.</div>' : "") +
              '<div class="small muted">If life is at risk, call 911.</div></div>', { maxWidth: 300 });
            distressLayer.addLayer(marker);
            if (open === p.id) marker.openPopup();
          });
        })
        .catch(function () { /* next time */ });
    };
    loadDistress();
    setInterval(function () { if (!document.hidden) loadDistress(); }, 30000);
  }

  // --- Playback (FR-98 to FR-100) ----------------------------------------------------------
  // ▶ Playback (signed in): radar, the alerts in effect at each moment and storm reports over
  // a past window, frame by frame. Other layers stay live. While it's on, the live refresh
  // leaves alerts, reports and radar alone; "Back to live" puts them back.
  var pb = null, pbBar = null;
  var PB_SPEEDS = [1, 2, 4];
  function pbIso(ms) { return new Date(ms).toISOString().replace(/\.\d{3}Z$/, "Z"); }
  function pbOpen() {
    if (!cfg.playback || pbBar) return;
    pbBar = document.createElement("div");
    pbBar.className = "pb-bar";
    var presets = cfg.playback.presets.map(function (h) {
      return '<option value="' + h + '"' + (String(prefs.pbHours || 3) === String(h) ? " selected" : "") + ">Last " + h + " h</option>";
    }).join("");
    pbBar.innerHTML =
      '<div class="pb-row">' +
        '<b class="pb-title">▶ Playback</b>' +
        '<select data-pb-window aria-label="Window">' + presets + '<option value="custom">Custom…</option></select>' +
        '<span class="pb-custom" hidden><input type="datetime-local" data-pb-start aria-label="Start"> – ' +
          '<input type="datetime-local" data-pb-end aria-label="End"></span>' +
        '<button type="button" class="btn small primary" data-pb-load>Load</button>' +
        '<span class="pb-status small" role="status" data-pb-status></span>' +
        '<button type="button" class="btn small pb-live" data-pb-live>Back to live</button>' +
      '</div>' +
      '<div class="pb-row pb-controls" hidden>' +
        '<button type="button" class="btn small" data-pb-first title="First frame">⏮</button>' +
        '<button type="button" class="btn small" data-pb-prev title="Previous frame">◀</button>' +
        '<button type="button" class="btn small primary" data-pb-play title="Play / pause (space)">▶</button>' +
        '<button type="button" class="btn small" data-pb-next title="Next frame">▶|</button>' +
        '<button type="button" class="btn small" data-pb-last title="Last frame">⏭</button>' +
        '<input type="range" min="0" max="0" value="0" data-pb-slider aria-label="Time">' +
        '<b class="mono pb-time" data-pb-time></b>' +
        '<label class="small">Speed <select data-pb-speed>' + PB_SPEEDS.map(function (v) {
          return '<option value="' + v + '"' + ((prefs.pbSpeed || 2) === v ? " selected" : "") + ">" + v + " frames/s</option>";
        }).join("") + "</select></label>" +
        '<label class="small check"><input type="checkbox" data-pb-keep' + (prefs.pbKeep ? " checked" : "") + '> Keep earlier reports</label>' +
        '<label class="small check"><input type="checkbox" data-pb-loop' + (prefs.pbLoop !== false ? " checked" : "") + '> Loop</label>' +
      '</div>' +
      '<div class="pb-banner small" data-pb-banner hidden></div>';
    el.appendChild(pbBar);
    el.classList.add("pb-on");
    L.DomEvent.disableClickPropagation(pbBar);
    L.DomEvent.disableScrollPropagation(pbBar);
    var q = function (sel) { return pbBar.querySelector(sel); };
    q("[data-pb-window]").addEventListener("change", function (ev) {
      q(".pb-custom").hidden = ev.target.value !== "custom";
      if (ev.target.value === "custom") {
        var end = new Date(), start = new Date(end.getTime() - 3 * 3600e3);
        var local = function (d) { return new Date(d.getTime() - d.getTimezoneOffset() * 60e3).toISOString().slice(0, 16); };
        if (!q("[data-pb-start]").value) q("[data-pb-start]").value = local(start);
        if (!q("[data-pb-end]").value) q("[data-pb-end]").value = local(end);
      }
    });
    q("[data-pb-load]").addEventListener("click", pbLoad);
    q("[data-pb-live]").addEventListener("click", pbClose);
    q("[data-pb-play]").addEventListener("click", function () { pbPlaying(!(pb && pb.timer)); });
    q("[data-pb-first]").addEventListener("click", function () { pbPlaying(false); pbShow(0); });
    q("[data-pb-last]").addEventListener("click", function () { pbPlaying(false); if (pb) pbShow(pb.times.length - 1); });
    q("[data-pb-prev]").addEventListener("click", function () { pbPlaying(false); if (pb) pbShow(Math.max(0, pb.idx - 1)); });
    q("[data-pb-next]").addEventListener("click", function () { pbPlaying(false); if (pb) pbShow(Math.min(pb.times.length - 1, pb.idx + 1)); });
    q("[data-pb-slider]").addEventListener("input", function (ev) { pbPlaying(false); pbShow(+ev.target.value); });
    q("[data-pb-speed]").addEventListener("change", function (ev) {
      prefs.pbSpeed = +ev.target.value; savePrefs();
      if (pb && pb.timer) { pbPlaying(false); pbPlaying(true); }
      if (pb) pbShow(pb.idx);
    });
    q("[data-pb-keep]").addEventListener("change", function (ev) { prefs.pbKeep = ev.target.checked; savePrefs(); if (pb) pbShow(pb.idx); });
    q("[data-pb-loop]").addEventListener("change", function (ev) { prefs.pbLoop = ev.target.checked; savePrefs(); });
    pbBar.addEventListener("keydown", function (ev) {
      if (ev.key === " " && ev.target.tagName !== "SELECT" && ev.target.tagName !== "INPUT") { ev.preventDefault(); pbPlaying(!(pb && pb.timer)); }
    });
    map.invalidateSize();
  }
  function pbStatus(text, bad) {
    var s = pbBar && pbBar.querySelector("[data-pb-status]");
    if (s) { s.textContent = text || ""; s.classList.toggle("err", !!bad); }
  }
  function pbLoad() {
    var q = function (sel) { return pbBar.querySelector(sel); };
    var choice = q("[data-pb-window]").value, start, end;
    if (choice === "custom") {
      start = new Date(q("[data-pb-start]").value); end = new Date(q("[data-pb-end]").value);
      if (isNaN(start) || isNaN(end)) { pbStatus("Choose a start and an end.", true); return; }
    } else {
      prefs.pbHours = +choice; savePrefs();
      end = new Date(); start = new Date(end.getTime() - (+choice) * 3600e3);
    }
    var product = productInfo(prefs.radarProduct);
    var params = "start=" + encodeURIComponent(start.toISOString()) + "&end=" + encodeURIComponent(end.toISOString()) +
      "&product=" + encodeURIComponent(product.id) + (product.site && (shownSite() || autoSite()) ? "&site=" + encodeURIComponent(shownSite() || "auto") : "");
    var filter = window.sssReportFilter ? window.sssReportFilter.query() : "";
    pbStatus("Loading…");
    fetch(cfg.playback.url + "?" + params + (filter ? "&" + filter : ""), { credentials: "same-origin", headers: { Accept: "application/json" } })
      .then(function (r) { return r.json().then(function (b) { return { ok: r.ok, b: b }; }); })
      .then(function (res) {
        if (!res.ok || res.b.error) { pbStatus(res.b.error || "Couldn't load that window.", true); return; }
        pbStart(res.b);
      })
      .catch(function () { pbStatus("Couldn't reach the server.", true); });
  }
  function pbStart(data) {
    pbStop();
    var t0 = Date.parse(data.start), t1 = Date.parse(data.end), times = [];
    var frames = data.radar && data.radar.frames ? data.radar.frames : [];
    if (frames.length) times = frames.map(function (f) { return Date.parse(f.time); });
    else for (var t = t0; t <= t1; t += 5 * 60e3) times.push(t);
    if (!times.length) times = [t0];
    var step = times.length > 1 ? (times[times.length - 1] - times[0]) / (times.length - 1) : 5 * 60e3;
    data.reports.features.forEach(function (f) { f._t = Date.parse(f.properties.observed); });
    data.alerts.forEach(function (a) {
      a.intervals.forEach(function (iv) { iv._from = Date.parse(iv.from); iv._to = iv.to ? Date.parse(iv.to) : Infinity; });
    });
    pb = { data: data, times: times, step: step, idx: 0, timer: null, radar: L.layerGroup().addTo(map), tiles: {}, ready: {} };
    // Live radar off while playing back; the frames draw in the same pane.
    if (map.hasLayer(radar)) map.removeLayer(radar);
    if (radarTimer) { clearTimeout(radarTimer); radarTimer = null; }
    var q = function (sel) { return pbBar.querySelector(sel); };
    q(".pb-controls").hidden = false;
    var slider = q("[data-pb-slider]");
    slider.max = String(times.length - 1);
    var banner = q("[data-pb-banner]");
    banner.hidden = false;
    var radarNote = !prefs.radar ? "radar off (Layers)" : data.radar && data.radar.error ? data.radar.error : data.radar ? "radar: " + data.radar.label : "";
    banner.textContent = "Radar, alerts and storm reports as they were; other layers are live. " + radarNote;
    pbStatus(times.length + " frames · " + data.alerts.length + " alert" + (data.alerts.length === 1 ? "" : "s") +
      " · " + data.reports.features.length + " report" + (data.reports.features.length === 1 ? "" : "s"));
    pbShow(0);
  }
  function pbRadarLayer(i) {
    var frames = pb.data.radar && pb.data.radar.frames;
    if (!prefs.radar || !frames || !frames[i]) return null;
    if (pb.tiles[i]) return pb.tiles[i];
    var f = frames[i];
    var make = function () {
      // Past Level II volumes are drawn here, in the person's colours.
      var url = f.prepare ? f.url + paletteQuery(paletteMoment()) : f.url;
      var layer = L.tileLayer(url, Object.assign({ pane: "radarPane", opacity: 0, maxZoom: 18, attribution: pb.data.radar.attribution },
        f.maxNativeZoom ? { maxNativeZoom: f.maxNativeZoom } : {}));
      pb.tiles[i] = layer;
      pb.radar.addLayer(layer);
      return layer;
    };
    if (f.prepare && !pb.ready[i]) {
      // A past Level II volume: decoded on the server first (a few seconds), then drawn.
      pb.ready[i] = "pending";
      var mine = pb;
      fetch(f.prepare, { credentials: "same-origin" }).then(function (r) { return r.json(); }).then(function (b) {
        if (pb !== mine) return;
        pb.ready[i] = b.ok ? "ok" : "failed";
        if (b.ok) { make(); if (pb.idx === i) pbShowRadar(i); }
      }).catch(function () { if (pb === mine) pb.ready[i] = "failed"; });
      return null;
    }
    if (f.prepare && pb.ready[i] !== "ok") return null;
    return make();
  }
  function pbShowRadar(i) {
    if (!pb.data.radar || !pb.data.radar.frames) return;
    // The frame at or before this time, and a few ahead loading (hidden) so playing is smooth.
    var shown = pbRadarLayer(i);
    for (var k = 1; k <= 3; k++) pbRadarLayer(i + k);
    Object.keys(pb.tiles).forEach(function (key) {
      var n = +key, layer = pb.tiles[key];
      if (n === i) layer.setOpacity(radarOpacity());
      else if (shown || n !== pb.shownRadar) layer.setOpacity(0);
      if (n < i - 2 || n > i + 6) { pb.radar.removeLayer(layer); delete pb.tiles[key]; }
    });
    if (shown) pb.shownRadar = i;
    var f = pb.data.radar.frames[i];
    if (f) setCaption(pb.data.radar.caption + " " + dayHhmmz(f.time), false, null, null, pb.data.radar.label);
  }
  function pbShow(i) {
    if (!pb) return;
    pb.idx = i;
    var t = pb.times[i];
    var q = function (sel) { return pbBar.querySelector(sel); };
    q("[data-pb-slider]").value = String(i);
    q("[data-pb-time]").textContent = dayHhmmz(pbIso(t));
    // Alerts in effect at t (FR-99).
    var geoms = pb.data.geometries, af = [];
    pb.data.alerts.forEach(function (a) {
      var iv = null;
      for (var k = 0; k < a.intervals.length; k++) {
        if (a.intervals[k]._from <= t && t < a.intervals[k]._to) { iv = a.intervals[k]; break; }
      }
      if (!iv || !geoms[iv.g]) return;
      af.push({ type: "Feature", geometry: geoms[iv.g], properties: {
        id: a.id, event: a.event, sig: a.sig, emoji: a.emoji, priority: a.priority, kind: a.kind, color: a.color,
        fillOpacity: a.fillOpacity, weight: a.weight, dashed: a.dashed, headline: iv.headline,
        area: a.area, office: a.office, expires: iv.expires, past: pbIso(t),
      } });
    });
    // Reports (FR-100): each stays at least 5 seconds of playback after its time.
    var fps = prefs.pbSpeed || 2, keep = Math.max(5 * fps * pb.step, pb.step);
    var rf = pb.data.reports.features.filter(function (f) {
      return f._t <= t && (prefs.pbKeep || f._t > t - keep);
    });
    var data = { alerts: { type: "FeatureCollection", features: af }, wideAlerts: { type: "FeatureCollection", features: [] },
      reports: { type: "FeatureCollection", features: rf }, cwas: lastData ? lastData.cwas : { features: [] },
      repeaters: lastData ? lastData.repeaters : null };
    redrawing = true;
    alertLayers = {}; reportLayers = {};
    alerts.clearLayers(); reports.clearLayers();
    alerts.addData({ type: "FeatureCollection", features: af.filter(shown).filter(sigShown).sort(function (a, b) { return b.properties.priority - a.properties.priority; }) });
    reports.addData({ type: "FeatureCollection", features: rf.filter(shown) });
    redrawing = false;
    reopen();
    legend.update(data);
    annotateDistances();
    statusBase = "▶ Playback " + dayHhmmz(pbIso(t)) + " · " + af.length + " alert" + (af.length === 1 ? "" : "s") +
      " · " + rf.length + " report" + (rf.length === 1 ? "" : "s");
    statusEl.textContent = statusBase;
    if (prefs.radar) pbShowRadar(i);
  }
  function pbPlaying(on) {
    if (!pb) return;
    var btn = pbBar.querySelector("[data-pb-play]");
    if (pb.timer) { clearInterval(pb.timer); pb.timer = null; }
    btn.textContent = on ? "⏸" : "▶";
    if (!on) return;
    if (pb.idx >= pb.times.length - 1) pbShow(0);
    pb.timer = setInterval(function () {
      var next = pb.idx + 1;
      if (next >= pb.times.length) {
        if (prefs.pbLoop !== false) next = 0;
        else { pbPlaying(false); return; }
      }
      // Wait for a Level II frame still being prepared, rather than skipping it.
      var fr = pb.data.radar && pb.data.radar.frames && pb.data.radar.frames[next];
      if (prefs.radar && fr && fr.prepare && pb.ready[next] === "pending") return;
      pbShow(next);
    }, 1000 / (prefs.pbSpeed || 2));
  }
  function pbStop() {
    if (!pb) return;
    if (pb.timer) clearInterval(pb.timer);
    map.removeLayer(pb.radar);
    pb = null;
  }
  function pbClose() {
    pbStop();
    if (pbBar) { pbBar.remove(); pbBar = null; }
    el.classList.remove("pb-on");
    map.invalidateSize();
    radarSig = "";
    applyLayers();
    refresh(true);
    if (map.hasLayer(radar)) loadRadar();
  }
  if (cfg.playback) {
    var head = el.closest(".panel") && el.closest(".panel").querySelector(".map-head");
    if (head) {
      var pbButton = document.createElement("button");
      pbButton.type = "button";
      pbButton.className = "btn small pb-button";
      pbButton.title = "Play back radar, alerts and storm reports over a past window";
      pbButton.textContent = "▶ Playback";
      pbButton.addEventListener("click", function () { if (pbBar) pbClose(); else pbOpen(); });
      head.appendChild(pbButton);
    }
  }

  // The grid can resize the map's box without a window resize.
  if (window.ResizeObserver) new ResizeObserver(function () { map.invalidateSize(); fitControls(); }).observe(el);

  syncControls();
  applyOrder();
  applyLayers();
  if (placefiles) placefiles.apply();
  if (placeLists) placeLists.apply();
  applyDistricts();
  refresh();
  refreshNet();
  schedule();

  if (netMode) {
    // The net page's layer tabs (Warnings / Reports / Stations) and its "something changed".
    window.sssNetMap = {
      refresh: refreshNet,
      pick: pickPoint,
      draw: drawArea,
      // Show a spot (a log note's pin): turn notes on, centre there, open its popup.
      focus: function (lat, lon) {
        if (!prefs.netNotes) { prefs.netNotes = true; savePrefs(); syncControls(); applyLayers(); }
        map.setView([lat, lon], Math.max(map.getZoom(), 12));
        Object.keys(noteLayers).some(function (id) {
          var ll = noteLayers[id].getLatLng();
          if (Math.abs(ll.lat - lat) < 1e-5 && Math.abs(ll.lng - lon) < 1e-5) { noteLayers[id].openPopup(); return true; }
          return false;
        });
      },
      layer: function (name, on) {
        var key = { warnings: "alerts", reports: "netReports", stations: "stations", notes: "netNotes", keypoints: "netKeyPoints" }[name];
        if (on === undefined) return !!prefs[key];
        prefs[key] = !!on; savePrefs(); syncControls(); applyLayers();
        return prefs[key];
      },
    };
    document.dispatchEvent(new CustomEvent("sss:netmap-ready"));
  }
})();
