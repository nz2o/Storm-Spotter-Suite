// Buttons with data-copy="text" copy it to the clipboard (the net's check-in link, the
// profile's placefile links); without clipboard access, a prompt to copy it by hand.
(function () {
  document.addEventListener("click", function (ev) {
    var btn = ev.target.closest && ev.target.closest("[data-copy]");
    if (!btn) return;
    var text = btn.getAttribute("data-copy"), label = btn.textContent;
    function done() { btn.textContent = "✓ Copied"; setTimeout(function () { btn.textContent = label; }, 2000); }
    function ask() { window.prompt("Copy the link:", text); }
    if (navigator.clipboard && window.isSecureContext) navigator.clipboard.writeText(text).then(done, ask);
    else ask();
  });
})();
