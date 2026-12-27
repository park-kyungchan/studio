// The door: the server says "denied" and, to a device it knows, the state. Only the word cut_off may make a device wipe itself.
import test from 'node:test'; import assert from 'node:assert/strict'; import fs from 'node:fs'; import path from 'node:path'; import { fileURLToPath } from 'node:url';
import { memory } from './service.mjs'; import { makeDoor } from '../server/door.js'; import { Fault, connect } from '../server/contract.js'; import { openLine } from '../server/line.js'; import { pressedUsual } from '../day/rules.js'; import { makeClock } from '../day/time.js'; import { nameOf, placeOf, same } from '../day/names.js'; import { keptFor } from '../make/kept.mjs'; import { doorOf } from '../parts/door.js'; import * as K from '../words/ko.js';
const set = ({ pages = 'open', register = async () => ({ device_num: 7 }), store = memory() } = {}) => { let i = 0, asked = 0; const list = [pages].flat(); return { store, get asked() { return asked; }, door: makeDoor({ look: async () => list[Math.min(i++, list.length - 1)], register: async k => { asked++; return register(k); }, store, kind: () => 'phone' }) }; }, says = (code, state) => async () => { throw new Fault(code, state); };

test('a new device asks once to be let in and knows its number', async () => { const s = set(); assert.equal(await s.door.why(null), 'device_not_approved'); assert.equal(await s.door.why(null), 'device_not_approved'); assert.equal(s.asked, 1); assert.equal(s.door.number, 7); });
test('one that asked before waits under the old number', async () => { const store = memory(); store.setItem('studio-number', '4'); const s = set({ register: says('denied'), store }); assert.equal(await s.door.why(null), 'device_not_approved'); assert.equal(s.door.number, 4); });
test('too many wait', async () => assert.equal(await set({ register: says('too_many_waiting_devices') }).door.why(null), 'too_many_devices'));
test('a login nobody knows', async () => assert.equal(await set({ pages: 'shut' }).door.why(null), 'login_unknown'));
test('the state the server says is what holds, and nothing is asked for it', async () => { const s = set({ pages: 'away' }); for (const [state, is] of [['cut_off', 'device_cut_off'], ['waiting', 'device_not_approved'], ['ended', 'unauthenticated'], ['something_new', 'other']]) assert.equal(await s.door.why(state), is); assert.equal(s.asked, 0); });
test('a lost cookie: it asks to be let in again, also when it was known before', async () => { const s = set(); assert.equal(await s.door.why('waiting'), 'device_not_approved'); assert.equal(await s.door.why(null), 'device_not_approved'); s.door.opened(); await s.door.why(null); assert.equal(s.asked, 2); });
test('the server away while it looks: nothing is concluded', async () => { assert.equal(await set({ pages: 'away' }).door.why(null), 'away'); assert.equal(await set({ register: says('away') }).door.why(null), 'away'); });

test('a session that ended is opened again once and the question asked again; no other refusal is', async () => {
  let ended = true, sent = []; const c = connect(async (method, path, body) => { sent.push(method + ' ' + path); if (path === '/api/session' && method === 'POST') { assert.deepEqual(body, {}); ended = false; return { contract: 2 }; } if (ended) throw new Fault('denied', 'ended'); return { press: body && body.press, result: 'done' }; });
  assert.equal((await c.press({ press: 'p1' })).result, 'done'); assert.deepEqual(sent, ['POST /api/press', 'POST /api/session', 'POST /api/press']);
  for (const state of ['waiting', 'cut_off', null]) { const all = [], d = connect(async (m, p) => { all.push(p); throw new Fault('denied', state); }); await assert.rejects(d.day('d'), e => e.state === state); assert.equal(all.length, 1); }
  const all = [], d = connect(async (m, p) => { all.push(p); throw new Fault('denied', 'ended'); }); await assert.rejects(d.day('d'), e => e.state === 'ended'); assert.equal(all.length, 2);
});

async function line(state, pages) {
  const store = memory(), contract = { session: says('denied', state), press: says('denied', state) }; store.setItem('studio-contact', JSON.stringify({ ms: Date.now() - 36e5, iso: '2027-03-15T12:00:00+09:00' })); store.setItem('studio-keep', '{"children":["x"]}'); store.setItem('studio-days', '["d"]'); store.setItem('studio-day-d', '{"a":1}');
  const s = set({ pages, store }), l = openLine({ contract, store, clock: makeClock(memory()), door: s.door }); l.press({ press: 'p1', action: 'child_new', input: { child: 'n1', label: 'x' }, date: 'd', saw: { gen: 1, day: 0 } }); await l.push(); return { l, store };
}
test('only a device that was cut off keeps nothing; whatever else is refused, every press and the day stay', async () => {
  for (const [state, pages, is] of [['ended', 'open', 'unauthenticated'], ['waiting', 'open', 'device_not_approved'], [null, 'open', 'device_not_approved'], [null, 'shut', 'login_unknown'], ['something_new', 'open', 'other']]) { const a = await line(state, pages); assert.equal(a.l.trouble, is); assert.equal(a.l.waiting, 1); for (const k of ['waiting', 'keep', 'days', 'day-d']) assert.ok(a.store.getItem('studio-' + k), is + ' ' + k); }
  const b = await line('cut_off', 'open'); assert.equal(b.l.trouble, 'device_cut_off'); assert.equal(b.l.waiting, 0); for (const k of ['waiting', 'sent', 'keep', 'days', 'day-d', 'aside', 'contact']) assert.equal(b.store.getItem('studio-' + k), null, k);
});
test('"every such weekday" says the usual she saw, not today', () => {
  const call = { call: 'p1', word: 'x' }, k = { child: 'c1', usual: { to: null, home: { ride: { run: 'h1' }, stop: 's1', receive: call, at: null } }, home: { run: 'h2' }, stop: 's2', receive: { alone: true } };
  assert.equal(pressedUsual(k, 'stop_set', 'home'), 's1'); assert.deepEqual(pressedUsual(k, 'receiver_set', 'home'), { kind: 'call', who: 'p1' }); assert.deepEqual(pressedUsual(k, 'ride_set', 'home'), [{ child: 'c1', mode: 'run', run: 'h1', stop: 's1', receive: { kind: 'call', who: 'p1' } }]);
  assert.deepEqual(pressedUsual(k, 'ride_set', 'to'), [{ child: 'c1', mode: 'none', run: null, stop: null, receive: { kind: 'not_known' } }]); assert.equal(pressedUsual(k, 'stop_set', 'to'), null);
});
test('every state of the door has its sign, and one for what nobody foresaw', () => { for (const t of ['device_not_approved', 'unauthenticated', 'device_cut_off', 'login_unknown', 'too_many_devices', 'version_mismatch']) { assert.equal(doorOf({ data: null, line: { trouble: t } }), t); for (const n of [null, 7]) assert.ok(K.door.signs[t].words(n).every(w => /[가-힣]/.test(w) && !/null|undefined/.test(w))); } assert.equal(doorOf({ data: null, line: { trouble: 'role_denied' } }), 'other'); assert.equal(doorOf({ data: {}, line: { trouble: 'unauthenticated' } }), null); });

test('what she types: names, stops', () => { assert.deepEqual(nameOf('  김  하늘 '), { ok: '김 하늘' }); for (const [s, why] of [['', 'empty'], ['  \u3000 ', 'empty'], ['가'.repeat(13), 'long'], ['<b>', 'signs']]) assert.equal(nameOf(s).why, why, s); assert.ok(nameOf('Alex Kim').ok); assert.ok(placeOf('한빛아파트 101동 (정문)').ok); assert.ok(same('솔숲 놀이터', '솔숲놀이터 ')); assert.ok(!same('솔숲', '솔밭')); });
test('the list of the files the device keeps is of now: node web/make/kept.mjs', () => assert.equal(fs.readFileSync(path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../kept.js'), 'utf8'), keptFor()));
