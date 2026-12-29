// Walks through one run in a real browser, as a thumb would, 360 px wide. Not part of the hosted check: it needs Playwright, which this repository does not carry.
// PLAYWRIGHT=<folder of the package playwright> node web/test/run.walk.mjs [folder for pictures]
import assert from 'node:assert/strict'; import fs from 'node:fs'; import http from 'node:http'; import path from 'node:path'; import { createRequire } from 'node:module';
import { RUN } from '../make/run-kept.mjs';
const { chromium } = createRequire(import.meta.url)(process.env.PLAYWRIGHT ?? 'playwright'), pictures = process.argv[2];

const TYPES = { html: 'text/html; charset=utf-8', js: 'text/javascript', css: 'text/css' };
const server = http.createServer((q, a) => { const f = path.join(RUN, path.basename(new URL(q.url, 'http://x').pathname) || 'index.html'); if (!fs.existsSync(f)) { a.writeHead(404); return a.end(); } a.writeHead(200, { 'content-type': TYPES[f.split('.').pop()] ?? 'text/plain' }); a.end(fs.readFileSync(f)); });
await new Promise(go => server.listen(0, '127.0.0.1', go)); const HOME = 'http://127.0.0.1:' + server.address().port + '/';
const browser = await chromium.launch(), context = await browser.newContext({ viewport: { width: 360, height: 640 }, deviceScaleFactor: 2, hasTouch: true, isMobile: true, locale: 'ko-KR', permissions: ['clipboard-read', 'clipboard-write'] });
const faults = []; let page; const open = async () => { const p = await context.newPage(); p.on('pageerror', e => faults.push(e.message)); p.on('console', m => m.type() === 'error' && faults.push(m.text())); await p.goto(HOME); return p; };
let shots = 0; const shot = async name => { if (pictures) { await page.waitForTimeout(260); fs.mkdirSync(pictures, { recursive: true }); await page.screenshot({ path: path.join(pictures, String(++shots).padStart(2, '0') + '-' + name + '.png') }); } };
const calm = () => page.waitForTimeout(650), tap = async (name, p = page) => { await p.getByRole('button', { name, exact: typeof name === 'string' }).tap(); };
const column = name => page.evaluate(n => { const c = [...document.querySelectorAll('.child')].find(e => e.firstChild.textContent === n); return [...c.closest('li').children].indexOf(c.parentNode); }, name);       // 0 pavement, 1 van, 2 handed over
const twice = async name => { const b = await page.getByRole('button', { name, exact: typeof name === 'string' }).boundingBox(), x = b.x + b.width / 2, y = b.y + b.height / 2; await page.touchscreen.tap(x, y); await page.touchscreen.tap(x, y); };
const status = () => page.getByRole('status').textContent(), events = () => page.evaluate(() => JSON.parse(localStorage['studio-run']).events.length), wide = async () => assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), 'nothing stands outside the width');
const fits = async () => { const cut = await page.evaluate(() => [...document.querySelectorAll('button, h1, .sums div')].filter(e => e.scrollWidth > e.clientWidth + 1 || e.scrollHeight > e.clientHeight + 1).map(e => e.textContent)); assert.deepEqual(cut, [], 'no word is cut'); const low = await page.evaluate(() => [...document.querySelectorAll('button:not(nav *)')].filter(e => { const b = e.getBoundingClientRect(); return b.height < 40 || b.width < 44; }).map(e => e.textContent + e.getBoundingClientRect().height)); assert.deepEqual(low, [], 'every button is big enough'); };

page = await open(); await page.getByText('이제 신호가 없어도 열려요').waitFor(); await shot('start');
await page.getByLabel('어느 차예요?').fill('15:50 2호차 하원'); await page.getByLabel(/^아이들/).fill('1. 누리\n2. 다솔 (피아노)\n3. 가온, 소담\n4. 은별'); await page.getByLabel(/^모두 몇/).fill('5'); await tap('출발');
assert.match(await status(), /빨간 줄/); await shot('start-wrong');
const LIST = '1. 누리\n2. 다솔 (피아노)\n3. 가온\n4. 소담 (정문, 할머니)\n5. 은별\n6. 하람 2학년\n7. 새론';
await calm(); await page.getByLabel(/^아이들/).fill(LIST); await page.getByLabel(/^모두 몇/).fill('6'); await tap('출발'); assert.match(await status(), /7줄인데 6명/); await shot('start-count');
await calm(); await page.getByLabel(/^모두 몇/).fill('7명'); await tap('출발'); await shot('waiting'); await wide(); await fits();
await calm(); await tap(/출발 되돌리기/); assert.equal(await page.getByLabel(/^모두 몇/).inputValue(), '7'); assert.equal((await page.getByLabel(/^아이들/).inputValue()).split('\n').length, 7); await calm(); await tap('출발'); await calm();

const lanes = () => page.evaluate(() => { const top = document.querySelector('ol').getBoundingClientRect().top; return [...document.querySelectorAll('ol li')].slice(0, 7).map(e => e.getBoundingClientRect().top - top); }), stood = await lanes(), still = async () => assert.deepEqual(await lanes(), stood, 'no lane moves');
await twice('누리 태우기'); assert.equal(await column('누리'), 1, 'a double tap leaves the child in the van'); assert.equal(await events(), 1); await calm();
await tap('다솔 태우기'); await tap('소담 태우기'); await tap('하람 2학년 태우기'); assert.equal(await events(), 4, 'two children one after the other are two presses');
await calm(); await twice(/되돌리기/); assert.equal(await events(), 5, 'a double tap on undo takes back one press'); assert.equal(await column('하람 2학년'), 0); await calm();
await tap('하람 2학년 태우기'); await calm(); await tap('소담 인계하기'); await calm();
await page.locator('.child', { hasText: '은별' }).tap(); await shot('child'); await fits(); await calm(); await tap('오늘 안 타요'); await calm(); await shot('under-way'); await still(); await wide(); await fits();
assert.equal(await page.getByRole('button', { name: /운행 끝/ }).isDisabled(), true);

await page.reload(); assert.deepEqual([await column('누리'), await column('소담'), await column('은별'), await column('가온')], [1, 2, 0, 0], 'a reload shows the same');
const other = await open(); await tap('가온 태우기', other); await page.waitForFunction(() => /가온/.test(document.querySelector('[role=status]').textContent)); assert.equal(await column('가온'), 1, 'a second window follows'); await other.close();

await page.evaluate(() => { Storage.prototype.kept = Storage.prototype.setItem; Storage.prototype.setItem = () => { throw new Error('full'); }; }); const before = await events();
await tap('새론 태우기'); assert.equal(await column('새론'), 0, 'not saved, not moved'); assert.match(await status(), /새론 태우기, 저장이 안 됐어요/); assert.equal(await events(), before); await shot('not-saved');
await page.evaluate(() => { Storage.prototype.setItem = Storage.prototype.kept; }); await calm(); await tap('새론 태우기'); await calm();

await context.setOffline(true); server.close(); server.closeAllConnections(); await page.close(); page = await open(); assert.equal(await column('새론'), 1, 'without signal the closed page opens again with the run'); await shot('no-signal');
await tap('+ 아이'); await page.getByLabel('더 탈 아이 이름').fill('누리'); await calm(); await tap('넣기'); assert.match(await status(), /같은 이름/); await page.getByLabel('더 탈 아이 이름').fill('하랑 (후문)'); await shot('one-more'); await calm(); await tap('넣기'); await calm(); await tap('하랑 태우기'); await calm();
await tap('글 복사'); await page.getByText('복사했어요').waitFor(); assert.match(await page.evaluate(() => navigator.clipboard.readText()), /현재 · 모두 8명\n차 안 6명: 누리, 다솔, 가온, 하람 2학년, 새론, 하랑\n인계함 1명: 소담 \d\d:\d\d\n안 탐 1명: 은별$/); await calm();
await page.evaluate(() => { navigator.clipboard.writeText = () => Promise.reject(new Error('shut')); }); await tap('글 복사'); await page.locator('dialog').waitFor(); await shot('copy-by-hand'); await tap('닫기'); await calm();
for (const n of ['누리', '다솔', '가온', '하람 2학년', '새론', '하랑']) await tap(n + ' 인계하기');
await page.locator('.road').evaluate(e => { e.scrollTop = 1e4; }); await calm(); await shot('before-the-end'); await twice(/운행 끝/); assert.equal(await page.locator('main.over').count(), 1); await calm(); await shot('end'); await wide(); await fits();
await page.reload(); assert.equal(await page.locator('main.over').count(), 1); await tap('새 운행 적기'); await calm(); await tap('끝난 운행 보기'); assert.equal(await column('누리'), 2);

// a full van: fourteen children, long names, on the same small screen
await calm(); await tap('새 운행 적기'); await page.getByLabel(/^아이들/).fill(['누리 (피아노, 정문 앞 벤치)', '다솔', '가온', '소담', '은별', '하람 2학년', '하람 바이올린 화요일반', '새론', '하랑', '한울', '미르', '보람', '슬기', '아라'].join('\n')); await page.getByLabel(/^모두 몇/).fill('14'); await calm(); await tap('출발'); await calm();
for (const n of ['누리', '다솔', '하람 바이올린 화요일반', '새론']) await tap(n + ' 태우기'); await calm(); await tap('다솔 인계하기'); await shot('fourteen'); await wide(); await fits();
const seen = () => page.evaluate(() => { const road = document.querySelector('.road').getBoundingClientRect(), nav = document.querySelector('nav').getBoundingClientRect(), strip = [...document.querySelectorAll('nav button')].filter(e => { const b = e.getBoundingClientRect(); return b.right <= nav.right && b.bottom <= nav.bottom; }).map(e => e.textContent); return [...document.querySelectorAll('.child')].filter(e => { const b = e.getBoundingClientRect(); return !(b.top >= road.top - 13 && b.bottom <= road.bottom + 13) && !strip.includes(e.firstChild.textContent); }).map(e => e.textContent); });
assert.deepEqual(await seen(), [], 'whoever is not on the road is in the strip'); await tap('아라'); await calm(); assert.deepEqual(await seen(), []); await shot('fourteen-below'); await page.setViewportSize({ width: 360, height: 760 }); await shot('fourteen-tall');

// a browser that shuts its storage: the page says so and does not pretend to start
await page.close(); await context.addInitScript(() => Object.defineProperty(window, 'localStorage', { get() { throw new Error('shut'); } })); page = await open(); await page.getByText('기록을 읽을 수 없어요').waitFor();
await page.getByLabel(/^아이들/).fill('누리'); await page.getByLabel(/^모두 몇/).fill('1'); await tap('출발'); assert.match(await status(), /채팅 명단만 쓰세요/);
await browser.close(); assert.deepEqual(faults, []); console.log('walked: ok, ' + shots + ' pictures');
