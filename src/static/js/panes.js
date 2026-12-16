/* Resizable panels with minimize / restore (home page and net control; owner request
   2026-12-04).

   - Drag the borders between panels (or focus one and use the arrow keys) to resize.
   - "–" minimizes a panel: a side panel becomes a thin labelled strip, a bottom one a title
     bar; click it (or "+") to restore. "⤢" on the map fills the page with it; again (or Esc)
     puts it back. "Reset layout" (on the map) restores the default sizes.
   - Kept per page in this browser. On phones (panels stacked) there's nothing to drag;
     minimize still folds a panel to its title.
   - Auto-hide (owner request 2026-12-16): the button beside "–" hides the whole left or
     right sidebar or the bottom bar and gives its room to the map. A slim tab stays at that
     edge; point at it (or tap it) and the sidebar slides out over the map, and it slides away
     again when you move off it, click elsewhere or press Esc. 📌 turns auto-hide off. Not on
     phones (panels stacked).
   Sizes are kept as fr weights, so a layout carries over between window sizes. */
(function () {
  "use strict";
  var SPECS = {
    home: {
      grid: "ops-grid", key: "sss.panes.home", stack: 800,
      cols: [1, 2.4, 1], colMin: [170, 320, 190],
      rows: [0.32, 0.68, 0.22], rowMin: [60, 110, 60], rowPrefix: "",
      colGutters: [{ after: 0, rows: [0, 1] }, { after: 1, rows: [0, 1] }],
      rowGutters: [{ after: 0, cols: [2, 2] }, { after: 1, cols: [0, 2] }],
      panes: {
        left: { col: 0 }, layers: { col: 2, row: 0, startMin: true }, right: { col: 2, row: 1 },
        bottom: { row: 2 }, map: { maximize: true },
      },
      docks: { left: { col: 0 }, right: { col: 2 }, bottom: { row: 2 } },
    },
    net: {
      grid: "net-grid", key: "sss.panes.net", stack: 900,
      cols: [1, 2.2, 1.1], colMin: [190, 320, 210],
      rows: [0.7, 1.3, 1, 0.75], rowMin: [60, 90, 90, 70], rowPrefix: "auto ",
      colGutters: [{ after: 0, rows: [0, 2] }, { after: 1, rows: [0, 2] }],
      rowGutters: [{ after: 0, cols: [2, 2] }, { after: 1, cols: [2, 2] }, { after: 2, cols: [0, 2] }],
      panes: {
        stations: { col: 0 }, layers: { col: 2, row: 0, startMin: true }, queue: { col: 2, row: 1 },
        tasks: { col: 2, row: 2 }, log: { row: 3 }, map: { maximize: true },
      },
      docks: { left: { col: 0 }, right: { col: 2 }, bottom: { row: 3 } },
    },
  };
  var STRIP = 34, BAR = 38, STEP = 24;

  var main = document.querySelector("main");
  if (!main) return;
  var spec = null;
  Object.keys(SPECS).forEach(function (k) { if (main.classList.contains(SPECS[k].grid)) spec = SPECS[k]; });
  if (!spec) return;
  var panes = {};
  main.querySelectorAll("[data-pane]").forEach(function (el) { panes[el.getAttribute("data-pane")] = el; });

  // Panels that start minimized (the Layers panel) are kept as "opened" once restored, so
  // the default still applies to layouts saved before the panel existed.
  function defaultMin() {
    var min = {};
    Object.keys(spec.panes).forEach(function (n) { if (spec.panes[n].startMin && panes[n]) min[n] = true; });
    return min;
  }
  var state = { cols: spec.cols.slice(), rows: spec.rows.slice(), min: defaultMin(), hide: {} };
  try {
    var saved = window.sssPrefs.get(spec.key);
    if (saved && saved.cols && saved.cols.length === spec.cols.length) state.cols = saved.cols;
    if (saved && saved.rows && saved.rows.length === spec.rows.length) state.rows = saved.rows;
    if (saved && saved.min) Object.keys(saved.min).forEach(function (k) { if (panes[k]) state.min[k] = true; });
    if (saved && saved.open) Object.keys(saved.open).forEach(function (k) { delete state.min[k]; });
    if (saved && saved.hide) Object.keys(saved.hide).forEach(function (d) { if (spec.docks[d]) state.hide[d] = true; });
  } catch (e) { /* ignore */ }
  var maxed = null;
  function save() {
    var open = {};
    Object.keys(spec.panes).forEach(function (n) { if (spec.panes[n].startMin && !state.min[n]) open[n] = true; });
    window.sssPrefs.set(spec.key, { cols: state.cols, rows: state.rows, min: state.min, open: open, hide: state.hide });
  }
  // Which dock (left / right sidebar, bottom bar) a panel belongs to.
  function dockOf(n) {
    var p = spec.panes[n] || {};
    return Object.keys(spec.docks).filter(function (d) {
      var k = spec.docks[d];
      return k.col !== undefined ? p.col === k.col : p.col === undefined && p.row === k.row;
    })[0] || null;
  }
  function hidden() {
    var h = {};
    if (stacked() || maxed) return h;
    Object.keys(state.hide).forEach(function (d) {
      if (Object.keys(panes).some(function (n) { return dockOf(n) === d; })) h[d] = true;
    });
    return h;
  }
  var stackQuery = window.matchMedia("(max-width: " + spec.stack + "px)");
  function stacked() { return stackQuery.matches; }

  // Which tracks are collapsed: a column when every panel that owns it is minimized; a row
  // when its panel is minimized (and the panel's column isn't already a strip). A collapsed
  // row whose panel shares its column (net control's reports / checklist) hands its share to
  // the other panel's row, so the panels beside them keep their height.
  function collapsed() {
    var cols = spec.cols.map(function () { return false; });
    var rows = spec.rows.map(function () { return false; });
    var give = {};
    cols.forEach(function (_, c) {
      var owners = Object.keys(spec.panes).filter(function (n) { return spec.panes[n].col === c && panes[n]; });
      cols[c] = owners.length > 0 && owners.every(function (n) { return state.min[n]; });
    });
    Object.keys(spec.panes).forEach(function (n) {
      var p = spec.panes[n];
      if (p.row === undefined || !panes[n] || !state.min[n]) return;
      if (p.col !== undefined && cols[p.col]) return;
      rows[p.row] = true;
      if (p.col === undefined) return;
      // Shared out among the column's open panels by their size, so the rows beside them
      // keep their share of the height.
      var others = Object.keys(spec.panes).filter(function (o) {
        var q = spec.panes[o];
        return o !== n && panes[o] && q.col === p.col && q.row !== undefined && !state.min[o];
      });
      var total = others.reduce(function (t, o) { return t + state.rows[spec.panes[o].row]; }, 0);
      others.forEach(function (o) {
        var r = spec.panes[o].row;
        give[r] = (give[r] || 0) + state.rows[p.row] * (total ? state.rows[r] / total : 1 / others.length);
      });
    });
    var hid = hidden(), hideCols = {}, hideRows = {};
    Object.keys(hid).forEach(function (d) {
      var k = spec.docks[d];
      if (k.col !== undefined) hideCols[k.col] = true; else hideRows[k.row] = true;
    });
    return { cols: cols, rows: rows, give: give, hid: hid, hideCols: hideCols, hideRows: hideRows };
  }

  function layout() {
    var c = collapsed();
    Object.keys(panes).forEach(function (n) {
      var p = spec.panes[n] || {}, el = panes[n];
      var min = !!state.min[n] && !maxed;
      el.classList.toggle("pane-min", min);
      var dock = dockOf(n);
      el.classList.toggle("pane-col", min && !stacked() && p.col !== undefined && c.cols[p.col] && !c.hid[dock]);
      ["left", "right", "bottom"].forEach(function (d) { el.classList.toggle("pane-hidden-" + d, dock === d && !!c.hid[d]); });
      var hb = el.querySelector("[data-pane-hide]");
      if (hb) {
        hb.hidden = stacked() || !!maxed;
        hb.textContent = c.hid[dock] ? "📌" : HIDE_GLYPH[dock];
        hb.title = c.hid[dock] ? "Keep this " + DOCK_NAME[dock] + " open (turn off auto-hide)"
          : "Auto-hide this " + DOCK_NAME[dock] + ": the map gets its room; point at the edge to bring it back";
        hb.setAttribute("aria-pressed", c.hid[dock] ? "true" : "false");
      }
      var btn = el.querySelector("[data-pane-min]");
      if (btn) {
        btn.textContent = min ? "+" : "–";
        btn.title = (min ? "Restore " : "Minimize ") + title(el);
        btn.setAttribute("aria-expanded", min ? "false" : "true");
      }
    });
    if (stacked() || maxed) {
      main.style.gridTemplateColumns = main.style.gridTemplateRows = "";
    } else {
      main.style.gridTemplateColumns = state.cols.map(function (w, i) {
        return c.hideCols[i] ? "0px" : c.cols[i] ? STRIP + "px" : "minmax(0, " + w + "fr)";
      }).join(" ");
      main.style.gridTemplateRows = spec.rowPrefix + state.rows.map(function (w, i) {
        return c.hideRows[i] ? "0px" : c.rows[i] ? BAR + "px" : "minmax(0, " + (w + (c.give[i] || 0)) + "fr)";
      }).join(" ");
      dockSizes(c);
    }
    main.classList.toggle("panes-autohide", Object.keys(c.hid).length > 0);
    Object.keys(edges).forEach(function (d) {
      edges[d].hidden = !c.hid[d];
      if (!c.hid[d]) main.classList.remove("dock-open-" + d);
    });
    main.classList.toggle("panes-maxed", !!maxed);
    Object.keys(panes).forEach(function (n) { panes[n].classList.toggle("pane-maxed", maxed === n); });
    var custom = JSON.stringify(state.cols) !== JSON.stringify(spec.cols) ||
      JSON.stringify(state.rows) !== JSON.stringify(spec.rows) ||
      Object.keys(state.min).some(function (n) { return !(spec.panes[n] || {}).startMin; }) ||
      Object.keys(state.hide).length > 0;
    main.querySelectorAll("[data-pane-reset]").forEach(function (b) { b.hidden = !custom || !!maxed; });
    placeGutters();
  }

  function title(el) {
    var t = el.getAttribute("data-pane-title");
    if (t) return t;
    var h = el.querySelector("h2");
    return h ? h.textContent.trim().split("\n")[0] : "panel";
  }

  // --- tools in each panel -------------------------------------------------------------------
  Object.keys(panes).forEach(function (n) {
    var el = panes[n], p = spec.panes[n] || {};
    var tools = document.createElement("div");
    tools.className = "pane-tools";
    var html = '<span class="pane-strip-title">' + escapeHtml(title(el)) + "</span>";
    if (p.maximize) {
      html += '<button type="button" class="pane-btn" data-pane-reset hidden title="Reset layout">⟲</button>' +
        '<button type="button" class="pane-btn" data-pane-max title="Fill the page with the map">⤢</button>';
    } else {
      if (dockOf(n)) html += '<button type="button" class="pane-btn" data-pane-hide aria-pressed="false"></button>';
      html += '<button type="button" class="pane-btn" data-pane-min aria-expanded="true">–</button>';
    }
    tools.innerHTML = html;
    el.insertBefore(tools, el.firstChild);
  });
  function escapeHtml(s) {
    return String(s).replace(/[&<>"']/g, function (ch) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[ch];
    });
  }

  main.addEventListener("click", function (ev) {
    var pane = ev.target.closest && ev.target.closest("[data-pane]");
    if (!pane) return;
    var name = pane.getAttribute("data-pane");
    if (ev.target.closest("[data-pane-hide]")) {
      var dock = dockOf(name);
      if (state.hide[dock]) delete state.hide[dock]; else state.hide[dock] = true;
      main.classList.remove("dock-open-" + dock);
      save(); layout(); return;
    }
    if (ev.target.closest("[data-pane-min]")) {
      if (state.min[name]) delete state.min[name]; else state.min[name] = true;
      save(); layout(); return;
    }
    if (ev.target.closest("[data-pane-max]")) { setMax(maxed === name ? null : name); return; }
    if (ev.target.closest("[data-pane-reset]")) {
      state = { cols: spec.cols.slice(), rows: spec.rows.slice(), min: defaultMin(), hide: {} };
      save(); layout(); return;
    }
    // A click anywhere on a minimized strip / bar restores it.
    if (pane.classList.contains("pane-min")) { delete state.min[name]; save(); layout(); }
  });
  function setMax(name) {
    maxed = name;
    var btn = main.querySelector("[data-pane-max]");
    if (btn) {
      btn.textContent = maxed ? "⤡" : "⤢";
      btn.title = maxed ? "Back to all panels (Esc)" : "Fill the page with the map";
    }
    layout();
  }
  document.addEventListener("keydown", function (ev) {
    if (ev.key === "Escape" && maxed && !ev.defaultPrevented) setMax(null);
  });

  // --- auto-hide -----------------------------------------------------------------------------
  var HIDE_GLYPH = { left: "⇤", right: "⇥", bottom: "⤓" };
  var DOCK_NAME = { left: "sidebar", right: "sidebar", bottom: "bar" };
  var edges = {}, closeTimer = {}, openedAt = {};
  Object.keys(spec.docks).forEach(function (d) {
    var names = Object.keys(panes).filter(function (n) { return dockOf(n) === d; });
    if (!names.length) return;
    var b = document.createElement("button");
    b.type = "button";
    b.className = "pane-edge pane-edge-" + d;
    b.hidden = true;
    var label = names.map(function (n) { return title(panes[n]); }).join(" · ");
    b.innerHTML = '<span class="pane-edge-label">' + escapeHtml(label) + "</span>";
    b.title = "Show " + label;
    b.setAttribute("aria-label", "Show " + label);
    main.appendChild(b);
    edges[d] = b;
    b.addEventListener("mouseenter", function () { openDock(d); });
    // A click toggles it (touch screens), except right after pointing at the tab opened it.
    b.addEventListener("click", function () {
      if (main.classList.contains("dock-open-" + d) && Date.now() - (openedAt[d] || 0) > 600) closeDock(d);
      else openDock(d);
    });
    names.forEach(function (n) {
      var el = panes[n];
      el.addEventListener("mouseenter", function () { clearTimeout(closeTimer[d]); });
      el.addEventListener("mouseleave", function () { laterClose(d); });
      el.addEventListener("focusin", function () { if (el.classList.contains("pane-hidden-" + d)) openDock(d); });
    });
  });
  function dockPanes(d) {
    return Object.keys(panes).filter(function (n) { return dockOf(n) === d; }).map(function (n) { return panes[n]; });
  }
  function openDock(d) {
    clearTimeout(closeTimer[d]);
    if (!state.hide[d] || main.classList.contains("dock-open-" + d)) return;
    openedAt[d] = Date.now();
    main.classList.add("dock-open-" + d);
  }
  function closeDock(d) {
    clearTimeout(closeTimer[d]);
    main.classList.remove("dock-open-" + d);
  }
  function laterClose(d) {
    clearTimeout(closeTimer[d]);
    closeTimer[d] = setTimeout(function () {
      // Not while something in it has focus (a dropdown that's open, a field being typed in).
      var a = document.activeElement;
      if (a && a !== document.body && dockPanes(d).some(function (el) { return el.contains(a); }) &&
          /^(INPUT|SELECT|TEXTAREA)$/.test(a.tagName)) return;
      closeDock(d);
    }, 450);
  }
  document.addEventListener("pointerdown", function (ev) {
    Object.keys(edges).forEach(function (d) {
      if (!main.classList.contains("dock-open-" + d)) return;
      if (edges[d].contains(ev.target) || dockPanes(d).some(function (el) { return el.contains(ev.target); })) return;
      closeDock(d);
    });
  });
  document.addEventListener("keydown", function (ev) {
    if (ev.key !== "Escape") return;
    Object.keys(edges).forEach(function (d) {
      if (main.classList.contains("dock-open-" + d)) { closeDock(d); ev.preventDefault(); }
    });
  });
  // A hidden sidebar keeps the width (a hidden bar the height) it would have had.
  function dockSizes(c) {
    var cs = getComputedStyle(main);
    var gapX = parseFloat(cs.columnGap) || 0, gapY = parseFloat(cs.rowGap) || 0;
    var head = spec.rowPrefix ? main.querySelector(".net-header") : null;
    var w = main.clientWidth - (parseFloat(cs.paddingLeft) || 0) - (parseFloat(cs.paddingRight) || 0) - gapX * (state.cols.length - 1);
    var h = main.clientHeight - (parseFloat(cs.paddingTop) || 0) - (parseFloat(cs.paddingBottom) || 0) -
      gapY * (state.rows.length - (head ? 0 : 1)) - (head ? head.offsetHeight : 0);
    var sumC = state.cols.reduce(function (a, b) { return a + b; }, 0);
    var sumR = state.rows.reduce(function (a, b) { return a + b; }, 0);
    Object.keys(c.hid).forEach(function (d) {
      var k = spec.docks[d];
      if (k.col !== undefined) {
        main.style.setProperty("--dock-w-" + d, Math.round(Math.max(spec.colMin[k.col], w * state.cols[k.col] / sumC)) + "px");
      } else {
        main.style.setProperty("--dock-h-" + d, Math.round(Math.max(spec.rowMin[k.row], h * state.rows[k.row] / sumR)) + "px");
      }
    });
    var top = head ? head.offsetTop + head.offsetHeight + gapY : (parseFloat(cs.paddingTop) || 0);
    main.style.setProperty("--dock-top", top + "px");
    // Side tabs stop above the bottom bar while it's shown.
    var bar = dockPanes("bottom")[0];
    var bottom = bar && !c.hid.bottom ? main.clientHeight - bar.offsetTop + gapY : gapY;
    main.style.setProperty("--dock-bottom", bottom + "px");
  }

  // --- gutters -------------------------------------------------------------------------------
  var gutters = [];
  function px(list) { return list.split(" ").map(parseFloat); }
  function trackInfo() {
    var cs = getComputedStyle(main);
    var cols = px(cs.gridTemplateColumns), rows = px(cs.gridTemplateRows);
    var prefix = spec.rowPrefix ? 1 : 0;
    return {
      cols: cols, rows: rows.slice(prefix), prefixRows: rows.slice(0, prefix),
      gapX: parseFloat(cs.columnGap) || 0, gapY: parseFloat(cs.rowGap) || 0,
      padL: parseFloat(cs.paddingLeft) || 0, padT: parseFloat(cs.paddingTop) || 0,
    };
  }
  function start(list, i, gap, offset) {
    var x = offset;
    for (var k = 0; k < i; k++) x += list[k] + gap;
    return x;
  }
  spec.colGutters.forEach(function (g) { gutters.push(makeGutter("col", g)); });
  spec.rowGutters.forEach(function (g) { gutters.push(makeGutter("row", g)); });
  function makeGutter(kind, g) {
    var el = document.createElement("div");
    el.className = "pane-gutter pane-gutter-" + kind;
    el.setAttribute("role", "separator");
    el.setAttribute("tabindex", "0");
    el.setAttribute("aria-orientation", kind === "col" ? "vertical" : "horizontal");
    el.setAttribute("aria-label", "Resize panels (arrow keys)");
    main.appendChild(el);
    var gutter = { kind: kind, g: g, el: el };
    el.addEventListener("pointerdown", function (ev) { beginDrag(gutter, ev); });
    el.addEventListener("keydown", function (ev) {
      var d = 0;
      if (kind === "col" && ev.key === "ArrowLeft") d = -STEP;
      if (kind === "col" && ev.key === "ArrowRight") d = STEP;
      if (kind === "row" && ev.key === "ArrowUp") d = -STEP;
      if (kind === "row" && ev.key === "ArrowDown") d = STEP;
      if (!d) return;
      ev.preventDefault();
      var t = trackInfo();
      moveBoundary(gutter, kind === "col" ? t.cols : t.rows, d);
      save(); layout();
    });
    return gutter;
  }
  function placeGutters() {
    var hide = stacked() || !!maxed;
    var c = collapsed();
    var t = hide ? null : trackInfo();
    var prefixH = t ? t.prefixRows.reduce(function (a, b) { return a + b + t.gapY; }, 0) : 0;
    gutters.forEach(function (gt) {
      var g = gt.g, el = gt.el;
      var off = hide || (gt.kind === "col" ? (c.cols[g.after] || c.cols[g.after + 1] || c.hideCols[g.after] || c.hideCols[g.after + 1])
        : (c.rows[g.after] || c.rows[g.after + 1] || c.hideRows[g.after] || c.hideRows[g.after + 1]));
      if (gt.kind === "row" && !off) {
        // A row border inside a column that's a strip has nothing to resize.
        var allStrip = true;
        for (var k = g.cols[0]; k <= g.cols[1]; k++) if (!c.cols[k] && !c.hideCols[k]) allStrip = false;
        off = allStrip;
      }
      el.hidden = off;
      if (off) return;
      if (gt.kind === "col") {
        var x = start(t.cols, g.after + 1, t.gapX, t.padL) - t.gapX;
        var y0 = t.padT + prefixH + start(t.rows, g.rows[0], t.gapY, 0);
        var y1 = t.padT + prefixH + start(t.rows, g.rows[1] + 1, t.gapY, 0) - t.gapY;
        Object.assign(el.style, { left: x + "px", width: t.gapX + "px", top: y0 + "px", height: (y1 - y0) + "px" });
      } else {
        var y = t.padT + prefixH + start(t.rows, g.after + 1, t.gapY, 0) - t.gapY;
        var x0 = start(t.cols, g.cols[0], t.gapX, t.padL);
        var x1 = start(t.cols, g.cols[1] + 1, t.gapX, t.padL) - t.gapX;
        Object.assign(el.style, { top: y + "px", height: t.gapY + "px", left: x0 + "px", width: (x1 - x0) + "px" });
      }
    });
  }
  function moveBoundary(gt, sizes, delta) {
    var i = gt.g.after, mins = gt.kind === "col" ? spec.colMin : spec.rowMin;
    var a = sizes[i], b = sizes[i + 1];
    delta = Math.max(mins[i] - a, Math.min(b - mins[i + 1], delta));
    if (a + delta < mins[i] || b - delta < mins[i + 1]) return;  // no room at all
    var weights = gt.kind === "col" ? state.cols : state.rows;
    var total = sizes.reduce(function (s, v) { return s + v; }, 0);
    var sum = weights.reduce(function (s, v) { return s + v; }, 0);
    // Sizes in px become fr weights (scaled to the current total), so other tracks keep theirs.
    sizes = sizes.slice();
    sizes[i] = a + delta; sizes[i + 1] = b - delta;
    for (var k = 0; k < weights.length; k++) weights[k] = Math.round((sizes[k] / total) * sum * 1000) / 1000;
  }
  function beginDrag(gt, ev) {
    if (ev.button !== 0) return;
    ev.preventDefault();
    var t = trackInfo();
    var sizes = gt.kind === "col" ? t.cols : t.rows;
    var origin = gt.kind === "col" ? ev.clientX : ev.clientY;
    var saved = (gt.kind === "col" ? state.cols : state.rows).slice();
    gt.el.setPointerCapture(ev.pointerId);
    main.classList.add("panes-dragging", "panes-dragging-" + gt.kind);
    function move(e) {
      var w = gt.kind === "col" ? state.cols : state.rows;
      for (var k = 0; k < w.length; k++) w[k] = saved[k];
      moveBoundary(gt, sizes, (gt.kind === "col" ? e.clientX : e.clientY) - origin);
      layout();
    }
    function up() {
      gt.el.removeEventListener("pointermove", move);
      gt.el.removeEventListener("pointerup", up);
      gt.el.removeEventListener("pointercancel", up);
      main.classList.remove("panes-dragging", "panes-dragging-" + gt.kind);
      save();
    }
    gt.el.addEventListener("pointermove", move);
    gt.el.addEventListener("pointerup", up);
    gt.el.addEventListener("pointercancel", up);
  }

  if (stackQuery.addEventListener) stackQuery.addEventListener("change", layout);
  function resized() {
    placeGutters();
    if (!stacked() && !maxed) dockSizes(collapsed());
  }
  if (window.ResizeObserver) new ResizeObserver(resized).observe(main);
  else window.addEventListener("resize", resized);
  layout();
})();
