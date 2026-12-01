/* Storm report page (FR-131) with offline-safe sending (FR-132).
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
  var state = { hazard: null, lat: null, lon: null, source: null, accuracy: null };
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

  // --- map -----------------------------------------------------------------------------------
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

  // --- hazards, time ---------------------------------------------------------------------------
  var hazardsByCode = {};
  cfg.hazards.forEach(function (h) { hazardsByCode[h.code] = h; });
  var hazardButtons = document.querySelectorAll(".hazard-grid .hazard");

  function selectHazard(code) {
    state.hazard = code;
    hazardButtons.forEach(function (b) {
      var on = b.dataset.code === code;
      b.classList.toggle("on", on); b.setAttribute("aria-pressed", on ? "true" : "false");
    });
    var h = hazardsByCode[code];
    var row = $("magnitude-row");
    if (h && h.magnitude_label) {
      row.hidden = false;
      $("magnitude-label").textContent = h.magnitude_label + (h.magnitude_unit ? " (" + h.magnitude_unit + ")" : "");
      $("magnitude").step = h.magnitude_unit === "in" ? "0.25" : "1";
    } else {
      row.hidden = true; $("magnitude").value = "";
    }
    fieldError("hazard", "");
  }
  hazardButtons.forEach(function (b) { b.addEventListener("click", function () { selectHazard(b.dataset.code); }); });

  function utcNowLocalInput() { return new Date().toISOString().slice(0, 16); }
  $("time-now").addEventListener("click", function () { $("observed-at").value = utcNowLocalInput(); });

  function fieldError(name, text) {
    var el = document.querySelector('.field-error[data-for="' + name + '"]');
    if (el) el.textContent = text || "";
  }

  function resetForm(keepCallsign) {
    var cs = $("callsign").value;
    $("report-form").reset();
    if (keepCallsign) $("callsign").value = cs;
    selectHazard(null);
    $("observed-at").value = utcNowLocalInput();
    $("form-error").hidden = true;
  }

  function restoreToForm(item, errors) {
    $("callsign").value = item.callsign || "";
    selectHazard(item.hazard);
    $("magnitude").value = item.magnitude || "";
    if (item.lat != null) { setPin(item.lat, item.lon, item.location_source, item.accuracy_m); map.setView([item.lat, item.lon], 12); }
    $("observed-at").value = (item.observed_at || "").slice(0, 16);
    $("location-text").value = item.location_text || "";
    $("notes").value = item.notes || "";
    Object.keys(errors).forEach(function (k) { fieldError(k, errors[k]); });
    var general = errors.__all__;
    $("form-error").hidden = !general && !Object.keys(errors).length;
    $("form-error").textContent = general || "The server couldn't accept this report. Fix the marked fields and send again.";
    $("report-form").scrollIntoView({ behavior: "smooth" });
  }

  $("report-form").addEventListener("submit", function (e) {
    e.preventDefault();
    var problems = 0;
    ["hazard", "location", "observed_at", "magnitude"].forEach(function (k) { fieldError(k, ""); });
    if (!state.hazard) { fieldError("hazard", "Pick what you saw."); problems++; }
    if (state.lat == null) { fieldError("location", "Use your location or tap the map."); problems++; }
    var when = $("observed-at").value;
    if (!when) { fieldError("observed_at", "Enter the time (UTC)."); problems++; }
    if (problems) return;
    var h = hazardsByCode[state.hazard];
    var mag = $("magnitude").value;
    var item = {
      client_id: uuid(),
      user: cfg.userId,
      hazard: state.hazard,
      magnitude: mag,
      lat: state.lat, lon: state.lon,
      location_source: state.source, accuracy_m: state.accuracy,
      observed_at: when + ":00Z",
      callsign: $("callsign").value.trim().toUpperCase(),
      location_text: $("location-text").value.trim(),
      notes: $("notes").value.trim(),
      alert_id: cfg.alertId,
      test_event: cfg.testEvent,
    };
    item.summary = (cfg.testEvent ? "TEST " : "") + h.label + (mag ? " " + mag + " " + (h.magnitude_unit || "") : "") + " at " +
      when.slice(11, 16) + "Z" + (item.location_text ? " — " + item.location_text : "");
    var q = loadQueue(); q.push(item); saveQueue(q);  // saved BEFORE sending
    awaiting[item.client_id] = true;
    lastSent = null;
    resetForm(true);
    renderStatus();
    flush();
  });

  // Cancel: back to the home page; ask first if something has been filled in. Reports
  // already sent or still waiting to send are not affected.
  $("cancel-report").addEventListener("click", function (ev) {
    var started = state.hazard || $("notes").value.trim() || $("location-text").value.trim() || $("magnitude").value;
    if (started && !window.confirm("Discard this report? It hasn't been sent.")) ev.preventDefault();
  });

  // --- start -------------------------------------------------------------------------------------
  $("callsign").value = cfg.callsign || "";
  $("observed-at").value = utcNowLocalInput();
  renderStatus();
  flush();
  setInterval(flush, RETRY_MS);
  window.addEventListener("online", flush);
  window.addEventListener("offline", renderStatus);
  if ("serviceWorker" in navigator && cfg.swUrl) {
    navigator.serviceWorker.register(cfg.swUrl, { scope: cfg.swUrl.replace(/[^/]*$/, "") }).catch(function () {});
  }
})();
