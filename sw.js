/* WildTrack — service worker for PWA installability, offline shell & auto-update */
const CACHE = 'wildtrack-v4';

/**
 * Precached shell. Protected-area GeoJSON is NOT here on purpose — it is
 * ~1.5 MB total; it is fetched lazily by the layer itself and cached on
 * first successful download (see the fetch handler below).
 */
const PRECACHE = [
  './',
  './index.html',
  './manifest.json',
  './icon-192.png',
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
    caches.open(CACHE)
      .then((cache) =>
        Promise.all(
          PRECACHE.map((url) =>
            fetch(new Request(url, { cache: 'reload' }))
              .then((res) => (res && res.ok ? cache.put(url, res) : null))
              .catch(() => null)
          )
        )
      )
      .then(() => self.skipWaiting())
  );
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    (async () => {
      const keys = await caches.keys();
      const oldKeys = keys.filter((k) => k !== CACHE);
      await Promise.all(oldKeys.map((k) => caches.delete(k)));
      await self.clients.claim();

      // One-time transition for clients still running wildtrack-v2 (which lacked controllerchange reload)
      const migratingFromV2 = oldKeys.includes('wildtrack-v2');
      const clients = await self.clients.matchAll({ type: 'window', includeUncontrolled: true });
      for (const client of clients) {
        if (migratingFromV2 && typeof client.navigate === 'function') {
          client.navigate(client.url).catch(() => {});
        } else {
          client.postMessage({ type: 'SW_UPDATED', cache: CACHE });
        }
      }
    })()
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

  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;
  if (url.pathname.startsWith('/api/')) return;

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

  // App shell & navigations: network-first so updates apply immediately, with offline cache fallback.
  const isAppShell =
    req.mode === 'navigate' ||
    url.pathname === '/' ||
    url.pathname.endsWith('/index.html') ||
    url.pathname.endsWith('/manifest.json');

  if (isAppShell) {
    event.respondWith(
      fetch(req)
        .then((res) => {
          if (res && res.ok) {
            const clone = res.clone();
            caches.open(CACHE).then((c) => c.put(req, clone)).catch(() => {});
          }
          return res;
        })
        .catch(() =>
          caches.match(req).then((hit) => hit || caches.match('./index.html') || caches.match('./'))
        )
    );
    return;
  }

  // Other static same-origin assets (icons, etc.): cache-first with background refresh.
  event.respondWith(
    caches.match(req).then((cached) => {
      const network = fetch(req)
        .then((res) => {
          if (res && res.ok) {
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
