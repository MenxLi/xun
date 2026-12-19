// Minimal pass-through service worker to satisfy PWA installability
// without caching dynamic API responses or stale frontend bundles.
self.addEventListener('install', () => {
  self.skipWaiting()
})

self.addEventListener('activate', (event) => {
  event.waitUntil(self.clients.claim())
})

self.addEventListener('fetch', () => {})
