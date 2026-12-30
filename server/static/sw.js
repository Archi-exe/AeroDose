/* AeroDose Service Worker — instant shell launch + graceful offline cache */
const CACHE_NAME = "aerodose-app-v3";
const SHELL_ASSETS = [
  "/app",
  "/manifest.json",
  "/brand/app-icon-192.png",
  "/brand/app-icon-512.png",
  "/brand/aerodose-icon.webp",
  "/static/aerodose-theme.css?v=10",
  "/static/aerodose-theme.js?v=11",
  "/static/aerodose-calendar.js?v=1",
];

self.addEventListener("install", (event) => {
  self.skipWaiting();
  event.waitUntil(
    caches.open(CACHE_NAME).then((cache) =>
      cache.addAll(SHELL_ASSETS).catch((err) => {
        console.warn("[SW] Shell precache partial failure:", err);
      })
    )
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((k) => k !== CACHE_NAME).map((k) => caches.delete(k)))
    ).then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", (event) => {
  const req = event.request;
  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;

  // Purge cached authenticated snapshots immediately on logout
  if (req.method === "POST" && url.pathname === "/api/v1/portal/logout") {
    event.waitUntil(
      caches.open(CACHE_NAME).then((cache) =>
        Promise.all([
          cache.delete("/api/v1/portal/data"),
          cache.delete("/api/v1/dashboard"),
        ])
      )
    );
    return;
  }
  if (req.method !== "GET") return;

  // Network-first for API data; fall back to cached copy if offline
  if (url.pathname.startsWith("/api/")) {
    event.respondWith(
      fetch(req)
        .then((resp) => {
          if (resp.ok && (url.pathname.includes("/portal/data") || url.pathname.includes("/dashboard"))) {
            const clone = resp.clone();
            caches.open(CACHE_NAME).then((c) => c.put(req, clone));
          }
          return resp;
        })
        .catch(() => caches.match(req).then((hit) => hit || new Response(
          JSON.stringify({ error: "Offline — cached data unavailable." }),
          { status: 503, headers: { "Content-Type": "application/json" } }
        )))
    );
    return;
  }

  // Network-first for HTML pages (/app) so updates deploy immediately; cache-first for static assets
  if (url.pathname === "/app") {
    event.respondWith(
      fetch(req)
        .then((resp) => {
          if (resp.ok) {
            const clone = resp.clone();
            caches.open(CACHE_NAME).then((c) => c.put(req, clone));
          }
          return resp;
        })
        .catch(() => caches.match(req))
    );
    return;
  }

  event.respondWith(
    caches.match(req).then((hit) => hit || fetch(req).then((resp) => {
      if (resp.ok && (url.pathname.startsWith("/static/") || url.pathname.startsWith("/brand/"))) {
        const clone = resp.clone();
        caches.open(CACHE_NAME).then((c) => c.put(req, clone));
      }
      return resp;
    }))
  );
});
