// Small page actions as data attributes, so templates carry no inline on…= handlers and the
// Content-Security-Policy can refuse inline script. Listeners sit on the document, so content
// that htmx swaps in later works too.
//   data-ask="Question?"       on a form (asked on submit) or a button/link (asked on click)
//   data-ask-promote="Q?"      form with a role <select>: asked only when it makes someone an
//                              administrator who wasn't one (select's data-was)
//   data-autosubmit            on a field: submit its form when it changes
//   data-select-all-text       on a field: select its text on focus or click
//   data-print                 print the page
//   data-show-dialog="id"      open that <dialog>
//   data-filter-options        text box: hide options in the <select> beside it that don't match
//   data-check-all="name"      checkbox: tick or clear every input[name=…] in its form
//   data-shows="selector"      checkbox: the elements in its form matching selector are shown
//                              only while it's ticked
//   data-hold-while="selector" on an htmx poller: skip a refresh while that selector matches
//                              (in place of an hx-trigger filter, which needs eval)
(function () {
  function stop(ev) { ev.preventDefault(); ev.stopImmediatePropagation(); }

  // Capture phase, so a "no" stops the action before htmx or other listeners see it.
  document.addEventListener("click", function (ev) {
    var el = ev.target.closest && ev.target.closest("[data-ask]");
    if (el && el.tagName !== "FORM" && !window.confirm(el.getAttribute("data-ask"))) stop(ev);
  }, true);

  document.addEventListener("submit", function (ev) {
    var form = ev.target;
    if (form.hasAttribute("data-ask") && !window.confirm(form.getAttribute("data-ask"))) return stop(ev);
    if (form.hasAttribute("data-ask-promote")) {
      var role = form.elements.role;
      if (role && role.value === "administrator" && role.getAttribute("data-was") !== "administrator" &&
          !window.confirm(form.getAttribute("data-ask-promote"))) stop(ev);
    }
  }, true);

  document.addEventListener("change", function (ev) {
    var el = ev.target;
    if (el.hasAttribute && el.hasAttribute("data-autosubmit") && el.form) el.form.submit();
    if (el.hasAttribute && el.hasAttribute("data-shows") && el.form) {
      var shown = el.form.querySelectorAll(el.getAttribute("data-shows"));
      for (var i = 0; i < shown.length; i++) shown[i].hidden = !el.checked;
    }
  });

  function selectText(ev) {
    var el = ev.target;
    if (el.hasAttribute && el.hasAttribute("data-select-all-text") && el.select) el.select();
  }
  document.addEventListener("focusin", selectText);
  document.addEventListener("click", selectText);

  document.addEventListener("click", function (ev) {
    var t = ev.target.closest ? ev.target : null;
    if (!t) return;
    if (t.closest("[data-print]")) { window.print(); return; }
    var opener = t.closest("[data-show-dialog]");
    if (opener) {
      var dlg = document.getElementById(opener.getAttribute("data-show-dialog"));
      if (dlg && dlg.showModal) dlg.showModal();
      return;
    }
    var all = t.closest("input[data-check-all]");
    if (all && all.form) {
      var boxes = all.form.querySelectorAll("input[name='" + CSS.escape(all.getAttribute("data-check-all")) + "']");
      for (var i = 0; i < boxes.length; i++) boxes[i].checked = all.checked;
    }
  });

  document.addEventListener("input", function (ev) {
    var box = ev.target;
    if (!box.hasAttribute || !box.hasAttribute("data-filter-options")) return;
    var select = box.parentElement && box.parentElement.querySelector("select");
    if (!select) return;
    var q = box.value.toLowerCase();
    for (var i = 0; i < select.options.length; i++) {
      select.options[i].hidden = !select.options[i].text.toLowerCase().includes(q);
    }
  });

  document.addEventListener("htmx:beforeRequest", function (ev) {
    var el = ev.detail && ev.detail.elt, sel = el && el.getAttribute && el.getAttribute("data-hold-while");
    if (sel && document.querySelector(sel)) ev.preventDefault();
  });
})();
