/* WildTrack — minimal service worker for PWA installability + light offline shell */
const CACHE = 'wildtrack-v2';

/**
 * Precached shell. Protected-area GeoJSON is NOT here on purpose — it is
 * ~1.5 MB total; it is fetched lazily by the layer itself and cached on
 * first successful download (see the fetch handler below).
 */
const PRECACHE = [
  './',
  './index.html',
  './manifest.json',
  './icon-512.png'
];

/** Protected-area LOD files — cache-first so the layer works offline. */
const PA_ASSETS = [
  './assets/protected-areas.geojson',
  './assets/protected-areas.low.geojson',
  './assets/protected-areas.min.geojson'
];

self.addEventListener('install', (event) => {
  event.waitUntil(
    caches.open(CACHE).then((cache) => cache.addAll(PRECACHE).catch(() => {})).then(() => self.skipWaiting())
  );
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k)))
    ).then(() => self.clients.claim())
  );
});

/**
 * Warm the protected-area cache once, so the layer is ready before the user
 * ever opens the settings panel. Failures are ignored — the layer falls back
 * to a live fetch later.
 */
self.addEventListener('message', (event) => {
  if (!event.data || event.data.type !== 'CACHE_PROTECTED_AREAS') return;
  event.waitUntil(
    caches.open(CACHE).then((cache) =>
      Promise.all(PA_ASSETS.map((url) =>
        cache.match(url).catch(() => null).then((hit) => hit || cache.add(url).catch(() => null))
      ))
    )
  );
});

self.addEventListener('fetch', (event) => {
  const req = event.request;
  if (req.method !== 'GET') return;

  // Network-first for API / Supabase / weather; cache-first for same-origin shell
  const url = new URL(req.url);
  const sameOrigin = url.origin === self.location.origin;

  if (!sameOrigin) {
    // External (maps, CDN, APIs): network only
    return;
  }

  // Protected-area GeoJSON: cache-first, fall back to network and cache it.
  if (PA_ASSETS.some((p) => url.pathname.endsWith(p.replace('./', '')))) {
    event.respondWith(
      caches.match(req).then((cached) => {
        if (cached) return cached;
        return fetch(req).then((res) => {
          if (res && res.ok) {
            const clone = res.clone();
            caches.open(CACHE).then((c) => c.put(req, clone)).catch(() => {});
          }
          return res;
        });
      })
    );
    return;
  }

  event.respondWith(
    caches.match(req).then((cached) => {
      const network = fetch(req)
        .then((res) => {
          if (res && res.ok && req.url.startsWith(self.location.origin)) {
            const clone = res.clone();
            caches.open(CACHE).then((c) => c.put(req, clone)).catch(() => {});
          }
          return res;
        })
        .catch(() => cached);
      return cached || network;
    })
  );
});
