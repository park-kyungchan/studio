// node --test web/test/list.test.mjs    Every child here is invented.
import test from 'node:test'; import assert from 'node:assert/strict'; import fs from 'node:fs'; import path from 'node:path';
import * as L from '../list/list.js'; import * as D from '../list/door.js'; import { LIST, kept } from '../make/list-kept.mjs'; import { play, weeks } from './list.days.mjs';

const TEXT = '4시30분 1호차\n누리(101동엄마)\n다솔(태권도)\n가온 소담(203동할머니)\n\n4시30분 2호차\n하람(정문)\n새론(105동)\n\n5시 1호차\n이든(공부방)';
const TUESDAY = '2027-01-05', NEXT = '2027-01-12', at = new Date('2027-01-05T14:00:00');
const open = (text = TEXT) => L.paste(L.empty(TUESDAY), L.parse(text).runs);
const run = (day, head) => day.runs.find(r => r.head === head), kid = (day, front) => +Object.keys(day.kids).find(id => L.front(day.kids[id].text) === front);
const send = day => L.told(L.copied(day, L.toSend(day).ids, at), true), text = day => L.textOf(day, L.toSend(day).ids);
const read = text => { const { runs, ...rest } = L.parse(text); return { runs: runs.map(({ head, lines }) => ({ head, lines })), ...rest }; };
// a text goes in with her word on it, one for all vans or one for each
const put = (day, text, word = 'new') => { const lists = L.vansIn(L.parse(text).runs).map(v => v.is); return L.paste(day, lists, lists.map((_, i) => Array.isArray(word) ? word[i] : word)); };
const memory = (start = {}) => { const m = new Map(Object.entries(start)); return { m, getItem: k => m.get(k) ?? null, setItem: (k, v) => m.set(k, v), keys: () => [...m.keys()] }; };

test('her text comes back as she wrote it, whatever the spaces in her headings', () => {
  for (const t of [TEXT, '5시1호차\n누리 (101동엄마)', '4시  2호차\n누리\n 다솔(2차 할머니!)', '1시반 1호차\n누리(4시 태권도)']) assert.equal(text(open(t)), t.split('\n').map(l => l.trim()).join('\n'));
});
test('a line nobody can place is named, never dropped; what KakaoTalk or this page put around her lines is left out', () => {
  assert.deepEqual(read('안녕하세요\n4시 1호차\n누리').stray, ['안녕하세요']);
  assert.deepEqual(read('[학원] [오후 3:10] 4시 1호차\n누리\n[기사님] [오후 3:11] 네'), { runs: [{ head: '4시 1호차', lines: ['누리'] }], stray: ['네'], cut: [] });
  const day = send(open()), again = L.parse(text(L.off(day, kid(day, '누리')))); assert.deepEqual(again, { runs: [{ head: '4시30분 1호차', lines: ['다솔(태권도)', '가온 소담(203동할머니)'], off: false, was: undefined, top: ['❌ 빠짐: 누리(101동엄마)'], n: 0 }], stray: [], cut: [] });
});
test('the time of a heading is read and changed in her form', () => {
  assert.deepEqual(['4시30분 1호차', '12시50분 1호차', '1시반 2호차', '11시 1호차', '1호차'].map(L.minutes), [990, 770, 810, 660, null]);
  assert.equal(L.retimed('4시30분 1호차', 1020), '5시 1호차'); assert.equal(L.retimed('5시1호차', 1025), '5시5분1호차'); assert.equal(L.minutesTo({ head: '4시30분 1호차' }, new Date('2027-01-05T16:12:00')), 18);
});
test('a text says on top who was taken out and who was added since the text she sent, and only for the vans that changed', () => {
  let day = send(open()); assert.equal(text(day), '');
  day = L.move(day, kid(day, '다솔'), run(day, '5시 1호차').id, kid(day, '이든')); day = L.off(day, kid(day, '누리'));
  assert.equal(text(day), '[바뀜] 4시30분 1호차\n❌ 빠짐: 누리(101동엄마)\n❌ 빠짐: 다솔(태권도) → 5시 1호차\n\n[바뀜] 5시 1호차\n⭕ 추가: 다솔(태권도)\n\n4시30분 1호차\n가온 소담(203동할머니)\n\n5시 1호차\n다솔(태권도)\n이든(공부방)');
  day = send(day); assert.equal(text(day), ''); day = L.on(day, kid(day, '누리')); assert.match(text(day), /⭕ 추가: 누리\(101동엄마\)\n\n4시30분 1호차\n누리/);
});
test('copied is not sent, and an undo never changes what the chat says', () => {
  let day = L.copied(open(), [1], at); assert.equal(L.status(day, day.runs[0]), 'new'); assert.equal(L.status(L.told(day, false), day.runs[0]), 'new');
  day = L.told(day, true); assert.equal(L.status(day, day.runs[0]), 'same'); assert.equal(L.status(L.untold(day), day.runs[0]), 'new'); assert.equal(L.undoable(day), null, 'a run the chat knows cannot be undone away');
  day = send(L.off(day, kid(day, '누리'))); assert.equal(L.untold(L.off(day, kid(day, '다솔'))), null); day = L.undo(day); assert.match(text(day), /⭕ 추가: 누리/);
  // changed after the copy, before she says that she sent it: what she sent is the text on the clipboard
  day = send(open()); day = L.copied(L.off(day, kid(day, '누리')), [1], at); day = L.told(L.off(day, kid(day, '다솔')), true); assert.match(text(day), /^\[바뀜\] 4시30분 1호차\n❌ 빠짐: 다솔\(태권도\)\n\n/);
});
test('one of two children on a line stays away, and comes back onto the line', () => {
  let day = send(open()); const line = kid(day, '가온 소담'); day = L.off(day, line, ['소담']);
  assert.equal(day.kids[line].text, '가온(203동할머니)'); assert.match(text(day), /❌ 빠짐: 소담\(203동할머니\)\n\n/); assert.equal(text(L.on(day, kid(day, '소담'))), '');
  assert.match(text(L.move(send(open()), line, run(open(), '5시 1호차').id, null, ['소담'])), /❌ 빠짐: 소담\(203동할머니\) → 5시 1호차/);
});
test('a time, an address, an order, a van that does not go', () => {
  const day = send(open()), first = run(day, '4시30분 1호차');
  assert.match(text(L.head(day, first.id, '4시40분 1호차')), /^\[바뀜\] 4시40분 1호차\n⏰ 시각: 4시30분 1호차 → 4시40분 1호차\n\n4시40분/); assert.equal(L.head(day, first.id, '누리'), null);
  assert.match(text(L.edit(day, kid(day, '누리'), '누리(101동할머니)')), /✏️ 고침: 누리\(101동엄마\) → 누리\(101동할머니\)/);
  assert.match(text(L.move(day, kid(day, '다솔'), first.id, kid(day, '누리'))), /↕️ 순서가 바뀌었어요/);
  const none = L.stop(day, first.id, true); assert.equal(text(none), '[바뀜] 4시30분 1호차\n⛔ 오늘 안 가요'); assert.match(text(L.stop(send(none), first.id, false)), /⭕ 다시 가요/);
});
test('no child gets lost without a word', () => {
  let day = open(); assert.deepEqual(L.lost(day), []);
  const none = L.stop(day, run(day, '4시30분 2호차').id, true); assert.deepEqual(L.lost(none).map(id => none.kids[id].text), ['하람(정문)', '새론(105동)']);
  assert.equal(L.lost(L.off(L.move(none, kid(none, '하람'), run(day, '5시 1호차').id), kid(none, '새론'))).length, 0);
  const other = L.edit(day, kid(day, '누리'), '별하(101동엄마)', true); assert.deepEqual(L.lost(other).map(id => other.kids[id].text), ['누리(101동엄마)']); assert.match(L.textOf(other, [1]), /^4시30분 1호차\n별하/);
  const fewer = L.edit(day, kid(day, '가온 소담'), '가온(203동할머니)', true); assert.deepEqual(L.lost(fewer).map(id => fewer.kids[id].text), ['소담(203동할머니)']);
  const again = L.paste(day, L.parse('4시30분 1호차\n누리(102동)\n별하').runs); assert.deepEqual(L.lost(again).map(id => again.kids[id].text), ['다솔(태권도)', '가온 소담(203동할머니)']); assert.equal(again.runs.length, 3);
  const back = L.add(again, run(day, '5시 1호차').id, '다솔(태권도)'); assert.equal(L.lost(back).length, 1, 'the same line typed again is the same child');
});
test('a child who took a place on a shared line stays when the other one rides again', () => {
  let day = L.edit(open(), kid(open(), '가온 소담'), '가온 별하(203동할머니)', true); const was = L.onlyThen(day); assert.deepEqual(was.map(o => [o.name, o.say]), [['가온 소담(203동할머니)', '고침: 가온 별하(203동할머니)']], 'next week she is told of it');
  const week = L.start(L.empty(NEXT), day, was.map(o => o.key)); assert.deepEqual(L.lost(week).map(id => week.kids[id].text), ['소담(203동할머니)'], 'and nobody is missing when it holds again');
  day = L.on(day, kid(day, '소담')); assert.match(text(day), /\n가온 별하\(203동할머니\)\n소담\(203동할머니\)\n/);
  const apart = L.off(open(), kid(open(), '가온 소담'), ['소담']); assert.equal(text(L.on(apart, kid(apart, '소담'))), TEXT, 'without a new child it is one line again');
});
test('the top names each child of a shared line with the van it is on now', () => {
  const day = send(open()), five = run(day, '5시 1호차').id, top = d => L.top(d, run(d, '4시30분 1호차')).slice(1), who = d => kid(d, '가온 소담');
  const apart = L.off(day, who(day), ['소담']), split = L.move(apart, kid(apart, '가온'), five);
  assert.deepEqual(top(split), ['❌ 빠짐: 소담(203동할머니)', '❌ 빠짐: 가온(203동할머니) → 5시 1호차']);
  const third = L.move(split, kid(split, '소담'), run(day, '4시30분 2호차').id); assert.deepEqual(top(third), ['❌ 빠짐: 소담(203동할머니) → 4시30분 2호차', '❌ 빠짐: 가온(203동할머니) → 5시 1호차']);
  const back = L.on(send(apart), kid(apart, '소담')); assert.deepEqual(top(back), ['⭕ 추가: 소담(203동할머니)']);
  const own = L.move(day, who(day), run(day, '4시30분 1호차').id, null, ['소담']), one = kid(own, '소담'); assert.deepEqual(top(own), ['✏️ 줄만 나누거나 합쳤어요. 타는 아이는 같아요']);
  assert.deepEqual(top(L.edit(own, one, '소담(정문)')), ['✏️ 고침: 소담(203동할머니) → 소담(정문)']); assert.deepEqual(top(L.edit(own, one, '소담 하늘(203동할머니)')), ['⭕ 추가: 하늘(203동할머니)']);
  assert.deepEqual(top(L.move(own, one, run(day, '4시30분 1호차').id, kid(day, '누리'))), ['↕️ 순서가 바뀌었어요']); assert.deepEqual(top(L.undo(send(own))), ['✏️ 줄만 나누거나 합쳤어요. 타는 아이는 같아요']);
  assert.deepEqual(top(L.add(day, run(day, '4시30분 1호차').id, '누리(학교)', null)), ['⭕ 추가: 누리(학교)'], 'a second child of that name moves nobody');
  const early = send(L.add(day, run(day, '4시30분 1호차').id, '별하(정문)', kid(day, '누리'))); assert.deepEqual(top(L.add(L.undo(early), run(day, '4시30분 1호차').id, '별하(정문)', null)), ['↕️ 순서가 바뀌었어요']);
  const swapped = L.edit(day, who(day), '가온 별하(203동할머니)', true); assert.deepEqual(top(swapped), ['❌ 빠짐: 소담(203동할머니)', '⭕ 추가: 별하(203동할머니)']); assert.deepEqual(top(L.on(swapped, kid(swapped, '소담'))), ['⭕ 추가: 별하(203동할머니)']);
  assert.deepEqual(top(L.edit(day, who(day), '가온 소다미(203동할머니)', false)), ['✏️ 고침: 가온 소담(203동할머니) → 가온 소다미(203동할머니)']); assert.deepEqual(top(L.move(day, who(day), five)), ['❌ 빠짐: 가온 소담(203동할머니) → 5시 1호차']);
});
test('whatever is pressed, every child stands in exactly one run and the record can be read again', () => {
  const names = d => Object.values(d.kids).flatMap(k => L.words(k.text)); const said = ['5시 1호차\n이든(공부방)\n누리(101동엄마)', '4시30분 1호차\n하람(정문)\n가온(203동할머니)\n\n5시 1호차\n별하(정문)', '[바뀜] 5시 1호차\n⛔ 오늘 안 가요']; let seed = 7, day = send(open()), pasted = 0; const pick = a => a[(seed = seed * 48271 % 2147483647) % a.length];
  for (let i = 0; i < 400; i++) {
    const id = pick(Object.keys(day.kids).map(Number)), r = pick(day.runs).id, before = Object.keys(day.kids).length, act = pick(['off', 'one', 'on', 'move', 'add', 'edit', 'swap', 'stop', 'paste', 'paste', 'paste', 'undo', 'send']);
    const next = { off: () => L.off(day, id), one: () => L.off(day, id, [L.words(day.kids[id].text)[0]]), on: () => L.on(day, id), move: () => L.move(day, id, r, pick(day.runs.find(x => x.id === r).kids.concat(null))), add: () => before < 40 ? L.add(day, r, '새' + i + ' 별' + i + '(정문)') : null, edit: () => L.edit(day, id, '고친' + i, true), swap: () => L.edit(day, id, L.words(day.kids[id].text)[0] + ' 바뀐' + i + '(정문)', true), stop: () => L.stop(day, r, i % 3 === 0), paste: () => put(day, pick(said), pick(['last', 'new', 'later', 'here'])), undo: () => L.undo(day), send: () => { const { ids } = L.toSend(day); if (ids.length) said.push(L.textOf(day, ids)); return send(day); } }[act]();
    if (!next) continue; if (act === 'paste' && text(next) !== text(day)) pasted++; assert.ok(!L.load(memory({ [L.KEY + TUESDAY]: JSON.stringify(next) }), TUESDAY).broken, act); if (act !== 'undo') assert.deepEqual(names(day).filter(w => !names(next).includes(w)), [], act + ' lost a name'); day = next;
    for (const r of day.runs.filter(r => L.status(day, r) === 'changed' && !r.off && !day.sent[r.id].off)) {                  // whoever or whatever place is new or gone stands on top
      const top = L.top(day, r).slice(1).join('\n'), where = kids => kids.flatMap(([, t]) => L.words(t).map(w => w + '|' + t.slice(L.front(t).length))), was = where(day.sent[r.id].kids), is = where(r.kids.filter(k => day.kids[k].state === 'on').map(k => [k, day.kids[k].text]));
      assert.ok(top, act + ' says nothing'); for (const w of [...was.filter(w => !is.includes(w)), ...is.filter(w => !was.includes(w))]) assert.ok(w.split('|').every(part => top.includes(part)), act + ' hides ' + w + ' in ' + top);
      const [a, b] = [day.sent[r.id].kids, r.kids.filter(k => day.kids[k].state === 'on').map(k => [k, day.kids[k].text])].map(kids => kids.flatMap(([, t]) => L.words(t))); const once = w => [a, b].every(v => v.filter(x => x === w).length === 1); if (a.filter(once).join() !== b.filter(once).join()) assert.match(top, /순서가 바뀌었어요/, act + ' hides the order');
    } assert.equal(L.toSend(send(send(day))).ids.length, 0);
    const items = L.onlyThen(day).map(o => o.key), week = L.start(L.empty(NEXT), day, items.filter(() => pick([0, 1]))); assert.ok(!L.load(memory({ [L.KEY + NEXT]: JSON.stringify(week) }), NEXT).broken); assert.ok(day.base.every(r => r.kids.every(k => week.kids[k[0]])), 'nobody of the usual lists is missing next week');
  } assert.ok(pasted > 20, 'the texts change the lists: ' + pasted);
});
test('the next week starts from the lists before the changes of that day; what she picks holds again', () => {
  let old = send(open()); old = L.off(old, kid(old, '누리')); old = L.move(old, kid(old, '하람'), run(old, '5시 1호차').id); old = L.add(old, 1, '별하(정문)', kid(old, '다솔')); old = L.head(old, run(old, '5시 1호차').id, '5시10분 1호차');
  const plain = L.start(L.empty(NEXT), old); assert.equal(text(plain), TEXT); assert.deepEqual(plain.sent, {}); assert.deepEqual(L.onlyThen(plain), []);
  assert.deepEqual(L.onlyThen(old).map(o => [o.name ?? o.head, o.say]), [['누리(101동엄마)', '안 탔어요'], ['별하(정문)', '추가'], ['5시 1호차', '5시 1호차 → 5시10분 1호차'], ['하람(정문)', '5시10분 1호차에 탔어요']]);
  const some = L.start(L.empty(NEXT), old, L.onlyThen(old).filter(o => !/하람/.test(o.name)).map(o => o.key));
  assert.equal(text(some), '4시30분 1호차\n별하(정문)\n다솔(태권도)\n가온 소담(203동할머니)\n\n4시30분 2호차\n하람(정문)\n새론(105동)\n\n5시10분 1호차\n이든(공부방)');
  const third = L.start(L.empty('2027-01-19'), some); assert.equal(text(third), text(some).replace('4시30분 1호차\n', '4시30분 1호차\n누리(101동엄마)\n'), 'what held again holds from then on, but a child that only stayed away twice is back');
  assert.doesNotMatch(text(L.start(L.empty('2027-01-19'), L.keep(some, kid(some, '누리')))), /누리/, 'until she says that it stays away for good');
  const turned = L.move(open(), kid(open(), '가온 소담'), run(open(), '4시30분 1호차').id, kid(open(), '누리')), order = L.onlyThen(turned); assert.deepEqual(order.map(o => [o.name ?? o.head, o.say]), [['4시30분 1호차', '다른 순서로 탔어요']]);
  assert.equal(text(L.start(L.empty(NEXT), turned)), TEXT); assert.equal(text(L.start(L.empty(NEXT), turned, order.map(o => o.key))), text(turned));
  const half = L.move(open(), kid(open(), '가온 소담'), run(open(), '5시 1호차').id, null, ['소담']), items = L.onlyThen(half); assert.deepEqual(items.map(o => [o.name, o.say]), [['가온 소담(203동할머니)', '소담 5시 1호차에 탔어요']]);
  assert.equal(text(L.start(L.empty(NEXT), half)), TEXT); assert.equal(text(L.start(L.empty(NEXT), half, [items[0].key])), text(half));
  const extra = L.paste(plain, L.parse('6시 1호차\n아라').runs); assert.deepEqual(L.onlyThen(extra).map(o => o.say), ['이날만 간 차']); assert.match(text(L.start(L.empty('2027-01-19'), extra, L.onlyThen(extra).map(o => o.key))), /6시 1호차\n아라$/);
  assert.equal(L.undo(plain).runs.length, 0); assert.equal(L.start(plain, old), null, 'a day that has begun is not begun again');
});
test('who was only added then hangs there as a hook; what is kept from the day itself holds without a question', () => {
  const old = L.add(open(), 1, '별하(정문)', null), week = L.start(L.empty(NEXT), old), extra = kid(week, '별하'); assert.deepEqual([week.kids[extra].state, week.kids[extra].then], ['off', true]); assert.equal(text(week), TEXT);
  assert.match(text(L.on(week, extra)), /별하/); assert.equal(Object.keys(L.start(L.empty('2027-01-19'), week).kids).length, 6, 'the hook is gone a week later'); assert.deepEqual(L.onlyThen(L.on(week, extra)).map(o => o.say), ['추가']);
  const kept = L.keep(old, kid(old, '별하')); assert.deepEqual(L.onlyThen(kept), []); assert.match(text(L.start(L.empty(NEXT), kept)), /가온 소담\(203동할머니\)\n별하/); assert.equal(L.keep(kept, kid(kept, '별하')), null);
  const moved = L.keep(L.move(open(), kid(open(), '하람'), 1, kid(open(), '다솔')), kid(open(), '하람')); assert.match(text(L.start(L.empty(NEXT), moved)), /누리\(101동엄마\)\n하람\(정문\)\n다솔/);
});
test('the whole of a van goes together; a child on two vans is asked about; a pasted text may be in the chat already', () => {
  let day = open(); const van = run(day, '4시30분 2호차').id; day = L.stop(day, van, true); const all = L.lost(day), other = run(day, '5시 1호차').id;
  assert.equal(L.lost(L.together(day, all, other)).length, 0); assert.match(text(L.together(day, all, other)), /이든\(공부방\)\n하람\(정문\)\n새론/); assert.deepEqual(L.together(day, all, null).kids[all[0]].state, 'off');
  const two = L.add(open(), other, '누리(학교)'); assert.deepEqual(L.others(two, '누리', kid(two, '누리')).map(id => two.kids[id].text), ['누리(학교)']);
  const heard = put(L.empty(TUESDAY), TEXT, 'last'); assert.equal(L.status(heard, heard.runs[0]), 'same'); assert.match(text(L.off(heard, kid(heard, '누리'))), /^\[바뀜\]/);
});
test('a late change says so; a heading that cannot be read never gives its children to the van above', () => {
  const day = send(open()), late = L.copied(L.off(day, kid(day, '누리')), [1], new Date('2027-01-05T16:20:00')).copied.text; assert.match(late, /^\[늦게 바뀜\] 4시30분 1호차\n/); assert.deepEqual(read(late).stray, []); assert.equal(L.parse(late).runs[0].lines.length, 2);
  assert.deepEqual(read('4시 1호차\n누리\n네시반 1호차\n다솔'), { runs: [{ head: '4시 1호차', lines: ['누리'] }], stray: ['네시반 1호차', '다솔'], cut: [] }); assert.equal(L.minutes('4:30 1호차'), 990); assert.equal(L.retimed('4:30 1호차', 1025), '5:05 1호차');
});
test('a record that cannot be read is said to be there; a save counts only when the store gives it back', () => {
  const day = open(), store = memory(); assert.deepEqual(L.load(store, TUESDAY), { day: null }); assert.ok(L.save(store, day)); assert.deepEqual(L.load(store, TUESDAY).day, day); assert.deepEqual(L.earlier(store, NEXT), [TUESDAY]); assert.deepEqual(L.earlier(store, TUESDAY), []);
  for (const bad of ['{', 'null', '{"v":2}', JSON.stringify({ ...day, date: NEXT }), JSON.stringify({ ...day, runs: [] })]) assert.ok(L.load(memory({ [L.KEY + TUESDAY]: bad }), TUESDAY).broken, bad);
  const kept = memory({ [L.KEY + TUESDAY]: '{' }); assert.ok(L.aside(kept, TUESDAY, 7)); assert.equal(kept.getItem(L.BROKEN + 7), '{'); assert.equal(L.aside({ ...kept, setItem() { throw new Error('full'); } }, TUESDAY, 8), false, 'without a copy it stays where it is');
  assert.equal(L.save({ setItem() {}, getItem: () => null }, day), false); assert.ok(L.load({ getItem() { throw new Error('shut'); } }, TUESDAY).broken);
});
test('a window that would lose her lists leads her on; every other one lets her begin', () => {
  const droid = 'Mozilla/5.0 (Linux; Android 16; SM-S931N', apple = 'Mozilla/5.0 (iPhone; CPU iPhone OS 18_7 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) ', at = 'https://a.example/';
  for (const [ua, is] of [[droid + '; wv) Chrome/143 Mobile Safari/537.36 KAKAOTALK/26.11.0 (INAPP)', 'chat'], [droid + '; wv) Chrome/143 Mobile Safari/537.36', 'chat'], [apple + 'Mobile/22H20 KAKAOTALK 26.11.0', 'chat'], [apple + 'Mobile/22H20 Safari Line/15.1.0', 'chat'], [apple + 'Mobile/22H20', 'chat'],
    [apple + 'Version/18.7 Mobile/15E148 Safari/604.1', 'tab'], [apple + 'CriOS/143.0 Mobile/15E148 Safari/604.1', 'tab'], [droid + ') AppleWebKit/537.36 Chrome/143 Mobile Safari/537.36', 'home'], [droid + ') AppleWebKit/537.36 SamsungBrowser/29.0 Chrome/136 Mobile Safari/537.36', 'home'], ['Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/143 Safari/537.36', 'home']]) assert.equal(D.place(ua, false), is, ua);
  assert.equal(D.place(apple + 'Mobile/15E148', true), 'home', 'from the icon of an iPhone'); assert.equal(D.out(droid + ') KAKAOTALK', at), 'kakaotalk://web/openExternal?url=https%3A%2F%2Fa.example%2F'); assert.equal(D.out(droid + '; wv)', at), 'intent://a.example/#Intent;scheme=https;end'); assert.equal(D.out(apple + 'Line/15', at), null);
});
// ---- the texts that she puts in
const LATE = '4시30분 1호차\n다솔(태권도)\n별하(정문)', is = (day, head) => L.status(day, run(day, head)), one = '4시30분 1호차', two = '4시30분 2호차', five = '5시 1호차', lies = day => L.lost(day).map(id => day.kids[id].text).sort();
test('a text that has a later one in the chat does not go in, is never offered, and the page waits for the later one', () => {
  const waits = day => { assert.equal(is(day, one), 'old'); const { id } = run(day, one), who = kid(day, '하람'); assert.ok(!L.toSend(day).ids.includes(id)); assert.equal(L.copied(day, [id], at), null); assert.equal(L.move(day, who, id), null, 'and nobody is put in'); assert.equal(L.add(day, id, '아라'), null); assert.doesNotMatch(text(day), /4시30분 1호차/); };
  // after a loss; over the list of last week; over the same text, when she said before that it was the last one
  const lost = put(L.empty(TUESDAY), TEXT, ['later', 'last', 'last']); waits(lost); assert.ok(!Object.values(lost.kids).some(k => /누리/.test(k.text))); assert.deepEqual(L.toSend(lost).ids, []);
  const week = L.start(L.empty(NEXT), open()), over = put(week, TEXT, ['later', 'new', 'new']); waits(over); const same = put(send(open()), TEXT, ['later', 'last', 'last']); waits(same); assert.equal(L.undo(same), null, 'no step back leads behind her word');
  for (const day of [lost, over, same]) { const now = put(day, LATE, 'last'); assert.equal(is(now, one), 'same'); assert.equal(L.textOf(now, [run(now, one).id]), LATE); if (day !== lost) assert.deepEqual(lies(now), ['가온 소담(203동할머니)', '누리(101동엄마)'], 'whoever is not in it any more is named'); }
  // it does not go after all: that is told, and going again needs its list again
  const none = L.stop(lost, run(lost, one).id, true); assert.equal(text(none), '[바뀜] 4시30분 1호차\n⛔ 오늘 안 가요'); waits(L.stop(send(none), run(none, one).id, false));
  assert.equal(L.drop(lost, run(lost, one).id).runs.length, 2); assert.equal(L.drop(over, run(over, one).id), null, 'a van with children never leaves the page'); assert.equal(L.drop(lost, run(lost, two).id), null); assert.equal(L.drop(L.stop(send(none), run(none, one).id, false), run(none, one).id), null, 'nor one that the chat was told of');
});
test('what hangs here can be the later one: then nothing changes', () => {
  const day = send(L.off(send(open()), kid(open(), '누리'))), still = put(day, TEXT, ['here', 'last', 'last']); assert.deepEqual([still.runs, still.kids, still.sent], [day.runs, day.kids, day.sent]); assert.ok(!L.differs(day, run(day, two), L.parse(TEXT).runs[1])); assert.ok(L.differs(day, run(day, one), L.parse(TEXT).runs[0]));
});
test('of two lists of one van she says which one is later, whatever stands first; the page never does', () => {
  for (const box of [TEXT + '\n' + LATE, LATE + '\n' + TEXT]) { const { runs } = L.parse(box), vans = L.vansIn(runs), v = vans.find(v => v.texts.length > 1); assert.deepEqual([vans.length, v.texts.length, v.is], [3, 2, undefined]); const late = v.texts.find(t => t.lines.length === 2); assert.equal(L.vansIn(runs, { [v.key]: L.says(late) }).find(o => o.key === v.key).is.lines, late.lines); }
  const { runs } = L.parse(LATE + '\n' + LATE); assert.deepEqual(L.vansIn(runs).map(v => v.texts.length), [1], 'the same list twice is no question');
  // she chose the one that was not sent: the other one may be the last one in the chat, so nothing here hangs straight against it
  const v = L.vansIn(L.parse(TEXT + '\n' + LATE).runs)[0], some = L.paste(send(open()), [v.texts[1]], ['new']); assert.equal(is(some, one), 'new'); assert.equal(is(L.undo(some), one), 'new');
});
test('a text that was not sent today: the van is offered; a van that does not go is told too', () => {
  const day = open(); assert.deepEqual(L.toSend(day), { changed: false, ids: day.runs.map(r => r.id) }); assert.equal(is(put(send(day), TEXT, 'new'), one), 'new', 'her last word counts');
  const more = put(send(day), LATE, 'new'); assert.match(text(more), /^\[바뀜\] 4시30분 1호차\n❌ 빠짐: 누리/); assert.equal(text(L.stop(day, run(day, five).id, true)).split('\n\n')[0], '[바뀜] 5시 1호차\n⛔ 오늘 안 가요'); assert.equal(L.paste(L.copied(day, [1], at), L.parse(LATE).runs), null, 'not while a copied text waits for her word');
  const sent = L.copied(L.off(send(day), kid(day, '누리')), [1], at); assert.equal(is(L.on(sent, kid(sent, '누리')), one), 'changed', 'the copied text may be in the chat already'); assert.match(L.textOf(send(L.stop(send(day), 1, true)), [1]), /⛔/, 'and what was sent can be copied once more');
});
test('what a corrected text says on its top: who stays away, another time, a van that does not go', () => {
  let day = send(open()); day = L.off(day, kid(day, '누리')); day = L.move(day, kid(day, '하람'), run(day, five).id); day = L.head(day, run(day, five).id, '5시10분 1호차'); day = L.stop(day, run(day, two).id, true); const sent = text(day), back = put(L.empty(TUESDAY), sent, 'last');
  assert.deepEqual(L.toSend(back).ids, []); assert.equal(L.textOf(back, back.runs.map(r => r.id)), L.textOf(send(day), day.runs.map(r => r.id))); const away = kid(back, '누리'); assert.equal(back.kids[away].state, 'off', 'a hook in sight'); assert.equal(Object.values(back.kids).filter(k => /하람/.test(k.text)).length, 1, 'who went over to another van is there only');
  const week = L.start(L.empty(NEXT), back); assert.match(text(week), /누리/, 'who stayed away one day is in the usual list'); assert.equal(is(week, two), 'old', 'the list of the van that did not go was never put in, so she is asked for it'); assert.equal(is(put(week, two + '\n새론(105동)', 'new'), two), 'new');
  const moved = put(put(L.empty(TUESDAY), TEXT, ['last', 'last', 'later']), sent, 'last'); assert.deepEqual(L.sorted(moved).map(r => r.head), [one, two, '5시10분 1호차'], 'the van with another time is the same van'); assert.equal(L.vansIn(L.parse(sent + '\n' + TEXT).runs).length, 3);
  assert.deepEqual(L.parse('[바뀜] 5시 1호차\n❌ 빠짐: 누리').cut, [five]); assert.deepEqual(L.parse('❌ 빠짐: 누리').stray, ['누리']); assert.deepEqual(L.parse('4시 1호차\n누리(정문)[바뀜] 5시 1호차\n⛔ 오늘 안 가요').runs.map(r => [r.head, r.off]), [['4시 1호차', false], [five, true]]);
});
test('who goes over to another van, or leaves a shared line, is one child', () => {
  const day = put(send(open()), '4시30분 2호차\n새론(105동)\n누리(101동엄마)\n소담(203동할머니)\n\n4시30분 1호차\n가온(203동할머니)\n다솔(태권도)', 'last'); assert.deepEqual(lies(day), ['하람(정문)']); assert.equal(Object.keys(day.kids).length, 7);
  assert.deepEqual(lies(put(open(), '4시30분 1호차\n가온(203동할머니)', 'last')), ['누리(101동엄마)', '다솔(태권도)', '소담(203동할머니)']); assert.deepEqual(lies(put(day, '4시30분 2호차\n새론 누리(105동)\n하람(정문)\n소담(203동할머니)', 'last')), ['누리(101동엄마)'], 'another place is another child until she says so');
  const first = put(put(L.empty(TUESDAY), TEXT.split('\n\n')[0], 'last'), '4시30분 1호차\n다솔(태권도)\n\n5시 1호차\n누리(101동엄마)', 'last'); assert.equal(text(L.start(L.empty(NEXT), first)).match(/누리/g).length, 1, 'and stands once in the usual lists');
});
test('a usual list that was read from a text is marked until the next day has started from it, whatever the text looked like; what the text says above the list stands there too', () => {
  const says = day => L.inside(day).flatMap(r => [r.head, ...r.read]), week = day => L.start(L.empty(NEXT), day), sent = (act, ...heads) => { const day = act(send(open())); return put(L.empty(TUESDAY), L.textOf(day, heads.map(h => run(day, h).id)), 'last'); };
  // plain texts: the first one of a day on which somebody stayed away before it went out, one by hand, on the day itself or on another one
  const first = L.off(week(open()), kid(open(), '누리')); assert.deepEqual(says(week(open())), [], 'she has started with it'); for (const word of ['last', 'new']) { const back = put(L.empty(TUESDAY), text(first), word); assert.ok(!kid(back, '누리')); assert.deepEqual(says(back), [one, two, five]); assert.deepEqual(says(week(back)), []); }
  assert.deepEqual(says(open()), [one, two, five]); assert.deepEqual(says(put(week(open()), LATE, 'new')), [], 'the usual list stays the one of last week'); assert.deepEqual(says(L.undo(put(open(), '6시 1호차\n별하(정문)'))), [one, two, five]);
  // a corrected text: a move, with and without the list of the other van
  const over = d => L.move(d, kid(d, '하람'), run(d, five).id), both = sent(over, two, five); assert.deepEqual(says(both), [two, '❌ 빠짐: 하람(정문) → 5시 1호차', five, '⭕ 추가: 하람(정문)']); assert.deepEqual(L.lost(both), []);
  const alone = sent(over, two); assert.deepEqual(lies(alone), ['하람(정문)'], 'the list of the other van is not there: on the floor'); assert.match(text(week(alone)), /4시30분 2호차\n새론\(105동\)\n하람/);
  assert.deepEqual(lies(put(alone, '5시 1호차\n이든(공부방)', 'last')), ['하람(정문)'], 'nor does that list have the child'); assert.deepEqual(lies(put(alone, '5시 1호차\n이든(공부방)\n하람(정문)', 'last')), [], 'it is the same child');
  assert.deepEqual(says(sent(d => L.add(d, run(d, two).id, '별하(정문)'), two)), [two, '⭕ 추가: 별하(정문)']); assert.deepEqual(says(sent(d => L.edit(d, kid(d, '하람'), '하람(후문)'), two)), [two, '✏️ 고침: 하람(정문) → 하람(후문)']);
  assert.deepEqual(says(sent(d => L.head(d, run(d, two).id, '4시40분 2호차'), '4시40분 2호차')), ['4시40분 2호차', '⏰ 시각: 4시30분 2호차 → 4시40분 2호차']); assert.deepEqual(says(sent(d => L.move(d, kid(d, '새론'), run(d, two).id, kid(d, '하람')), two)), [two, '↕️ 순서가 바뀌었어요']);
  // two corrections of one van: with both in the box both tops are kept
  let day = send(open()); day = L.off(day, kid(day, '누리')); const early = text(day); day = L.off(send(day), kid(day, '다솔')); const full = L.paste(L.empty(TUESDAY), [L.vansIn(L.parse(early + '\n' + text(day)).runs)[0].texts[1]], ['last']); assert.deepEqual(says(full), [one, '❌ 빠짐: 누리(101동엄마)', '❌ 빠짐: 다솔(태권도)']); assert.deepEqual([kid(full, '누리'), kid(full, '다솔')].map(id => full.kids[id].state), ['off', 'off']);
  // a van that waited for its list gets it from a text on a day that began with last week's lists; one that does not go has no list to look at
  const none = put(L.empty(TUESDAY), '[바뀜] 4시30분 1호차\n⛔ 오늘 안 가요', 'last'); assert.deepEqual(says(none), []); assert.deepEqual(says(put(week(none), LATE, 'last')), [one]);
});
test('a van that did not go last week waits for its list today, and is never offered as not going', () => {
  const OFF = '[바뀜] 5시 1호차\n⛔ 오늘 안 가요', day = put(L.empty(TUESDAY), LATE + '\n\n' + OFF, 'new'); assert.equal(is(day, five), 'old'); assert.ok(!run(day, five).off); assert.doesNotMatch(text(day), /⛔|5시/);
  assert.equal(is(put(day, five + '\n이든(공부방)'), five), 'new'); assert.ok(run(put(L.empty(TUESDAY), OFF, 'last'), five).off, 'of today it counts'); assert.ok(run(put(open(), OFF), five).off, 'and so where its list hangs');
});
test('two vans in one text, one of which takes the time of the other, stay two vans', () => {
  let day = send(open('4시 1호차\n누리(정문)\n\n4시30분 1호차\n다솔(태권도)')); const [a, b] = day.runs.map(r => r.id); day = L.head(L.head(day, b, '5시 1호차'), a, '4시30분 1호차'); const sent = text(day), vans = L.vansIn(L.parse(sent).runs);
  assert.match(sent, /⏰ 시각: 4시 1호차 → 4시30분 1호차[^]*⏰ 시각: 4시30분 1호차 → 5시 1호차/); assert.deepEqual(vans.map(v => v.texts.map(t => [t.head, ...t.lines])), [[['4시30분 1호차', '누리(정문)']], [['5시 1호차', '다솔(태권도)']]]);
  const back = put(L.empty(TUESDAY), sent, 'last'); assert.deepEqual(L.sorted(back).map(r => [r.head, ...r.kids.map(id => back.kids[id].text)]), [['4시30분 1호차', '누리(정문)'], ['5시 1호차', '다솔(태권도)']]);
});
test('two texts put in without a line break are two vans', () => {
  assert.deepEqual(read('4시 1호차\n가온(정문)5시 2호차\n마루(201동)').runs, [{ head: '4시 1호차', lines: ['가온(정문)'] }, { head: '5시 2호차', lines: ['마루(201동)'] }]); assert.equal(L.parse('4시 1호차\n가온(정문) 5시 2호차').runs[0].lines.length, 1, 'a note behind a gap stays a note');
});
test('beside the true chat: what hangs straight is true, an old list is never offered, whatever is wrong there is offered', () => {
  const did = play(L, { seed: 11, rounds: 60 }); for (const [what, least] of Object.entries({ straight: 1000, 'straight, off': 200, 'wrong and offered': 800, 'wrong and offered, off': 100, named: 200, 'waits for the text': 40, 'asked for, and put in': 8, 'word:last': 200, 'word:new': 150, 'word:later': 20, 'word:here': 30, chosen: 40, 'hand:sent': 50, 'hand:draft': 25, lose: 15, morrow: 10, untold: 20, undo: 50, time: 40 })) assert.ok(did[what] >= least, what + ' ' + did[what]); assert.ok((did.needless ?? 0) * 20 < did.straight, 'she is not asked to send what the chat has: ' + did.needless);
});
test('a wrong answer loses nothing for good: one text of each van, truly sent, sets all right', () => { const did = play(L, { seed: 5, rounds: 20, honest: false }); assert.ok(did.healed >= 60, did.healed); });
test('changes before and after the first text, a loss, the last texts, a week or another weekday: wherever a list is other than before the changes, the sentence names its van', () => {
  const did = weeks(L, { seed: 3, rounds: 400 }); for (const [what, least] of Object.entries({ 'taken out': 100, 'today is other': 300, 'next week is other': 300, 'as before': 300, 'asked for the list': 50, 'copied again': 80, 'by hand': 80, 'another weekday': 80 })) assert.ok(did[what] >= least, what + ' ' + did[what]);
  for (const [what, wrong, sees] of [['nothing is said', { inside: () => [] }, /OTHER WITHOUT A WORD/], ['said only of a text with a top (the review of fbb5f5e)', { inside: d => L.inside(d).filter(r => r.read.length) }, /OTHER WITHOUT A WORD/], ['who went over is dropped', { paste: (d, t, w) => L.paste(d, t.map(t => ({ ...t, top: t.top.filter(l => !/^❌.* → /u.test(l)) })), w) }, /NOWHERE ON THE PAGE/]]) assert.throws(() => weeks({ ...L, ...wrong }, { seed: 3, rounds: 400 }), sees, what);
});
test('the world beside the page sees a page that is wrong', () => {
  const says = (from, to) => ({ paste: (d, t, w) => L.paste(d, t, w.map(x => x === from ? to : x)) }), faults = [
    ['an old list goes in and is offered (the review of 62af1ec6)', says('later', 'new'), /AN OLD LIST OVER A RIGHT CHAT/], ['an old list goes in as the last one', says('later', 'last'), /STRAIGHT AND WRONG/], ['the later one is thrown out for the older one', says('here', 'new'), /NOT WHAT SHE SAID/],
    ['copied counts as sent', { told: d => L.told(d, true) }, /STRAIGHT AND WRONG/], ['a van that does not go is not offered', { toSend: d => { const { changed, ids } = L.toSend(d); return { changed, ids: ids.filter(id => !d.runs.find(r => r.id === id).off) }; } }, /NOT OFFERED/],
    ['who fell out of a list is gone', { paste: (...a) => { const d = L.paste(...a); if (d) for (const id of L.lost(d)) { for (const r of d.runs) r.kids = r.kids.filter(k => k !== id); delete d.kids[id]; } return d; } }, /LOST A NAME/], ['the top does not name who is gone', { textOf: (...a) => L.textOf(...a).replace(/❌ 빠짐.*\n/g, '') }, /SAYS NOT WHO IS GONE/]];
  for (const [what, wrong, sees] of faults) assert.throws(() => play({ ...L, ...wrong }, { seed: 11, rounds: 40, exact: /SAID/.test(sees.source) }), sees, what);
});
test('the phone keeps the files as they are now', () => assert.equal(fs.readFileSync(path.join(LIST, 'kept.js'), 'utf8'), kept(), 'run: node web/make/list-kept.mjs'));