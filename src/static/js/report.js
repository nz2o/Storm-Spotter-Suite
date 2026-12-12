/* Storm report page (FR-131): source, location, time (local), what happened; with
 * offline-safe sending (FR-132).
 *
 * A report is written to localStorage BEFORE it is sent, then sent with its own id. It
 * stays queued (and shown as "Not sent yet") until the server confirms it, retrying every
 * 15 s and whenever the browser comes back online. The server ignores repeats of the same
 * id, so a resend after a lost reply can't create a duplicate. Nothing is dropped silently:
 * a report the server rejects as invalid is put back into the form with the reasons.
 *
 * Photos (FR-56) are shrunk on the device (to Config → Photos' size), kept in IndexedDB
 * with the report's id, and uploaded one by one once the server has the report; they
 * retry the same way. Edits send their new photos with the edit in one request.
 */
(function () {
  "use strict";
  var cfg = JSON.parse(document.getElementById("report-config").textContent);
  var QKEY = "sss-report-queue";
  var RETRY_MS = 15000;
  var $ = function (id) { return document.getElementById(id); };
  var state = { lat: null, lon: null, source: null, accuracy: null };
  var VERSION = 2;  // payload format; older queued items can't be resent as they are
  var sending = false;

  // --- queue -------------------------------------------------------------------------------
  function loadQueue() {
    try { return JSON.parse(localStorage.getItem(QKEY) || "[]"); } catch (e) { return []; }
  }
  function saveQueue(q) { localStorage.setItem(QKEY, JSON.stringify(q)); }
  function mine(item) { return String(item.user) === String(cfg.userId); }

  function uuid() {
    if (window.crypto && crypto.randomUUID) return crypto.randomUUID();
    var b = new Uint8Array(16); crypto.getRandomValues(b);
    b[6] = (b[6] & 15) | 64; b[8] = (b[8] & 63) | 128;
    var h = Array.prototype.map.call(b, function (x) { return (x + 256).toString(16).slice(1); }).join("");
    return h.slice(0, 8) + "-" + h.slice(8, 12) + "-" + h.slice(12, 16) + "-" + h.slice(16, 20) + "-" + h.slice(20);
  }

  function csrf() {
    var m = document.cookie.match(new RegExp("(?:^|; )" + cfg.csrfCookie + "=([^;]*)"));
    return m ? decodeURIComponent(m[1]) : "";
  }

  var lastSent = null, lastProblem = null;
  // Reports sent from this page visit: once the server has them all, go back to the home
  // page. While any is waiting (offline), stay here so it keeps retrying.
  var awaiting = {};

  // --- photos waiting to upload (IndexedDB; memory if that's unavailable) ---------------------
  var PKEY = "sss-photo-targets";  // report client id -> where its photos go
  var photoDb = null, memPhotos = {}, photoSending = false, photoPending = 0, photoProblem = null;
  function idb() {
    if (photoDb) return photoDb;
    photoDb = new Promise(function (resolve) {
      try {
        var req = indexedDB.open("sss-report-photos", 1);
        req.onupgradeneeded = function () { req.result.createObjectStore("photos", { keyPath: "key" }); };
        req.onsuccess = function () { resolve(req.result); };
        req.onerror = function () { resolve(null); };
      } catch (e) { resolve(null); }
    });
    return photoDb;
  }
  function photoPut(rec) {
    return idb().then(function (db) {
      if (!db) { memPhotos[rec.key] = rec; return; }
      return new Promise(function (resolve) {
        try {
          var t = db.transaction("photos", "readwrite");
          t.objectStore("photos").put(rec);
          t.oncomplete = function () { resolve(); };
          t.onerror = t.onabort = function () { memPhotos[rec.key] = rec; resolve(); };  // e.g. storage full
        } catch (e) { memPhotos[rec.key] = rec; resolve(); }
      });
    });
  }
  function photoAll() {
    return idb().then(function (db) {
      var mem = Object.keys(memPhotos).map(function (k) { return memPhotos[k]; });
      if (!db) return mem;
      return new Promise(function (resolve) {
        try {
          var req = db.transaction("photos", "readonly").objectStore("photos").getAll();
          req.onsuccess = function () { resolve(req.result.concat(mem)); };
          req.onerror = function () { resolve(mem); };
        } catch (e) { resolve(mem); }
      });
    });
  }
  function photoDel(key) {
    delete memPhotos[key];
    return idb().then(function (db) {
      if (!db) return;
      return new Promise(function (resolve) {
        try {
          var t = db.transaction("photos", "readwrite");
          t.objectStore("photos").delete(key);
          t.oncomplete = t.onerror = t.onabort = function () { resolve(); };
        } catch (e) { resolve(); }
      });
    });
  }
  function loadTargets() { try { return JSON.parse(localStorage.getItem(PKEY) || "{}"); } catch (e) { return {}; } }
  function saveTargets(t) { localStorage.setItem(PKEY, JSON.stringify(t)); }

  function sendPhoto(rec, url, last) {
    var fd = new FormData();
    fd.append("photo", rec.blob, rec.name || "photo.jpg");
    fd.append("key", rec.key);
    fd.append("last", last ? "1" : "0");
    if (rec.meta) fd.append("meta", JSON.stringify(rec.meta));
    return fetch(url, { method: "POST", credentials: "same-origin", headers: { "X-CSRFToken": csrf() }, body: fd })
      .then(function (resp) {
        if (resp.status === 200 || resp.status === 201) return photoDel(rec.key).then(function () { return true; });
        return resp.json().catch(function () { return null; }).then(function (body) {
          var permanent = resp.status === 400 || resp.status === 404 || resp.status === 413 || (resp.status === 403 && body && body.code === "closed");
          if (permanent) {
            photoProblem = "A photo wasn't added (" + (rec.name || "photo") + "): " + (body && body.error ? body.error : "HTTP " + resp.status) + ".";
            return photoDel(rec.key).then(function () { return true; });
          }
          if (resp.status === 403) photoProblem = body && body.error ? body.error : "Sign in again to send the photos (they stay saved).";
          return false;  // server trouble or signed out: retry later
        });
      }).catch(function () { return false; });
  }

  function flushPhotos() {
    if (photoSending) return;
    photoSending = true;
    photoAll().then(function (recs) {
      recs = recs.filter(function (r) { return String(r.user) === String(cfg.userId); });
      var targets = loadTargets();
      var queued = {};
      loadQueue().forEach(function (i) { queued[i.client_id] = true; });
      var stale = recs.filter(function (r) { return !targets[r.client_id] && !queued[r.client_id]; });
      recs = recs.filter(function (r) { return stale.indexOf(r) < 0; });
      photoPending = recs.length;
      var left = {};
      recs.forEach(function (r) { left[r.client_id] = (left[r.client_id] || 0) + 1; });
      var ready = recs.filter(function (r) { return targets[r.client_id]; });
      return Promise.all(stale.map(function (r) { return photoDel(r.key); })).then(function () {
        return ready.reduce(function (chain, rec) {
          return chain.then(function (ok) {
            if (!ok) return false;
            return sendPhoto(rec, targets[rec.client_id], left[rec.client_id] === 1).then(function (done) {
              if (done) { left[rec.client_id]--; photoPending--; }
              return done;
            });
          });
        }, Promise.resolve(true));
      }).then(function () {
        Object.keys(targets).forEach(function (cid) { if (!left[cid]) delete targets[cid]; });
        saveTargets(targets);
      });
    }).catch(function () {}).then(function () {
      photoSending = false;
      renderStatus();
      maybeGoHome();
    });
  }

  // Reports from this page visit are in, and so are their photos: back to the home page.
  function maybeGoHome() {
    var waiting = Object.keys(awaiting).filter(function (k) { return k !== "done"; });
    if (!awaiting.done || waiting.length || !cfg.homeUrl || photoProblem) return;
    if (photoPending || photoSending) return;
    window.location.assign(cfg.homeUrl);
  }

  function renderStatus() {
    var box = $("queue-status");
    var q = loadQueue();
    var html = "";
    var waiting = q.filter(mine);
    if (waiting.length) {
      html += '<div class="result warn"><b>Not sent yet — saved on this screen until it goes through.</b>';
      html += "<ul>" + waiting.map(function (i) { return "<li>" + escapeHtml(i.summary) + "</li>"; }).join("") + "</ul>";
      html += '<span class="small">' + (navigator.onLine ? "Retrying every 15 seconds." : "No connection; will send when you're back online.") + "</span>";
      if (lastProblem) html += '<div class="small err">' + escapeHtml(lastProblem) + "</div>";
      html += "</div>";
    }
    var others = q.length - waiting.length;
    if (others) html += '<p class="muted small">' + others + " unsent report(s) saved for another account on this device; they send when that account signs in.</p>";
    if (lastSent) html += '<div class="result ok">✓ Sent: ' + escapeHtml(lastSent) + "</div>";
    if (photoPending) html += '<div class="result warn">📷 Sending ' + photoPending + " photo" + (photoPending === 1 ? "" : "s") + "… keep this page open; they're saved and will retry.</div>";
    if (photoProblem) html += '<div class="result err small">' + escapeHtml(photoProblem) + ' <a href="' + escapeHtml(cfg.homeUrl || "/") + '">Continue</a></div>';
    box.innerHTML = html;
  }

  function escapeHtml(s) {
    return String(s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }

  function removeFromQueue(clientId) {
    saveQueue(loadQueue().filter(function (i) { return i.client_id !== clientId; }));
  }

  function flush() {
    if (sending) return;
    var q = loadQueue().filter(mine);
    if (!q.length) {
      renderStatus();
      flushPhotos();
      return;
    }
    sending = true;
    var item = q[0];
    fetch(cfg.submitUrl, {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json", "X-CSRFToken": csrf() },
      body: JSON.stringify(item),
    }).then(function (resp) {
      var isJson = (resp.headers.get("Content-Type") || "").indexOf("application/json") !== -1;
      return (isJson ? resp.json() : Promise.resolve(null)).then(function (body) {
        if (resp.status === 200 || resp.status === 201) {
          if (body && body.photos_url) { var t = loadTargets(); t[item.client_id] = body.photos_url; saveTargets(t); }
          removeFromQueue(item.client_id);
          lastSent = item.summary; lastProblem = null;
          if (awaiting[item.client_id]) { delete awaiting[item.client_id]; awaiting.done = true; }
          return true;  // continue with the next one
        }
        if (resp.status === 400 && body && body.code === "invalid") {
          // Can never succeed as-is: put it back in the form to fix.
          removeFromQueue(item.client_id);
          delete awaiting[item.client_id];
          restoreToForm(item, body.errors || {});
          lastProblem = null;
          return true;
        }
        if (resp.status === 403) {
          lastProblem = body && body.error ? body.error : "Your session ended: reload this page (the report stays saved).";
        } else if (resp.status === 429 && body) {
          lastProblem = body.error;
        } else {
          lastProblem = "Server problem (" + resp.status + "); will retry.";
        }
        return false;
      });
    }).catch(function () {
      lastProblem = null;  // offline / unreachable: just retry
      return false;
    }).then(function (keepGoing) {
      sending = false;
      renderStatus();
      if (keepGoing) flush();
    });
  }

  // --- helpers -----------------------------------------------------------------------------
  var form = $("report-form");
  function q(sel, root) { return (root || document).querySelector(sel); }
  function qa(sel, root) { return Array.prototype.slice.call((root || document).querySelectorAll(sel)); }
  function val(id) { var el = $(id); return el ? el.value.trim() : ""; }
  function fieldError(name, text) {
    var el = q('.field-error[data-for="' + name + '"]');
    if (el) el.textContent = text || "";
  }
  function clearErrors() { qa(".field-error").forEach(function (e) { e.textContent = ""; }); $("form-error").hidden = true; }
  function setRecap(name, text, ok) {
    var el = q('[data-recap="' + name + '"]');
    if (el) { el.textContent = text || ""; el.classList.toggle("ok", !!ok); }
  }
  function openSection(id) { var d = $(id); if (d) d.open = true; }

  // --- 0. source ------------------------------------------------------------------------------
  function sourceType() { return $("source-type").value; }
  function syncSource() {
    var t = sourceType();
    qa("[data-source-for]").forEach(function (el) {
      el.hidden = el.getAttribute("data-source-for").split(" ").indexOf(t) < 0;
    });
  }
  $("source-type").addEventListener("change", syncSource);

  // --- 1. location ----------------------------------------------------------------------------
  if (cfg.markerIcon) {
    L.Icon.Default.imagePath = "";
    L.Icon.Default.mergeOptions(cfg.markerIcon);
  }
  var map = L.map("report-map", { zoomControl: true }).setView(cfg.center, 9);
  // The site's Referrer-Policy is same-origin, which strips the Referer from cross-site tile
  // requests; OSM's tile policy blocks browser requests without one (403 "Blocked" tiles).
  // Send just our origin (no path) with tile requests.
  L.tileLayer(cfg.tileUrl, {
    maxZoom: 18,
    attribution: cfg.tileAttribution,
    referrerPolicy: "strict-origin-when-cross-origin",
  }).addTo(map);
  var marker = null, ring = null;

  function locMode() { var r = q('input[name="loc-mode"]:checked'); return r ? r.value : "pin"; }
  function syncLocMode() {
    var mode = locMode();
    qa("[data-loc-for]").forEach(function (el) {
      el.hidden = el.getAttribute("data-loc-for").split(" ").indexOf(mode) < 0;
    });
    setTimeout(function () { map.invalidateSize(); }, 50);
    if (mode !== "pin" && !textPoint) setNote(TEXT_HINT);
    locationChanged();
  }
  qa('input[name="loc-mode"]').forEach(function (r) {
    r.addEventListener("change", function () {
      // One method only: switching clears what the other methods had.
      clearPin();
      if (locMode() !== "cross_streets") { $("loc-street1").value = ""; $("loc-street2").value = ""; }
      if (locMode() !== "landmark") $("loc-landmark").value = "";
      syncLocMode();
    });
  });

  var PIN_HINT = "Or tap the map to place the pin, and drag it to adjust.";
  var TEXT_HINT = "Fill in the place, city and state and we'll show where we think it is.";
  function setNote(text) { $("location-note").textContent = text; }
  function removeMarker() {
    if (marker) { map.removeLayer(marker); marker = null; }
    if (ring) { map.removeLayer(ring); ring = null; }
  }
  function clearPin() {
    state.lat = state.lon = state.source = state.accuracy = null;
    textPoint = null; lookedUp = ""; $("loc-lookup").hidden = true;
    removeMarker();
    setNote(locMode() === "pin" ? PIN_HINT : TEXT_HINT);
  }
  function placeMarker(lat, lon) {
    if (!marker) {
      marker = L.marker([lat, lon], { draggable: true, autoPan: true }).addTo(map);
      marker.on("dragend", function () {
        var p = marker.getLatLng(); tapped(p.lat, p.lng);
      });
    } else {
      marker.setLatLng([lat, lon]);
    }
  }
  // The map tapped or the pin dragged: the reporter's own point, whichever method.
  function tapped(lat, lon) {
    if (locMode() === "pin") setPin(lat, lon, "map_tap", null);
    else setTextPin(lat, lon, "pinned");
  }
  function setPin(lat, lon, source, accuracy) {
    state.lat = lat; state.lon = lon; state.source = source; state.accuracy = accuracy;
    placeMarker(lat, lon);
    if (ring) { map.removeLayer(ring); ring = null; }
    if (accuracy) ring = L.circle([lat, lon], { radius: accuracy, weight: 1, fillOpacity: 0.08 }).addTo(map);
    $("location-note").textContent = lat.toFixed(4) + ", " + lon.toFixed(4) +
      (source === "device" ? " · from your device" + (accuracy ? " (±" + Math.round(accuracy) + " m)" : "") : " · placed on the map") +
      ". Drag the pin or tap the map to move it.";
    fieldError("location", "");
    locationChanged();
  }
  map.on("click", function (e) { tapped(e.latlng.lat, e.latlng.lng); });

  // --- Typed places (FR-115): look them up before sending and show the pin -------------------
  // textPoint: {lat, lon, how: "found" (the geocoder's, approximate) | "pinned" (theirs)}.
  var textPoint = null, lookedUp = "", lookupTimer = null, lookupSeq = 0;
  function placeKey() {
    var loc = locationPayload();
    if (loc.mode === "device" || loc.mode === "map_tap" || !locationComplete(loc)) return "";
    return [loc.mode, loc.street1 || "", loc.street2 || "", loc.landmark || "", loc.city, loc.state].join("|").toLowerCase();
  }
  function setTextPin(lat, lon, how, quiet) {
    textPoint = { lat: lat, lon: lon, how: how };
    if (ring) { map.removeLayer(ring); ring = null; }
    placeMarker(lat, lon);
    $("loc-lookup").hidden = how !== "pinned" || !placeKey();
    if (!quiet) {
      setNote(how === "found"
        ? "📍 Found it (approximately here). If that's not right, drag the pin or tap the map."
        : "📍 Your pin: " + lat.toFixed(4) + ", " + lon.toFixed(4) + ". It's sent with the place you typed.");
    }
    fieldError("location", "");
    locationChanged();
  }
  function lookup(force) {
    var key = placeKey();
    if (!key || !cfg.locateUrl) return;
    if (!force && (key === lookedUp || (textPoint && textPoint.how === "pinned"))) return;
    lookedUp = key;
    var loc = locationPayload(), seq = ++lookupSeq;
    var params = new URLSearchParams({ mode: loc.mode, city: loc.city, state: loc.state,
      street1: loc.street1 || "", street2: loc.street2 || "", landmark: loc.landmark || "" });
    setNote("Looking it up…");
    fetch(cfg.locateUrl + "?" + params.toString(), { credentials: "same-origin" })
      .then(function (r) { return r.json(); })
      .then(function (data) {
        if (seq !== lookupSeq || placeKey() !== key) return;  // they kept typing
        if (data.found) {
          setTextPin(data.lat, data.lon, "found");
          map.setView([data.lat, data.lon], Math.max(map.getZoom(), 15));
        } else {
          if (textPoint && textPoint.how === "found") { textPoint = null; removeMarker(); }
          setNote(data.off
            ? "Tap the map to place the pin if you like; otherwise it goes out as typed."
            : data.error ? data.error
            : "Couldn't find that place. Tap the map to place the pin, or send it as typed (it won't be on the map).");
          locationChanged();
        }
      })
      .catch(function () {
        if (seq !== lookupSeq) return;
        lookedUp = "";
        setNote("Can't look it up right now (no signal?). Tap the map to place the pin, or it'll be looked up after you send it.");
      });
  }
  function typedPlaceChanged() {
    // A new place: the old geocoded pin no longer applies (their own pin stays).
    if (textPoint && textPoint.how === "found" && placeKey() !== lookedUp) { textPoint = null; removeMarker(); }
    $("loc-lookup").hidden = !(textPoint && textPoint.how === "pinned" && placeKey());
    clearTimeout(lookupTimer);
    lookupTimer = setTimeout(function () { lookup(false); }, 900);
  }
  $("loc-lookup").addEventListener("click", function () {
    textPoint = null; removeMarker(); lookup(true);
  });

  $("use-location").addEventListener("click", function () {
    if (!navigator.geolocation) { $("location-note").textContent = "This browser can't share location; tap the map instead."; return; }
    var btn = this; btn.disabled = true; btn.textContent = "📍 Finding you…";
    navigator.geolocation.getCurrentPosition(function (pos) {
      setPin(pos.coords.latitude, pos.coords.longitude, "device", pos.coords.accuracy);
      map.setView([pos.coords.latitude, pos.coords.longitude], 13);
      btn.disabled = false; btn.textContent = "📍 Use my location";
    }, function (err) {
      $("location-note").textContent = "Couldn't get your location (" + err.message + "). Tap the map to place the pin.";
      btn.disabled = false; btn.textContent = "📍 Use my location";
    }, { enableHighAccuracy: true, timeout: 15000, maximumAge: 60000 });
  });

  function locationPayload() {
    var mode = locMode();
    var out = { comment: val("loc-comment") };
    if (mode === "pin") {
      out.mode = state.source === "device" ? "device" : "map_tap";
      out.lat = state.lat; out.lon = state.lon; out.accuracy_m = state.accuracy;
    } else {
      out.mode = mode;
      out.city = val("loc-city"); out.state = val("loc-state").toUpperCase();
      if (mode === "cross_streets") { out.street1 = val("loc-street1"); out.street2 = val("loc-street2"); }
      else out.landmark = val("loc-landmark");
      if (typeof textPoint !== "undefined" && textPoint) out.point = { lat: textPoint.lat, lon: textPoint.lon, how: textPoint.how };
    }
    return out;
  }
  function locationComplete(loc) {
    if (loc.mode === "device" || loc.mode === "map_tap") return loc.lat != null;
    var where = loc.city && /^[A-Z]{2}$/.test(loc.state);
    return loc.mode === "cross_streets" ? !!(where && loc.street1 && loc.street2) : !!(where && loc.landmark);
  }
  function locationText(loc) {
    if (loc.mode === "device" || loc.mode === "map_tap") {
      return loc.lat == null ? "" : (loc.mode === "device" ? "My location · " : "Pinned · ") + loc.lat.toFixed(3) + ", " + loc.lon.toFixed(3);
    }
    var place = loc.mode === "cross_streets" ? loc.street1 + " & " + loc.street2 : loc.landmark;
    return place + ", " + loc.city + " " + loc.state + (loc.point ? " · 📍" : "");
  }
  var autoOpened = false;
  function locationChanged() {
    var loc = locationPayload(), done = locationComplete(loc);
    setRecap("location", done ? "✓ " + locationText(loc) : "", done);
    // Once the place is given, open the next steps (time defaults to now).
    if (done && !autoOpened) { autoOpened = true; openSection("sec-time"); openSection("sec-what"); }
  }
  ["loc-street1", "loc-street2", "loc-landmark", "loc-city", "loc-state"].forEach(function (id) {
    $(id).addEventListener("input", function () { locationChanged(); typedPlaceChanged(); });
    $(id).addEventListener("change", function () { clearTimeout(lookupTimer); lookup(false); });
  });

  // --- 2. time (the reporter's local time zone) ----------------------------------------------
  function nowLocal() {
    // "Now" in the profile's zone, whatever zone the device is set to.
    var parts = {};
    new Intl.DateTimeFormat("en-CA", {
      timeZone: cfg.timeZone, year: "numeric", month: "2-digit", day: "2-digit",
      hour: "2-digit", minute: "2-digit", hourCycle: "h23",
    }).formatToParts(new Date()).forEach(function (p) { parts[p.type] = p.value; });
    return parts.year + "-" + parts.month + "-" + parts.day + "T" + parts.hour + ":" + parts.minute;
  }
  function timeChanged() {
    var v = $("observed-at").value;
    setRecap("time", v ? "✓ " + v.replace("T", " ") : "", !!v);
  }
  $("time-now").addEventListener("click", function () { $("observed-at").value = nowLocal(); timeChanged(); });
  $("observed-at").addEventListener("input", timeChanged);

  // --- 3. what happened ------------------------------------------------------------------------
  function category() { var r = q('input[name="category"]:checked'); return r ? r.value : ""; }
  function syncGroups() {
    var c = category();
    qa(".rf-group").forEach(function (g) { g.hidden = g.getAttribute("data-group") !== c; });
    whatChanged();
  }
  qa('input[name="category"]').forEach(function (r) { r.addEventListener("change", syncGroups); });

  function fieldValue(name) {
    var els = qa('[data-field="' + name + '"]');
    if (!els.length) return "";
    if (els[0].type === "radio") {
      var on = els.filter(function (e) { return e.checked; })[0];
      return on ? on.value : "";
    }
    return els[0].value.trim();
  }
  function syncDetails() {
    qa("[data-kind]").forEach(function (box) {
      var d = q('[data-detail-for="' + box.getAttribute("data-kind") + '"]');
      if (d) d.hidden = !box.checked;
    });
    qa("[data-show-if]").forEach(function (el) {
      var rule = el.getAttribute("data-show-if").split("=");
      el.hidden = fieldValue(rule[0]) !== rule[1];
    });
  }
  form.addEventListener("change", function (e) {
    if (e.target.matches("[data-kind], [data-field], input[name=rotation]")) { syncDetails(); whatChanged(); }
  });

  function checkedKinds() {
    var c = category();
    if (!c) return [];
    var group = q('.rf-group[data-group="' + c + '"]');
    var kinds = qa("[data-kind]", group).filter(function (b) { return b.checked; }).map(function (b) { return b.getAttribute("data-kind"); });
    if (c === "severe") {
      var rot = q('input[name="rotation"]:checked');
      if (rot && rot.value) kinds.unshift(rot.value);
    }
    return kinds;
  }
  function observationPayload(kind) {
    var o = { kind: kind };
    ["value", "value2", "method", "beaufort", "detail", "qualifier", "description"].forEach(function (f) {
      var v = fieldValue(kind + "." + f);
      if (v !== "") o[f] = v;
    });
    if (kind === "hail") {
      var size = fieldValue("hail.size");
      if (size === "measured") o.method = "measured";
      else if (size) { o.method = "chart"; o.detail = size; }
    }
    if ((kind === "wind" || kind === "wind_nonsevere") && !o.method) o.method = "estimated";
    return o;
  }
  function whatChanged() {
    var kinds = checkedKinds();
    setRecap("what", kinds.length ? "✓ " + kinds.map(function (k) { return cfg.kinds[k].label; }).join(", ") : "", kinds.length > 0);
  }

  // Client-side checks (the server repeats them all).
  function checkObservation(o) {
    var k = o.kind;
    if (cfg.kinds[k].needsText && !o.description) return "Describe it.";
    if (k === "hail" && !o.detail && !o.value) return "Pick the hail size.";
    if ((k === "wind" || k === "wind_nonsevere")) {
      if (o.method === "measured") {
        if (!o.value) return "Enter the measured speed.";
        if (!o.detail) return "What measured it?";
      } else if (!o.beaufort) return "Pick what the wind was doing.";
    }
    if (k === "flooding" && !o.detail) return "Pick the kind of flooding.";
    if (k === "lightning" && !o.detail) return "How often?";
    if (k === "temperature" && !o.value) return "Enter the temperature.";
    if (k === "power_outage" && !o.detail) return "How widespread?";
    if (k === "road_blocked" && !o.detail) return "Blocked by what?";
    return "";
  }

  // --- build / restore --------------------------------------------------------------------------
  function buildItem() {
    var c = category();
    var item = {
      v: VERSION,
      client_id: uuid(),
      user: cfg.userId,
      acknowledged: true,
      alert_id: cfg.alertId,
      test_event: cfg.testEvent,
      source: {
        type: sourceType(), name: val("source-name"), callsign: val("source-callsign").toUpperCase(),
        phone: val("source-phone"), url: val("source-url"), comment: val("source-comment"),
      },
      location: locationPayload(),
      observed_local: $("observed-at").value,
      time_zone: cfg.timeZone,
      category: c,
      observations: checkedKinds().map(observationPayload),
      notes: c ? (q('[data-notes="' + c + '"]').value || "").trim() : "",
      photos: photoPayload(),
    };
    if (c === "severe" && (val("cas-injuries") || val("cas-fatalities") || val("cas-notes"))) {
      item.casualties = { injuries: val("cas-injuries"), fatalities: val("cas-fatalities"), notes: val("cas-notes") };
    }
    return item;
  }

  var SECTION_OF = { source: "", location: "sec-location", observed_at: "sec-time", category: "sec-what", observations: "sec-what", photos: "sec-photos", photo_urls: "sec-photos" };
  function showErrors(errors) {
    Object.keys(errors).forEach(function (k) {
      fieldError(k, errors[k]);
      var sec = SECTION_OF[k];
      if (sec === undefined) sec = /^(obs_|casualties_)/.test(k) ? "sec-what" : /^location/.test(k) ? "sec-location" : "";
      if (sec) openSection(sec);
    });
  }

  function validateClient(item) {
    var errors = {};
    var s = item.source, src = cfg.sources[s.type];
    if (src.required === "callsign" && !s.callsign) errors.source_callsign = "Enter their callsign.";
    if (src.required === "name" && !s.name) errors.source_name = "Enter their name.";
    if (src.required === "url" && !/^https?:\/\//.test(s.url)) errors.source_url = "Paste the link to the post (https://…).";
    var loc = item.location;
    if (!locationComplete(loc)) {
      if (loc.mode === "device" || loc.mode === "map_tap") errors.location = "Use your location or tap the map to place the pin.";
      else {
        if (!loc.city) errors.location_city = "Enter the city or town.";
        if (!/^[A-Z]{2}$/.test(loc.state)) errors.location_state = "Enter the 2-letter state.";
        if (loc.mode === "cross_streets" && (!loc.street1 || !loc.street2)) errors.location_streets = "Enter both streets.";
        if (loc.mode === "landmark" && !loc.landmark) errors.location_landmark = "Enter the landmark.";
      }
    }
    if (!item.observed_local) errors.observed_at = "Enter the date and time it happened.";
    if (!item.category) errors.category = "Choose Severe, Non-severe or Misc.";
    else if (!item.observations.length) errors.observations = "Tick at least one thing you saw.";
    item.observations.forEach(function (o) {
      var problem = checkObservation(o);
      if (problem) errors["obs_" + o.kind] = problem;
    });
    var ph = item.photos;
    if (ph.urls.length > P.maxLinks) errors.photo_urls = "Give up to " + P.maxLinks + " links.";
    else if (ph.urls.some(function (u) { return !/^https?:\/\/\S+$/.test(u); })) errors.photo_urls = "Each link should be a full web address (https://…).";
    if (keptExisting() + picked.length > P.maxPhotos) errors.photos = "Up to " + P.maxPhotos + " photos.";
    return errors;
  }

  function summarize(item) {
    var what = item.observations.map(function (o) { return cfg.kinds[o.kind].label; }).join(", ");
    return (cfg.testEvent ? "TEST " : "") + what + " at " + item.observed_local.slice(11, 16) +
      " — " + locationText(item.location);
  }

  function resetForm() {
    form.reset();
    clearPin();
    autoOpened = false;
    ["sec-time", "sec-what"].forEach(function (id) { $(id).open = false; });
    if ($("sec-photos")) $("sec-photos").open = false;
    $("sec-location").open = true;
    $("observed-at").value = nowLocal();
    picked = []; removeIds = {};
    syncSource(); syncLocMode(); syncGroups(); syncDetails(); timeChanged(); syncPhotos();
    clearErrors();
  }

  function setField(name, value) {
    qa('[data-field="' + name + '"]').forEach(function (el) {
      if (el.type === "radio") el.checked = String(el.value) === String(value);
      else el.value = value == null ? "" : value;
    });
  }
  function restoreToForm(item, errors, quiet) {
    if (item.v !== VERSION) {
      lastProblem = "An older unsent report (" + (item.summary || "unknown") + ") couldn't be sent in the new format; please re-enter it.";
      return;
    }
    resetForm();
    var s = item.source || {};
    $("source-type").value = s.type || "self";
    $("source-name").value = s.name || ""; $("source-callsign").value = s.callsign || "";
    $("source-phone").value = s.phone || ""; $("source-url").value = s.url || ""; $("source-comment").value = s.comment || "";
    var loc = item.location || {};
    var mode = loc.mode === "device" || loc.mode === "map_tap" ? "pin" : loc.mode;
    qa('input[name="loc-mode"]').forEach(function (r) { r.checked = r.value === mode; });
    if (mode === "pin" && loc.lat != null) { setPin(loc.lat, loc.lon, loc.mode, loc.accuracy_m); map.setView([loc.lat, loc.lon], 12); }
    $("loc-street1").value = loc.street1 || ""; $("loc-street2").value = loc.street2 || "";
    $("loc-landmark").value = loc.landmark || ""; $("loc-city").value = loc.city || "";
    $("loc-state").value = loc.state || ""; $("loc-comment").value = loc.comment || "";
    if (mode !== "pin" && loc.point && loc.point.lat != null) {
      setTextPin(loc.point.lat, loc.point.lon, loc.point.how === "pinned" ? "pinned" : "found");
      lookedUp = placeKey();
      map.setView([loc.point.lat, loc.point.lon], 15);
    }
    $("observed-at").value = item.observed_local || nowLocal();
    qa('input[name="category"]').forEach(function (r) { r.checked = r.value === item.category; });
    (item.observations || []).forEach(function (o) {
      if (cfg.rotationKinds.indexOf(o.kind) >= 0) {
        qa('input[name="rotation"]').forEach(function (r) { r.checked = r.value === o.kind; });
      } else {
        var box = q('[data-kind="' + o.kind + '"]'); if (box) box.checked = true;
      }
      Object.keys(o).forEach(function (f) { if (f !== "kind") setField(o.kind + "." + f, o[f]); });
      if (o.kind === "hail") setField("hail.size", o.method === "chart" ? o.detail : "measured");
    });
    if (item.category) q('[data-notes="' + item.category + '"]').value = item.notes || "";
    var cas = item.casualties || {};
    $("cas-injuries").value = cas.injuries || ""; $("cas-fatalities").value = cas.fatalities || ""; $("cas-notes").value = cas.notes || "";
    var ph = item.photos || {};
    qa('input[name="photo-status"]').forEach(function (r) { r.checked = r.value === (ph.status || ""); });
    if ($("photo-urls")) $("photo-urls").value = (ph.urls || []).join("\n");
    if (!quiet && item.client_id) reclaimPhotos(item.client_id);
    syncSource(); syncLocMode(); syncGroups(); syncDetails(); timeChanged(); syncPhotos();
    openSection("sec-time"); openSection("sec-what");
    showErrors(errors);
    if (quiet) return;
    var general = errors.__all__;
    $("form-error").hidden = false;
    $("form-error").textContent = general || "The server couldn't accept this report. Fix the marked fields and send again.";
    form.scrollIntoView({ behavior: "smooth" });
  }

  // Editing one's own report (FR-66): sent straight to the server, not queued offline.
  var saving = false;
  function saveEdit(item) {
    if (saving) return;
    saving = true;
    var btn = q("button.send"); if (btn) { btn.disabled = true; btn.textContent = "Saving…"; }
    function done(text) {
      saving = false;
      if (btn) { btn.disabled = false; btn.textContent = "Save changes"; }
      if (text) { $("form-error").hidden = false; $("form-error").textContent = text; form.scrollIntoView({ behavior: "smooth" }); }
    }
    var request = { method: "POST", credentials: "same-origin", headers: { "X-CSRFToken": csrf() } };
    if (picked.length) {
      var fd = new FormData();
      fd.append("data", JSON.stringify(item));
      picked.forEach(function (p) { fd.append("photo", p.blob, p.name); });
      fd.append("photo_meta", JSON.stringify(picked.map(function (p) { return p.meta || null; })));
      request.body = fd;
      if (btn) btn.textContent = "Saving (sending photos)…";
    } else {
      request.headers["Content-Type"] = "application/json";
      request.body = JSON.stringify(item);
    }
    fetch(cfg.edit.saveUrl, request).then(function (resp) {
      return resp.json().catch(function () { return null; }).then(function (body) {
        if (resp.ok && body && body.ok) { window.location.assign(body.next || cfg.edit.doneUrl); return; }
        if (resp.status === 400 && body && body.errors) {
          showErrors(body.errors);
          done(body.errors.__all__ || "Fix the marked fields and save again.");
          return;
        }
        done(body && body.error ? body.error : "Couldn't save (HTTP " + resp.status + "). Try again.");
      });
    }).catch(function () { done("Couldn't reach the server. Check your connection and save again."); });
  }

  form.addEventListener("submit", function (e) {
    e.preventDefault();
    clearErrors();
    var item = buildItem();
    var errors = validateClient(item);
    if (Object.keys(errors).length) {
      showErrors(errors);
      $("form-error").hidden = false;
      $("form-error").textContent = "Some details are missing — see the marked fields.";
      return;
    }
    if (cfg.edit) { saveEdit(item); return; }
    item.summary = summarize(item) + (picked.length ? " · 📷 " + picked.length : "");
    var files = picked.slice();
    var q2 = loadQueue(); q2.push(item); saveQueue(q2);  // saved BEFORE sending
    awaiting[item.client_id] = true;
    lastSent = null;
    photoProblem = null;
    resetForm();
    renderStatus();
    // Photos are stored with the report's id first, so they survive a closed page too.
    Promise.all(files.map(function (p, i) {
      return photoPut({ key: item.client_id + ":" + i, client_id: item.client_id, user: cfg.userId, blob: p.blob, name: p.name, meta: p.meta || null });
    })).then(function () { flush(); });
  });

  // Cancel: back to the home page; ask first if something has been filled in. Reports
  // already sent or still waiting to send are not affected.
  $("cancel-report").addEventListener("click", function (ev) {
    if (cfg.edit) {
      if (!window.confirm("Leave without saving your changes?")) ev.preventDefault();
      return;
    }
    var started = state.lat != null || category() || val("loc-street1") || val("loc-landmark") || val("source-name");
    if (started && !window.confirm("Discard this report? It hasn't been sent.")) ev.preventDefault();
  });

  // --- photos (FR-56) ------------------------------------------------------------------------------
  var P = cfg.photos || { enabled: false, maxPx: 0, maxMb: 15, maxPhotos: 5, maxLinks: 5 };
  var picked = [];     // [{blob, name, url}] chosen on this page, not sent yet
  var removeIds = {};  // editing: uploaded photos to remove
  function photoStatus() { var r = q('input[name="photo-status"]:checked'); return r ? r.value : ""; }
  function photoUrls() {
    var box = $("photo-urls");
    if (!box || photoStatus() !== "attached") return [];
    return box.value.split(/\s+/).map(function (u) { return u.trim(); }).filter(Boolean);
  }
  function existing() { return (cfg.edit && cfg.edit.photos) || []; }
  function keptExisting() { return existing().filter(function (p) { return !removeIds[p.id]; }).length; }
  function photoPayload() {
    var status = photoStatus();
    var attached = status === "attached";
    return {
      status: status,
      urls: photoUrls(),
      files: attached ? picked.length : 0,
      remove: Object.keys(removeIds).filter(function (k) { return removeIds[k]; }).map(Number)
        .concat(attached ? [] : existing().map(function (p) { return p.id; })),
    };
  }
  function syncPhotos() {
    var box = q("[data-photos-attach]");
    if (!box) return;
    var attached = photoStatus() === "attached";
    box.hidden = !attached;
    var n = keptExisting() + picked.length, links = photoUrls().length;
    var recap = attached ? (n ? "📷 " + n : "") + (links ? (n ? ", " : "") + links + " link" + (links === 1 ? "" : "s") : "") : "";
    var label = q('input[name="photo-status"]:checked');
    setRecap("photos", recap ? "✓ " + recap : (label && !attached ? "✓ " + label.parentNode.textContent.trim() : ""), true);
    var list = $("photo-picks");
    list.innerHTML = "";
    picked.forEach(function (p, i) {
      var div = document.createElement("div"); div.className = "photo-pick-item";
      var img = document.createElement("img"); img.src = p.url; img.alt = p.name; div.appendChild(img);
      var b = document.createElement("button"); b.type = "button"; b.className = "btn small"; b.textContent = "Remove";
      b.addEventListener("click", function () { URL.revokeObjectURL(p.url); picked.splice(i, 1); syncPhotos(); });
      div.appendChild(b); list.appendChild(div);
    });
    var ex = $("photo-existing");
    if (ex) {
      ex.innerHTML = "";
      ex.hidden = !existing().length;
      existing().forEach(function (p) {
        var div = document.createElement("div"); div.className = "photo-pick-item" + (removeIds[p.id] ? " removing" : "");
        if (p.thumb) { var img = document.createElement("img"); img.src = p.thumb; img.alt = "Photo"; div.appendChild(img); }
        if (p.hidden) { var h = document.createElement("span"); h.className = "small muted"; h.textContent = "Hidden by moderation"; div.appendChild(h); }
        var b = document.createElement("button"); b.type = "button"; b.className = "btn small";
        b.textContent = removeIds[p.id] ? "Keep" : "Remove";
        b.addEventListener("click", function () { removeIds[p.id] = !removeIds[p.id]; syncPhotos(); });
        div.appendChild(b); ex.appendChild(div);
      });
    }
  }
  // Shrink on the device (saves mobile data; also turns HEIC into JPEG where the browser
  // can read it). Anything it can't read is sent as it is, for the server to judge.
  function shrink(file) {
    if (!P.maxPx || !window.createImageBitmap) return Promise.resolve({ blob: file, name: file.name || "photo.jpg" });
    return createImageBitmap(file, { imageOrientation: "from-image" }).then(function (bmp) {
      var scale = Math.min(1, P.maxPx / Math.max(bmp.width, bmp.height));
      var c = document.createElement("canvas");
      c.width = Math.round(bmp.width * scale); c.height = Math.round(bmp.height * scale);
      var ctx = c.getContext("2d");
      ctx.fillStyle = "#fff"; ctx.fillRect(0, 0, c.width, c.height);
      ctx.drawImage(bmp, 0, 0, c.width, c.height);
      if (bmp.close) bmp.close();
      return new Promise(function (resolve) {
        c.toBlob(function (blob) {
          resolve(blob ? { blob: blob, name: (file.name || "photo").replace(/\.[^.]*$/, "") + ".jpg" } : { blob: file, name: file.name || "photo.jpg" });
        }, "image/jpeg", 0.88);
      });
    }).catch(function () { return { blob: file, name: file.name || "photo.jpg" }; });
  }
  // The photo's own time and GPS, read before shrinking drops them, for net control
  // (the server keeps them out of the files and shows them only to net control).
  function readExif(file) {
    if (!file || !file.slice || !/jpe?g/i.test((file.type || "") + (file.name || ""))) return Promise.resolve(null);
    var part = file.slice(0, 262144);
    var read = part.arrayBuffer ? part.arrayBuffer() : new Promise(function (resolve, reject) {
      var fr = new FileReader(); fr.onload = function () { resolve(fr.result); }; fr.onerror = reject; fr.readAsArrayBuffer(part);
    });
    return read.then(parseExif).catch(function () { return null; });
  }
  function parseExif(buf) {
    var v = new DataView(buf), n = v.byteLength, off = 2;
    if (n < 4 || v.getUint16(0) !== 0xFFD8) return null;
    while (off + 4 <= n) {
      var marker = v.getUint16(off), len = v.getUint16(off + 2);
      if ((marker & 0xFF00) !== 0xFF00 || marker === 0xFFDA) return null;
      if (marker === 0xFFE1 && off + 10 <= n && v.getUint32(off + 4) === 0x45786966) {
        return readTiff(v, off + 10, Math.min(n, off + 2 + len));
      }
      off += 2 + len;
    }
    return null;
  }
  function readTiff(v, t, end) {
    var le = v.getUint16(t) === 0x4949;
    function u16(o) { return v.getUint16(o, le); }
    function u32(o) { return v.getUint32(o, le); }
    function entries(ifd) {
      var out = {};
      if (!ifd || t + ifd + 2 > end) return out;
      var count = u16(t + ifd);
      for (var i = 0; i < count; i++) {
        var e = t + ifd + 2 + i * 12;
        if (e + 12 > end) break;
        out[u16(e)] = { type: u16(e + 2), count: u32(e + 4), at: e + 8 };
      }
      return out;
    }
    function ascii(en) {
      if (!en) return "";
      var o = en.count > 4 ? t + u32(en.at) : en.at, str = "";
      for (var i = 0; i < en.count && o + i < end; i++) { var c = v.getUint8(o + i); if (!c) break; str += String.fromCharCode(c); }
      return str;
    }
    function rationals(en) {
      if (!en || en.type !== 5 || en.count !== 3) return null;
      var o = t + u32(en.at), out = [];
      for (var i = 0; i < 3; i++) { if (o + 8 > end) return null; var d = u32(o + 4); out.push(d ? u32(o) / d : 0); o += 8; }
      return out;
    }
    var ifd0 = entries(u32(t + 4)), meta = {};
    if (ifd0[0x8769]) {
      var ex = entries(u32(ifd0[0x8769].at));
      meta.at = ascii(ex[0x9003]) || ascii(ifd0[0x0132]);
      meta.offset = ascii(ex[0x9011]);
    }
    if (ifd0[0x8825]) {
      var g = entries(u32(ifd0[0x8825].at)), la = rationals(g[2]), lo = rationals(g[4]);
      if (la && lo) {
        meta.lat = (la[0] + la[1] / 60 + la[2] / 3600) * (ascii(g[1]) === "S" ? -1 : 1);
        meta.lon = (lo[0] + lo[1] / 60 + lo[2] / 3600) * (ascii(g[3]) === "W" ? -1 : 1);
      }
    }
    return meta.at || meta.lat != null ? meta : null;
  }

  function reclaimPhotos(clientId) {
    // A report sent back to fix: its photos come back into the form.
    photoAll().then(function (recs) {
      recs.filter(function (r) { return r.client_id === clientId; }).forEach(function (r) {
        picked.push({ blob: r.blob, name: r.name, meta: r.meta || null, url: URL.createObjectURL(r.blob) });
        photoDel(r.key);
      });
      if (picked.length) {
        qa('input[name="photo-status"]').forEach(function (r) { r.checked = r.value === "attached"; });
        openSection("sec-photos");
      }
      syncPhotos();
    });
  }
  if ($("photo-files")) {
    $("photo-files").addEventListener("change", function (e) {
      var files = Array.prototype.slice.call(e.target.files || []);
      e.target.value = "";
      fieldError("photos", "");
      var room = P.maxPhotos - keptExisting() - picked.length;
      if (files.length > room) fieldError("photos", "Up to " + P.maxPhotos + " photos; the extra ones weren't added.");
      files.slice(0, Math.max(0, room)).reduce(function (chain, f) {
        return chain.then(function () {
          return Promise.all([shrink(f), readExif(f)]).then(function (both) {
            var p = both[0];
            p.meta = both[1];
            if (p.blob.size > P.maxMb * 1048576) { fieldError("photos", p.name + " is over " + P.maxMb + " MB."); return; }
            p.url = URL.createObjectURL(p.blob);
            picked.push(p);
            syncPhotos();
          });
        });
      }, Promise.resolve());
    });
    qa('input[name="photo-status"]').forEach(function (r) { r.addEventListener("change", syncPhotos); });
    $("photo-urls").addEventListener("input", syncPhotos);
  }

  // --- start -------------------------------------------------------------------------------------
  $("observed-at").value = nowLocal();
  syncSource(); syncLocMode(); syncGroups(); syncDetails(); timeChanged();
  if (cfg.edit) {
    restoreToForm(cfg.edit.item, {}, true);
    autoOpened = true;
    window.scrollTo(0, 0);
    return;  // nothing queued is sent from here; the report page does that
  }
  renderStatus();
  flush();
  setInterval(flush, RETRY_MS);
  setInterval(flushPhotos, RETRY_MS);
  window.addEventListener("online", flush);
  window.addEventListener("offline", renderStatus);
  if ("serviceWorker" in navigator && cfg.swUrl) {
    navigator.serviceWorker.register(cfg.swUrl, { scope: cfg.swUrl.replace(/[^/]*$/, "") }).catch(function () {});
  }
})();
