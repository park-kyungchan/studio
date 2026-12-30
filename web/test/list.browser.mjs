// For the walks in a real browser: serves web/list as its address does, or goes to the address itself, opens a phone and keeps a record of all that the browser asked for.
// PLAYWRIGHT=<folder of the package playwright>; the hosted check does not carry it. AT=https://... walks at the real address instead of a server of its own.
import assert from 'node:assert/strict'; import fs from 'node:fs'; import http from 'node:http'; import os from 'node:os'; import path from 'node:path'; import { createRequire } from 'node:module'; import { LIST, kept } from '../make/list-kept.mjs';
const { chromium } = createRequire(import.meta.url)(process.env.PLAYWRIGHT ?? 'playwright'), AT = process.env.AT;
const TYPES = { html: 'text/html; charset=utf-8', js: 'text/javascript', css: 'text/css', png: 'image/png', webmanifest: 'application/manifest+json' };
// what stands at the address and nothing else: the two files that keep the others, and the files that kept.js names. shelf: a walk may put another version there
export const NAMES = text => ['sw.js', 'kept.js', ...Object.keys(JSON.parse(text.slice(text.indexOf('{'), text.lastIndexOf('}') + 1)).files)], shelf = new Map(NAMES(kept()).map(f => [f, fs.readFileSync(path.join(LIST, f))]));
const server = http.createServer((q, a) => { const f = new URL(q.url, 'http://x').pathname.slice(1) || 'index.html', is = shelf.get(f); a.writeHead(is ? 200 : 404, is && { 'content-type': TYPES[f.split('.').pop()], 'cache-control': 'max-age=600' }); a.end(is); });
if (!AT) await new Promise(go => server.listen(0, '127.0.0.1', go)); export const HOME = AT ? new URL('./', AT).href : 'http://127.0.0.1:' + server.address().port + '/';
export const dark = () => { server.close(); server.closeAllConnections(); };                                                              // no signal: the server is gone too
const record = path.join(fs.mkdtempSync(path.join(os.tmpdir(), 'list-')), 'net.json');                                                     // the browser's own log of its network, workers included
export const browser = await chromium.launch({ args: ['--log-net-log=' + record] });
export const phone = (width = 360, height = 640, more = {}) => browser.newContext({ viewport: { width, height }, deviceScaleFactor: 2, hasTouch: true, isMobile: true, locale: 'ko-KR', timezoneId: 'Asia/Seoul', permissions: ['clipboard-read', 'clipboard-write'], ...more });
// closes the browser and reads the record: nothing was asked for but the page's own files, all at its own address
export async function asked() {
  await browser.close(); dark(); const text = fs.readFileSync(record, 'utf8'), urls = [...text.matchAll(/"url":"([^"]+)"/g)].map(m => m[1]).filter(u => /^(https?|wss?):/.test(u)), files = {}; fs.rmSync(path.dirname(record), { recursive: true });
  for (const u of urls) { const { origin, pathname } = new URL(u); assert.equal(origin + '/', new URL('/', HOME).href, 'asked somebody else: ' + u); const f = pathname.slice(new URL(HOME).pathname.length) || 'index.html'; assert.ok(shelf.has(f), 'asked for what is not there: ' + u); files[f] = (files[f] ?? 0) + 1; }
  assert.ok(files['index.html'] && files['sw.js'], 'the record is empty'); return files;
}
