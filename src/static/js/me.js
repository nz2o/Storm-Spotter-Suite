/* "Me" on the live map (FR-85/86/87; owner decisions 2026-12-07): the viewer's status, where
   they are, and distances in nautical miles. live-map.js creates one per map:
   window.sssMe.create(map, cfg.me, cfg.myPlaces, opts).

   Status (kept with the account): Offline (not shown); Mobile / Responding / On site follow
   the device's location while the map is open; In service (travelling) asks whether to keep
   following, else takes the location once; Home = the Home place, else the profile ZIP;
   Work = the Work place, else Home, else ZIP; ULS comes later. If the device's location is
   refused or unavailable: Home, else ZIP (FR-86).

   The device position stays in the browser, except while the person is checked in to the
   active net in a moving status (the server says so): then it's sent, at most every 30 s or
   100 m, so net control sees it. */
(function () {
  "use strict";
  var NM = 1852, R = 6371008.8;
  var MOVING = { mobile: 1, responding: 1, on_site: 1 };
  var ICON = {
    offline: "", in_service: "🚗", responding: "🚨", on_site: "📍", mobile: "📱",
    home: "🏠", work: "💼", uls: "📻",
  };
  var POINTS = ["N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE", "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW"];

  function rad(d) { return d * Math.PI / 180; }
  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }

  // Great-circle distance (m) and initial bearing (deg) from a to b ({lat, lng}).
  function distance(a, b) {
    var dLat = rad(b.lat - a.lat), dLon = rad(b.lng - a.lng);
    var h = Math.pow(Math.sin(dLat / 2), 2) + Math.cos(rad(a.lat)) * Math.cos(rad(b.lat)) * Math.pow(Math.sin(dLon / 2), 2);
    return 2 * R * Math.asin(Math.min(1, Math.sqrt(h)));
  }
  function bearing(a, b) {
    var y = Math.sin(rad(b.lng - a.lng)) * Math.cos(rad(b.lat));
    var x = Math.cos(rad(a.lat)) * Math.sin(rad(b.lat)) - Math.sin(rad(a.lat)) * Math.cos(rad(b.lat)) * Math.cos(rad(b.lng - a.lng));
    return (Math.atan2(y, x) * 180 / Math.PI + 360) % 360;
  }
  function compass(deg) { return POINTS[Math.round(deg / 22.5) % 16]; }
  function nm(m) {
    var n = m / NM;
    return n < 10 ? n.toFixed(1) : String(Math.round(n));
  }

  // Polygons: flat [[lat,lng],...] rings from a Leaflet polygon's latlngs (any nesting).
  function rings(latlngs, out) {
    out = out || [];
    if (!latlngs || !latlngs.length) return out;
    if (latlngs[0] && latlngs[0].lat !== undefined) { out.push(latlngs); return out; }
    latlngs.forEach(function (x) { rings(x, out); });
    return out;
  }
  function inside(p, ring) {
    var hit = false;
    for (var i = 0, j = ring.length - 1; i < ring.length; j = i++) {
      var a = ring[i], b = ring[j];
      if ((a.lat > p.lat) !== (b.lat > p.lat) &&
          p.lng < (b.lng - a.lng) * (p.lat - a.lat) / (b.lat - a.lat) + a.lng) hit = !hit;
    }
    return hit;
  }
  // Nearest point on a ring's edges to p (flat projection around p: fine at these ranges).
  function nearestOnRing(p, ring) {
    var k = Math.cos(rad(p.lat)), best = null, bestD = Infinity;
    for (var i = 0; i < ring.length; i++) {
      var a = ring[i], b = ring[(i + 1) % ring.length];
      var ax = (a.lng - p.lng) * k, ay = a.lat - p.lat, bx = (b.lng - p.lng) * k, by = b.lat - p.lat;
      var dx = bx - ax, dy = by - ay, len = dx * dx + dy * dy;
      var t = len ? Math.max(0, Math.min(1, -(ax * dx + ay * dy) / len)) : 0;
      var x = ax + t * dx, y = ay + t * dy, d = x * x + y * y;
      if (d < bestD) { bestD = d; best = { lat: p.lat + y, lng: p.lng + x / k }; }
    }
    return best;
  }

  /* How far a map layer (polygon, group, marker) or a lat/lng is from here:
     {m: metres, deg: bearing, inside: bool}, or null. */
  function measure(here, target) {
    if (!here || !target) return null;
    if (target.getLayers) {
      var best = null;
      target.getLayers().forEach(function (l) {
        var r = measure(here, l);
        if (r && (!best || r.m < best.m)) best = r;
      });
      return best;
    }
    if (target.getLatLngs && !target.getLatLng) {
      var rs = rings(target.getLatLngs());
      // A polygon with holes is approximated by its rings (inside an outer ring = inside).
      if (target instanceof L.Polygon && rs.some(function (r) { return inside(here, r); })) {
        return { m: 0, deg: 0, inside: true };
      }
      var near = null, nearD = Infinity;
      rs.forEach(function (r) {
        var q = nearestOnRing(here, r);
        var d = q ? distance(here, q) : Infinity;
        if (d < nearD) { nearD = d; near = q; }
      });
      return near ? { m: nearD, deg: bearing(here, near), inside: false } : null;
    }
    var ll = target.getLatLng ? target.getLatLng() : target;
    if (!ll || isNaN(ll.lat) || isNaN(ll.lng)) return null;
    return { m: distance(here, ll), deg: bearing(here, ll), inside: false };
  }

  /* Text for it: "12.4 nm NE", "You're inside", "Here". */
  function describe(here, target) {
    var r = measure(here, target);
    if (!r) return "";
    if (r.inside) return "You're inside";
    if (r.m < 50) return "Here";
    return nm(r.m) + " nm " + compass(r.deg);
  }

  // Live tracking age (owner decision 2026-12-08): green < 5 min, yellow < 15, red < 1 h,
  // gray after, until the person's age-out.
  function ageColour(seconds) {
    return seconds < 300 ? "green" : seconds < 900 ? "yellow" : seconds < 3600 ? "red" : "gray";
  }

  function create(map, cfg, myPlaces, opts) {
    if (!cfg) return null;
    opts = opts || {};
    var SEND_EVERY = 60000;  // at most one recorded position a minute
    var status = cfg.status || "offline", tracking = !!cfg.tracking;
    var viaAprs = false;  // the last position came from their APRS station (FR-174)
    var here = null, source = "", accuracy = null, note = "", fixAt = null;
    var watchId = null, record = false, share = !!cfg.checkedIn, lastSentAt = 0, poll = null;
    var listeners = [];
    var marker = null, circle = null;

    // One live tracker per account: the browser that started live tracking remembers it.
    // Opening the map elsewhere (a computer while the phone tracks) must not send this
    // browser's own position over the phone's, nor turn tracking off by answering the
    // sign-in question. "Elsewhere" = tracking is on, this browser didn't start it, and a
    // device position came in the last ELSEWHERE_MINUTES; with nothing that recent, this
    // browser carries on tracking as before (one device, or its storage was cleared).
    var TRACKER_KEY = "sss.trackHere", ELSEWHERE_MINUTES = 10;
    // When tracking last changed here: a reply to a request sent soon after may have been
    // answered before the change reached the server, so it can't turn tracking off.
    var trackChangedAt = Date.now();
    // This browser's own random id, sent with every update; starting tracking here claims
    // the tracker's place (apps.accounts.presence._tracker), and a browser told another is
    // the tracker stops sending.
    var DEVICE_KEY = "sss.deviceId", deviceId = "", claimNext = false;
    try { deviceId = localStorage.getItem(DEVICE_KEY) || ""; } catch (e) { /* blocked */ }
    if (!deviceId) {
      deviceId = (window.crypto && crypto.randomUUID) ? crypto.randomUUID() : String(Math.random()).slice(2) + Date.now();
      try { localStorage.setItem(DEVICE_KEY, deviceId); } catch (e) { /* this page only */ }
    }
    function startedHere() { elsewhere = false; trackHere(true); trackChangedAt = Date.now(); claimNext = true; }
    function trackHere(on) {
      try {
        if (on === undefined) return localStorage.getItem(TRACKER_KEY) === "1";
        if (on) localStorage.setItem(TRACKER_KEY, "1"); else localStorage.removeItem(TRACKER_KEY);
      } catch (e) { /* storage blocked: behave as before */ }
      return false;
    }
    var elsewhere = (function () {
      var last = cfg.last, at = last && Date.parse(last.at);
      return !!(tracking && !trackHere() && last && last.source !== "aprs" && !isNaN(at) &&
        (Date.now() - at) / 60000 < ELSEWHERE_MINUTES);
    })();
    if (tracking && !elsewhere) trackHere(true);

    function place(kind) {
      var feats = (myPlaces && myPlaces.features) || [];
      for (var i = 0; i < feats.length; i++) {
        if (feats[i].properties && feats[i].properties.kind === kind) {
          var c = feats[i].geometry.coordinates;
          return L.latLng(c[1], c[0]);
        }
      }
      return null;
    }
    function zip() { return cfg.zip ? L.latLng(cfg.zip[0], cfg.zip[1]) : null; }
    function fallback(why) {
      var h = place("home");
      if (h) { set(h, "home place", null, why); return; }
      var z = zip();
      if (z) { set(z, "ZIP " + (cfg.zipCode || ""), null, why); return; }
      set(null, "", null, why ? why + " Add a Home place (Places → Home & Work) or a ZIP code on your profile to be placed on the map." : "");
    }

    function set(latlng, src, acc, why, at) {
      here = latlng; source = src; accuracy = acc; note = why || "";
      fixAt = (src === "device" || src === "last position") ? (at || Date.now()) : null;
      draw();
      listeners.forEach(function (fn) { try { fn(here); } catch (e) { /* keep going */ } });
    }
    function age() { return fixAt ? (Date.now() - fixAt) / 1000 : null; }
    function draw() {
      if (marker) { map.removeLayer(marker); marker = null; }
      if (circle) { map.removeLayer(circle); circle = null; }
      if (!here || status === "offline") return;
      var a = age(), colour = a === null ? "place" : ageColour(a);
      marker = L.marker(here, {
        pane: opts.pane || "markerPane", keyboard: false, zIndexOffset: 1000,
        icon: L.divIcon({ className: "me-icon me-" + colour + (tracking ? " me-live" : "") + (cfg.photo ? " me-photo" : ""),
          iconSize: cfg.photo ? [34, 34] : [28, 28],
          // Your profile photo, when you have one, with your status as a small badge.
          html: cfg.photo ? '<span><img src="' + esc(cfg.photo) + '" alt=""></span><b class="me-badge">' + (ICON[status] || "•") + "</b>"
            : "<span>" + (ICON[status] || "•") + "</span>" }),
      }).bindTooltip("You · " + esc(statusLabel()) + (source ? " (" + esc(source) + ")" : "") +
        (a !== null ? " · " + esc(ago(a)) : ""), { direction: "top" });
      marker.addTo(map);
      if (accuracy && accuracy > 30 && accuracy < 5000) {
        circle = L.circle(here, { radius: accuracy, pane: opts.pane || "markerPane", color: "#7cc4fa", weight: 1, fillOpacity: 0.08, interactive: false }).addTo(map);
      }
    }
    function ago(seconds) {
      if (seconds < 90) return "just now";
      if (seconds < 3600) return Math.round(seconds / 60) + " min ago";
      return (seconds / 3600).toFixed(1) + " h ago";
    }
    function statusLabel() {
      for (var i = 0; i < cfg.statuses.length; i++) if (cfg.statuses[i][0] === status) return cfg.statuses[i][1];
      return status;
    }

    function csrf() {
      try { return JSON.parse(document.body.getAttribute("hx-headers") || "{}")["X-CSRFToken"] || ""; }
      catch (e) { return ""; }
    }
    function post(body) {
      if (!cfg.presenceUrl) return;
      var sentAt = Date.now();
      body.device = deviceId;
      if (claimNext && tracking) { body.claim = true; claimNext = false; }
      fetch(cfg.presenceUrl, {
        method: "POST", credentials: "same-origin",
        headers: { "Content-Type": "application/json", "X-CSRFToken": csrf() },
        body: JSON.stringify(body),
      }).then(function (r) { return r.ok ? r.json() : null; })
        .then(function (d) {
          if (!d) return;
          var was = record;
          record = !!d.record; share = !!d.share;
          // Another browser started tracking since: this one stops sending.
          if (d.trackerElsewhere && watchId !== null && sentAt - trackChangedAt > 5000) {
            elsewhere = true; trackHere(false);
            apply();
          }
          // Stopped from another device (or the other device signed off): stop here too.
          if ("tracking" in d && !d.tracking && tracking && sentAt - trackChangedAt > 5000) {
            tracking = false; elsewhere = false; trackHere(false);
            if ("status" in d) status = d.status;
            apply();
          }
          if (cfg.net && "enRoute" in d) cfg.net.enRoute = d.enRoute;
          // Recording just became possible (checked in, under "only during nets"): send now.
          if (record && !was && tracking && here && source === "device") send(true);
          refreshNote();
          // My Alerts (home page) follows the new status or position.
          document.body.dispatchEvent(new CustomEvent("sss:presence-changed"));
        })
        .catch(function () { /* the next update tries again */ });
    }
    function send(force) {
      if (!tracking || !here || source !== "device") return;
      if (!force && Date.now() - lastSentAt < SEND_EVERY) return;
      lastSentAt = Date.now();
      post({ lat: here.lat, lon: here.lng, accuracy: accuracy });
    }

    function stopWatch() {
      if (watchId !== null && navigator.geolocation) navigator.geolocation.clearWatch(watchId);
      watchId = null;
      if (poll) { clearInterval(poll); poll = null; }
    }
    function denied(err) {
      var why = !navigator.geolocation ? "This browser can't give your location."
        : err && err.code === 1 ? "Location permission was refused."
        : "Your device couldn't find its location.";
      fallback(why);
    }
    function fromDevice(pos) {
      set(L.latLng(pos.coords.latitude, pos.coords.longitude), "device", Math.round(pos.coords.accuracy || 0));
      send(false);
    }
    function locateOnce() {
      if (!navigator.geolocation) { denied(); return; }
      navigator.geolocation.getCurrentPosition(fromDevice, denied, { enableHighAccuracy: true, timeout: 20000, maximumAge: 60000 });
    }
    function follow() {
      if (!navigator.geolocation) { denied(); return; }
      stopWatch();
      watchId = navigator.geolocation.watchPosition(fromDevice, denied, { enableHighAccuracy: true, timeout: 30000, maximumAge: 15000 });
      // Standing still sends no new fixes: send the last one again each minute, and learn
      // whether recording is on (e.g. someone checks the person in to a net).
      // A minute's timer can land just short of SEND_EVERY: then a plain check instead, so a
      // stop from another device still reaches this one within the minute.
      poll = setInterval(function () {
        if (record && here && source === "device" && Date.now() - lastSentAt >= SEND_EVERY - 2000) send(true);
        else post({});
      }, SEND_EVERY);
    }
    function lastPosition() {
      // Not tracking: the last recorded position, while it hasn't aged out.
      var last = cfg.last;
      if (!last) return false;
      var at = Date.parse(last.at);
      if (isNaN(at) || (Date.now() - at) / 60000 > (cfg.ageOutMinutes || 60)) return false;
      viaAprs = last.source === "aprs";
      set(L.latLng(last.lat, last.lon), "last position", last.accuracy, "", at);
      return true;
    }

    function apply() {
      stopWatch();
      if (status === "offline") { set(null, "", null, ""); return; }
      // Home and Work: the saved place from the profile, tracking or not (never the device).
      if (status === "home") { fallback(""); return; }
      if (status === "work") {
        var w = place("work");
        if (w) set(w, "work place", null, ""); else fallback("No Work place set.");
        return;
      }
      if (tracking && elsewhere) {
        if (!lastPosition()) fallback("");
        note = "Live tracking is on from another device; this one isn't sending its position.";
        refreshNote();
        return;
      }
      if (tracking) { follow(); return; }
      if (status === "uls") { fallback("ULS addresses aren't available yet."); return; }
      if (lastPosition()) return;
      if (status === "in_service") { locateOnce(); return; }
      fallback("");
    }

    function choose(value) {
      if (value === status && value !== "in_service") return;
      var body = { status: value };
      if (value === "in_service") {
        tracking = window.confirm("In service (travelling): start live tracking?\n\nOK = track while the map is open, Cancel = just place me once.");
        body.tracking = tracking;
        if (tracking) startedHere();
      } else if (MOVING[value]) {
        if (!tracking) startedHere();
        tracking = true;
      } else if (value === "offline" || value === "uls") {
        tracking = false;
        elsewhere = false; trackHere(false);
      }
      status = value;
      lastSentAt = 0;
      post(body);
      apply();
    }
    function setTracking(on) {
      // Home and Work stay as they are: tracking there is the saved place, not the device.
      if (on && (status === "offline" || status === "uls")) status = "mobile";
      tracking = !!on;
      if (tracking) startedHere(); else { elsewhere = false; trackHere(false); trackChangedAt = Date.now(); }
      lastSentAt = 0;
      post({ status: status, tracking: tracking });
      apply();
    }

    function controlsHtml() {
      var opts2 = cfg.statuses.map(function (s) {
        return '<option value="' + esc(s[0]) + '"' + (s[0] === status ? " selected" : "") + (s[2] ? "" : " disabled") + ">" +
          esc((ICON[s[0]] ? ICON[s[0]] + " " : "") + s[1]) + (s[2] ? "" : " (coming later)") + "</option>";
      }).join("");
      return '<div class="me-control"><label>My status <select data-me-status>' + opts2 + "</select></label>" +
        '<button type="button" class="btn small me-track" data-me-track></button>' +
        '<button type="button" class="btn small me-track" data-me-track-here hidden>▶ Track from this device</button>' +
        '<div class="small muted" data-me-note></div>' +
        (cfg.net ? '<div class="me-net" data-me-net></div>' : "") + "</div>";
    }

    // Checked in to a net: tell net control you're departing for somewhere, then arrived
    // (owner request 2026-12-08). Logged on the net and shown on its roster.
    var netSig = null;
    var DEPART = { in_service: "In service", responding: "Responding", mobile: "Mobile", on_site: "On site" };
    function netHtml() {
      var n = cfg.net, e = n.enRoute;
      if (e) {
        return '<div class="me-net-head">Net · ' + esc(n.callsign) + "</div>" +
          '<div class="small">On the way to <b>' + esc(e.to) + "</b>" +
          (e.eta ? ", ETA " + esc(window.sssTime.hm(e.eta)) : "") + "</div>" +
          '<button type="button" class="btn small me-net-btn" data-me-arrive>✓ Arrived</button>' +
          '<div class="small err" data-me-net-err></div>';
      }
      var depStatus = DEPART[status] ? status : "in_service";
      var depOpts = Object.keys(DEPART).map(function (k) {
        return '<option value="' + k + '"' + (k === depStatus ? " selected" : "") + ">" + esc((ICON[k] ? ICON[k] + " " : "") + DEPART[k]) + "</option>";
      }).join("");
      var opts3 = (n.home ? '<option value="home">Home</option>' : "") +
        (n.work ? '<option value="work">Work</option>' : "") + '<option value="other">Somewhere else…</option>';
      return '<div class="me-net-head">Net · ' + esc(n.callsign) + "</div>" +
        '<label class="small">Departing for <select data-me-dest>' + opts3 + "</select></label>" +
        '<input type="text" maxlength="200" placeholder="Where (e.g. Hwy 31 &amp; I-65)" data-me-dest-text' +
        (n.home || n.work ? " hidden" : "") + ">" +
        '<label class="small">Depart with status <select data-me-dep-status>' + depOpts + "</select></label>" +
        '<label class="small">ETA in minutes (optional) <input type="number" min="1" max="720" placeholder="e.g. 20" data-me-eta></label>' +
        '<label class="small me-check"><input type="checkbox" data-me-dep-track' + (tracking || !(n.home || n.work) ? " checked" : "") +
        "> Live tracking on the way</label>" +
        '<button type="button" class="btn small primary me-net-btn" data-me-depart>Tell net control</button>' +
        '<div class="small err" data-me-net-err></div>';
    }
    function syncNet(root) {
      var box = root.querySelector("[data-me-net]");
      if (!box || !cfg.net) return;
      var sig = JSON.stringify(cfg.net.enRoute || null);
      if (sig === netSig && box.firstChild) return;  // don't wipe what's being typed
      netSig = sig;
      box.innerHTML = netHtml();
    }
    function netSend(root, body) {
      var err = root.querySelector("[data-me-net-err]");
      if (err) err.textContent = "";
      fetch(cfg.net.url, {
        method: "POST", credentials: "same-origin",
        headers: { "Content-Type": "application/json", "X-CSRFToken": csrf() },
        body: JSON.stringify(body),
      }).then(function (r) { return r.json().then(function (d) { return { ok: r.ok, d: d }; }); })
        .then(function (res) {
          if (!res.ok) { if (err) err.textContent = res.d.error || "That didn't work."; return; }
          cfg.net.enRoute = res.d.enRoute;
          status = res.d.status; tracking = !!res.d.tracking; record = !!res.d.record;
          if (body.action === "depart" && tracking) startedHere();
          lastSentAt = 0;
          apply();
          syncControls(root);
          document.dispatchEvent(new CustomEvent("sss:net-changed"));
        })
        .catch(function () { if (err) err.textContent = "Couldn't reach the server; try again."; });
    }
    var controlRoot = null;
    function refreshNote() { if (controlRoot) syncControls(controlRoot); }
    function syncControls(root) {
      controlRoot = root;
      syncNet(root);
      var sel = root.querySelector("[data-me-status]");
      if (sel && document.activeElement !== sel) sel.value = status;
      var btn = root.querySelector("[data-me-track]");
      if (btn) {
        btn.textContent = tracking ? "■ Stop live tracking" : "▶ Start live tracking";
        btn.classList.toggle("on", tracking);
      }
      var here2 = root.querySelector("[data-me-track-here]");
      if (here2) here2.hidden = !(tracking && elsewhere);
      var n = root.querySelector("[data-me-note]");
      if (n) {
        var parts = [], a = age();
        if (status !== "offline") {
          parts.push(here ? "You're shown " + (source === "device" ? "from your device" + (accuracy ? " (±" + accuracy + " m)" : "")
            : source === "last position" ? "at your last position" + (viaAprs ? " via APRS" : "") + ", " + ago(a) : "at your " + source) : "Not placed yet");
          if (tracking) parts.push(record ? "recording" + (share ? "; net control sees you" : "")
            : cfg.recordMode === "net" ? "recorded only while checked in to a net" : "starting…");
        }
        if (note) parts.push(note);
        n.innerHTML = esc(parts.join(" · ")) +
          (note && cfg.homeWorkUrl && /Home place/.test(note) ? ' <a href="' + esc(cfg.homeWorkUrl) + '">Home &amp; Work</a>' : "") +
          (cfg.trailUrl ? (parts.length ? " · " : "") + '<a href="' + esc(cfg.trailUrl) + '?hours=24" data-trail-toggle data-trail-name="You"' +
            ' data-trail-label="Show my trail|Hide my trail">Show my trail</a> · <a href="' + esc(cfg.trailUrl) + '">History page</a>' : "");
        if (window.sssTrails) window.sssTrails.mark();
      }
    }
    function handle(target) {
      if (!target || !target.matches) return false;
      if (target.matches("[data-me-status]")) { choose(target.value); return true; }
      if (target.matches("[data-me-track]")) { setTracking(!tracking); return true; }
      if (target.matches("[data-me-track-here]")) { setTracking(true); return true; }
      var root = target.closest("[data-me-net]");
      if (root && target.matches("[data-me-dest]")) {
        root.querySelector("[data-me-dest-text]").hidden = target.value !== "other";
        if (target.value === "other") root.querySelector("[data-me-dest-text]").focus();
        return true;
      }
      if (root && target.matches("[data-me-depart]")) {
        var place = root.querySelector("[data-me-dest]").value;
        netSend(controlRoot, {
          action: "depart", place: place,
          destination: place === "other" ? root.querySelector("[data-me-dest-text]").value : "",
          eta: root.querySelector("[data-me-eta]").value,
          status: root.querySelector("[data-me-dep-status]").value,
          track: root.querySelector("[data-me-dep-track]").checked,
        });
        return true;
      }
      if (root && target.matches("[data-me-arrive]")) { netSend(controlRoot, { action: "arrive" }); return true; }
      return false;
    }

    // The age colour of the dot changes as time passes.
    setInterval(function () { if (fixAt) { if (!tracking && (Date.now() - fixAt) / 60000 > (cfg.ageOutMinutes || 60)) apply(); else draw(); refreshNote(); } }, 30000);

    // Signing in: the person's choice (start, ask, or don't track). Otherwise carry on as
    // the account left off; a tracking start asks the browser (its prompt is the consent).
    if (elsewhere) apply();  // another device tracks: the sign-in choice is for starting here
    else if (cfg.signIn === "start" && !tracking) setTracking(true);
    else if (cfg.signIn === "off" && tracking) setTracking(false);
    else if (cfg.signIn === "ask" && window.confirm("Start live tracking now?\n\nYou can start or stop it any time from your status menu at the top right, next to your name.") !== tracking) setTracking(!tracking);
    else apply();
    if (tracking) post({});

    // Where My Alerts thinks you are (home page; owner request 2026-12-19), when it isn't
    // where your own dot is: e.g. your FCC license address once your position is old.
    // Only you see it.
    var alertsMarker = null;
    function drawAlertsSpot() {
      var el = document.querySelector("#my-alerts [data-my-position]");
      if (alertsMarker) { map.removeLayer(alertsMarker); alertsMarker = null; }
      if (!el) return;
      var ll = el.getAttribute("data-my-position").split(",").map(Number);
      if (ll.length !== 2 || isNaN(ll[0]) || isNaN(ll[1])) return;
      var spot = L.latLng(ll[0], ll[1]);
      if (here && status !== "offline" && here.distanceTo(spot) < 100) return;  // the same place
      alertsMarker = L.marker(spot, {
        pane: opts.pane || "markerPane", keyboard: false, zIndexOffset: 900,
        icon: L.divIcon({ className: "me-alerts-icon", iconSize: [18, 18], html: "<span></span>" }),
      }).bindTooltip("Where My Alerts thinks you are · " + esc(el.getAttribute("data-my-position-label") || ""),
        { direction: "top" }).addTo(map);
    }
    document.body.addEventListener("htmx:afterSwap", function (ev) {
      if (ev.target && ev.target.id === "my-alerts") drawAlertsSpot();
    });
    listeners.push(drawAlertsSpot);
    drawAlertsSpot();

    return {
      here: function () { return here; },
      status: function () { return status; },
      tracking: function () { return tracking; },
      age: function () { return fixAt ? ageColour((Date.now() - fixAt) / 1000) : ""; },
      onChange: function (fn) { listeners.push(fn); },
      describe: function (target) { return describe(here, target); },
      distanceTo: function (latlng) { return here ? distance(here, latlng) : null; },
      metresTo: function (target) { var r = measure(here, target); return r ? r.m : null; },
      controlsHtml: controlsHtml,
      syncControls: syncControls,
      handle: handle,
    };
  }

  window.sssMe = { create: create, describe: describe, measure: measure, distance: distance, ageColour: ageColour };
})();
