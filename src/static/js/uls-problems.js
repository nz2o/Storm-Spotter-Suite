/* Config → Address problems: "All shown" ticks or clears every row's box for the bulk
   Ignore / Put back buttons. */
(function () {
  "use strict";
  var all = document.querySelector("[data-tick-all]");
  if (!all) return;
  all.addEventListener("change", function () {
    document.querySelectorAll('input[name="keys"][form="bulk"]').forEach(function (box) {
      box.checked = all.checked;
    });
  });
})();
