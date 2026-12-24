/* A base-map chooser for the smaller maps (Places → place list editor, Home & Work): Roads
   (dark), Satellite and Topographic, as offered in Config → Map → Base maps, each falling
   back to its second source when the first one's tiles fail (as on the live map).
   window.sssBaseMaps.attach(map, cfg): cfg has tileUrl / tileAttribution, tileUrlDark /
   tileAttributionDark and basemaps ([{key, label, url, attribution, native, fallback}]). The
   choice is remembered in this browser. */
(function () {
  "use strict";
  var KEY = "sss.smallMapBase";
  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }

  function attach(map, cfg) {
    var list = cfg.basemaps || [];
    var base = null, failed = {};
    var chosen = "roads";
    try { chosen = localStorage.getItem(KEY) || "roads"; } catch (e) { /* private mode */ }
    function info(key) { return list.filter(function (b) { return b.key === key; })[0] || null; }
    function set(key) {
      var b = info(key), src, className = "";
      if (!b || b.key === "roads") {
        var own = !!cfg.tileUrlDark;
        src = own ? { url: cfg.tileUrlDark, attribution: cfg.tileAttributionDark, native: 18 }
          : { url: cfg.tileUrl, attribution: cfg.tileAttribution, native: 18 };
        className = own ? "" : "basemap-darkened";
        b = null;
      } else {
        src = failed[b.key] && b.fallback ? b.fallback : b;
      }
      if (base) map.removeLayer(base);
      var layer = base = L.tileLayer(src.url, {
        maxZoom: 18,
        maxNativeZoom: Math.min(src.native || 18, 18),
        attribution: src.attribution,
        referrerPolicy: "strict-origin-when-cross-origin",
        className: className,
      }).addTo(map);
      layer.bringToBack();
      if (b && b.fallback && !failed[b.key]) {
        var errors = 0, loaded = false;
        layer.on("tileload", function () { loaded = true; });
        layer.on("tileerror", function () {
          if (loaded || base !== layer || ++errors < 4) return;
          failed[b.key] = true;
          set(key);
        });
      }
    }
    set(chosen);
    if (list.length < 2) return;
    var Picker = L.Control.extend({
      options: { position: "topright" },
      onAdd: function () {
        var div = L.DomUtil.create("div", "map-control basemap-pick");
        div.innerHTML = '<label>Map <select aria-label="Base map">' + list.map(function (b) {
          return '<option value="' + esc(b.key) + '"' + (b.key === chosen ? " selected" : "") + ">" + esc(b.label) + "</option>";
        }).join("") + "</select></label>";
        L.DomEvent.disableClickPropagation(div);
        div.querySelector("select").addEventListener("change", function (ev) {
          chosen = ev.target.value;
          try { localStorage.setItem(KEY, chosen); } catch (e) { /* private mode */ }
          set(chosen);
        });
        return div;
      },
    });
    new Picker().addTo(map);
  }

  window.sssBaseMaps = { attach: attach };
})();
