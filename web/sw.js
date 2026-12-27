// The page's own files are kept on the device, so that it opens without the server. Only the files of kept.js, each checked against its fingerprint, so
// that two versions never mix. Nothing of the academy ever lies here: /api/ passes by untouched. A new version waits until the page says "go" (server/renew.js).
/* global KEPT */
importScripts('kept.js');
const NAME = 'kept-' + KEPT.version, HOME = new URL('./', self.location).pathname;
const print = async bytes => [...new Uint8Array(await crypto.subtle.digest('SHA-256', bytes))].map(b => b.toString(16).padStart(2, '0')).join('');

self.addEventListener('install', e => e.waitUntil((async () => {
  const kept = await caches.open(NAME);
  await Promise.all(Object.entries(KEPT.files).map(async ([file, is]) => { const r = await fetch(HOME + file, { cache: 'no-store' }), bytes = await r.arrayBuffer(); if (!r.ok || await print(bytes) !== is) throw new Error('not the file of this version: ' + file); await kept.put(HOME + file, new Response(bytes, { headers: r.headers })); }));
})()));
self.addEventListener('activate', e => e.waitUntil((async () => { for (const n of await caches.keys()) if (n.startsWith('kept-') && n !== NAME) await caches.delete(n); await self.clients.claim(); })()));
self.addEventListener('message', e => { if (e.data === 'go') self.skipWaiting(); });
self.addEventListener('fetch', e => {
  const u = new URL(e.request.url), file = u.pathname.slice(HOME.length) || 'index.html'; if (e.request.method !== 'GET' || u.origin !== self.location.origin || u.search || !(file in KEPT.files)) return;
  e.respondWith(caches.open(NAME).then(kept => kept.match(HOME + file)).then(r => r || fetch(e.request)));
});
