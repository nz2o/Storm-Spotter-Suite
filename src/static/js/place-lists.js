/* Place list editor (FR-90/91, FR-182; owner request 2026-12-16): add points (tap the map,
   find an address or use this device's location) and areas (tap the corners, then Finish),
   each with a name, comments and an emoji or small icon. Points can be dragged; an area is
   redrawn rather than edited corner by corner. Saved one place at a time (JSON to the
   list's items URL). Read only (an administrator reviewing a request): just the map and
   the list. */
(function () {
  "use strict";
  var cfgEl = document.getElementById("pl-config");
  var el = document.getElementById("pl-map");
  if (!cfgEl || !el || !window.L) return;
  var cfg = JSON.parse(cfgEl.textContent);
  var ro = !!cfg.readOnly;
  var color = cfg.list.color || "#7cc4fa";
  var csrf = "";
  try { csrf = JSON.parse(document.body.getAttribute("hx-headers") || "{}")["X-CSRFToken"] || ""; } catch (e) { /* none */ }

  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }
  function $(sel) { return document.querySelector(sel); }

  var map = L.map(el).setView(cfg.center, 9);
  // Roads (dark), Satellite or Topographic, as the site offers them (basemap-picker.js).
  window.sssBaseMaps.attach(map, cfg);
  L.control.scale({ position: "bottomright", metric: false }).addTo(map);

  var items = cfg.items.slice();
  var layers = {};  // item id -> Leaflet layer
  var group = L.featureGroup().addTo(map);

  function markerIcon(it) {
    if (it.iconUrl) {
      return L.divIcon({ className: "pl-marker pl-marker-img", iconSize: [30, 30], iconAnchor: [15, 15],
        html: '<img src="' + esc(it.iconUrl) + '" alt="">' });
    }
    if (it.emoji) {
      return L.divIcon({ className: "pl-marker pl-marker-emoji", iconSize: [30, 30], iconAnchor: [15, 15],
        html: "<span>" + esc(it.emoji) + "</span>" });
    }
    return L.divIcon({ className: "pl-marker pl-marker-dot", iconSize: [16, 16], iconAnchor: [8, 8],
      html: '<span style="background:' + esc(color) + '"></span>' });
  }
  function popupHtml(it) {
    return '<div class="map-popup"><b>' + (it.emoji ? esc(it.emoji) + " " : "") + esc(it.name) + "</b>" +
      (it.comments ? '<div class="small pl-comments">' + esc(it.comments).replace(/\n/g, "<br>") + "</div>" : "") +
      (ro ? "" : '<button type="button" class="btn small" data-edit-item="' + it.id + '">Edit</button>') + "</div>";
  }
  function draw(it) {
    if (layers[it.id]) group.removeLayer(layers[it.id]);
    var g = it.geometry, layer;
    if (g.type === "Point") {
      layer = L.marker([g.coordinates[1], g.coordinates[0]], { icon: markerIcon(it), draggable: !ro, title: it.name });
      layer.on("dragend", function () {
        var p = layer.getLatLng();
        save(it, { type: "Point", coordinates: [p.lng, p.lat] }, "Moved.");
      });
    } else {
      layer = L.polygon(g.coordinates[0].map(function (c) { return [c[1], c[0]]; }),
        { color: color, weight: 2, fillOpacity: 0.15 });
      if (it.emoji || it.iconUrl) {
        var c = layer.getBounds().getCenter();
        layer = L.featureGroup([layer, L.marker(c, { icon: markerIcon(it), interactive: false, keyboard: false })]);
      }
    }
    layer.bindPopup(popupHtml(it));
    layer.bindTooltip(esc(it.name), { direction: "top" });
    layers[it.id] = layer.addTo(group);
  }
  function renderList() {
    var ul = $("[data-items]");
    $("[data-count]").textContent = items.length ? "(" + items.length + ")" : "";
    ul.innerHTML = items.length ? items.map(function (it) {
      var mark = it.iconUrl ? '<img src="' + esc(it.iconUrl) + '" alt="" class="pl-mini">'
        : it.emoji ? '<span class="pl-mini">' + esc(it.emoji) + "</span>"
        : '<span class="pl-mini pl-dot" style="background:' + esc(color) + '"></span>';
      return '<li data-id="' + it.id + '">' + mark + ' <button type="button" class="linkish" data-zoom="' + it.id + '">' +
        esc(it.name) + '</button> <span class="muted small">' + (it.kind === "area" ? "area" : "point") + "</span>" +
        (ro ? "" : ' <button type="button" class="btn small" data-edit-item="' + it.id + '">Edit</button>') + "</li>";
    }).join("") : '<li class="muted small">No places yet.</li>';
  }
  items.forEach(draw);
  renderList();
  if (items.length) map.fitBounds(group.getBounds().pad(0.2), { maxZoom: 14 });

  document.addEventListener("click", function (ev) {
    var z = ev.target.closest("[data-zoom]");
    if (z) {
      var layer = layers[z.getAttribute("data-zoom")];
      if (layer) {
        if (layer.getLatLng) map.setView(layer.getLatLng(), Math.max(map.getZoom(), 14));
        else map.fitBounds(layer.getBounds().pad(0.2));
        layer.openPopup ? layer.openPopup() : null;
      }
    }
    var e = ev.target.closest("[data-edit-item]");
    if (e && !ro) { map.closePopup(); edit(+e.getAttribute("data-edit-item")); }
  });
  if (ro) return;

  // --- adding -------------------------------------------------------------------------------
  var mode = null, corners = [], sketch = null, pendingGeom = null, editing = null;
  var form = $("[data-item-form]"), hint = $("[data-hint]");
  var pending = L.layerGroup().addTo(map);

  function setMode(m) {
    mode = m;
    document.querySelectorAll("[data-mode]").forEach(function (b) {
      b.classList.toggle("on", b.getAttribute("data-mode") === m);
    });
    $("[data-area-row]").hidden = m !== "area";
    el.classList.toggle("pl-picking", !!m);
    if (m === "point") hint.textContent = "Tap the map where it is.";
    if (m === "area") { corners = []; drawSketch(); hint.textContent = "Tap each corner of the area, then Finish area."; }
    if (!m) hint.innerHTML = "Find an address, or choose <b>Add a point</b> and tap the map, or <b>Draw an area</b> and tap its corners.";
  }
  function drawSketch() {
    pending.clearLayers();
    if (corners.length) {
      sketch = corners.length > 2 ? L.polygon(corners, { color: color, dashArray: "4 4", weight: 2, fillOpacity: 0.1 })
        : L.polyline(corners, { color: color, dashArray: "4 4", weight: 2 });
      pending.addLayer(sketch);
      corners.forEach(function (c) { pending.addLayer(L.circleMarker(c, { radius: 4, color: color, fillOpacity: 1 })); });
    }
    $("[data-area-count]").textContent = corners.length + " corner" + (corners.length === 1 ? "" : "s");
  }
  function pointAt(lat, lon, zoom) {
    pending.clearLayers();
    pendingGeom = { type: "Point", coordinates: [lon, lat] };
    // Not saved yet: drag it to fine-tune before saving.
    var pin = L.marker([lat, lon], { draggable: true, icon: L.divIcon({ className: "pl-marker pl-marker-dot pl-pending", iconSize: [18, 18],
      html: '<span style="background:' + esc(color) + '"></span>' }) });
    pin.on("dragend", function () {
      var p = pin.getLatLng();
      pendingGeom = { type: "Point", coordinates: [p.lng, p.lat] };
      $("[data-geom-note]").textContent = "Point at " + p.lat.toFixed(5) + ", " + p.lng.toFixed(5);
    });
    pending.addLayer(pin);
    if (zoom) map.setView([lat, lon], Math.max(map.getZoom(), 14));
    setMode(null);
    openForm(editing, "Point at " + lat.toFixed(5) + ", " + lon.toFixed(5));
  }
  map.on("click", function (e) {
    if (mode === "point") pointAt(e.latlng.lat, e.latlng.lng);
    else if (mode === "area") {
      if (corners.length >= cfg.maxPoints) return;
      corners.push([e.latlng.lat, e.latlng.lng]);
      drawSketch();
    }
  });
  document.querySelectorAll("[data-mode]").forEach(function (b) {
    b.addEventListener("click", function () {
      var m = b.getAttribute("data-mode");
      closeForm();
      setMode(mode === m ? null : m);
    });
  });
  $("[data-undo]").addEventListener("click", function () { corners.pop(); drawSketch(); });
  $("[data-cancel]").addEventListener("click", function () { corners = []; pending.clearLayers(); setMode(null); });
  $("[data-finish]").addEventListener("click", function () {
    if (corners.length < 3) { hint.textContent = "An area needs at least three corners."; return; }
    var ring = corners.map(function (c) { return [c[1], c[0]]; });
    ring.push(ring[0]);
    pendingGeom = { type: "Polygon", coordinates: [ring] };
    var n = corners.length;
    setMode(null);
    openForm(editing, "Area with " + n + " corners");
  });
  function status(text, bad) {
    var s = $("[data-form-status]"); s.textContent = text || ""; s.classList.toggle("err", !!bad);
  }
  $("[data-find]").addEventListener("click", function () {
    var q = $("[data-address]").value.trim();
    if (!q || !cfg.lookupUrl) return;
    hint.textContent = "Looking it up…";
    fetch(cfg.lookupUrl + "?q=" + encodeURIComponent(q), { credentials: "same-origin" })
      .then(function (r) { return r.json(); })
      .then(function (b) {
        if (!b.ok) { hint.textContent = b.error || "Not found."; return; }
        // A new place found by address: its name starts as what was typed (change it before saving).
        var fresh = !editing;
        pointAt(b.lat, b.lon, true);
        if (fresh && !form.name.value) form.name.value = q.slice(0, 100);
        $("[data-geom-note]").textContent = "Found: " + q + " (check the pin; drag it if it's off)";
      })
      .catch(function () { hint.textContent = "Couldn't reach the server."; });
  });
  $("[data-address]").addEventListener("keydown", function (ev) {
    if (ev.key === "Enter") { ev.preventDefault(); $("[data-find]").click(); }
  });
  if (!cfg.lookupUrl) $("[data-address]").hidden = $("[data-find]").hidden = true;
  $("[data-here]").addEventListener("click", function () {
    if (!navigator.geolocation) { hint.textContent = "This browser can't share its location."; return; }
    hint.textContent = "Getting your location…";
    navigator.geolocation.getCurrentPosition(function (pos) {
      pointAt(pos.coords.latitude, pos.coords.longitude, true);
    }, function () { hint.textContent = "Location not available (permission denied?)."; },
    { enableHighAccuracy: true, timeout: 15000 });
  });

  // --- the place form -----------------------------------------------------------------------
  var emojiGrid = $("[data-emoji-grid]");
  emojiGrid.innerHTML = cfg.emoji.map(function (e) {
    return '<button type="button" class="pl-emoji" data-emoji="' + esc(e) + '">' + esc(e) + "</button>";
  }).join("");
  emojiGrid.addEventListener("click", function (ev) {
    var b = ev.target.closest("[data-emoji]");
    if (b) { form.emoji.value = b.getAttribute("data-emoji"); markEmoji(); }
  });
  function markEmoji() {
    emojiGrid.querySelectorAll("[data-emoji]").forEach(function (b) {
      b.classList.toggle("on", b.getAttribute("data-emoji") === form.emoji.value);
    });
  }
  form.emoji.addEventListener("input", markEmoji);

  var icons = null;
  function loadIcons() {
    return fetch(cfg.iconsUrl, { credentials: "same-origin" }).then(function (r) { return r.json(); })
      .then(function (b) { icons = b.icons || []; renderIcons(); });
  }
  function renderIcons() {
    var grid = $("[data-icon-grid]");
    grid.innerHTML = icons.length ? icons.map(function (i) {
      return '<button type="button" class="pl-icon' + (String(i.id) === form.icon.value ? " on" : "") + '" data-icon-id="' + i.id +
        '" title="' + esc(i.name || "Icon") + (i.mine && !i.public ? " (yours, private)" : "") + '"><img src="' + esc(i.url) + '" alt="' + esc(i.name) + '"></button>';
    }).join("") : '<span class="muted small">No icons yet: upload one.</span>';
  }
  $("[data-icon-grid]").addEventListener("click", function (ev) {
    var b = ev.target.closest("[data-icon-id]");
    if (b) { form.icon.value = b.getAttribute("data-icon-id"); renderIcons(); }
  });
  $("[data-icon-upload]").addEventListener("change", function (ev) {
    var f = ev.target.files[0];
    if (!f) return;
    var fd = new FormData();
    fd.append("icon", f);
    fd.append("name", f.name);
    status("Uploading…");
    fetch(cfg.iconsUrl, { method: "POST", body: fd, credentials: "same-origin", headers: { "X-CSRFToken": csrf } })
      .then(function (r) { return r.json(); })
      .then(function (b) {
        ev.target.value = "";
        if (!b.ok) { status(b.error || "Couldn't add that icon.", true); return; }
        status("Icon added.");
        if (!icons.some(function (i) { return i.id === b.icon.id; })) icons.unshift(b.icon);
        form.icon.value = b.icon.id;
        renderIcons();
      })
      .catch(function () { status("Couldn't reach the server.", true); });
  });
  function iconTab(tab) {
    document.querySelectorAll("[data-icon-tab]").forEach(function (b) { b.classList.toggle("primary", b.getAttribute("data-icon-tab") === tab); });
    document.querySelectorAll("[data-icon-pane]").forEach(function (p) { p.hidden = p.getAttribute("data-icon-pane") !== tab; });
    form.setAttribute("data-icon-kind", tab);
    if (tab === "icons" && icons === null) loadIcons();
  }
  document.querySelectorAll("[data-icon-tab]").forEach(function (b) {
    b.addEventListener("click", function () { iconTab(b.getAttribute("data-icon-tab")); });
  });

  function openForm(it, geomNote) {
    form.hidden = false;
    $("[data-form-title]").textContent = it ? "Edit " + it.name : "New place";
    if (!form.getAttribute("data-open")) {
      form.name.value = it ? it.name : "";
      form.comments.value = it ? it.comments : "";
      form.emoji.value = it ? it.emoji : "";
      form.icon.value = it && it.icon ? it.icon : "";
      iconTab(it && it.icon ? "icons" : it && !it.emoji ? "none" : "emoji");
      markEmoji();
    }
    form.setAttribute("data-open", "1");
    $("[data-geom-note]").textContent = geomNote || "";
    $("[data-delete]").hidden = !it;
    $("[data-redraw]").hidden = !(it && it.kind === "area");
    status("");
    form.name.focus();
  }
  function closeForm() {
    form.hidden = true;
    form.removeAttribute("data-open");
    editing = null; pendingGeom = null;
    pending.clearLayers();
  }
  function edit(id) {
    var it = items.filter(function (x) { return x.id === id; })[0];
    if (!it) return;
    closeForm();
    setMode(null);
    editing = it;
    openForm(it, it.kind === "area" ? "Area (Redraw to change its shape)" : "Point (drag it on the map to move it)");
  }
  $("[data-form-cancel]").addEventListener("click", function () { closeForm(); setMode(null); });
  $("[data-redraw]").addEventListener("click", function () { setMode("area"); });
  $("[data-delete]").addEventListener("click", function () {
    if (!editing || !confirm("Delete " + editing.name + "?")) return;
    var it = editing;
    fetch(cfg.itemsUrl + it.id + "/", { method: "DELETE", credentials: "same-origin", headers: { "X-CSRFToken": csrf } })
      .then(function (r) { return r.json(); })
      .then(function (b) {
        if (!b.ok) { status("Couldn't delete it.", true); return; }
        group.removeLayer(layers[it.id]); delete layers[it.id];
        items = items.filter(function (x) { return x.id !== it.id; });
        renderList(); closeForm();
      });
  });

  function payload(it, geometry, fromForm) {
    var kind = form.getAttribute("data-icon-kind");
    var body = !fromForm ? { name: it.name, comments: it.comments, emoji: it.emoji, icon: it.icon }
      : { name: form.name.value, comments: form.comments.value,
          emoji: kind === "emoji" ? form.emoji.value : "", icon: kind === "icons" ? form.icon.value : "" };
    if (geometry) body.geometry = geometry;
    return body;
  }
  // fromForm: the form's fields; otherwise the place as it is (a dragged point).
  function save(it, geometry, done, fromForm) {
    var url = it ? cfg.itemsUrl + it.id + "/" : cfg.itemsUrl;
    return fetch(url, {
      method: "POST", credentials: "same-origin",
      headers: { "Content-Type": "application/json", "X-CSRFToken": csrf },
      body: JSON.stringify(payload(it, geometry, fromForm)),
    }).then(function (r) { return r.json(); }).then(function (b) {
      if (!b.ok) { status(b.error || "Couldn't save it.", true); if (it) draw(it); return null; }
      var saved = b.item;
      items = items.filter(function (x) { return x.id !== saved.id; });
      items.push(saved);
      items.sort(function (a, c) { return a.id - c.id; });
      if (editing && editing.id === saved.id) editing = saved;
      draw(saved);
      renderList();
      if (done) hint.textContent = done;
      return saved;
    }).catch(function () { status("Couldn't reach the server.", true); return null; });
  }
  form.addEventListener("submit", function (ev) {
    ev.preventDefault();
    if (!editing && !pendingGeom) { status("Put it on the map first.", true); return; }
    status("Saving…");
    save(editing, pendingGeom, null, true).then(function (saved) {
      if (saved) { closeForm(); setMode(null); hint.textContent = "Saved " + saved.name + "."; }
    });
  });
})();
