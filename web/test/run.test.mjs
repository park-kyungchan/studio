// node --test web/test/run.test.mjs      Invented children only.
import test from 'node:test'; import assert from 'node:assert/strict'; import fs from 'node:fs'; import path from 'node:path';
import { KEY, STATES, add, begin, fold, load, parseList, readLine, save, textOf, undoable } from '../run/run.js';
import { RUN, kept } from '../make/run-kept.mjs';

const at = (h, m) => new Date(2026, 0, 12, h, m), FIVE = '1. 누리\n2) 다솔 (피아노)\n- 가온\n• 소담\n\n은별', HEAD = '15:50 2호차 하원';
const start = (text = FIVE, count = 5) => begin(HEAD, text, count, at(15, 50)).run;
const press = (run, kind, id, h = 15, m = 52) => { const next = add(run, { kind, id }, at(h, m)); assert.ok(next, kind + ' ' + id + ' is allowed'); return next; };
const memory = () => { const kept = new Map(); return { kept, getItem: k => kept.get(k) ?? null, setItem: (k, v) => { kept.set(k, String(v)); } }; };

test('five lines and a count of five start; marks before a name and brackets after it are read', () => {
  const run = start();
  assert.deepEqual(run.kids.map(k => [k.id, k.name, k.note]), [[1, '누리', ''], [2, '다솔', '피아노'], [3, '가온', ''], [4, '소담', ''], [5, '은별', '']]);
  assert.equal(begin(' ', FIVE, 5, at(15, 50)).run.head, '15:50 출발');
});
test('a wrong count, several children on one line and one name twice are refused', () => {
  assert.deepEqual(begin(HEAD, FIVE, 4, at(15, 50)), { why: 'count', lines: 5 });
  assert.equal(begin(HEAD, FIVE, NaN, at(15, 50)).why, 'count'); assert.equal(begin(HEAD, ' \n\u200b\n', 0, at(15, 50)).why, 'none');
  for (const line of ['누리, 가온', '누리/가온', '누리·가온', '누리 & 가온', '누리(피아노), 가온(미술)', '누리(피아노) 가온(미술)']) assert.equal(parseList(line).wrong[0]?.why, 'several', line);
  assert.deepEqual(parseList('하람\n하 람 (미술)').wrong, [{ line: '하 람 (미술)', why: 'same' }]);
  assert.deepEqual(parseList('하람\n하람 2학년').wrong, []);
  assert.equal(readLine('3. (피아노)').why, 'empty'); assert.equal(readLine('가'.repeat(41)).why, 'long');
});
test('no line is dropped: a heading counts as a child, and every line that is not blank is a child or wrong', () => {
  assert.equal(parseList('2호차 명단\n' + FIVE).kids.length, 6);
  const { kids, wrong } = parseList('가온\r\n\r\n-\r누리,다솔\u2028가온\n가온 (정문'); assert.equal(kids.length + wrong.length, 5);
});

const DONE = run => { const { kids, ended } = fold(run); return JSON.stringify([kids, ended]); };
test('1,000 random runs: nobody is ever lost, no end while a child waits or rides, an undo gives exactly the state before', () => {
  let seed = 7; const dice = n => { seed = (seed * 1103515245 + 12345) % 2147483648; return Math.floor(seed / 65536) % n; };
  let ends = 0, undos = 0, refused = 0;
  for (let i = 0; i < 1000; i++) {
    let run = start(); const states = new Map(), names = new Set(run.kids.map(k => k.name));       // states: press -> the state before it
    for (let j = 0; j < 40; j++) {
      const before = fold(run), open = [...before.waiting, ...before.in], kind = j % 13 ? ['in', 'in', 'out', 'out', 'absent', 'undo', 'end'][dice(7)] : 'add', id = open.length && dice(4) ? open[dice(open.length)].id : 1 + dice(before.kids.length + 1);
      const event = kind === 'undo' ? { kind, of: dice(4) ? (undoable(run, dice(2) ? id : undefined)?.n ?? 0) : dice(run.events.length + 1) } : kind === 'add' ? { kind, name: '새싹' + dice(12), note: '' } : { kind, id };
      const next = add(run, event, at(16, j)), was = JSON.stringify(run.events);
      if (!next) { refused++; continue; }
      const after = fold(next), of = event.of;
      assert.equal(JSON.stringify(next.events.slice(0, -1)), was, 'events are only appended');
      if (kind === 'add') names.add(event.name);
      assert.deepEqual(new Set(after.kids.map(k => k.name)), names); assert.equal(STATES.reduce((n, s) => n + after[s].length, 0), names.size);
      if (kind === 'end') { ends++; assert.equal(before.waiting.length + before.in.length, 0); }
      if (after.ended) assert.equal(after.waiting.length + after.in.length, 0);
      if (kind === 'undo') {
        undos++; const e = run.events.find(x => x.n === of); assert.ok(!['add', 'undo'].includes(e.kind));
        if (e.kind === 'end') assert.equal(DONE(next), states.get(of)); else { assert.deepEqual(after.kids.find(k => k.id === e.id), states.get(of)); assert.deepEqual(after.kids.filter(k => k.id !== e.id), before.kids.filter(k => k.id !== e.id)); }
      } else if (kind !== 'add') states.set(next.events.at(-1).n, kind === 'end' ? DONE(run) : before.kids.find(k => k.id === id));
      run = next;
    }
  }
  assert.ok(ends > 50 && undos > 1000 && refused > 1000, [ends, undos, refused].join());
});
test('what a press is not allowed to do', () => {
  let run = start(); const no = (event, why) => assert.equal(add(run, event, at(16, 0)), null, why);
  no({ kind: 'out', id: 1 }, 'nobody is handed over who did not get in'); no({ kind: 'in', id: 9 }); no({ kind: 'end' }); no({ kind: 'toString', id: 1 }); no({ kind: 'undo' });
  run = press(run, 'in', 1); no({ kind: 'in', id: 1 }); no({ kind: 'absent', id: 1 }, 'who is in the van does not "not ride"');
  run = add(run, { kind: 'add', name: '하랑', note: '정문' }, at(15, 53)); no({ kind: 'add', name: '하 랑' }); no({ kind: 'add', name: '한울, 새론' });
  assert.equal(undoable(run).id, 1, 'an added child is not taken back'); no({ kind: 'undo', of: 2 });
  run = press(run, 'in', 2); const first = undoable(run, 1).n; run = add(run, { kind: 'undo', of: first }, at(15, 54));
  assert.deepEqual([fold(run).in.map(k => k.id), fold(run).waiting.length], [[2], 5], 'an older press of one child leaves the newer ones'); no({ kind: 'undo', of: first }); no({ kind: 'undo', of: run.events.at(-1).n });
});

test('the text for the chat, letter for letter, during and after the run', () => {
  let run = start('누리\n다솔\n가온\n소담\n은별'); for (const id of [1, 2, 4]) run = press(run, 'in', id);
  run = press(press(run, 'out', 4, 16, 1), 'absent', 5);
  assert.equal(textOf(run, at(16, 5)), '15:50 2호차 하원 · 16:05 현재 · 모두 5명\n차 안 2명: 누리, 다솔\n기다리는 중 1명: 가온\n인계함 1명: 소담 16:01\n안 탐 1명: 은별');
  assert.match(textOf(run, new Date(2026, 0, 13, 8, 5)), /^15:50 2호차 하원 · 1\/13 08:05 현재/, 'the next day says so');
  run = press(run, 'in', 3); for (const [i, id] of [1, 2, 3].entries()) run = press(run, 'out', id, 16, 10 + i);
  run = press(run, 'end', undefined, 16, 32); const text = textOf(run, at(18, 0));
  assert.equal(text, '15:50 2호차 하원 · 16:32 끝 · 모두 5명\n인계함 4명: 누리 16:10, 다솔 16:11, 가온 16:12, 소담 16:01\n안 탐 1명: 은별');
  for (const k of fold(run).kids) assert.equal(text.split(k.name).length, 2, k.name);
});

test('what was pressed is kept: a reload after every event shows the same', () => {
  const store = memory(); let run = start(); assert.deepEqual(load(store), { run: null });
  for (const [kind, id] of [['in', 1], ['in', 2], ['absent', 3], ['out', 1], ['in', 4], ['absent', 5], ['out', 2], ['out', 4], ['end']]) { run = press(run, kind, id); assert.equal(save(store, run), true); assert.deepEqual(fold(load(store).run), fold(run)); }
});
test('a store that fails says so and keeps the record before; what cannot be read is never taken for "no run"', () => {
  const store = memory(), run = start(); save(store, run); const was = store.kept.get(KEY);
  const full = { ...store, setItem() { throw new Error('full'); } }, deaf = { ...store, setItem() {} };
  for (const s of [full, deaf]) { assert.equal(save(s, press(run, 'in', 1)), false); assert.equal(store.kept.get(KEY), was); }
  assert.deepEqual(load({ getItem() { throw new Error('shut'); } }), { broken: true });
  for (const bad of ['', '{', '{"v":2}', 'null', JSON.stringify({ ...run, events: [{ n: 1, kind: 'in', id: 99 }] })]) { store.kept.set(KEY, bad); assert.deepEqual(load(store), { broken: true }, bad); }
});

test('the phone keeps the files as they are now', () => assert.equal(fs.readFileSync(path.join(RUN, 'kept.js'), 'utf8'), kept(), 'run: node web/make/run-kept.mjs'));
