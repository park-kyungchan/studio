// A new version of the page takes over at a quiet moment: nothing held, nothing open, nothing waiting, and no touch for a while. Presses lie on the device
// all the time, so a new page goes on with them. now() is for the button "open anew", when the server no longer understands this version.
const AGAIN = 10 * 6e4;                                                    // how often it asks for a new version while the page stands open
export function makeRenew({ quiet, tick = 1000 }) {
  const sw = navigator.serviceWorker; if (!sw) return { check() {}, now: () => location.reload(), stop() {} };
  let reg = null, had = !!sw.controller, taken = false, last = Date.now();
  sw.addEventListener('controllerchange', () => { taken = had; had = true; });      // the very first one only begins to keep this page
  sw.register('sw.js', { updateViaCache: 'none' }).then(r => { reg = r; }).catch(() => { /* the page works, but does not open without the server */ });
  const check = () => { last = Date.now(); return reg ? reg.update().catch(() => {}) : null; };
  const beat = setInterval(() => { if (Date.now() - last > AGAIN) check(); if (!(taken || (reg && reg.waiting)) || !quiet()) return; if (taken) location.reload(); else reg.waiting.postMessage('go'); }, tick);
  document.addEventListener('visibilitychange', () => { if (document.visibilityState === 'visible') check(); });
  return {
    check, stop() { clearInterval(beat); }, get ready() { return taken || !!(reg && reg.waiting); },
    async now() {
      await check(); for (let i = 0; i < 40 && reg && reg.installing; i++) await new Promise(r => setTimeout(r, 200));
      if (reg && reg.waiting) { reg.waiting.postMessage('go'); for (let i = 0; i < 25 && !taken; i++) await new Promise(r => setTimeout(r, 200)); }
      else if (reg) { await reg.unregister(); for (const n of await caches.keys()) await caches.delete(n); }      // no newer one was found here: the server's own is read
      location.reload();
    },
  };
}
