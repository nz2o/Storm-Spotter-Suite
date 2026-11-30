/* Service worker for the report page (scope /report/): lets the page open without signal
 * (FR-132). Network first; the last good copy is used when offline. Report submissions
 * (POST) are never touched here: the page itself queues and retries them. */
const CACHE = "sss-report-v1";
const ASSETS = __ASSETS__;

self.addEventListener("install", (event) => {
  event.waitUntil(caches.open(CACHE).then((c) => c.addAll(ASSETS)).catch(() => {}));
  self.skipWaiting();
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys().then((keys) => Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", (event) => {
  const req = event.request;
  if (req.method !== "GET") return;
  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;  // map tiles etc. go straight to the network
  const isPage = req.mode === "navigate" && url.pathname === "/report/";
  if (!isPage && !ASSETS.includes(url.pathname)) return;
  event.respondWith(
    fetch(req)
      .then((resp) => {
        if (resp.ok) {
          const copy = resp.clone();
          caches.open(CACHE).then((c) => c.put(isPage ? "/report/" : req, copy));
        }
        return resp;
      })
      .catch(() => caches.match(isPage ? "/report/" : req))
  );
});
