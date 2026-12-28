/* Net control page (FR-125-130): elapsed timer, map layer tabs, quick-entry forms that
   clear after a successful send, and the panel refresh (htmx polls #net-poll; the server
   answers 204 when nothing changed). */
(function () {
  "use strict";

  // Elapsed net time, HH:MM:SS, from the header's data-since (re-read after each refresh).
  function pad(n) { return (n < 10 ? "0" : "") + n; }
  function tick() {
    var el = document.querySelector(".net-elapsed[data-since]");
    var since = el ? Date.parse(el.getAttribute("data-since")) : NaN;
    if (!isNaN(since)) {
      var s = Math.max(0, Math.floor((Date.now() - since) / 1000));
      el.textContent = pad(Math.floor(s / 3600)) + ":" + pad(Math.floor(s / 60) % 60) + ":" + pad(s % 60);
    }
    // Station ID countdown (MM:SS); past due it counts up, marked OVERDUE.
    var id = document.querySelector(".net-id-due[data-due]");
    var due = id ? Date.parse(id.getAttribute("data-due")) : NaN;
    if (!isNaN(due)) {
      var left = Math.round((due - Date.now()) / 1000), over = left < 0, a = Math.abs(left);
      id.textContent = (over ? "OVERDUE " : "") + pad(Math.floor(a / 60)) + ":" + pad(a % 60);
      id.closest(".net-id").classList.toggle("overdue", over);
      id.closest(".net-id").classList.toggle("soon", !over && left <= 60);
    }
  }
  tick();
  setInterval(tick, 1000);

  // Hold the refresh while someone is choosing a "not relayed" reason or ticking inside a
  // panel that is about to be replaced; it resumes on the next poll.
  document.body.addEventListener("htmx:beforeRequest", function (ev) {
    if (!ev.detail.elt || ev.detail.elt.id !== "net-poll") return;
    var active = document.activeElement;
    var busy = document.querySelector(".net-not-relayed[open]") ||  // Not relayed / Reject
      (active && active.closest && active.closest("#net-queue form, #net-stations form, #net-header form"));
    if (busy) ev.preventDefault();
  });

  var errorTimer = null;
  // After a successful action: clear the quick-entry form and put the cursor back.
  document.body.addEventListener("htmx:afterRequest", function (ev) {
    var form = ev.detail.elt;
    var xhr = ev.detail.xhr;
    if (!xhr) return;
    var result = xhr.getResponseHeader("X-Net-Result");
    if (result === "ok" && form && form.matches && form.matches("form[data-reset]")) {
      // Fields named in data-keep (the check-in type) stay as they were for the next one.
      var keep = {};
      (form.getAttribute("data-keep") || "").split(/\s+/).filter(Boolean).forEach(function (name) {
        var checked = form.querySelector("input[name='" + name + "']:checked");
        if (checked) keep[name] = checked.value;
      });
      form.reset();
      Object.keys(keep).forEach(function (name) {
        var radio = form.querySelector("input[name='" + name + "'][value='" + keep[name] + "']");
        if (radio) radio.checked = true;
      });
      clearPin(form);
      var first = form.querySelector("input[type=text]");
      if (first) first.focus();
      var box = form.closest("details");
      if (box) box.open = false;
    }
    if (result === "error") {
      clearTimeout(errorTimer);
      errorTimer = setTimeout(function () {
        var e = document.getElementById("net-error");
        if (e) e.textContent = "";
      }, 8000);
    }
    if (result === "ok" || (ev.detail.elt && ev.detail.elt.id === "net-poll" && xhr.status === 200)) {
      if (window.sssNetMap) window.sssNetMap.refresh();
      tick();
    }
  });

  // Panels arrive by out-of-band swap: restart the timer text at once, and if this person
  // just gained or lost control of the net (NCS taken over, net secured), reload so the
  // entry forms match.
  var operate = (document.getElementById("net-poll") || {}).dataset;
  operate = operate ? operate.operate : null;
  document.body.addEventListener("htmx:oobAfterSwap", function (ev) {
    tick();
    var el = ev.target;  // the new element (detail.target is the one it replaced)
    if (el && el.id === "net-poll" && operate !== null && el.dataset.operate !== operate) {
      window.location.reload();
    }
  });

  // --- Check-in form: keyboard and map pin ---------------------------------------------
  var checkin = document.querySelector(".net-checkin");
  function clearPin(form) {
    if (!form || !form.querySelector) return;
    var note = form.querySelector(".net-pin-note");
    if (!note) return;
    form.querySelector("input[name=lat]").value = "";
    form.querySelector("input[name=lon]").value = "";
    note.hidden = true; note.textContent = "";
  }
  if (checkin) {
    // On the type buttons: 1-5 pick directly, Enter checks in (radios don't submit on Enter).
    checkin.addEventListener("keydown", function (ev) {
      var t = ev.target;
      if (!t || t.name !== "kind") return;
      if (ev.key === "Enter") { ev.preventDefault(); checkin.requestSubmit(); return; }
      var pick = checkin.querySelector("input[name=kind][data-n='" + ev.key + "']");
      if (pick && !ev.ctrlKey && !ev.altKey && !ev.metaKey) { ev.preventDefault(); pick.checked = true; pick.focus(); }
    });
    checkin.addEventListener("click", function (ev) {
      if (ev.target.closest("[data-pin-clear]")) { clearPin(checkin); return; }
      if (!ev.target.closest("[data-pin-checkin]") || !window.sssNetMap) return;
      var call = checkin.querySelector("input[name=callsign]").value.trim().toUpperCase() || "the station";
      window.sssNetMap.pick("Click where " + call + " is", function (lat, lon) {
        checkin.querySelector("input[name=lat]").value = lat;
        checkin.querySelector("input[name=lon]").value = lon;
        var note = checkin.querySelector(".net-pin-note");
        note.innerHTML = '📍 Pinned <span class="mono">' + lat.toFixed(4) + ", " + lon.toFixed(4) + '</span> <button type="button" class="linkish" data-pin-clear>clear</button>';
        note.hidden = false;
        checkin.querySelector("button[type=submit]").focus();
      });
    });
  }
  // The log entry form: 📍 puts the note on the net map (owner request 2026-12-10).
  var logForm = document.querySelector("form.net-log-entry");
  if (logForm) {
    logForm.addEventListener("click", function (ev) {
      if (ev.target.closest("[data-pin-clear]")) { clearPin(logForm); return; }
      if (!ev.target.closest("[data-pin-note]") || !window.sssNetMap) return;
      window.sssNetMap.pick("Click where this note is about", function (lat, lon) {
        logForm.querySelector("input[name=lat]").value = lat;
        logForm.querySelector("input[name=lon]").value = lon;
        var note = logForm.querySelector(".net-pin-note");
        note.innerHTML = '📍 Pinned <span class="mono">' + lat.toFixed(4) + ", " + lon.toFixed(4) + '</span> <button type="button" class="linkish" data-pin-clear>clear</button>';
        note.hidden = false;
        logForm.querySelector("input[name=text]").focus();
      });
    });
  }
  // A log line: 📍 place shows it on the map; "pin" / "move pin" puts it there.
  document.body.addEventListener("click", function (ev) {
    var focus = ev.target.closest && ev.target.closest("[data-note-focus]");
    if (focus && window.sssNetMap && window.sssNetMap.focus) {
      window.sssNetMap.focus(parseFloat(focus.getAttribute("data-lat")), parseFloat(focus.getAttribute("data-lon")));
      return;
    }
    var pin = ev.target.closest && ev.target.closest("[data-pin-entry]");
    if (!pin || !window.sssNetMap || !window.htmx || !logForm) return;
    var url = logForm.getAttribute("hx-post").replace(/note\/$/, "note_locate/");
    window.sssNetMap.pick("Click where this note is about", function (lat, lon) {
      window.htmx.ajax("POST", url, { swap: "none", values: { entry: pin.getAttribute("data-pin-entry"), lat: lat, lon: lon } });
    });
  });

  // 📍 on a roster row: pin that station.
  document.body.addEventListener("click", function (ev) {
    var btn = ev.target.closest && ev.target.closest("[data-pin-station]");
    if (!btn || !window.sssNetMap || !window.htmx) return;
    var url = (checkin && checkin.getAttribute("hx-post") || "").replace(/check_in\/$/, "locate/");
    window.sssNetMap.pick("Click where " + btn.getAttribute("data-callsign") + " is", function (lat, lon) {
      window.htmx.ajax("POST", url, { swap: "none", values: { station: btn.getAttribute("data-pin-station"), lat: lat, lon: lon } });
    });
  });

  // Key points (FR-17): set one from an address, a pin or an area drawn on the net map;
  // "Move / change" fills the form for that one (a new spot moves it, none keeps it).
  var kpForm = document.querySelector("form[data-key-form]");
  function kpWhere(text) {
    var w = kpForm.querySelector("[data-kp-where]");
    w.innerHTML = text ? text + ' <button type="button" class="linkish" data-kp-clear>clear</button>' : "";
    w.hidden = !text;
  }
  function kpClear(all) {
    ["lat", "lon", "area"].forEach(function (n) { kpForm.querySelector("input[name=" + n + "]").value = ""; });
    kpWhere("");
    if (all) {
      kpForm.querySelector("input[name=point]").value = "";
      kpForm.querySelector("[data-kp-title]").textContent = "Set a key point";
      kpForm.querySelector("[data-kp-save]").textContent = "Set";
      kpForm.querySelector("[data-kp-cancel]").hidden = true;
    }
  }
  if (kpForm) {
    kpForm.addEventListener("click", function (ev) {
      if (ev.target.closest("[data-kp-clear]")) { kpClear(false); return; }
      if (ev.target.closest("[data-kp-cancel]")) { kpForm.reset(); kpClear(true); return; }
      if (!window.sssNetMap) return;
      if (ev.target.closest("[data-kp-pin]")) {
        window.sssNetMap.pick("Click where it is", function (lat, lon) {
          kpClear(false);
          kpForm.querySelector("input[name=lat]").value = lat;
          kpForm.querySelector("input[name=lon]").value = lon;
          kpWhere('📍 Pinned <span class="mono">' + lat.toFixed(4) + ", " + lon.toFixed(4) + "</span>");
        });
      }
      if (ev.target.closest("[data-kp-draw]") && window.sssNetMap.draw) {
        window.sssNetMap.draw("Click the area's corners", function (area) {
          kpClear(false);
          kpForm.querySelector("input[name=area]").value = JSON.stringify(area);
          kpWhere("⬠ Area with " + (area.coordinates[0].length - 1) + " corners");
        });
      }
    });
    document.body.addEventListener("htmx:afterRequest", function (ev) {
      if (ev.detail.elt === kpForm && ev.detail.xhr && ev.detail.xhr.getResponseHeader("X-Net-Result") === "ok") kpClear(true);
    });
  }
  document.body.addEventListener("click", function (ev) {
    var edit = ev.target.closest && ev.target.closest("[data-kp-edit]");
    if (edit && kpForm) {
      kpForm.reset(); kpClear(true);
      kpForm.querySelector("input[name=point]").value = edit.getAttribute("data-kp-edit");
      kpForm.querySelector("select[name=kp_kind]").value = edit.getAttribute("data-kind");
      kpForm.querySelector("input[name=name]").value = edit.getAttribute("data-name");
      kpForm.querySelector("input[name=notes]").value = edit.getAttribute("data-notes");
      kpForm.querySelector("input[name=address]").value = "";
      kpForm.querySelector("input[name=address]").placeholder = "New address (or pin / draw; leave empty to keep the spot)";
      kpForm.querySelector("[data-kp-title]").textContent = "Move / change " + edit.getAttribute("data-name");
      kpForm.querySelector("[data-kp-save]").textContent = "Save";
      kpForm.querySelector("[data-kp-cancel]").hidden = false;
      kpForm.scrollIntoView({ block: "nearest", behavior: "smooth" });
      kpForm.querySelector("input[name=name]").focus();
      return;
    }
    var focus = ev.target.closest && ev.target.closest("[data-kp-focus]");
    if (focus && window.sssNetMap && window.sssNetMap.focus) {
      if (!window.sssNetMap.layer("keypoints")) window.sssNetMap.layer("keypoints", true);
      window.sssNetMap.focus(parseFloat(focus.getAttribute("data-lat")), parseFloat(focus.getAttribute("data-lon")));
    }
  });

  // Map tabs: Warnings / Reports / Stations.
  function wireTabs() {
    document.querySelectorAll("[data-net-layer]").forEach(function (btn) {
      var name = btn.getAttribute("data-net-layer");
      function show(on) { btn.classList.toggle("on", on); btn.setAttribute("aria-pressed", on ? "true" : "false"); }
      show(window.sssNetMap.layer(name));
      btn.addEventListener("click", function () { show(window.sssNetMap.layer(name, !window.sssNetMap.layer(name))); });
    });
  }
  if (window.sssNetMap) wireTabs();
  else document.addEventListener("sss:netmap-ready", wireTabs, { once: true });
})();

// Regulars (owner request 2026-12-27): remember whether the list is open and how it's
// sorted, in this browser.
(function () {
  var box = document.querySelector("details.net-regulars");
  if (!box) return;
  var store = window.localStorage;
  try {
    if (store.getItem("sss:regulars-open") === "1") box.open = true;
    var sort = store.getItem("sss:regulars-sort");
    var pick = sort && box.querySelector("input[name=regulars_sort][value='" + sort + "']");
    if (pick) pick.checked = true;
  } catch (e) { /* storage off: defaults */ }
  box.addEventListener("toggle", function () {
    try { store.setItem("sss:regulars-open", box.open ? "1" : "0"); } catch (e) { /* ignore */ }
  });
  box.addEventListener("change", function (ev) {
    if (ev.target.name !== "regulars_sort") return;
    try { store.setItem("sss:regulars-sort", ev.target.value); } catch (e) { /* ignore */ }
  });
})();
