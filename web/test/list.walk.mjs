// Walks through two Tuesdays in a real browser, as a thumb would, 360 px wide. By hand: it needs Playwright. Every child here is invented.
// PLAYWRIGHT=<folder of the package playwright> node web/test/list.walk.mjs [folder for pictures]    AT=https://... in front: at the real address
import assert from 'node:assert/strict'; import fs from 'node:fs'; import path from 'node:path';
import { HOME, asked, dark, phone } from './list.browser.mjs';
const pictures = process.argv[2], context = await phone(), faults = [], KEY = 'studio-list/2027-01-05'; let page, touches = 0;
await context.clock.install({ time: new Date('2027-01-05T14:20:00+09:00') });
const open = async () => { const p = await context.newPage(); p.on('pageerror', e => faults.push(e.message)); p.on('console', m => m.type() === 'error' && faults.push(m.text())); await p.goto(HOME); return p; };
const calm = () => context.clock.runFor(1000), button = (name, p = page) => p.locator('main').getByRole('button', { name, exact: typeof name === 'string' }).first();
const tap = async (name, p = page) => { await calm(); await button(name, p).tap(); touches++; };
const twice = async name => { await calm(); const b = await button(name).boundingBox(), x = b.x + b.width / 2, y = b.y + b.height / 2; await page.touchscreen.tap(x, y); await page.touchscreen.tap(x, y); };
const clip = () => page.evaluate(() => navigator.clipboard.readText()), kept = (key = KEY) => page.evaluate(k => localStorage[k], key), foot = () => page.locator('footer').innerText();
let shots = 0; const shot = async name => {                                   // each picture is also looked over: nothing outside the width, no word cut, every button big enough
  await calm(); await page.waitForTimeout(60);
  const wrong = await page.evaluate(() => [...(document.documentElement.scrollWidth > innerWidth ? ['wider than the screen'] : []), ...[...document.querySelectorAll('button:not([inert] *)')].filter(e => e.offsetHeight < 44 || e.offsetWidth < 44).map(e => 'small: ' + e.textContent), ...[...document.querySelectorAll('.van b, .bit b, .bit small, footer button, h1, h2')].filter(e => e.scrollWidth > e.clientWidth + 1 && !e.closest('.undo')).map(e => 'cut: ' + e.textContent)]);
  assert.deepEqual(wrong, [], name); if (pictures) { fs.mkdirSync(pictures, { recursive: true }); await page.screenshot({ path: path.join(pictures, String(++shots).padStart(2, '0') + '-' + name + '.png') }); }
};
const TEXT = '4시 1호차\n누리(101동엄마)\n다솔(태권도)\n가온 소담(203동할머니)\n은별(정문)\n\n4시 2호차\n하람(한빛아파트입구)\n새론(105동엄마)\n\n4시30분 1호차\n하랑(101동아빠)\n한울(2차할머니)\n미르(후문편의점)\n보람(공부방)\n슬기(107동1-2라인엄마)\n아라(태권도)\n\n5시 1호차\n이든(104동엄마)\n라온(놀이터엄마)\n\n5시 2호차\n마루(201동)\n바다(정문)\n해솔(한빛아파트입구이모님)\n초롱(태권도)\n\n5시30분 1호차\n도담(102동엄마)\n아름(103동엄마)\n별하(공부방)\n\n6시10분 1호차\n시내(101동)\n여울(2차할머니)';

page = await open(); await page.evaluate(() => navigator.serviceWorker.ready); await shot('first'); await page.locator('#text').fill('안녕하세요\n' + TEXT); await shot('pasted'); await page.reload(); assert.match(await page.locator('#text').inputValue(), /여울/, 'the pasted text outlives a closed page');
await tap('노란 줄은 빼고 넣기'); await shot('in-the-chat'); await tap('오늘은 아직 안 보냈어요'); await shot('paper'); await tap('안 보낸 글 복사'); assert.equal(await clip(), TEXT); await shot('asked'); await page.reload(); assert.match(await foot(), /채팅에 보내셨어요/, 'the question outlives a closed page'); await tap('보냈어요'); await shot('level');

// a mother calls: the child does not come
touches = 0; await tap('6:10'); await tap(/^여울/); await shot('child'); await tap('오늘 안 타요'); await shot('crooked'); await tap('바뀐 글 복사'); assert.ok(touches <= 5, touches + ' touches'); console.log('a child in the last van, from the call to the clipboard: ' + touches + ' touches');
assert.equal(await clip(), '[바뀜] 6시10분 1호차\n❌ 빠짐: 여울(2차할머니)\n\n6시10분 1호차\n시내(101동)'); await shot('asked-again');
touches = 0; await tap(/^초롱/); await tap('오늘 안 타요'); await tap('보냈어요'); await tap('바뀐 글 복사'); assert.ok(touches <= 5); assert.match(await clip(), /^\[바뀜\] 5시 2호차\n❌ 빠짐: 초롱\(태권도\)\n\n5시 2호차/); await tap('보냈어요');
await tap(/^여울/); await tap('다시 타요'); await tap('바뀐 글 복사'); assert.match(await clip(), /⭕ 추가: 여울\(2차할머니\)\n\n6시10분/); await tap('아직이요'); assert.match(await foot(), /채팅과 달라요/); await tap(/^시내/); await tap('오늘 안 타요'); await tap('바뀐 글 복사'); await tap(/^시내/); await tap('다시 타요'); assert.match(await foot(), /아까 복사한 글/); await shot('old-question'); await tap('아직이요'); await tap('바뀐 글 복사'); await tap('보냈어요'); await tap('‘보냈어요’ 취소'); assert.match(await foot(), /채팅에 보내셨어요/); await tap('보냈어요');

// one of two on a line goes with another van; a time; a new child; a van that does not go
await tap(/^가온 소담/); await tap('소담'); await shot('one-of-two'); await tap('다른 차로'); await shot('which-van'); await tap('5시 2호차'); await shot('which-place'); await page.getByRole('button', { name: '여기' }).nth(1).tap(); await calm(); await shot('moved');
await tap(/^5시 1호차/); await tap('+5분'); await button('+5분').tap(); await shot('clock'); await tap('이 시각으로 바꾸기'); await tap(/^4시 1호차/); await tap('아이 넣기'); await page.locator('#line').fill('미리내(정문)'); await page.keyboard.press('Enter'); await tap('맨 뒤에');
await tap(/^4시 2호차/); await tap('오늘 안 가요'); await shot('floor'); await tap(/^하람/); await tap('오늘 안 타요'); await tap(/되돌리기$/); await tap('모두 함께'); await shot('together'); await tap('모두 한 차로'); await tap('4시30분 1호차'); assert.equal(await page.locator('.floor').count(), 0);
await tap('바뀐 글 복사'); const all = await clip(); assert.match(all, /❌ 빠짐: 소담\(203동할머니\) → 5시 2호차\n⭕ 추가: 미리내\(정문\)/); assert.match(all, /\[바뀜\] 4시 2호차\n⛔ 오늘 안 가요/); assert.match(all, /⏰ 시각: 5시 1호차 → 5시10분 1호차/); assert.match(all, /5시 2호차\n마루\(201동\)\n소담\(203동할머니\)\n바다/); await tap('보냈어요'); await shot('all-sent');
await tap(/^누리/); await tap('고치기'); await page.locator('#line').fill('노을(101동엄마)'); await tap('이렇게 고치기'); await shot('another-child'); await tap('다른 아이예요'); await shot('fell'); await tap(/되돌리기$/);

// a child on two vans
await tap(/^5시30분 1호차/); await tap('아이 넣기'); await page.locator('#line').fill('마'); await tap('마루(201동)'); await shot('on-two-vans'); await tap('맨 뒤에'); await tap(/^마루/); await tap('오늘 안 타요'); await shot('there-too'); await tap('거기도 안 타요'); assert.match(await foot(), /5시 2호차, 채팅과 달라요/); for (let i = 0; i < 3; i++) await tap(/되돌리기$/);

// a van does not go, and an older list of it is put in: what hangs here is later, the chat still has to hear that it does not go, and can be told once more
await tap(/^5시30분 1호차/); await tap('오늘 안 가요'); await tap('+ 차 글 붙여 넣기'); await page.locator('#text').fill('5시30분 1호차\n도담(102동엄마)\n별하(공부방)'); await tap('이대로 넣기'); await shot('last-or-not'); await tap('더 나중 글이 있어요'); await shot('here-or-not'); await tap('네, 그대로 두기'); assert.match(await foot(), /5시30분 1호차, 채팅과 달라요/); await shot('none-goes');
const NONE = '[바뀜] 5시30분 1호차\n⛔ 오늘 안 가요'; await tap('바뀐 글 복사'); assert.equal(await clip(), NONE); await tap('보냈어요'); await tap(/^5시30분 1호차/); await shot('none-goes-van'); await tap('이 차 글 복사'); assert.equal(await clip(), NONE); await tap('보냈어요'); await tap(/^5시30분 1호차/); await tap('다시 가요'); await tap('바뀐 글 복사'); assert.match(await clip(), /⭕ 다시 가요\n[^]*\n\n5시30분 1호차\n도담/); await tap('보냈어요');
// a thumb that taps twice; another window; a phone that does not save
const steps = async () => JSON.parse(await kept()).past.length, was = await steps(); await tap('4:00'); await tap(/^누리/); await twice('오늘 안 타요'); assert.equal(await steps(), was + 1); assert.equal(JSON.parse(await kept()).copied, null, 'a double tap copies nothing'); await twice(/되돌리기$/); assert.equal(await steps(), was);
const other = await open(); await other.evaluate(() => { window.stop(); }); await tap(/^은별/, other); await tap('오늘 안 타요', other); await page.waitForFunction(() => /은별 안 타요/.test(document.querySelector('footer').textContent)); await tap(/되돌리기$/, other); await other.close(); await calm();
await page.evaluate(() => { Storage.prototype.kept = Storage.prototype.setItem; Storage.prototype.setItem = () => { throw new Error('full'); }; }); const before = await kept(); await tap(/^은별/); await tap('오늘 안 타요'); assert.match(await foot(), /저장이 안 됐어요/); assert.equal(await kept(), before); await shot('not-saved'); await page.evaluate(() => { Storage.prototype.setItem = Storage.prototype.kept; });
await page.evaluate(k => { const d = JSON.parse(localStorage[k]); d.runs[0].head = '4시20분 1호차'; localStorage[k] = JSON.stringify(d); }, KEY); await tap('닫기').catch(() => {}); await tap(/^은별/); await tap('오늘 안 타요'); assert.match(await foot(), /다른 창에서 바뀌었어요/); assert.match(await kept(), /4시20분/, 'an old window writes nothing over a newer day'); await page.evaluate(([k, s]) => { localStorage[k] = s; }, [KEY, before]); await page.reload();

// without signal, on the next day, a week later
await context.setOffline(true); dark(); await page.close(); page = await open(); assert.match(await page.locator('.wall').innerText(), /여울/); await context.clock.setFixedTime(new Date('2027-01-06T13:00:00+09:00')); await page.evaluate(() => document.dispatchEvent(new Event('visibilitychange')));
assert.match(await page.locator('header').innerText(), /수요일/); assert.equal(await page.locator('.wall').count(), 0, 'yesterday never goes on by accident'); await shot('wednesday');
await context.clock.setFixedTime(new Date('2027-01-12T15:48:00+09:00')); await page.evaluate(() => document.dispatchEvent(new Event('visibilitychange'))); await shot('next-tuesday');
await context.clock.setSystemTime(new Date('2027-01-12T15:48:00+09:00')); await tap(/^미리내/); await tap(/명단으로 시작/); await shot('started'); await tap('안 보낸 글 복사'); assert.equal(await clip(), TEXT.replace('은별(정문)', '은별(정문)\n미리내(정문)')); assert.match(await foot(), /전화도 해 주세요/); await shot('late');
await page.evaluate(() => { navigator.clipboard.writeText = () => Promise.reject(new Error('shut')); }); await tap('아직이요'); await tap('안 보낸 글 복사'); await page.locator('dialog').waitFor(); if (pictures) await shot('by-hand'); await page.getByRole('button', { name: '닫기' }).last().tap();

// a record that cannot be read
await page.evaluate(() => { localStorage['studio-list/2027-01-12'] = '{'; }); await page.reload(); assert.match(await page.locator('main').innerText(), /읽을 수 없어요/); await shot('broken');
await page.evaluate(() => { const set = Storage.prototype.setItem; Storage.prototype.setItem = function (k, v) { if (window.full && k.startsWith('studio-list-broken/')) throw new Error('full'); return set.call(this, k, v); }; window.full = true; });
await tap(/명단으로 시작/); assert.match(await page.locator('footer').innerText(), /저장이 안 됐어요/); assert.equal(await page.evaluate(() => { window.full = false; return localStorage['studio-list/2027-01-12']; }), '{', 'no copy, no new list');
await tap(/명단으로 시작/); assert.equal(await page.evaluate(() => Object.entries(localStorage).filter(([k, v]) => k.startsWith('studio-list-broken/') && v === '{').length), 1);
// the phone loses everything in the middle of the day. The page says so and asks for the last texts; an old one stays out, its van waits in sight and is not offered, also after a reload; the later one ends it
await page.evaluate(() => localStorage.clear()); await page.reload(); assert.match(await page.locator('main').innerText(), /지금은 남은 게 없어요/); await shot('lost-everything'); const box = t => page.locator('#text').fill(t), OLD = TEXT.split('\n\n').slice(0, 2).join('\n\n'), NOW = '4시 1호차\n다솔(태권도)\n별하(공부방)', wall = () => page.locator('.wall').innerText();
await box(OLD); await tap('이대로 넣기'); await shot('all-last'); await tap('차마다 달라요'); await shot('one-by-one'); await tap('더 나중 글이 있어요'); await tap('네, 마지막이에요'); assert.match(await page.locator('label').innerText(), /4시 1호차, 채팅에 있는 마지막 글을/); await shot('asks-for-the-later'); await tap('돌아가기'); await page.reload(); await shot('waits');
assert.match(await foot(), /4시 1호차, 채팅의 마지막 글이 필요해요/); assert.doesNotMatch(await foot(), /복사/); assert.doesNotMatch(await wall(), /누리|은별/); await tap(/^4시 1호차/); assert.doesNotMatch(await foot(), /복사/); await shot('waits-van'); await tap('글 넣기');
await box(OLD.split('\n\n')[0] + '\n' + NOW); assert.ok(await page.locator('[data-do="ask"]').isDisabled()); await shot('which-is-later'); await tap(/^다솔, 별하/); await tap('이대로 넣기'); await tap('네, 마지막이에요'); assert.match(await wall(), /4시 1호차\s+보냄\s+다솔[^]*별하/); assert.match(await foot(), /채팅과 똑같아요/); await shot('found-again');
await tap('+ 차 글 붙여 넣기'); await box('5시 1호차\n별하(학원)'); assert.match(await page.locator('#read').innerText(), /두 차에 있어요[^]*별하 · 4시 1호차, 5시 1호차/); await shot('on-two-vans-pasted');
const files = await asked(); assert.deepEqual(faults, []); console.log('walked: ok, ' + shots + ' pictures; asked for ' + Object.entries(files).map(([f, n]) => f + ' ' + n).join(', ') + ', and for nothing else');