// node --test web/test/list.test.mjs    Every child here is invented.
import test from 'node:test'; import assert from 'node:assert/strict'; import fs from 'node:fs'; import path from 'node:path';
import * as L from '../list/list.js'; import * as D from '../list/door.js'; import { LIST, kept } from '../make/list-kept.mjs'; import { play } from './list.days.mjs';

const TEXT = '4시30분 1호차\n누리(101동엄마)\n다솔(태권도)\n가온 소담(203동할머니)\n\n4시30분 2호차\n하람(정문)\n새론(105동)\n\n5시 1호차\n이든(공부방)';
const TUESDAY = '2027-01-05', NEXT = '2027-01-12', at = new Date('2027-01-05T14:00:00');
const open = (text = TEXT) => L.heard(L.paste(L.empty(TUESDAY), L.parse(text).runs), false);
const run = (day, head) => day.runs.find(r => r.head === head), kid = (day, front) => +Object.keys(day.kids).find(id => L.front(day.kids[id].text) === front);
const send = day => L.told(L.copied(day, L.toSend(day).ids, at), true), text = day => L.textOf(day, L.toSend(day).ids);
// a text goes in as she would put it in: every question gets the answer that say() picks; sent: what she says when she is asked whether the chat has it
const put = (day, text, say = () => assert.fail('asks'), sent = false) => { const { runs } = L.parse(text), answers = {}; for (let a; (a = L.weigh(day, runs, answers).asks.find(a => !a.answer));) { assert.equal(L.paste(day, runs, answers), null, 'nothing goes in before she decided'); answers[a.key] = say(a).value; } const next = L.paste(day, runs, answers); return L.asking(next).length ? L.heard(next, sent) : next; };
const memory = (start = {}) => { const m = new Map(Object.entries(start)); return { m, getItem: k => m.get(k) ?? null, setItem: (k, v) => m.set(k, v), keys: () => [...m.keys()] }; };

test('her text comes back as she wrote it, whatever the spaces in her headings', () => {
  for (const t of [TEXT, '5시1호차\n누리 (101동엄마)', '4시  2호차\n누리\n 다솔(2차 할머니!)', '1시반 1호차\n누리(4시 태권도)']) assert.equal(text(open(t)), t.split('\n').map(l => l.trim()).join('\n'));
});
test('a line nobody can place is named, never dropped; what KakaoTalk or this page put around her lines is left out', () => {
  assert.deepEqual(L.parse('안녕하세요\n4시 1호차\n누리').stray, ['안녕하세요']);
  assert.deepEqual(L.parse('[학원] [오후 3:10] 4시 1호차\n누리\n[기사님] [오후 3:11] 네'), { runs: [{ head: '4시 1호차', lines: ['누리'] }], stray: ['네'], cut: [] });
  const day = send(open()), again = L.parse(text(L.off(day, kid(day, '누리')))); assert.deepEqual(again, { runs: [{ head: '4시30분 1호차', lines: ['다솔(태권도)', '가온 소담(203동할머니)'], top: { away: ['누리(101동엄마)'], more: [], other: [] } }], stray: [], cut: [] });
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
  const again = put(day, '4시30분 1호차\n누리(102동)\n별하', a => a.options.find(o => !o.here)); assert.deepEqual(L.lost(again).map(id => again.kids[id].text), ['다솔(태권도)', '가온 소담(203동할머니)']); assert.equal(again.runs.length, 3);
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
  const names = d => Object.values(d.kids).flatMap(k => L.words(k.text)), said = ['5시 1호차\n이든(공부방)\n누리(101동엄마)', '4시30분 1호차\n하람(정문)\n가온(203동할머니)\n\n5시 1호차\n별하(정문)']; let seed = 7, day = send(open()), pasted = 0; const pick = a => a[(seed = seed * 48271 % 2147483647) % a.length];
  for (let i = 0; i < 300; i++) {
    const id = pick(Object.keys(day.kids).map(Number)), r = pick(day.runs).id, before = Object.keys(day.kids).length, act = pick(['off', 'one', 'on', 'move', 'add', 'edit', 'swap', 'stop', 'paste', 'paste', 'paste', 'undo', 'send']);
    const next = { off: () => L.off(day, id), one: () => L.off(day, id, [L.words(day.kids[id].text)[0]]), on: () => L.on(day, id), move: () => L.move(day, id, r, pick(day.runs.find(x => x.id === r).kids.concat(null))), add: () => before < 40 ? L.add(day, r, '새' + i + ' 별' + i + '(정문)') : null, edit: () => L.edit(day, id, '고친' + i, true), swap: () => L.edit(day, id, L.words(day.kids[id].text)[0] + ' 바뀐' + i + '(정문)', true), stop: () => L.stop(day, r, i % 3 === 0), paste: () => put(day, pick(said), a => pick(a.options), pick([true, false, 'part'])), undo: () => L.undo(day), send: () => { const d = L.toSend(day).ids.length ? L.copied(day, L.toSend(day).ids, at) : null; if (!d) return null; said.push(d.copied.text); return L.told(d, true); } }[act]();
    if (!next) continue; if (act === 'paste' && JSON.stringify(hangs(next)) !== JSON.stringify(hangs(day))) pasted++; assert.ok(!L.load(memory({ [L.KEY + TUESDAY]: JSON.stringify(next) }), TUESDAY).broken, act); if (act !== 'undo') assert.deepEqual(names(day).filter(w => !names(next).includes(w)), [], act + ' lost a name'); day = next;
    for (const r of day.runs.filter(r => L.status(day, r) === 'changed' && !r.off)) for (const s of L.may(day, r).filter(s => s && !s.off)) {                  // whoever or whatever place is new or gone stands on top, whichever text the chat has
      const top = L.top(day, r).slice(1).join('\n'), where = kids => kids.flatMap(([, t]) => L.words(t).map(w => w + '|' + t.slice(L.front(t).length))), now = r.kids.filter(k => day.kids[k].state === 'on').map(k => [k, day.kids[k].text]), was = where(s.kids), is = where(now);
      assert.ok(top, act + ' says nothing'); for (const w of [...was.filter(w => !is.includes(w)), ...is.filter(w => !was.includes(w))]) assert.ok(w.split('|').every(part => top.includes(part)), act + ' hides ' + w + ' in ' + top);
      const [a, b] = [s.kids, now].map(kids => kids.flatMap(([, t]) => L.words(t))); const once = w => [a, b].every(v => v.filter(x => x === w).length === 1); if (a.filter(once).join() !== b.filter(once).join()) assert.match(top, /순서가 바뀌었어요/, act + ' hides the order');
    } assert.equal(L.toSend(send(send(day))).ids.length, 0);
    const items = L.onlyThen(day).map(o => o.key), week = L.start(L.empty(NEXT), day, items.filter(() => pick([0, 1]))); assert.ok(!L.load(memory({ [L.KEY + NEXT]: JSON.stringify(week) }), NEXT).broken); assert.ok(day.base.every(r => r.kids.every(k => week.kids[k[0]])), 'nobody of the usual lists is missing next week');
  } assert.ok(pasted > 9, 'the pasted texts change the lists: ' + pasted);
});
test('the next week starts from the lists before the changes of that day; what she picks holds again', () => {
  let old = send(open()); old = L.off(old, kid(old, '누리')); old = L.move(old, kid(old, '하람'), run(old, '5시 1호차').id); old = L.add(old, 1, '별하(정문)', kid(old, '다솔')); old = L.head(old, run(old, '5시 1호차').id, '5시10분 1호차');
  const plain = L.start(L.empty(NEXT), old); assert.equal(text(plain), TEXT); assert.deepEqual(plain.chat, {}); assert.deepEqual(L.onlyThen(plain), []);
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
  const heard = L.heard(L.paste(L.empty(TUESDAY), L.parse(TEXT).runs), true); assert.equal(L.status(heard, heard.runs[0]), 'same'); assert.match(text(L.off(heard, kid(heard, '누리'))), /^\[바뀜\]/);
});
test('a late change says so; a heading that cannot be read never gives its children to the van above', () => {
  const day = send(open()), late = L.copied(L.off(day, kid(day, '누리')), [1], new Date('2027-01-05T16:20:00')).copied.text; assert.match(late, /^\[늦게 바뀜\] 4시30분 1호차\n/); assert.deepEqual(L.parse(late).stray, []); assert.equal(L.parse(late).runs[0].lines.length, 2);
  assert.deepEqual(L.parse('4시 1호차\n누리\n네시반 1호차\n다솔'), { runs: [{ head: '4시 1호차', lines: ['누리'] }], stray: ['네시반 1호차', '다솔'], cut: [] }); assert.equal(L.minutes('4:30 1호차'), 990); assert.equal(L.retimed('4:30 1호차', 1025), '5:05 1호차');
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
test('a phone that lost everything gets the lists back from the chat: the last texts, corrections among them', () => {
  let day = send(open()); day = send(L.off(day, kid(day, '누리'))); day = L.move(day, kid(day, '하람'), run(day, '5시 1호차').id); const last = L.textOf(day, day.runs.map(r => r.id)), again = L.paste(L.empty(TUESDAY), L.parse(last).runs);
  assert.match(last, /^\[바뀜\]/); assert.deepEqual(L.parse(last).stray, []); assert.equal(text(again), L.textOf(send(day), day.runs.map(r => r.id)));
});
// She presses, sends, pastes and answers whatever she likes, and now and then the phone loses everything. says: the newest text of each van in the chat, by all that she has said; null: after her answers nobody can know it
test('a van hangs straight exactly when its list is the newest text that the chat has of it; every child has one place', () => {
  let seed = 11; const pick = a => a[(seed = seed * 48271 % 2147483647) % a.length], count = { pasted: 0, timed: 0, picked: 0, yes: 0, no: 0, part: 0, unknown: 0, lost: 0, straight: 0, crooked: 0 };
  const list = r => r.off ? 'off' : r.lines.join('\n'), lists = d => Object.fromEntries(d.runs.map(r => [r.head, list({ off: r.off, lines: r.kids.filter(id => d.kids[id].state === 'on').map(id => d.kids[id].text) })]));
  const names = d => new Set(Object.values(d.kids).flatMap(k => L.words(k.text))), less = (lines, w) => lines.split('\n').flatMap(l => !L.words(l).includes(w) ? l : L.words(l).length > 1 ? L.words(l).filter(x => x !== w).join(' ') + l.slice(L.front(l).length) : []).join('\n');
  for (let round = 0; round < 60; round++) {
    let day = open(), chat = [TEXT], says = {}, asked = null, vague = new Set(), trail = [], seen = {}, firm = {}, steps = [];                  // seen: the time of the newest text of each van that went by the page; an undo forgets it, unless she said that the chat has that text
    const check = act => {
      trail.push(act); const about = () => round + ': ' + trail.slice(-6).join(' > '); assert.ok(!L.load(memory({ [L.KEY + TUESDAY]: JSON.stringify(day) }), TUESDAY).broken, about()); const is = lists(day); assert.equal(Object.keys(is).length, day.runs.length, about());
      for (const r of day.runs) { const straight = L.status(day, r) === 'same'; count[straight ? 'straight' : 'crooked']++; assert.equal(straight, says[r.head] != null && says[r.head] === is[r.head] && (asked?.[r.head] ?? is[r.head]) === is[r.head], about() + '\n' + r.head + ' hangs ' + L.status(day, r) + ', the chat says\n' + says[r.head] + '\nand its list is\n' + is[r.head]); }
    };
    const answer = yes => { assert.deepEqual(L.asking(day).map(id => day.runs.find(r => r.id === id).head).sort(), Object.keys(asked).sort()); if (Object.keys(asked).length) { day = L.heard(day, yes); count[{ true: 'yes', false: 'no', part: 'part' }[yes]]++; if (yes === true) for (const h of Object.keys(asked)) { says[h] = vague.has(h) ? null : asked[h]; firm[h] = Math.max(firm[h] ?? 0, seen[h] ?? 0); } else if (yes) for (const h of Object.keys(asked)) says[h] = null; } asked = null; check('sent: ' + yes); };
    const paste = () => {
      const by = pick(day.runs.concat({ head: '6시 1호차' })), hand = () => { const lines = (lists(day)[by.head] ?? '').split('\n').filter(l => l && l !== 'off' && pick([0, 1, 1, 1])); for (const l of ['누리(101동엄마)', '하람(정문)', '소담(203동할머니)', '별하(정문)']) if (pick([0, 0, 0, 1]) && !lines.some(x => L.words(x).includes(L.front(l)))) lines.splice(pick([0, lines.length]), 0, l); return by.head + '\n' + lines.join('\n'); };
      const some = pick([[0], [0, 1], [0, 1, 2]]).map(() => pick([0, 0, 1]) ? hand() : pick([0, 0, 1]) ? pick(chat).replace(/\n\n✏️.*$/, '') : pick(chat)), { runs } = L.parse(some.join('\n')), answers = {}; let asks;
      while ((asks = L.weigh(day, runs, answers).asks).some(a => !a.answer)) { const a = asks.find(a => !a.answer); assert.equal(L.paste(day, runs, answers), null); answers[a.key] = pick(a.options).value; }
      const next = L.paste(day, runs, answers); if (!next) return assert.equal(runs.length, 0); const was = lists(day), now = lists(next), want = { ...was }; asked = {}; vague = new Set(); steps.push({ ...seen });
      for (const head of new Set(runs.map(r => r.head))) {
        const own = runs.filter(r => r.head === head), top = Math.max(0, ...own.map(r => r.at ?? 0)), newest = own.find(r => r.at && r.at === top), known = seen[head] ?? 0, a = asks.find(a => a.head === head), o = a?.options.find(o => o.value === a.answer), first = was[head] == null;
        want[head] = o ? list(o) : newest && (first || top > known) ? list(newest) : first ? list(own[0]) : was[head];
        if (!o) for (const r of own) assert.ok(r.at ? r.at <= Math.max(top, known) : list(r) === want[head], 'a text without a time never goes by without a question'); if (newest) { count.timed++; seen[head] = Math.max(known, top); }
        if (own.some(r => list(r) === want[head] && (!r.at || r.at === top && top >= known))) { if (says[head] !== want[head]) asked[head] = want[head]; if (!o && own.some(r => !r.at && list(r) === want[head]) && own.some(r => list(r) !== want[head])) vague.add(head); }         // vague: two texts, and she was not asked which one is later
        else if (o && says[head] != null && says[head] !== was[head] && a.options.some(o => !o.here && list(o) !== says[head])) { says[head] = null; count.unknown++; }        // she keeps what she changed here
      }
      for (const a of asks.filter(a => a.name && a.answer !== 'all')) { count.picked++; for (const { head } of a.options) if (head && head !== a.answer) want[head] = less(want[head], a.name); }
      assert.deepEqual(now, want, 'each list is the text she chose, without whom she put on another van'); if (JSON.stringify(was) !== JSON.stringify(now)) count.pasted++;
      for (const w of [...names(day), ...runs.flatMap(r => r.lines).flatMap(L.words)]) assert.ok(names(next).has(w), 'lost ' + w); day = next; check('paste ' + JSON.stringify(some) + JSON.stringify(asks.map(a => [a.head ?? a.name, a.answer])));
    };
    for (let i = 0; i < 40; i++) {
      if (asked && pick([0, 1])) { answer(pick([true, true, false, 'part'])); continue; }
      const id = pick(Object.keys(day.kids).map(Number)), r = pick(day.runs), act = id == null ? asked ? 'go' : 'paste' : pick(['off', 'one', 'on', 'on', 'move', 'swap', 'stop', 'go', ...(asked ? [] : ['undo', 'send', 'send', 'send', 'paste', 'paste', 'paste', 'lose'])]);
      if (act === 'paste') { paste(); continue; } if (act === 'lose') { if (chat.length < 3 || pick([0, 1, 1])) continue; count.lost++; day = L.empty(TUESDAY); says = {}; seen = {}; firm = {}; steps = []; trail.push('lose'); while (!day.runs.length) paste(); continue; }
      const next = { off: () => L.off(day, id), one: () => L.off(day, id, [L.words(day.kids[id].text)[0]]), on: () => L.on(day, id), move: () => L.move(day, id, r.id, pick(r.kids.concat(null))), swap: () => L.edit(day, id, L.words(day.kids[id].text)[0] + ' 새' + i + '(정문)', true), stop: () => L.stop(day, r.id, true), go: () => L.stop(day, r.id, false), undo: () => day.past.length > 1 ? L.undo(day) : null,
        send: () => { const { ids } = L.toSend(day); if (!ids.length) return null; const d = L.copied(day, ids, new Date(2027, 0, 5, 13, i)), yes = pick([true, true, false]); chat.push(d.copied.text); if (yes) for (const id of ids) { const h = d.runs.find(r => r.id === id).head; says[h] = lists(d)[h]; seen[h] = firm[h] = L.parse(d.copied.text).runs[0].at; } return L.told(d, yes); } }[act]();
      if (!next) continue; if (act === 'undo') { const was = steps.pop() ?? {}; seen = Object.fromEntries(Object.keys({ ...was, ...firm }).map(h => [h, Math.max(was[h] ?? 0, firm[h] ?? 0)])); } else if (act !== 'send') steps.push({ ...seen });
      day = next; check(act + ' ' + L.front(day.kids[id]?.text ?? ''));
    }
  }
  for (const [what, least] of Object.entries({ pasted: 200, timed: 200, picked: 30, yes: 100, no: 50, part: 50, unknown: 10, lost: 10, straight: 500, crooked: 500 })) assert.ok(count[what] >= least, what + ' ' + count[what]);
});
// ---- the way back. One day with everything in it, sent text by text; last a list that she wrote in the chat by hand, copied from the text before with its last line
const PLAYED = (() => {
  const chat = [], first = '4시 1호차\n누리(101동엄마)\n다솔(태권도)\n가온 소담(203동할머니)\n\n4시 2호차\n하람(정문)\n새론(105동)\n\n5시 1호차\n이든(공부방)\n라온(놀이터)\n\n5시 2호차\n마루(201동)';
  let day = open(first), minute = 0; const say = d => { d = L.copied(d, L.toSend(d).ids, new Date(2027, 0, 5, 14, minute += 7)); chat.push(d.copied.text); day = L.told(d, true); };
  say(day); say(L.off(day, kid(day, '누리'))); say(L.move(day, kid(day, '하람'), run(day, '5시 1호차').id)); say(L.off(day, kid(day, '가온 소담'), ['소담'])); say(L.stop(day, run(day, '5시 2호차').id, true));
  chat.push('5시 1호차\n이든(공부방)\n하람(정문)\n별하(정문)\n\n' + chat[2].split('\n').at(-1));
  return { first, chat, last: { '4시 1호차': '다솔(태권도), 가온(203동할머니)', '4시 2호차': '새론(105동)', '5시 1호차': '이든(공부방), 하람(정문), 별하(정문)', '5시 2호차': 'off' } };
})();
const hangs = day => Object.fromEntries(L.sorted(day).map(r => [r.head, r.off ? 'off' : r.kids.filter(id => day.kids[id].state === 'on').map(id => day.kids[id].text).join(', ')]));
const orders = a => a.length < 2 ? [a] : a.flatMap((x, i) => orders(a.toSpliced(i, 1)).map(o => [x, ...o]));
// she looks into the chat and says what is so there in the end; asked too early, before that text is in, she says what she sees
const truth = last => a => a.options.find(o => a.head ? (o.off ? 'off' : o.lines.join(', ')) === last[o.head] : last[o.head]?.includes(a.name)) ?? a.options[0];
test('whatever order the texts of a day come back in, at once or one by one, the last word of the chat wins or she is asked', () => {
  const { chat, last, first } = PLAYED; let asked = 0;
  for (const order of orders(chat)) for (const parts of [[order.join('\n')], order]) {
    let day = L.empty(TUESDAY); for (const p of parts) day = put(day, p, a => { if (parts.length === 1) { asked++; assert.equal(a.head, '5시 1호차', 'only the list by hand has no time'); } return truth(last)(a); });
    assert.deepEqual(hangs(day), last); assert.deepEqual(L.lost(day).map(id => day.kids[id].text).sort(), ['누리(101동엄마)', '라온(놀이터)', '마루(201동)', '소담(203동할머니)'], 'whoever rides nowhere waits for her');
    assert.deepEqual(text(L.start(L.empty(NEXT), day)).split('\n\n').sort(), first.split('\n\n').sort(), 'the usual lists are the first ones, nobody twice');
  }
  assert.equal(asked, 720, 'one question in each order'); for (const order of orders(chat.slice(0, 5))) put(L.empty(TUESDAY), order.join('\n'));      // without the list by hand: no question at all
});
test('of some of the texts the newest wins too, and nobody hangs on two vans without a question', () => {
  const { chat } = PLAYED, heads = Object.keys(PLAYED.last);
  for (let some = 1; some < 32; some++) for (const turn of [a => a, a => a.toReversed()]) {
    const texts = chat.slice(0, 5).filter((_, i) => some >> i & 1), twice = [], day = put(L.empty(TUESDAY), turn(texts).join('\n\n'), a => { twice.push(a.name); return a.options.find(o => o.value === 'all'); }), is = hangs(day);
    for (const head of heads) { const newest = texts.flatMap(t => L.parse(t).runs).filter(r => r.head === head).at(-1); assert.equal(is[head], newest && (newest.off ? 'off' : newest.lines.join(', '))); }
    const all = Object.values(is).join(', ').split(', '); assert.deepEqual(all.filter((k, i) => k !== 'off' && k && all.indexOf(k) !== i).map(L.front), twice.filter(Boolean));
  }
});
test('the review: a van that does not go, two corrections of one van, a list by hand after a correction, a shared line', () => {
  const first = send(open()), back = (t, say) => put(L.empty(TUESDAY), t, say), newest = a => a.options.find(o => o.stamp) ?? assert.fail(); let day = first; const say = d => { d = L.copied(d, L.toSend(d).ids, at); day = L.told(d, true); return d.copied.text; }, now = d => L.lost(d).map(id => d.kids[id].text).sort();
  const one = say(L.stop(day, run(day, '5시 1호차').id, true)), two = say(L.off(day, kid(day, '다솔'))), three = say(L.off(day, kid(day, '누리'))); assert.doesNotMatch(three, /다솔/, 'a correction names only what is new in it');
  // texts of before, without a time: she is asked, and the word of the correction holds
  for (const t of [one.replace(/\n\n✏️.*/, '') + '\n' + TEXT, TEXT + '\n' + one]) assert.equal(hangs(back(t, a => { assert.equal(a.head, '5시 1호차'); return a.options.find(o => o.off); }))['5시 1호차'], 'off');
  for (const texts of orders([TEXT, two, three])) { const got = back(texts.join('\n'), newest); assert.equal(hangs(got)['4시30분 1호차'], '가온 소담(203동할머니)', 'the older correction never wins'); assert.deepEqual(now(got), ['누리(101동엄마)', '다솔(태권도)']); assert.equal(text(L.start(L.empty(NEXT), got)), TEXT); }
  const got = back(two); assert.deepEqual(now(got), ['다솔(태권도)']); assert.match(text(L.start(L.empty(NEXT), got)), /\n다솔\(태권도\)$/, 'out of a correction alone the usual list has the child too'); assert.ok(got.runs[0].first.top, 'and the page asks for the first text');
  const none = back(one); assert.deepEqual(hangs(none), { '5시 1호차': 'off' }); assert.equal(hangs(put(none, L.copied(open(), [1, 2, 3, 4, 5, 6, 7, 8, 9], new Date(2027, 0, 5, 13, 0)).copied.text))['5시 1호차'], 'off', 'the first text comes later, and is older');
  // by hand after a correction: she says which one is later, whatever she put in first
  const hand = '4시30분 1호차\n가온 소담(203동할머니)\n다솔(태권도)'; for (const parts of [[three, hand], [hand, three], [hand + '\n' + three]]) { let d = L.empty(TUESDAY), asked = 0; for (const p of parts) d = put(d, p, a => { asked++; return a.options.find(o => o.lines.length === 2); }); assert.equal(asked, 1); assert.equal(hangs(d)['4시30분 1호차'], '가온 소담(203동할머니), 다솔(태권도)'); }
  const half = send(L.off(first, kid(first, '가온 소담'), ['소담'])), top = L.textOf(L.off(first, kid(first, '가온 소담'), ['소담']), [1]); assert.ok(half); assert.equal(text(L.start(L.empty(NEXT), back(TEXT + '\n' + top, a => a.options.find(o => /^가온\(/.test(o.lines.at(-1)))))), TEXT, 'nobody stands in the usual list twice');
  const twice = send(L.add(first, run(first, '5시 1호차').id, '누리(101동엄마)')); assert.equal(now(back(L.textOf(L.off(twice, kid(twice, '누리')), twice.runs.map(r => r.id)))).length, 1, 'the same line on another van does not hide who was taken out here'); assert.deepEqual(L.parse('❌ 빠짐: 누리').stray, ['누리']);
});
test('a text says when it was written, and not after it was changed by hand', () => {
  const copy = (d, h, m) => L.copied(d, d.runs.map(r => r.id), new Date(2027, 0, 5, h, m)), a = copy(open(), 14, 5), b = copy(L.told(a, false), 14, 5), when = t => L.parse(t).runs.map(r => r.at);
  assert.match(a.copied.text, /\n이든\(공부방\)\n\n✏️ 1\/5 오후 2:05에 쓴 글 \(\w{3}\)$/); assert.match(b.copied.text, /오후 2:06에/, 'no two texts have one time'); assert.ok(when(a.copied.text)[0] < when(b.copied.text)[0]); assert.match(copy(open(), 11, 30).copied.text, /오전 11:30에/);
  for (const t of [a.copied.text.replace('다솔', '다온'), a.copied.text.replace('\n새론(105동)', ''), a.copied.text.replace('2:05', '2:15')]) assert.deepEqual(when(t), [undefined, undefined, undefined], 'changed by hand');
  assert.deepEqual(when(a.copied.text.replaceAll('\n\n', '\n').replace('✏️', '✏') + b.copied.text).map(Boolean), [true, true, true, true, true, true], 'without empty lines, one glued to the other'); assert.deepEqual(when('5시 2호차\n마루\n' + a.copied.text).map(Boolean), [false, true, true, true], 'what she wrote above it has no time');
  assert.deepEqual(L.parse('4시 1호차\n누리(정문)[바뀜] 5시 1호차\n⛔ 오늘 안 가요').runs.map(r => [r.head, r.lines.length, !!r.off]), [['4시 1호차', 1, false], ['5시 1호차', 0, true]]); assert.deepEqual(L.parse('[바뀜] 5시 1호차\n❌ 빠짐: 누리').cut, ['5시 1호차']);
  const old = L.copied(open(), [1, 2, 3, 4, 5, 6, 7, 8, 9], new Date(2026, 11, 29, 17, 0)).copied.text, today = L.copied(L.off(open(), kid(open(), '누리')), [1, 2, 3, 4, 5, 6, 7, 8, 9], at).copied.text; assert.doesNotMatch(hangs(put(L.empty(TUESDAY), today + '\n' + old))['4시30분 1호차'], /누리/, 'a text of last year is older');
});
test('a van at another time is the same van; a child on two vans that no text shows together is asked about', () => {
  let day = send(open()); const first = L.copied(open(), [1, 2, 3, 4, 5, 6, 7, 8, 9], new Date(2027, 0, 5, 13, 0)).copied.text, later = L.copied(L.head(day, run(day, '5시 1호차').id, '5시10분 1호차'), [run(day, '5시 1호차').id], at).copied.text;
  for (const parts of [[first, later], [later, first], [later + '\n' + first]]) { let d = L.empty(TUESDAY); for (const p of parts) d = put(d, p); assert.equal(hangs(d)['5시10분 1호차'], '이든(공부방)'); assert.equal(d.runs.length, 3); assert.equal(text(L.start(L.empty(NEXT), d)), TEXT); }
  const two = '4시 1호차\n누리(정문)\n다솔\n\n5시 1호차\n누리(정문)'; assert.deepEqual(hangs(put(L.empty(TUESDAY), two, a => a.options.find(o => o.head === '5시 1호차'))), { '4시 1호차': '다솔', '5시 1호차': '누리(정문)' }); assert.deepEqual(Object.values(hangs(put(L.empty(TUESDAY), two, a => a.options.at(-1)))), ['누리(정문), 다솔', '누리(정문)']);
  const both = put(L.empty(TUESDAY), two, a => a.options.at(-1)); put(L.empty(TUESDAY), L.copied(both, both.runs.map(r => r.id), at).copied.text); day = put(open(), '4시30분 1호차\n누리(101동엄마)', a => a.options.find(o => o.here)); assert.equal(L.lost(day).length, 0, 'what hangs here can be the later one');
});
test('the van she did not choose for a child has a wrong text in the chat, and the page says so; what she keeps against a text hangs crooked', () => {
  const two = '4시 1호차\n누리(정문)\n다솔\n\n5시 1호차\n누리(정문)', five = a => a.options.find(o => o.head === '5시 1호차'); let day = put(L.empty(TUESDAY), two, five, true); const four = run(day, '4시 1호차');
  assert.deepEqual(hangs(day), { '4시 1호차': '다솔', '5시 1호차': '누리(정문)' }); assert.deepEqual(L.toSend(day), { changed: true, ids: [four.id] }); assert.equal(text(day), '[바뀜] 4시 1호차\n❌ 빠짐: 누리(정문)\n\n4시 1호차\n다솔'); assert.deepEqual(L.lost(day), []); assert.equal(L.toSend(send(day)).ids.length, 0);
  assert.equal(L.toSend(put(L.empty(TUESDAY), two, five)).ids.length, 2, 'not sent yet'); assert.equal(text(put(L.empty(TUESDAY), '4시 1호차\n누리 다솔(정문)\n\n5시 1호차\n누리(정문)', five, true)), '[바뀜] 4시 1호차\n❌ 빠짐: 누리(정문)\n\n4시 1호차\n다솔(정문)', 'one of two on a line');
  // a van that was sent and hangs crooked does not become straight by a text that is in the chat for long
  day = put(send(open()), '6시 1호차\n누리(학교)', a => a.options.find(o => o.head === '6시 1호차'), true); const crooked = run(day, '4시30분 1호차'); assert.equal(L.status(day, crooked), 'changed'); assert.equal(L.status(put(day, TEXT.split('\n\n')[0], a => a.options.find(o => o.here) ?? a.options.at(-1), true), crooked), 'changed');
  day = L.off(send(open()), kid(open(), '누리')); day = put(day, '4시30분 1호차\n다솔(태권도)', a => a.options.find(o => o.here)); assert.equal(L.status(day, day.runs[0]), 'changed', 'which text is the last one nobody knows'); assert.equal(L.status(L.undo(day), L.undo(day).runs[0]), 'changed'); assert.equal(text(day), '[바뀜] 4시30분 1호차\n❌ 빠짐: 누리(101동엄마)\n⭕ 추가: 가온 소담(203동할머니)\n\n4시30분 1호차\n다솔(태권도)\n가온 소담(203동할머니)', 'the top fits both');
  // an answer belongs to the options she saw
  const one = L.parse('4시30분 1호차\n누리(101동엄마)').runs, more = L.parse('4시30분 1호차\n누리(101동엄마)\n\n4시30분 1호차\n다솔(태권도)').runs, [ask] = L.weigh(open(), one).asks, answers = { [ask.key]: ask.options[0].value }; assert.equal(L.weigh(open(), one, answers).open, false); assert.equal(L.weigh(open(), more, answers).open, true);
});
test('nobody leaves a pasted list without a word: whoever was moved to a van whose text is missing, whoever shared a line', () => {
  const first = send(open()), back = t => put(L.empty(TUESDAY), t), now = d => L.lost(d).map(id => d.kids[id].text), moved = text(L.move(first, kid(first, '하람'), run(first, '5시 1호차').id));
  assert.deepEqual(now(back(moved)), [], 'moved, and in the text of the other van'); assert.deepEqual(now(back(moved.split('\n\n').filter(b => /4시30분/.test(b.split('\n')[0])).join('\n\n'))), ['하람(정문)'], 'the text of the other van is not there');
  assert.deepEqual(now(put(first, text(L.off(first, kid(first, '다솔'))), a => a.options.find(o => !o.here))), ['다솔(태권도)'], 'on a day that has the van: asked once'); assert.deepEqual(now(put(first, TEXT.replace('가온 소담', '가온'), a => a.options.find(o => !o.here))), ['소담(203동할머니)']);
});
test('two vans that stand in one text stay two, also when one takes the time of the other', () => {
  const FIRST = '4시 1호차\n누리(정문)\n다솔\n\n4시30분 1호차\n하람(정문)', chat = []; let day = open(FIRST), minute = 0; const say = d => { d = L.copied(d, L.toSend(d).ids, new Date(2027, 0, 5, 13, minute += 5)); chat.push(d.copied.text); day = L.told(d, true); }, [a, b] = day.runs.map(r => r.id);
  say(day); say(L.head(L.head(day, b, '5시 1호차'), a, '4시30분 1호차')); say(L.off(day, kid(day, '다솔'))); const last = { '4시30분 1호차': '누리(정문)', '5시 1호차': '하람(정문)' }; assert.deepEqual(hangs(day), last);
  for (const order of orders(chat)) for (const parts of [[order.join('\n')], order]) { let d = L.empty(TUESDAY); for (const p of parts) d = put(d, p, truth(last), true); assert.deepEqual(hangs(d), last, parts.length + ' ' + order.map(t => chat.indexOf(t))); assert.deepEqual(L.toSend(d).ids, []); assert.equal(text(L.start(L.empty(NEXT), d)), FIRST); }
  // one van that goes later, and then a correction of it
  chat.length = 0; day = open(); say(day); say(L.head(day, run(day, '5시 1호차').id, '5시10분 1호차')); say(L.off(day, kid(day, '이든')));
  for (const order of orders(chat)) for (const parts of [[order.join('\n')], order]) { let d = L.empty(TUESDAY); for (const p of parts) d = put(d, p, truth(hangs(day)), true); assert.deepEqual(hangs(d), hangs(day)); assert.equal(d.runs.length, 3); assert.deepEqual(L.toSend(d).ids, []); assert.equal(text(L.start(L.empty(NEXT), d)), TEXT); }
});
test('two texts pasted without a line break are two vans; the answer that a text was sent today can be taken back', () => {
  assert.deepEqual(L.parse('4시 1호차\n가온(정문)5시 2호차\n마루(201동)').runs, [{ head: '4시 1호차', lines: ['가온(정문)'] }, { head: '5시 2호차', lines: ['마루(201동)'] }]); assert.equal(L.parse('4시 1호차\n가온(정문) 5시 2호차').runs[0].lines.length, 1, 'a note behind a gap stays a note');
  const day = L.paste(L.empty(TUESDAY), L.parse(TEXT).runs), all = day.runs.map(r => r.id), heard = L.heard(day, true); assert.deepEqual(L.asking(day), all); assert.equal(L.toSend(heard).ids.length, 0); assert.deepEqual(L.toSend(L.untold(heard)).ids, all); assert.deepEqual(L.asking(L.untold(heard)), all, 'and she is asked again');
  assert.equal(L.copied(day, all, at), null, 'no other text while the question is open'); assert.equal(L.paste(day, L.parse('6시 1호차\n아라').runs), null); assert.equal(L.undoable(day), null); assert.equal(L.paste(L.copied(open(), all, at), L.parse('6시 1호차\n아라').runs), null);
});
// the two ways to a cancelled van of which nobody was told, and their neighbours
test('a van that does not go is told to the chat, whatever the chat may have of it', () => {
  const two = '4시30분 2호차', off = d => L.stop(d, run(d, two).id, true), tells = (d, head = two) => { const { ids } = L.toSend(d); assert.ok(ids.includes(d.runs.find(r => r.off).id)); assert.ok(L.textOf(d, ids).includes('[바뀜] ' + head + '\n⛔ 오늘 안 가요'), L.textOf(d, ids)); }, here = a => a.options.find(o => o.here), pasted = a => a.options.find(o => !o.here), other = two + '\n하람(정문)';
  tells(put(off(send(open())), other, here)); tells(off(put(send(open()), other + '\n\n5시 1호차\n이든(공부방)\n별하(정문)', pasted, false)));
  tells(off(put(L.empty(TUESDAY), TEXT, undefined, 'part'))); tells(off(open()));                                       // after a loss: a list that was not sent, while the chat has one that the page has never seen
  const id = run(open(), two).id, later = L.head(send(open()), id, '4시40분 2호차'); tells(L.stop(later, id, true)); assert.equal(text(L.stop(put(L.off(send(later), kid(later, '하람')), two + '\n아라', here), id, true)), '[바뀜] 4시40분 2호차\n⏰ 시각: 4시30분 2호차 → 4시40분 2호차\n⛔ 오늘 안 가요', 'by every time that the chat may know');
  const done = send(send(off(send(open())))); assert.deepEqual(L.toSend(done).ids, []); assert.match(L.textOf(done, [run(done, two).id]), /⛔/, 'and it can be told once more');
});
test('two vans that turn out to be one: the newest text of both counts', () => {
  const say = (d, minute) => { const c = L.copied(d, L.toSend(d).ids, new Date(2027, 0, 5, 13, minute)); return [L.told(c, true), c.copied.text]; }, both = a => a.options.at(-1), five = '5시 1호차', ten = '5시10분 1호차'; let [day, one] = say(open(TEXT + '\n라온(정문)'), 0), two, three;
  [day, two] = say(L.head(day, run(day, five).id, ten), 5); [day, three] = say(L.off(day, kid(day, '이든')), 10); let page = put(put(L.empty(TUESDAY), one, undefined, true), three, both, true); assert.equal(page.runs.length, 4, 'nothing shows yet that they are one');
  const plain = put(page, two); assert.equal(plain.runs.length, 3); assert.deepEqual(L.toSend(plain).ids, []);
  [page] = say(L.add(page, run(page, five).id, '별하(정문)'), 20); page = put(page, two); assert.equal(page.runs.length, 3); assert.equal(L.status(page, run(page, ten)), 'changed'); assert.match(text(page), /⏰ 시각: 5시 1호차 → 5시10분 1호차\n(❌.*\n)*❌ 빠짐: 별하/);
});
test('after a loss an old text never hangs straight when she says that later ones were sent', () => {
  const day = put(L.empty(TUESDAY), TEXT, undefined, 'part'); assert.deepEqual(L.toSend(day), { changed: true, ids: day.runs.map(r => r.id) }); assert.match(text(day), /^\[바뀜\] 4시30분 1호차\n✏️ 이 명단으로 봐 주세요\n/); assert.deepEqual(L.toSend(send(day)).ids, []);
  const back = L.parse(text(day)); assert.deepEqual([back.stray, back.runs.length], [[], 3]);
  const one = send(open()), sent = L.copied(L.off(one, kid(one, '누리')), [1], at), same = L.on(sent, kid(sent, '누리')); assert.equal(L.status(same, same.runs[0]), 'changed', 'the copied text may be in the chat already'); assert.equal(L.status(L.told(same, false), same.runs[0]), 'same');
});
test('a list by hand put in together with an older text of the page: "it is the last one" can mean either', () => {
  let day = send(open()); const first = L.copied(open(), [1, 2, 3], new Date(2027, 0, 5, 13, 0)).copied.text; day = L.off(day, kid(day, '누리')); const hand = '4시30분 1호차\n다솔(태권도)\n가온 소담(203동할머니)';
  day = put(day, first + '\n' + hand, undefined, true); assert.equal(L.status(day, run(day, '4시30분 1호차')), 'changed'); assert.match(text(day), /^\[바뀜\] 4시30분 1호차\n❌ 빠짐: 누리/);
});
test('a record of the time when the page kept one text for each van is read', () => {
  const day = send(open()), { chat, ...rest } = day, old = { ...rest, before: { sent: {} }, sent: Object.fromEntries(Object.entries(chat).map(([id, [{ at, ...s }]]) => [id, s])) }, got = L.load(memory({ [L.KEY + TUESDAY]: JSON.stringify(old) }), TUESDAY).day; assert.deepEqual(L.toSend(got).ids, []); assert.match(text(L.off(got, kid(got, '누리'))), /❌ 빠짐: 누리/);
});
test('beside the true chat: what hangs straight is true, and whatever is wrong there is offered to her', () => {
  const did = play(L, { seed: 11, rounds: 40 }); for (const [what, least] of Object.entries({ straight: 1000, 'straight, off': 200, 'wrong and offered': 800, 'wrong and offered, off': 100, named: 200, 'heard:true': 20, 'heard:false': 20, 'heard:part': 10, 'hand:sent': 30, 'hand:draft': 15, lose: 15, morrow: 10, untold: 20, undo: 50, time: 40 })) assert.ok(did[what] >= least, what + ' ' + did[what]); assert.ok(did.needless * 20 < did.straight, 'she is not asked to send what the chat has: ' + did.needless);
});
test('a wrong answer loses nothing for good: one text of each van, truly sent, sets all right', () => { const did = play(L, { seed: 5, rounds: 20, honest: false }); assert.ok(did.healed >= 60, did.healed); });
test('the phone keeps the files as they are now', () => assert.equal(fs.readFileSync(path.join(LIST, 'kept.js'), 'utf8'), kept(), 'run: node web/make/list-kept.mjs'));
