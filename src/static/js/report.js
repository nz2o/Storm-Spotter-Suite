/* Storm report page (FR-131): source, location, time (local), what happened; with
 * offline-safe sending (FR-132).
 *
 * A report is written to localStorage BEFORE it is sent, then sent with its own id. It
 * stays queued (and shown as "Not sent yet") until the server confirms it, retrying every
 * 15 s and whenever the browser comes back online. The server ignores repeats of the same
 * id, so a resend after a lost reply can't create a duplicate. Nothing is dropped silently:
 * a report the server rejects as invalid is put back into the form with the reasons.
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
      var waiting = Object.keys(awaiting).filter(function (k) { return k !== "done"; });
      if (awaiting.done && !waiting.length && cfg.homeUrl) window.location.assign(cfg.homeUrl);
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
    if (mode === "pin") setTimeout(function () { map.invalidateSize(); }, 50);
    locationChanged();
  }
  qa('input[name="loc-mode"]').forEach(function (r) {
    r.addEventListener("change", function () {
      // One method only: switching clears what the other methods had.
      if (locMode() !== "pin") clearPin();
      if (locMode() !== "cross_streets") { $("loc-street1").value = ""; $("loc-street2").value = ""; }
      if (locMode() !== "landmark") $("loc-landmark").value = "";
      syncLocMode();
    });
  });

  function clearPin() {
    state.lat = state.lon = state.source = state.accuracy = null;
    if (marker) { map.removeLayer(marker); marker = null; }
    if (ring) { map.removeLayer(ring); ring = null; }
    $("location-note").textContent = "Or tap the map to place the pin, and drag it to adjust.";
  }
  function setPin(lat, lon, source, accuracy) {
    state.lat = lat; state.lon = lon; state.source = source; state.accuracy = accuracy;
    if (!marker) {
      marker = L.marker([lat, lon], { draggable: true, autoPan: true }).addTo(map);
      marker.on("dragend", function () {
        var p = marker.getLatLng(); setPin(p.lat, p.lng, "map_tap", null);
      });
    } else {
      marker.setLatLng([lat, lon]);
    }
    if (ring) { map.removeLayer(ring); ring = null; }
    if (accuracy) ring = L.circle([lat, lon], { radius: accuracy, weight: 1, fillOpacity: 0.08 }).addTo(map);
    $("location-note").textContent = lat.toFixed(4) + ", " + lon.toFixed(4) +
      (source === "device" ? " · from your device" + (accuracy ? " (±" + Math.round(accuracy) + " m)" : "") : " · placed on the map") +
      ". Drag the pin or tap the map to move it.";
    fieldError("location", "");
    locationChanged();
  }
  map.on("click", function (e) { setPin(e.latlng.lat, e.latlng.lng, "map_tap", null); });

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
    return place + ", " + loc.city + " " + loc.state;
  }
  var autoOpened = false;
  function locationChanged() {
    var loc = locationPayload(), done = locationComplete(loc);
    setRecap("location", done ? "✓ " + locationText(loc) : "", done);
    // Once the place is given, open the next steps (time defaults to now).
    if (done && !autoOpened) { autoOpened = true; openSection("sec-time"); openSection("sec-what"); }
  }
  ["loc-street1", "loc-street2", "loc-landmark", "loc-city", "loc-state"].forEach(function (id) {
    $(id).addEventListener("input", locationChanged);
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
    };
    if (c === "severe" && (val("cas-injuries") || val("cas-fatalities") || val("cas-notes"))) {
      item.casualties = { injuries: val("cas-injuries"), fatalities: val("cas-fatalities"), notes: val("cas-notes") };
    }
    return item;
  }

  var SECTION_OF = { source: "", location: "sec-location", observed_at: "sec-time", category: "sec-what", observations: "sec-what" };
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
    $("sec-location").open = true;
    $("observed-at").value = nowLocal();
    syncSource(); syncLocMode(); syncGroups(); syncDetails(); timeChanged();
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
    syncSource(); syncLocMode(); syncGroups(); syncDetails(); timeChanged();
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
    fetch(cfg.edit.saveUrl, {
      method: "POST", credentials: "same-origin",
      headers: { "Content-Type": "application/json", "X-CSRFToken": csrf() },
      body: JSON.stringify(item),
    }).then(function (resp) {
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
    item.summary = summarize(item);
    var q2 = loadQueue(); q2.push(item); saveQueue(q2);  // saved BEFORE sending
    awaiting[item.client_id] = true;
    lastSent = null;
    resetForm();
    renderStatus();
    flush();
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
  window.addEventListener("online", flush);
  window.addEventListener("offline", renderStatus);
  if ("serviceWorker" in navigator && cfg.swUrl) {
    navigator.serviceWorker.register(cfg.swUrl, { scope: cfg.swUrl.replace(/[^/]*$/, "") }).catch(function () {});
  }
})();
