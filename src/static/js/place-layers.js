/* Place lists on the live map (FR-90/91, FR-181/182; owner request 2026-12-16). live-map.js
   creates one per map: window.sssPlaceLists.create(map, catalog, prefs, savePrefs, opts).

   Each list (the viewer's own and the public ones) is a layer group in its own pane
   ("pl-<id>"; drawing-order key "pl:<id>"), turned on and off in the Layers panel under
   *Place lists* (prefs.placeLists {id: true/false}; public lists an administrator marked
   "on by default" start on). Points draw as their emoji or icon (else a dot in the list's
   colour); areas as an outline in the list's colour. Everything people typed is escaped. */
(function () {
  "use strict";

  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }
  function paneName(id) { return "pl-" + id; }

  function create(map, catalog, prefs, savePrefs, opts) {
    opts = opts || {};
    catalog = catalog || [];
    var state = {};
    catalog.forEach(function (p) {
      map.createPane(paneName(p.id)).style.zIndex = 405;
      state[p.id] = { group: L.layerGroup(), data: null, etag: null };
    });

    function isOn(p) {
      var v = (prefs.placeLists || {})[p.id];
      return v === undefined ? !!p.defaultOn : !!v;
    }

    function marker(f, latlng, p, pane, interactive) {
      var q = f.properties, html, size = [30, 30], cls = "pl-marker";
      if (q.iconUrl) { html = '<img src="' + esc(q.iconUrl) + '" alt="">'; cls += " pl-marker-img"; }
      else if (q.emoji) { html = "<span>" + esc(q.emoji) + "</span>"; cls += " pl-marker-emoji"; }
      else { html = '<span style="background:' + esc(p.color) + '"></span>'; cls += " pl-marker-dot"; size = [16, 16]; }
      return L.marker(latlng, {
        pane: pane, interactive: interactive !== false, keyboard: false, title: q.name,
        icon: L.divIcon({ className: cls, iconSize: size, iconAnchor: [size[0] / 2, size[1] / 2], html: html }),
      });
    }

    function popup(f, p) {
      var q = f.properties;
      return '<div class="map-popup"><b>' + (q.emoji ? esc(q.emoji) + " " : "") + esc(q.name) + "</b>" +
        (q.comments ? '<div class="small pl-comments">' + esc(q.comments).replace(/\n/g, "<br>") + "</div>" : "") +
        '<div class="small muted">' + esc(p.name) + " · " + (p.public ? "Public list" : "Only you see this") +
        (p.editUrl ? ' · <a href="' + esc(p.editUrl) + '">Edit</a>' : "") + "</div></div>";
    }

    function draw(p) {
      var s = state[p.id], pane = paneName(p.id);
      s.group.clearLayers();
      if (!s.data) return;
      L.geoJSON(s.data, {
        pane: pane,
        style: function () { return { color: p.color, weight: 2, fillOpacity: 0.12, pane: pane }; },
        pointToLayer: function (f, latlng) { return marker(f, latlng, p, pane); },
        onEachFeature: function (f, layer) {
          layer.bindTooltip(esc(f.properties.name), { direction: "top" });
          layer.bindPopup(popup(f, p), { maxWidth: 280 });
          // An area with an emoji or icon also shows it at its middle.
          if (f.geometry.type === "Polygon" && (f.properties.emoji || f.properties.iconUrl)) {
            s.group.addLayer(marker(f, layer.getBounds().getCenter(), p, pane, false));
          }
        },
      }).eachLayer(function (l) { s.group.addLayer(l); });
    }

    function load(p) {
      var s = state[p.id];
      var headers = s.etag ? { "If-None-Match": s.etag } : {};
      fetch(p.url, { credentials: "same-origin", headers: headers })
        .then(function (r) {
          if (r.status === 304) return null;
          if (!r.ok) throw new Error("HTTP " + r.status);
          s.etag = r.headers.get("ETag");
          return r.json();
        })
        .then(function (d) { if (d) { s.data = d; if (isOn(p)) draw(p); } })
        .catch(function () { /* try again on the next apply */ });
    }

    function apply() {
      catalog.forEach(function (p) {
        var s = state[p.id];
        if (isOn(p)) {
          if (!map.hasLayer(s.group)) s.group.addTo(map);
          load(p);
        } else if (map.hasLayer(s.group)) {
          map.removeLayer(s.group);
        }
      });
    }

    function controlsHtml() {
      if (!catalog.length && !opts.manageUrl) return "";
      var rows = catalog.map(function (p) {
        return '<label><input type="checkbox" data-pl="' + p.id + '"' + (isOn(p) ? " checked" : "") + "> " +
          '<span class="pl-swatch" style="background:' + esc(p.color) + '"></span> ' + esc(p.name) +
          (p.mine ? ' <span class="muted small">(mine)</span>' : "") + "</label>";
      }).join("");
      return '<details class="pf-group"' + (catalog.some(isOn) ? " open" : "") + "><summary>Place lists</summary>" +
        (rows || '<div class="small muted">None yet.</div>') +
        (opts.manageUrl ? '<div class="small"><a href="' + esc(opts.manageUrl) + '">Make and change your lists…</a></div>' : "") +
        "</details>";
    }

    function handle(target) {
      var id = target && target.getAttribute && target.getAttribute("data-pl");
      if (!id) return false;
      prefs.placeLists = Object.assign({}, prefs.placeLists || {});
      prefs.placeLists[id] = target.checked;
      savePrefs();
      apply();
      return true;
    }

    function sync(root) {
      root.querySelectorAll("input[data-pl]").forEach(function (input) {
        var p = catalog.filter(function (x) { return String(x.id) === input.getAttribute("data-pl"); })[0];
        if (p) input.checked = isOn(p);
      });
    }

    return { apply: apply, controlsHtml: controlsHtml, handle: handle, sync: sync, paneName: paneName };
  }

  window.sssPlaceLists = { create: create };
})();
