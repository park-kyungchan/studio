// The traps a run was once caught in, each in a real browser: what stands on the screen when it matters, and where. By hand: it needs Playwright.
// PLAYWRIGHT=<folder of the package playwright> node web/test/run.traps.mjs [folder for pictures]; ONLY=<words of its name> runs one
import assert from 'node:assert/strict'; import fs from 'node:fs'; import path from 'node:path';
import { HOME, browser, phone, server } from './run.browser.mjs';
const pictures = process.argv[2], HEAD = '15:50 2호차 하원', NAMES = '김누리 이다솔 박가온 최소담 정은별 강하람 조새론 윤하랑 장한울 임미르 한보람 오슬기 서아라 신나래 권도담 황바다'.split(' ');
let context, page, bad = 0;
const open = async at => { const p = await context.newPage(); p.setDefaultTimeout(3000); if (at) await p.clock.setSystemTime(new Date(at + ':00+09:00')); await p.goto(HOME); return p; };
const shot = async name => { if (pictures) { await page.waitForTimeout(260); fs.mkdirSync(pictures, { recursive: true }); await page.screenshot({ path: path.join(pictures, name + '.png') }); } };
const calm = () => page.waitForTimeout(650), tap = (name, p = page) => p.getByRole('button', { name, exact: typeof name === 'string' }).tap();
const fill = async (text, count) => { await page.getByLabel('어느 차예요?').fill(HEAD); await page.getByLabel(/^아이들/).fill(text); await page.getByLabel(/^모두 몇/).fill(String(count)); };
const start = async names => { await fill(names.join('\n'), names.length); for (const b of await page.locator('.ask button').all()) { await b.tap(); await calm(); } await tap('출발'); await calm(); };
const all = async (word, names) => { for (const n of names) await tap(n + ' ' + word); await calm(); };
const status = () => page.getByRole('status').textContent(), header = () => page.locator('header').innerText(), places = s => page.locator('.child.' + s + ' span').allTextContents();
const uncut = async () => assert.deepEqual(await page.evaluate(() => [...document.querySelectorAll('button, small, h1 *, .other, [role=status]')].filter(e => e.scrollWidth > e.clientWidth + 1 && getComputedStyle(e).display !== 'inline').map(e => e.textContent)), [], 'no word is cut');
const trap = async (name, size, run) => { if (!name.includes(process.env.ONLY ?? '')) return; context = await phone(...size); page = null; try { await run(); console.log('ok   ' + name); } catch (e) { bad++; console.log('FAIL ' + name + ': ' + String(e.message).split('\n')[0]); } await context.close(); };
const SMALL = [360, 640];

await trap('an open run of yesterday says so', SMALL, async () => {
  page = await open('2026-12-28T15:48'); await start(NAMES.slice(0, 5)); await all('태우기', NAMES.slice(0, 5)); await page.clock.setSystemTime(new Date('2026-12-28T16:10:00+09:00')); await all('인계하기', NAMES.slice(0, 3)); await page.close();
  page = await open('2026-12-29T15:45'); await shot('yesterday-open'); assert.match(await header(), /어제\(12\/28\) 운행이에요. 아직 안 끝났어요/); assert.match(await status(), /어제\(12\/28\)/);
  assert.deepEqual(await page.locator('.child.out small').allTextContents(), Array(3).fill('12/28 16:10')); await uncut();
  await tap('최소담 인계하기'); await calm(); assert.match(await status(), /12\/29 15:45 최소담/); assert.match(await header(), /아직 안 끝났어요/);
});
await trap('a screen that was left on overnight says so when she looks again', SMALL, async () => {
  page = await open('2026-12-28T15:48'); await start(['누리']); await tap('누리 태우기'); await page.clock.setSystemTime(new Date('2026-12-29T07:30:00+09:00')); await page.evaluate(() => document.dispatchEvent(new Event('visibilitychange')));
  assert.match(await header(), /어제\(12\/28\)/); assert.deepEqual(await places('in'), ['누리']);
});
await trap('an ended run of yesterday offers a new one first', SMALL, async () => {
  page = await open('2026-12-28T15:48'); await start(['누리', '다솔']); await all('태우기', ['누리', '다솔']); await all('인계하기', ['누리', '다솔']); await tap(/운행 끝/); await calm(); await page.close();
  page = await open('2026-12-29T15:45'); await shot('yesterday-ended'); assert.match(await header(), /어제\(12\/28\) 운행이에요. 끝났어요/); assert.match(await page.locator('.tail').innerText(), /12\/28 15:48/); await uncut();
  assert.equal(await page.locator('footer button').first().textContent(), '새 운행 적기'); await tap('새 운행 적기'); await page.getByLabel(/^아이들/).waitFor();
});
for (const [size, n] of [[SMALL, 5], [SMALL, 8], [[360, 700], 9], [[412, 780], 7], [SMALL, 14]]) await trap('all handed over: back seats and end under the thumb, ' + size.join('x') + ', ' + n + ' children', size, async () => {
  page = await open(); const kids = NAMES.slice(0, n), [last, ...ride] = [...kids].reverse(); await start(kids); await page.locator('.child', { hasText: last }).tap(); await tap('오늘 안 타요'); await calm(); await all('태우기', ride); await all('인계하기', ride); await shot('due-' + n);
  assert.equal(await status(), '모두 내렸어요. 뒷자리를 봐 주세요'); const at = await page.getByRole('button', { name: /운행 끝/ }).boundingBox(), undo = await page.getByRole('button', { name: new RegExp(ride.at(-1) + ' 인계 되돌리기') }).boundingBox();
  assert.ok(at.y > size[1] - 110 && at.y + at.height <= size[1], 'the end stands whole in the thumb area'); assert.ok(at.width > undo.width * 1.3, 'the undo beside it is smaller'); assert.match(await page.locator('footer').innerText(), new RegExp('정말 안 탄 아이들인가요\\?\\s+' + last)); await uncut();
  await tap(/인계 되돌리기/); assert.deepEqual(await places('in'), [ride.at(-1)]); assert.equal(await page.getByRole('button', { name: /운행 끝/ }).isDisabled(), true);
});
await trap('the end never slides under a thumb that goes on tapping, and no lane slides', SMALL, async () => {
  page = await open(); const kids = NAMES.slice(0, 9); await start(kids); await all('태우기', kids.slice(0, 8)); await all('인계하기', kids.slice(0, 8)); await page.locator('.road').evaluate(e => { e.scrollTop = 1e4; }); await page.waitForTimeout(100);
  const top = () => page.locator('ol').evaluate(e => e.getBoundingClientRect().top); await page.locator('.child', { hasText: kids[8] }).tap(); const was = await top(), b = await page.getByRole('button', { name: '오늘 안 타요' }).boundingBox();
  for (let i = 0; i < 6; i++) { await page.touchscreen.tap(b.x + 60, b.y + 25); await page.waitForTimeout(200); }
  assert.equal(await page.locator('main.over').count(), 0, 'not ended by six taps'); assert.deepEqual(await places('absent'), [kids[8]]); assert.equal(await top(), was); await calm(); await tap(/운행 끝/); assert.equal(await page.locator('main.over').count(), 1);
});
await trap('two children on one line: asked, not guessed, and the count does not lead to yes', SMALL, async () => {
  page = await open(); await fill('누리 다솔\n가온\n소담', 4); await shot('ask'); assert.match(await page.locator('#read').innerText(), /누리\s+다솔\s+한 명 맞아요\?/); await tap('출발'); assert.equal(await page.locator('.road').count(), 0); await calm();
  await page.getByLabel(/^모두 몇/).fill('3'); await tap('출발'); assert.equal(await page.locator('.road').count(), 0, 'the number of lines does not start it'); await calm();
  await page.getByLabel(/^모두 몇/).fill('4'); await tap('누리 다솔, 한 명 맞아요'); await tap('출발'); assert.match(await status(), /한 줄에 두 명이 있거나, 제목 줄/); assert.doesNotMatch(await status(), /\d/); await shot('count'); await uncut(); await calm();
  await fill('2호차 하원\n누리\n가온\n소담', 4); await tap('출발'); assert.equal(await page.locator('.road').count(), 0, 'a heading is asked about'); await calm(); await fill('1.누리 2.다솔 3.가온', 1); assert.equal(await page.locator('#read .wrong').count(), 1);
});
await trap('+ 아이: a line with a gap is asked about, two pasted lines are refused', SMALL, async () => {
  page = await open(); await start(['누리']); const line = page.getByLabel('더 탈 아이 이름'), kids = () => page.locator('.child').count(); await tap('+ 아이');
  await page.evaluate(() => navigator.clipboard.writeText('가온\n소담')); await line.focus(); await page.keyboard.press('Control+V'); assert.match(await status(), /한 번에 한 명/); assert.equal(await line.inputValue(), '');
  await line.fill('가온 소담'); await tap('넣기'); assert.match(await status(), /‘가온 소담’, 한 명 맞아요\?/); assert.equal(await kids(), 1); await shot('add-ask'); await line.press('Enter'); assert.equal(await kids(), 1);
  await line.fill('가온'); await calm(); await tap('넣기'); assert.equal(await kids(), 2); await calm(); await tap('+ 아이'); await line.fill('하람 2학년'); await tap('넣기'); await calm(); await tap('한 명 맞아요'); assert.equal(await kids(), 3);
});
for (const [name, size, kids] of [['16', SMALL, NAMES], ['16 on 390x664', [390, 664], NAMES], ['14 with an added word', SMALL, NAMES.slice(0, 14).map((n, i) => n + ' ' + ['피아노', '미술'][i % 2])]]) await trap('the strip names or counts everybody outside the screen: ' + name, size, async () => {
  page = await open(); await start(kids); await all('태우기', kids);
  for (const y of [0, 1e4]) {
    await page.locator('.road').evaluate((e, to) => { e.scrollTop = to; }, y); await page.waitForTimeout(150); await shot('strip-' + kids.length + '-' + size[0] + (y ? '-below' : ''));
    const s = await page.evaluate(() => { const nav = document.querySelector('nav').getBoundingClientRect(), road = document.querySelector('.road').getBoundingClientRect(), items = [...document.querySelectorAll('nav > *')]; return { cut: items.filter(e => { const b = e.getBoundingClientRect(); return b.top < nav.top || b.bottom > nav.bottom || b.right > nav.right || e.scrollWidth > e.clientWidth; }).map(e => e.textContent), said: items.map(e => e.textContent), out: [...document.querySelectorAll('.child')].filter(e => { const b = e.getBoundingClientRect(); return b.top < road.top - 12 || b.bottom > road.bottom + 12; }).map(e => e.firstChild.textContent.split(' ')[0]) }; });
    assert.deepEqual(s.cut, []); const rest = s.said.find(t => /^외/.test(t)), named = s.said.filter(t => t !== rest); assert.equal(named.length + (rest ? parseInt(rest.slice(2), 10) : 0), s.out.length); assert.ok(named.every(n => s.out.includes(n)), named.join());
  }
});
await trap('a press on another child right after an undo counts, and so does an undo right after a press', SMALL, async () => {
  page = await open(); await start(['누리', '다솔', '가온']); await tap('누리 태우기'); await calm(); await tap(/누리 태우기 되돌리기/); await page.waitForTimeout(250); await tap('다솔 태우기'); assert.deepEqual(await places('in'), ['다솔']);
  await calm(); await tap('다솔 인계하기'); await page.waitForTimeout(150); await tap(/다솔 인계 되돌리기/); assert.deepEqual(await places('in'), ['다솔']);
});
await trap('a window that missed the news never writes over an open run', SMALL, async () => {
  page = await open(); await start(['누리']); await tap('누리 태우기'); await calm(); await tap('누리 인계하기'); await calm(); await page.locator('.road').evaluate(e => { e.scrollTop = 1e4; }); await tap(/운행 끝/); await calm();
  const deaf = page; await deaf.evaluate(() => addEventListener('storage', e => e.stopImmediatePropagation(), true)); await deaf.evaluate(() => addEventListener('visibilitychange', e => e.stopImmediatePropagation(), true));
  await deaf.evaluate(() => { const run = JSON.parse(localStorage['studio-run']); localStorage['studio-run'] = JSON.stringify({ ...run, kids: [{ id: 1, name: '다솔', note: '' }], events: [{ n: 1, at: run.at, kind: 'in', id: 1 }] }); });
  await tap('새 운행 적기'); assert.deepEqual(await places('in'), ['다솔']);
});
// a window that the phone put to sleep hears nothing of the others until it wakes; drowsy() before the page opens: at the window itself, whoever listens first hears first
const drowsy = () => context.addInitScript(() => { for (const kind of ['storage', 'visibilitychange']) addEventListener(kind, e => self.asleep && e.stopImmediatePropagation(), true); }), sleeps = p => p.evaluate(() => { self.asleep = true; });
const looks = p => p.evaluate(() => { self.asleep = false; document.dispatchEvent(new Event('visibilitychange')); }), kept = () => page.evaluate(() => localStorage['studio-run'] ?? null);
for (const then of ['a cancelled start', 'a newer run']) for (const how of ['wakes', 'is pressed']) await trap('a window that slept through the end and ' + then + ' never brings its old run back when it ' + how, SMALL, async () => {
  await drowsy(); page = await open(); await start(['누리', '다솔']); await tap('누리 태우기'); await calm(); const old = page; await sleeps(old);
  page = await open(); await tap('다솔 태우기'); await calm(); await all('인계하기', ['누리', '다솔']); await tap(/운행 끝/); await calm(); await tap('새 운행 적기'); await calm(); await start(['가온', '소담']);
  if (then === 'a cancelled start') { await tap(/출발 되돌리기/); await calm(); } const was = await kept();
  if (how === 'wakes') await looks(old); else await tap('다솔 태우기', old);
  assert.deepEqual(await old.locator('.child').evaluateAll(e => e.map(x => x.className + ' ' + x.firstChild.textContent)), then === 'a newer run' ? ['child waiting 가온', 'child waiting 소담'] : []); assert.equal(await kept(), was, 'what is kept stays as it was');
  await page.reload(); if (then === 'a newer run') return assert.deepEqual(await places('waiting'), ['가온', '소담']);
  assert.equal(await page.getByLabel(/^아이들/).inputValue(), '가온\n소담'); assert.equal(await page.locator('.bad').count(), 0, 'the mark is not a record that cannot be read'); await calm(); await tap('출발'); await calm(); assert.deepEqual(await places('waiting'), ['가온', '소담']);
});
await trap('storage wiped after the start and before the first press: the list stays and is kept again', SMALL, async () => {
  const kids = ['누리', '다솔', '가온'], wipe = () => page.evaluate(() => localStorage.clear()); page = await open(); await start(kids); const was = await kept();
  await wipe(); await looks(page); assert.deepEqual(await places('waiting'), kids); assert.equal(await kept(), was); await page.reload(); assert.deepEqual(await places('waiting'), kids);
  await wipe(); await tap(/출발 되돌리기/); assert.equal(await page.getByLabel(/^아이들/).inputValue(), kids.join('\n')); await calm(); await tap('출발'); await calm();
  await wipe(); await tap('다솔 태우기'); assert.deepEqual(await places('in'), ['다솔']); await page.reload(); assert.deepEqual([await places('waiting'), await places('in')], [['누리', '가온'], ['다솔']]);
});
await trap('an undo of the start that cannot be saved says so, and the run stays', SMALL, async () => {
  page = await open(); await start(['누리', '다솔']); const was = await kept(); await page.evaluate(() => { Storage.prototype.setItem = () => { throw new Error('full'); }; });
  await tap(/출발 되돌리기/); assert.deepEqual(await places('waiting'), ['누리', '다솔']); assert.match(await status(), /출발 되돌리기, 저장이 안 됐어요/); assert.equal(await kept(), was); await shot('cancel-not-saved'); await uncut();
});
const later = at => page.clock.setSystemTime(new Date(at + ':00+09:00')), copied = async () => { await page.getByText('복사했어요').waitFor(); return page.evaluate(() => navigator.clipboard.readText()); }, records = () => page.evaluate(() => JSON.stringify(localStorage));
for (const how of ['the page is opened again', 'the screen was left on', 'the screen was left on and heard nothing']) await trap('a list of yesterday is never started today: ' + how, SMALL, async () => {
  page = await open('2026-12-28T15:48'); await start(['누리', '하람 2학년']); await tap(/출발 되돌리기/); await calm(); assert.equal(await page.getByLabel(/^아이들/).inputValue(), '누리\n하람 2학년', 'the same day it stays');
  if (how === 'the page is opened again') { await page.close(); page = await open('2026-12-29T15:45'); } else await later('2026-12-29T15:45');
  if (how === 'the screen was left on') await looks(page); await tap('출발'); await calm(); await shot('list-of-yesterday');
  assert.equal(await page.locator('.road').count(), 0, 'one press does not start it'); assert.equal(await page.getByLabel(/^아이들/).inputValue(), ''); assert.equal(await page.getByLabel(/^모두 몇/).inputValue(), '');
  await start(['누리', '하람 2학년']); assert.deepEqual(await places('waiting'), ['누리', '하람 2학년']);
});
await trap('a list of yesterday that was emptied says why', SMALL, async () => {
  page = await open('2026-12-28T15:48'); await fill('누리', 1); await page.close(); page = await open('2026-12-29T15:45'); assert.match(await status(), /오늘 적은 명단이 아니라서 비웠어요/); await uncut();
});
await trap('an open run of yesterday can be put away: the open children are named, nothing is pressed for them, and the page goes on naming them', SMALL, async () => {
  const [a, b, c] = NAMES; page = await open('2026-12-28T15:48'); await start([a, b + ' (할머니)', c]); assert.equal(await page.getByRole('button', { name: '새 운행 적기' }).count(), 0, 'not on its own day'); await all('태우기', [a, b]); await all('인계하기', [a]); await page.close();
  page = await open('2026-12-29T15:45'); await tap('새 운행 적기'); await calm(); await shot('put-away-ask'); await uncut(); const asked = await page.locator('footer').innerText(); assert.ok(asked.includes(b) && asked.includes(c) && !asked.includes(a), asked);
  await tap('돌아가기'); await calm(); assert.deepEqual([await places('in'), await places('waiting')], [[b], [c]]); await tap('새 운행 적기'); await calm(); await tap(/확인했어요/); await calm(); await shot('put-away'); await uncut();
  const left = () => page.locator('.left').innerText(); assert.ok((await left()).includes(b + ' (할머니)') && (await left()).includes(c) && !(await left()).includes(a)); await page.reload(); assert.ok((await left()).includes(b));
  await page.locator('.left').getByRole('button').tap(); const text = await copied(); assert.match(text, /12\/29 15:45/); assert.match(text, new RegExp('인계를 안 누름 1명: ' + b + ' \\(할머니\\)\\n태우기를 안 누름 1명: ' + c + '\\n인계함 1명: ' + a + ' 12/28 15:48$')); await calm();
  await start(['누리']); assert.deepEqual(await places('waiting'), ['누리']); await tap(/출발 되돌리기/); assert.ok((await left()).includes(b), 'a start and its undo do not take the names away'); assert.ok((await records()).includes(c));
});
await trap('a start of yesterday is not taken back today: its children would leave without being named', SMALL, async () => {
  page = await open('2026-12-28T15:48'); await start(['누리']); await later('2026-12-29T15:45'); await tap(/출발 되돌리기/); await calm(); assert.match(await header(), /어제\(12\/28\) 운행이에요. 아직 안 끝났어요/); assert.deepEqual(await places('waiting'), ['누리']);
  await tap('새 운행 적기'); await calm(); assert.match(await page.locator('footer').innerText(), /태우기를 안 눌렀어요\s+누리/);
});
await trap('a run without a heading that is taken back and started later is called by the later time', SMALL, async () => {
  page = await open('2026-12-29T15:10'); await page.getByLabel(/^아이들/).fill('누리'); await page.getByLabel(/^모두 몇/).fill('1'); await tap('출발'); await calm(); assert.match(await header(), /15:10 출발/);
  await tap(/출발 되돌리기/); await calm(); assert.equal(await page.getByLabel('어느 차예요?').inputValue(), ''); await later('2026-12-29T15:50'); await tap('출발'); await calm(); assert.match(await header(), /15:50 출발/); await tap('글 복사'); assert.match(await copied(), /^15:50 출발 · /);
});
await trap('the text for the chat keeps whom to call for every child that is not handed over', SMALL, async () => {
  page = await open('2026-12-29T15:50'); await start(['누리 (할머니)', '다솔 (정문)', '가온']); await tap('누리 태우기'); await calm(); await tap('글 복사'); assert.match(await copied(), /차 안 1명: 누리 \(할머니\)\n기다리는 중 2명: 다솔 \(정문\), 가온$/);
  await page.locator('.child', { hasText: '다솔' }).tap(); await calm(); await tap('오늘 안 타요'); await calm(); await tap('글 복사'); assert.match(await copied(), /안 탐 1명: 다솔 \(정문\)$/);
});
await trap('one more letter does not make the list of yesterday a list of today', SMALL, async () => {
  page = await open('2026-12-28T15:48'); await fill('누리', 1); await later('2026-12-29T15:45'); await page.getByLabel(/^아이들/).pressSequentially(' '); await calm();
  assert.equal(await page.getByLabel(/^아이들/).inputValue(), ''); assert.match(await status(), /오늘 적은 명단이 아니라서 비웠어요/);
});
await trap('the next start keeps the finished run with its handover times', SMALL, async () => {
  page = await open('2026-12-29T14:10'); await start(['누리', '다솔']); await all('태우기', ['누리', '다솔']); await all('인계하기', ['누리', '다솔']); await tap(/운행 끝/); await calm(); await later('2026-12-29T15:50'); await tap('새 운행 적기'); await calm(); await start(['가온']);
  assert.match(await records(), /누리.*"kind\\*":\\*"out/); await tap(/출발 되돌리기/); await calm(); await page.getByText(/^지난 운행/).tap(); await shot('runs-before'); await uncut(); assert.match(await page.locator('.past').innerText(), /인계함 2명: 누리 14:10, 다솔 14:10/); await page.locator('.past').getByRole('button').tap(); assert.match(await copied(), /14:10 끝 · 모두 2명\n인계함 2명/);
});
await trap('a run says that the chat does not reach it', SMALL, async () => { page = await open(); await start(['누리']); await shot('departed'); await uncut(); assert.match(await status(), /채팅 명단이 바뀌면/); assert.match(await page.locator('.tail').innerText(), /채팅 명단이 바뀌어도 여기는 그대로예요/); });
await browser.close(); server.close(); server.closeAllConnections(); console.log(bad ? bad + ' caught' : 'no trap left'); process.exitCode = bad ? 1 : 0;
