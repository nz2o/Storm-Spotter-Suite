/* Placefiles (GRLevelX format) on the live map (FR-149). live-map.js creates one manager
   per map: window.sssPlacefiles.create(map, catalog, prefs, savePrefs, opts).

   The server parses each placefile (apps/placefiles/parse.py) and serves its items as JSON;
   this draws them in Leaflet. Each placefile is a layer group the viewer turns on in the
   Layers tool (kept in prefs.placefiles {id: true/false}; site-wide ones an administrator
   marked "on by default" start on). Live (URL) placefiles are fetched again at their
   Refresh, with an ETag so unchanged ones cost a 304.

   Threshold: an item shows only while the map's visible height is at most its threshold
   in nautical miles. TimeRange: only while now is inside it. Hover text is a tooltip,
   always escaped. */
(function () {
  "use strict";
  var NM = 1852;

  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }
  function rgba(c) {
    c = c || [255, 255, 255, 255];
    return "rgba(" + c[0] + "," + c[1] + "," + c[2] + "," + ((c[3] == null ? 255 : c[3]) / 255).toFixed(3) + ")";
  }
  function hex(c) {
    c = c || [255, 255, 255];
    return "#" + [c[0], c[1], c[2]].map(function (v) { return ("0" + v.toString(16)).slice(-2); }).join("");
  }
  // TimeRange: an item shows if its range holds now, and every item of the newest frame
  // that has started shows even after its range closed (a loop a few minutes behind real
  // time, e.g. CIMSS ProbSevere), as apps/placefiles/parse.current_items does.
  function latestFrame(items, now) {
    var latest = null;
    items.forEach(function (item) {
      var s = item.time && item.time[0] ? Date.parse(item.time[0]) : NaN;
      if (!isNaN(s) && s <= now && (latest === null || s > latest)) latest = s;
    });
    return latest;
  }
  function inTime(item, now, latest) {
    var t = item.time;
    if (!t) return true;
    var s = t[0] ? Date.parse(t[0]) : null, e = t[1] ? Date.parse(t[1]) : null;
    if (s !== null && s === latest) return true;
    return (s === null || s <= now) && (e === null || e >= now);
  }
  function tooltip(layer, text, opts) {
    if (text) layer.bindTooltip(esc(text).replace(/\n/g, "<br>"), Object.assign({ sticky: true, direction: "top" }, opts || {}));
    return layer;
  }

  function paneName(id) { return "pf-" + id; }

  function create(map, catalog, prefs, savePrefs, opts) {
    opts = opts || {};
    catalog = catalog || [];
    // One pane per placefile, so each has its own place in the drawing order (live-map.js
    // sets the panes' z-index from the layer order; key "pf:<id>").
    var state = {};
    catalog.forEach(function (p) {
      map.createPane(paneName(p.id)).style.zIndex = 405;
      state[p.id] = { group: L.layerGroup(), data: null, etag: null, timer: null };
    });

    function isOn(p) {
      var v = (prefs.placefiles || {})[p.id];
      return v === undefined ? !!p.defaultOn : !!v;
    }

    function visibleNm() {
      var b = map.getBounds();
      return map.distance(b.getNorthWest(), b.getSouthWest()) / NM;
    }

    function iconUrl(data, file, icon) {
      return data.iconUrl.replace(/\/icon\/0\/0\.png$/, "/icon/" + file + "/" + icon + ".png");
    }

    // Offsets (pixels, x right, y up) from an Object's point: one marker whose drawing is
    // placed relative to that point.
    function anchoredHtml(html, w, h, ax, ay) {
      return L.divIcon({ className: "pf-anchor", html: html, iconSize: [w, h], iconAnchor: [ax, ay] });
    }

    function drawItem(p, data, item, group) {
      var obj = item.object;
      var markerPane = paneName(p.id), pane = paneName(p.id);
      if (item.type === "line") {
        if (obj) {
          // A shape drawn in pixels around a point: an SVG in a marker.
          var xs = item.points.map(function (q) { return q[0]; }), ys = item.points.map(function (q) { return -q[1]; });
          var minX = Math.min.apply(null, xs), minY = Math.min.apply(null, ys);
          var w = Math.max.apply(null, xs) - minX + item.width * 2, h = Math.max.apply(null, ys) - minY + item.width * 2;
          var pts = item.points.map(function (q) { return (q[0] - minX + item.width) + "," + (-q[1] - minY + item.width); }).join(" ");
          var svg = '<svg width="' + w + '" height="' + h + '"><polyline points="' + pts + '" fill="none" stroke="' +
            rgba(item.color) + '" stroke-width="' + item.width + '"/></svg>';
          group.addLayer(tooltip(L.marker(obj, { pane: markerPane, interactive: !!item.hover,
            icon: anchoredHtml(svg, w, h, -minX + item.width, -minY + item.width) }), item.hover));
          return;
        }
        group.addLayer(tooltip(L.polyline(item.points, {
          pane: pane, color: hex(item.color), opacity: (item.color[3] == null ? 255 : item.color[3]) / 255,
          weight: item.width, interactive: !!item.hover,
        }), item.hover));
      } else if (item.type === "polygon") {
        var c = item.color || [255, 255, 255, 255];
        group.addLayer(L.polygon(item.contours, {
          pane: pane, stroke: false, fillColor: hex(c), fillOpacity: (c[3] == null ? 255 : c[3]) / 255,
          fillRule: "evenodd", interactive: false,
        }));
      } else if (item.type === "triangles") {
        for (var i = 0; i + 2 < item.points.length; i += 3) {
          var cs = [item.colors[i], item.colors[i + 1], item.colors[i + 2]].map(function (x) { return x || [255, 255, 255, 255]; });
          var avg = [0, 1, 2, 3].map(function (k) { return Math.round((cs[0][k] + cs[1][k] + cs[2][k]) / 3); });
          group.addLayer(L.polygon(item.points.slice(i, i + 3), {
            pane: pane, stroke: false, fillColor: hex(avg), fillOpacity: avg[3] / 255, interactive: false,
          }));
        }
      } else if (item.type === "image") {
        var url = data.images[item.file];
        if (!url) return;
        group.addLayer(L.imageOverlay(url, L.latLngBounds(item.points), { pane: pane, interactive: false }));
      } else if (item.type === "icon") {
        var spec = data.iconfiles[String(item.file)];
        if (!spec || !spec.available) return;
        var dx = obj ? item.at[0] : 0, dy = obj ? item.at[1] : 0;
        var img = '<img src="' + esc(iconUrl(data, item.file, item.icon)) + '" width="' + spec.w + '" height="' + spec.h +
          '" style="transform-origin:' + spec.hx + "px " + spec.hy + "px;transform:rotate(" + (item.angle || 0) + 'deg)" alt="">';
        group.addLayer(tooltip(L.marker(obj || item.at, {
          pane: markerPane, interactive: !!item.hover, keyboard: false,
          icon: anchoredHtml(img, spec.w, spec.h, spec.hx - dx, spec.hy + dy),
        }), item.hover));
      } else if (item.type === "text" || item.type === "place") {
        var font = (data.fonts || {})[String(item.font)] || { px: 12, bold: false, italic: false, face: "" };
        var style = "color:" + rgba(item.color) + ";font-size:" + font.px + "px;" +
          (font.bold ? "font-weight:700;" : "") + (font.italic ? "font-style:italic;" : "") +
          (font.face ? "font-family:" + esc(font.face).replace(/;/g, "") + ",sans-serif;" : "");
        var tx = obj ? item.at[0] : 0, ty = obj ? -item.at[1] : 0;
        var label = (item.type === "place" ? '<span class="pf-dot" style="background:' + rgba(item.color) + '"></span>' : "") +
          '<span class="pf-label" style="' + style + "transform:translate(calc(-50% + " + tx + "px), calc(-50% + " + ty + 'px))">' +
          esc(item.text).replace(/\n/g, "<br>") + "</span>";
        group.addLayer(tooltip(L.marker(obj || item.at, {
          pane: markerPane, interactive: !!item.hover, keyboard: false,
          icon: L.divIcon({ className: "pf-text", html: label, iconSize: [0, 0] }),
        }), item.hover));
      }
    }

    function draw(p) {
      var s = state[p.id];
      s.group.clearLayers();
      if (!s.data) return;
      var now = Date.now(), nm = visibleNm(), latest = latestFrame(s.data.items, now);
      s.data.items.forEach(function (item) {
        if (item.threshold != null && nm > item.threshold) return;
        if (!inTime(item, now, latest)) return;
        try { drawItem(p, s.data, item, s.group); } catch (e) { /* a bad item is skipped */ }
      });
    }

    function schedule(p, soonSeconds) {
      var s = state[p.id];
      clearTimeout(s.timer);
      s.timer = null;
      if (!isOn(p)) return;
      // The server was fetching a fresh copy (nobody had this on): ask again shortly.
      if (soonSeconds) s.timer = setTimeout(function () { load(p); }, soonSeconds * 1000);
      else if (p.refresh > 0) s.timer = setTimeout(function () { load(p); }, Math.max(30, p.refresh) * 1000);
    }

    function load(p) {
      var s = state[p.id];
      var headers = { Accept: "application/json" };
      if (s.etag) headers["If-None-Match"] = s.etag;
      var soon = 0;
      fetch(p.url, { credentials: "same-origin", headers: headers })
        .then(function (r) {
          soon = parseInt(r.headers.get("X-Refresh-Soon") || "0", 10) || 0;
          if (r.status === 304) return null;
          if (!r.ok) throw new Error("HTTP " + r.status);
          s.etag = r.headers.get("ETag");
          return r.json();
        })
        .then(function (d) {
          if (d) { s.data = d; if (isOn(p)) draw(p); }
          schedule(p, soon);
        })
        .catch(function () { schedule(p); });
    }

    function apply() {
      catalog.forEach(function (p) {
        var s = state[p.id];
        if (isOn(p)) {
          if (!map.hasLayer(s.group)) s.group.addTo(map);
          if (!s.data) load(p); else { draw(p); schedule(p); }
        } else {
          if (map.hasLayer(s.group)) map.removeLayer(s.group);
          clearTimeout(s.timer);
          s.timer = null;
        }
      });
    }

    map.on("zoomend", function () {
      catalog.forEach(function (p) { if (isOn(p)) draw(p); });
    });

    function controlsHtml() {
      if (!catalog.length && !opts.manageUrl) return "";
      var rows = catalog.map(function (p) {
        return '<label><input type="checkbox" data-pf="' + p.id + '"' + (isOn(p) ? " checked" : "") + "> " +
          esc(p.name) + (p.mine ? ' <span class="muted small">(mine)</span>' : "") + "</label>";
      }).join("");
      return '<details class="pf-group"' + (catalog.some(isOn) ? " open" : "") + "><summary>Placefiles</summary>" +
        (rows || '<div class="small muted">None yet.</div>') +
        (opts.manageUrl ? '<div class="small"><a href="' + esc(opts.manageUrl) + '">Add your own…</a></div>' : "") +
        "</details>";
    }

    function handle(target) {
      var id = target && target.getAttribute && target.getAttribute("data-pf");
      if (!id) return false;
      prefs.placefiles = Object.assign({}, prefs.placefiles || {});
      prefs.placefiles[id] = target.checked;
      savePrefs();
      apply();
      return true;
    }

    function sync(root) {
      root.querySelectorAll("input[data-pf]").forEach(function (input) {
        var p = catalog.filter(function (x) { return String(x.id) === input.getAttribute("data-pf"); })[0];
        if (p) input.checked = isOn(p);
      });
    }

    return { apply: apply, controlsHtml: controlsHtml, handle: handle, sync: sync, paneName: paneName };
  }

  window.sssPlacefiles = { create: create };
})();
