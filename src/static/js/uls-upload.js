/* Config → FCC ULS Data → Load a file by hand: sends the FCC's zip in pieces (apps.uls.upload),
   retrying a piece a few times if the connection drops, then asks for it to be loaded. */
(function () {
  "use strict";
  var box = document.querySelector("[data-uls-upload]");
  if (!box) return;
  var input = box.querySelector("[data-file]");
  var service = box.querySelector("[data-service]");
  var kind = box.querySelector("[data-kind]");
  var send = box.querySelector("[data-send]");
  var bar = box.querySelector("[data-progress]");
  var note = box.querySelector("[data-note]");
  var csrf = "";
  try { csrf = JSON.parse(document.body.getAttribute("hx-headers") || "{}")["X-CSRFToken"] || ""; } catch (e) { /* none */ }
  if (!csrf) {
    var m = document.cookie.match(/(?:^|; )csrftoken=([^;]+)/);
    csrf = m ? decodeURIComponent(m[1]) : "";
  }

  function say(text, bad) {
    note.textContent = text;
    note.className = "small" + (bad ? " err" : "");
  }

  // The FCC's names say what a file is: l_amat / l_gmrs full, l_am_mon / l_gm_sun daily.
  input.addEventListener("change", function () {
    var file = input.files[0];
    send.disabled = !file;
    if (!file) return;
    var name = file.name.toLowerCase();
    if (/^l_gm/.test(name)) service.value = "gmrs";
    else if (/^l_am/.test(name)) service.value = "amateur";
    if (/^l_(am|gm)_[a-z]{3}/.test(name)) kind.value = "daily";
    else if (/^l_(amat|gmrs)/.test(name)) kind.value = "full";
    say(Math.round(file.size / 1048576) + " MB");
  });

  function post(url, body) {
    return fetch(url, {
      method: "POST", body: body, credentials: "same-origin",
      headers: { "X-CSRFToken": csrf, "X-Requested-With": "fetch" },
    }).then(function (r) {
      return r.json().catch(function () { return { error: "HTTP " + r.status }; })
        .then(function (data) { data.status = r.status; return data; });
    });
  }

  function form(fields) {
    var f = new FormData();
    Object.keys(fields).forEach(function (k) { f.append(k, fields[k]); });
    return f;
  }

  function piece(url, file, offset, size, tries) {
    var f = form({ offset: offset });
    f.append("piece", file.slice(offset, offset + size), "piece");
    return post(url, f).catch(function (err) {
      if (tries <= 0) throw err;
      say("Connection dropped; trying again…");
      return new Promise(function (ok) { setTimeout(ok, 3000); })
        .then(function () { return piece(url, file, offset, size, tries - 1); });
    });
  }

  send.addEventListener("click", function () {
    var file = input.files[0];
    if (!file) return;
    if (kind.value === "full" && !window.confirm("Load " + file.name + " as the full " +
        service.options[service.selectedIndex].text + " file? It replaces those licenses.")) return;
    send.disabled = input.disabled = true;
    bar.hidden = false;
    bar.value = 0;
    say("Starting…");
    var token, chunk, pieceUrl;
    post(box.dataset.start, form({ name: file.name, size: file.size, service: service.value, kind: kind.value }))
      .then(function (r) {
        if (r.error) throw new Error(r.error);
        token = r.token;
        chunk = r.chunk;
        pieceUrl = box.dataset.piece.replace("TOKEN", token);
        var offset = 0;
        function next() {
          if (offset >= file.size) return null;
          return piece(pieceUrl, file, offset, chunk, 5).then(function (r) {
            if (r.status === 409 && typeof r.have === "number" && r.have !== offset) {
              offset = r.have; // the server has a different amount: carry on from there
            } else if (r.error) {
              throw new Error(r.error);
            } else {
              offset = r.have;
            }
            bar.value = Math.floor((offset / file.size) * 100);
            say(Math.round(offset / 1048576) + " of " + Math.round(file.size / 1048576) + " MB");
            return next();
          });
        }
        return next();
      })
      .then(function () {
        say("Checking the file…");
        return post(box.dataset.done.replace("TOKEN", token), new FormData());
      })
      .then(function (r) {
        if (r.error) throw new Error(r.error);
        say("Uploaded; loading it in the background.");
        window.location.href = r.next;
        window.location.reload();
      })
      .catch(function (err) {
        say(String(err.message || err), true);
        send.disabled = input.disabled = false;
      });
  });
})();
