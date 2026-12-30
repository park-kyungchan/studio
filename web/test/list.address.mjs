// How she gets to the page and keeps her lists there: the link in the chat, both kinds of phone, a new version in the middle of her week, the way back, a slow line. By hand:
// PLAYWRIGHT=<folder of the package playwright> node web/test/list.address.mjs [folder for pictures]. A phone is only played here: its name and its size are true, its chat program is not there.
import assert from 'node:assert/strict'; import crypto from 'node:crypto'; import fs from 'node:fs'; import path from 'node:path'; import { HOME, asked, phone, shelf } from './list.browser.mjs'; import * as L from '../list/list.js';
const pictures = process.argv[2], TEXT = '4시 1호차\n누리(101동엄마)\n다솔(태권도)\n\n5시 2호차\n마루(201동)\n바다(정문)';
const ANDROID = 'Mozilla/5.0 (Linux; Android 16; SM-S931N Build/BP2A; wv) AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/143.0.0.0 Mobile Safari/537.36', IPHONE = 'Mozilla/5.0 (iPhone; CPU iPhone OS 18_7 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko)';
const shot = async (page, name) => {
  await page.waitForTimeout(1500); const wrong = await page.evaluate(() => [...(document.documentElement.scrollWidth > innerWidth ? ['wider than the screen'] : []), ...[...document.querySelectorAll('button:not([inert] *), footer a')].filter(e => e.offsetHeight < 44).map(e => 'small: ' + e.textContent), ...[...document.querySelectorAll('h1, h2, strong, footer button, footer a')].filter(e => e.scrollWidth > e.clientWidth + 1).map(e => 'cut: ' + e.textContent)]);
  assert.deepEqual(wrong, [], name); if (pictures) { fs.mkdirSync(pictures, { recursive: true }); await page.screenshot({ path: path.join(pictures, name + '.png') }); }
};
const open = async (context, alone) => { const page = await context.newPage(); if (alone) await page.addInitScript(() => Object.defineProperty(navigator, 'standalone', { value: true })); await page.goto(HOME); await page.evaluate(() => navigator.serviceWorker.ready); return page; };
const kept = page => page.evaluate(() => Object.keys(localStorage).filter(k => k.startsWith('studio-list/')).length), tap = async (page, name) => { await page.waitForTimeout(500); await page.locator('main').getByRole('button', { name }).first().tap(); };                       // a second tap at the same place counts only after that time
const make = async page => { const [one, two] = TEXT.split('\n\n'); for (const text of [one, two]) await page.evaluate(t => { const box = document.querySelector('#text'), data = new DataTransfer(); data.setData('text', t); box.focus(); box.dispatchEvent(new ClipboardEvent('paste', { clipboardData: data, bubbles: true, cancelable: true })); }, text); assert.equal(await page.locator('#text').inputValue(), one + '\n' + two, 'each text begins on a line of its own'); await tap(page, '이대로 넣기'); await tap(page, '네, 모두 마지막'); assert.equal(await kept(page), 1); };

// the link is tapped in the chat: no list can be begun there, and one press leads out
for (const [name, ua, size] of [['chat-android', ANDROID + ' KAKAOTALK/26.11.0 (INAPP)', [360, 640]], ['chat-iphone', IPHONE + ' Mobile/22H20 KAKAOTALK 26.11.0', [375, 667]]]) {
  const context = await phone(...size, { userAgent: ua }), page = await open(context); assert.equal(await page.locator('#text').count(), 0); assert.equal(await page.locator('footer a').getAttribute('href'), 'kakaotalk://web/openExternal?url=' + encodeURIComponent(HOME)); await shot(page, name);
  await tap(page, '주소 복사'); assert.equal(await page.evaluate(() => navigator.clipboard.readText()), HOME); await shot(page, name + '-copied'); assert.equal(await kept(page), 0); await context.close();
}
// an iPhone: the page says before the first list where it is kept; who goes on in the tab is not asked again; the icon opens the lists at once
{ const context = await phone(375, 667, { userAgent: IPHONE + ' Version/18.7 Mobile/15E148 Safari/604.1' }), tab = await open(context); assert.equal(await tab.locator('#text').count(), 0); await shot(tab, 'iphone-tab');
  const icon = await open(context, true); assert.equal(await icon.locator('#text').count(), 1); await icon.close(); await tap(tab, '여기서 새로 시작하기'); await make(tab); await tab.reload(); assert.equal(await tab.locator('.door').count(), 0); await context.close(); }

// the storage is gone a week later: she puts in the texts of the chat, old ones among them, and only the last one of each van counts. Texts of Saturday are not under the question of Tuesday
{ const context = await phone(375, 553, { userAgent: IPHONE + ' Version/18.7 Mobile/15E148 Safari/604.1' }); await context.clock.install({ time: new Date('2027-01-09T14:00:00+09:00') }); const page = await open(context); await context.clock.runFor(1000);
  const put = async t => { await page.locator('#text').focus(); await page.evaluate(t => { const data = new DataTransfer(); data.setData('text', t); return document.querySelector('#text').dispatchEvent(new ClipboardEvent('paste', { clipboardData: data, bubbles: true, cancelable: true })); }, t); }, look = async name => { await context.clock.runFor(1500); await shot(page, name); }, press = async name => { await context.clock.runFor(1000); await tap(page, name); await context.clock.runFor(1000); };
  await look('iphone-tab-low'); await press('여기서 새로 시작하기'); await put(TEXT); await page.reload(); assert.equal(await page.locator('#text').inputValue(), TEXT, 'a tab that was loaded again still has her text');
  await context.clock.setSystemTime(new Date('2027-01-12T14:00:00+09:00')); await page.reload(); await press('여기서 새로 시작하기'); assert.equal(await page.locator('#text').inputValue(), '', 'a text of another day');
  // what the chat holds of that day: the first text, two corrections of one van, a van that does not go, and a list that she wrote there by hand
  const chat = [], id = name => +Object.keys(day.kids).find(k => L.front(day.kids[k].text) === name), say = (d, minute) => { d = L.copied(d, L.toSend(d).ids, new Date(2027, 0, 12, 13, minute)); chat.push(d.copied.text); day = L.told(d, true); }; let day = L.paste(L.empty('2027-01-12'), L.parse(TEXT).runs);
  say(day, 0); say(L.off(day, id('누리')), 10); say(L.off(day, id('다솔')), 20); say(L.stop(day, day.runs[1].id, true), 30); const HAND = '4시 1호차\n별하(정문)', wall = () => page.locator('.wall').innerText(), foot = () => page.locator('footer').innerText();
  // the oldest text first: both vans wait, and the page asks for what is later
  await put(chat[0]); await press('이대로 넣기'); await look('sent-today'); await press('차마다 달라요'); await press('더 나중 글이 있어요'); await press('더 나중 글이 있어요'); assert.match(await page.locator('label').innerText(), /4시 1호차, 5시 2호차, 채팅에 있는 마지막 글을/); await press('돌아가기'); await look('two-wait'); assert.match(await foot(), /차 2대는 채팅의 마지막 글이 필요해요/); assert.doesNotMatch(await wall(), /누리|마루/);
  // then all the others at once: of the three lists of one van she says which one is later
  await press('글 넣기'); for (const t of [chat[1], HAND, chat[2], chat[3]]) await put(t); assert.equal(await page.locator('.ask').count(), 1); assert.match(await page.locator('.ask h2').innerText(), /^4시 1호차, 어느 글이/); assert.ok(await page.locator('[data-do="ask"]').isDisabled()); await look('question'); await press(/^별하/); await look('answered');
  await press('이대로 넣기'); await press('네, 모두 마지막'); await look('restored'); assert.match(await wall(), /4시 1호차\s+보냄\s+별하\s+정문\s+누리\s+안 타요\s+다솔\s+안 타요\s+5시 2호차\s+오늘 안 가요/, 'whom the corrections took out is in sight, also if the list by hand is the last'); assert.match(await foot(), /채팅과 똑같아요/);
  await press('+ 차 글 붙여 넣기'); await put(HAND); await press('이대로 넣기'); await press('네, 마지막이에요'); assert.match(await foot(), /명단은 그대로예요/);
  await context.clock.setSystemTime(new Date('2027-01-19T14:00:00+09:00')); await page.reload(); assert.match(await wall(), /바뀐 글로 만든 명단이에요\s+4시 1호차[^]*빠짐: 누리[^]*빠짐: 다솔[^]*별하[^]*누리[^]*다솔/); await look('the-week-after'); await context.close(); }

// an Android phone: the browser and the icon on the home screen keep one store. First screen, the offer of the icon when all is sent, the second day
const context = await phone(); let page = await open(context); await shot(page, 'first'); await make(page);
await page.evaluate(() => { const e = new Event('beforeinstallprompt', { cancelable: true }); e.prompt = () => { window.asked = true; }; dispatchEvent(e); }); await shot(page, 'home-offer'); await tap(page, '홈 화면에 두기'); assert.ok(await page.evaluate(() => window.asked));
const manifest = JSON.parse(shelf.get('list.webmanifest')); assert.equal(new URL(manifest.start_url, HOME).href, HOME); assert.ok(manifest.icons.every(i => shelf.has(i.src)));

// a new version in the middle of the week, a half published one, and the way back: her lists stay, and the page changes only when it was closed
const first = new Map(shelf), print = b => crypto.createHash('sha256').update(b).digest('hex');
const publish = (files, whole = true) => { for (const [f, b] of files) if (whole || f === 'kept.js') shelf.set(f, b); };
const next = new Map(first); next.set('list.css', Buffer.concat([first.get('list.css'), Buffer.from('\n:root { --version: 2; }\n')])); next.set('kept.js', Buffer.from(first.get('kept.js').toString().replace(/"version": "\w+"/, '"version": "second"').replace(print(first.get('list.css')), print(next.get('list.css')))));
const version = () => page.evaluate(() => getComputedStyle(document.documentElement).getPropertyValue('--version').trim()), lists = () => page.locator('.wall').innerText(), before = await lists(), again = async () => { await page.close(); page = await open(context); };
// the ten minutes in which a browser may still hold the old kept.js are skipped
const update = async () => { const c = await context.newCDPSession(page); await c.send('Network.clearBrowserCache'); await page.evaluate(async () => { const r = await navigator.serviceWorker.ready; await r.update().catch(() => {}); const w = r.installing; if (w) await new Promise(go => w.addEventListener('statechange', go)); }); };
publish(next, false); await update(); await again(); assert.equal(await version(), '', 'a half published version is not taken'); assert.equal(await lists(), before);
publish(next); await update(); assert.equal(await version(), '', 'nothing changes under her hands'); await again(); assert.equal(await version(), '2'); assert.equal(await lists(), before);
publish(first); await update(); await again(); assert.equal(await version(), '', 'the way back'); assert.equal(await lists(), before);
await context.setOffline(true); await page.close(); page = await context.newPage(); await page.goto(HOME); assert.equal(await lists(), before, 'without signal'); await context.close();

// an empty browser on a slow line: 1.6 Mbit/s and 300 ms for every answer
{ const slow = await phone(), page = await slow.newPage(), line = await slow.newCDPSession(page); await line.send('Network.enable'); await line.send('Network.emulateNetworkConditions', { offline: false, latency: 300, downloadThroughput: 2e5, uploadThroughput: 1e5 });
  const at = Date.now(); await page.goto(HOME, { waitUntil: 'commit' }); await page.locator('#text').waitFor(); const ms = Date.now() - at; assert.ok(ms < 3000, ms + ' ms'); console.log('an empty browser on a slow line shows the page after ' + ms + ' ms, without the time for the name and the key of the address'); }
console.log('the way to the page: ok; asked only for ' + Object.keys(await asked()).join(', '));