// Keeps the page's own files on the phone, so that it opens without signal. Only the files of kept.js, each checked against its fingerprint, so that two
// versions never mix. A new version takes over when no window of the page is open any more: never in the middle of a run. No name of a child ever lies here.
/* global KEPT */
importScripts('kept.js');
const NAME = 'studio-list-' + KEPT.version, HOME = new URL('./', self.location).pathname;
const print = async bytes => [...new Uint8Array(await crypto.subtle.digest('SHA-256', bytes))].map(b => b.toString(16).padStart(2, '0')).join('');

self.addEventListener('install', e => e.waitUntil((async () => {
  const kept = await caches.open(NAME);
  await Promise.all(Object.entries(KEPT.files).map(async ([file, is]) => {
    const r = await fetch(HOME + file, { cache: 'no-store' }), bytes = await r.arrayBuffer();
    if (!r.ok || await print(bytes) !== is) throw new Error('not the file of this version: ' + file);
    await kept.put(HOME + file, new Response(bytes, { headers: r.headers }));
  }));
})()));
self.addEventListener('activate', e => e.waitUntil((async () => {
  for (const n of await caches.keys()) if (n.startsWith('studio-list-') && n !== NAME) await caches.delete(n);
  await self.clients.claim();
})()));
self.addEventListener('fetch', e => {
  const u = new URL(e.request.url), file = u.pathname.slice(HOME.length) || 'index.html';
  if (e.request.method !== 'GET' || u.origin !== self.location.origin || !Object.hasOwn(KEPT.files, file)) return;
  e.respondWith(caches.open(NAME).then(kept => kept.match(HOME + file)).then(r => r || fetch(e.request)));
});
