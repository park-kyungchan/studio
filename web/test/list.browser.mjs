// For the walks in a real browser: serves web/list and opens a phone. PLAYWRIGHT=<folder of the package playwright>; the hosted check does not carry it.
import fs from 'node:fs'; import http from 'node:http'; import path from 'node:path'; import { createRequire } from 'node:module'; import { LIST } from '../make/list-kept.mjs';
const { chromium } = createRequire(import.meta.url)(process.env.PLAYWRIGHT ?? 'playwright');
const TYPES = { html: 'text/html; charset=utf-8', js: 'text/javascript', css: 'text/css' };
export const server = http.createServer((q, a) => { const f = path.join(LIST, path.basename(new URL(q.url, 'http://x').pathname) || 'index.html'); if (!fs.existsSync(f)) { a.writeHead(404); return a.end(); } a.writeHead(200, { 'content-type': TYPES[f.split('.').pop()] ?? 'text/plain' }); a.end(fs.readFileSync(f)); });
await new Promise(go => server.listen(0, '127.0.0.1', go)); export const HOME = 'http://127.0.0.1:' + server.address().port + '/';
export const browser = await chromium.launch(), phone = (width = 360, height = 640) => browser.newContext({ viewport: { width, height }, deviceScaleFactor: 2, hasTouch: true, isMobile: true, locale: 'ko-KR', timezoneId: 'Asia/Seoul', permissions: ['clipboard-read', 'clipboard-write'] });
