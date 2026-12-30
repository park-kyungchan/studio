// The real world beside the page: the true chat, and a person with one phone. Every child here is invented.
// The page never sees the chat. This does, and looks after every step whether what the page says about the chat is true. play() throws at the first step at which it is not. list.test.mjs runs it.
//   honest: she answers as the chat stands. She still forgets to send, answers late, keeps a question open, pastes old texts, drafts and lists by hand, and loses the storage.
//   not honest: she answers anything. Then the page may be wrong, but nothing may be lost for good: one text of each van, truly sent, sets all right
import assert from 'node:assert/strict';
// every heading belongs to one van, so that the world knows which van a text speaks of, whatever the page thinks
const VANS = [['4시30분 1호차', '4시35분 1호차', '4시40분 1호차'], ['4시30분 2호차', '4시35분 2호차', '4시40분 2호차'], ['5시 1호차', '5시5분 1호차', '5시10분 1호차'], ['6시 1호차', '6시5분 1호차', '6시10분 1호차']], vanOf = head => VANS.findIndex(v => v.includes(head));
const FIRST = '4시30분 1호차\n누리(101동엄마)\n다솔(태권도)\n가온 소담(203동할머니)\n\n4시30분 2호차\n하람(정문)\n새론(105동)\n\n5시 1호차\n이든(공부방)', SOME = ['누리(101동엄마)', '하람(정문)', '소담(203동할머니)', '별하(정문)', '아라(태권도)'];
const names = lines => lines.flatMap(l => l.split('(')[0].trim().split(/[\s,]+/)), equal = (a, b) => a.off || b.off ? !!a.off === !!b.off : a.head === b.head && a.lines.join('\n') === b.lines.join('\n');
// how a driver reads a text: what is under [바뀜] tells only of the change, but a van that does not go stands nowhere else
const read = text => text.split('\n\n').map(b => b.split('\n')).filter(b => !/^✏/.test(b[0])).flatMap(([first, ...rest]) => !/^\[/.test(first) ? [{ head: first, lines: rest.filter(l => l !== '(타는 아이 없어요)') }] : rest.includes('⛔ 오늘 안 가요') ? [{ head: first.replace(/^\[[^\]]+\] /, ''), off: true, lines: [] }] : []);

export function play(L, { seed, rounds, honest = true, answer = a => a }) {
  const roll = n => (seed = seed * 48271 % 2147483647) % n, pick = a => a[roll(a.length)], often = n => roll(n) > 0, count = {}, did = what => { count[what] = (count[what] ?? 0) + 1; };
  for (let round = 0; round < rounds; round++) {
    let date = new Date(2027, 0, 5, 13), day, chat = [], old = [], drafts = [], clip = null, open = null, trail = [];               // chat: the texts of today; old: of the days before; drafts: copied, and never sent; clip: is the copied text in the chat? open: what she pasted, until she says whether the chat has it
    const lists = d => d.runs.map(r => ({ id: r.id, van: vanOf(r.head), head: r.head, off: r.off, lines: r.off ? [] : r.kids.filter(k => d.kids[k].state === 'on').map(k => d.kids[k].text) })), known = d => new Set(names(Object.values(d.kids).map(k => k.text)));
    const said = van => chat.flatMap((t, i) => read(t).map(b => ({ ...b, i }))).filter(b => vanOf(b.head) === van), newest = van => said(van).at(-1), about = () => 'seed ' + seed + ', day ' + round + '\n' + trail.slice(-9).join('\n');
    const check = sure => {
      const { changed, ids } = L.toSend(day), all = lists(day), today = L.dateOf(date);
      assert.ok(!L.load({ getItem: () => JSON.stringify(day) }, today).broken, 'each child stands in one place\n' + about());
      for (const is of all) {
        const run = day.runs.find(r => r.id === is.id), status = L.status(day, run), last = newest(is.van), say = () => is.head + ' hangs ' + status + ': ' + (is.off ? 'off' : is.lines) + '\nthe chat: ' + (last ? last.head + ' ' + (last.off ? 'off' : last.lines) : 'nothing') + '\n' + about();
        if (all.filter(o => o.van === is.van).length > 1) { did('one van twice'); continue; } if (!honest && !sure) continue;           // two lists of one van, and no text here shows that they are one: she sees both
        if (status === 'same') { did(is.off ? 'straight, off' : 'straight'); assert.ok(last && equal(last, is), 'STRAIGHT AND WRONG ' + say()); continue; } assert.ok(!sure, 'not straight after a true word ' + say());
        if (!last || equal(last, is)) { did(!last ? 'nothing there' : day.copied || L.asking(day).length ? 'question open' : 'needless'); continue; } assert.ok(ids.includes(run.id) || (changed && status === 'new'), 'NOT OFFERED ' + say()); did(is.off ? 'wrong and offered, off' : 'wrong and offered');
        const text = L.textOf(day, [run.id]), told = read(text); assert.ok(told.length === 1 && vanOf(told[0].head) === is.van && equal(told[0], is), 'THE TEXT IS NOT THE LIST ' + text + '\n' + say());
        if (day.copied || L.asking(day).length || !L.may || L.may(day, run).includes(null)) continue;                 // she cannot copy it now, or the page has not seen what the chat has
        if (!last.off) assert.ok(text.includes(last.head), 'SAYS NOT WHICH VAN ' + text + '\n' + say()); if (!is.off && !last.off) for (const w of names(last.lines)) if (!names(is.lines).includes(w)) { did('named'); assert.match(text, new RegExp('(빠짐|고침): .*' + w), 'SAYS NOT WHO IS GONE ' + text + '\n' + say()); }
      }
    };
    const step = (what, next) => { if (!next) return false; day = JSON.parse(JSON.stringify(next)); trail.push(what); did(what.split(' ')[0]); check(); return true; };       // every step goes through the storage, as after a reload
    // which of two texts is the later one: she looks into the chat. What she has not sent yet, or changed here, is later than all of it; a text of another day is older
    const later = a => {
      if (!honest || a.name) return pick(a.options); const run = day.runs.find(r => vanOf(r.head) === vanOf(a.head));
      const at = o => { const i = said(vanOf(a.head)).findLast(b => equal(b, o))?.i; return o.here && run && L.status(day, run) !== 'same' && often(2) ? 1e9 : i ?? (old.some(t => read(t).some(b => equal(b, o))) ? -1 : 1e8); }, rank = a.options.map(at); return a.options[rank.indexOf(Math.max(...rank))];
    };
    const paste = texts => {
      const { runs } = L.parse(texts.join('\n')), answers = {}, chosen = new Map(); if (!runs.length) return false;
      for (const r of runs) { const v = vanOf(r.head), c = chosen.get(v); if (!c || (r.at ?? 0) > (c.at ?? 0)) chosen.set(v, r); }
      for (let a; (a = L.weigh(day, runs, answers).asks.find(a => !a.answer));) { const o = later(a); answers[a.key] = o.value; if (a.head) chosen.set(vanOf(a.head), o); did('chosen'); }
      const next = L.paste(day, runs, answers); if (!next) return false; for (const w of [...known(day), ...names([...chosen.values()].flatMap(o => o.lines))]) assert.ok(known(next).has(w), 'LOST A NAME ' + w + '\n' + about());
      open = { chosen, runs }; return step('paste ' + texts.map(t => JSON.stringify(t)).join(' + ') + ' -> ' + [...chosen.values()].map(o => o.head + (o.here ? ' here' : '')), next);
    };
    // "is it the last one in the chat today?" true, false (none of it is there) or 'part'
    const truth = () => { const vans = L.asking(day).map(id => vanOf(day.runs.find(r => r.id === id).head)), mine = open.runs.filter(r => vans.includes(vanOf(r.head))); return vans.every(v => newest(v) && open.chosen.has(v) && equal(newest(v), open.chosen.get(v))) || (mine.some(r => said(vanOf(r.head)).some(b => equal(b, r))) ? 'part' : false); };
    const respond = () => { if (day.copied) return step('told ' + clip, L.told(day, honest ? clip : pick([true, false]))); const yes = honest ? truth() : pick([true, false, 'part']); did('heard:' + yes); return step('heard ' + yes, L.heard(day, answer(yes))); };
    const copy = (ids, sent) => { const next = L.copied(day, ids, date); if (!next) return false; clip = sent; (clip ? chat : drafts).push(next.copied.text); return step('copy ' + (clip ? 'and send ' : 'only ') + JSON.stringify(next.copied.text), next); };
    const hand = () => { const heads = pick(VANS), is = lists(day).find(l => heads.includes(l.head)), lines = (is?.lines ?? []).filter(() => often(4)); for (const l of SOME) if (!often(4) && !names(lines).includes(names([l])[0])) lines.splice(pick([0, lines.length]), 0, l); const text = [is?.head ?? heads[0], ...lines].join('\n'); if (often(3)) { chat.push(text); did('hand:sent'); } else { drafts.push(text); did('hand:draft'); } return [text]; };
    const texts = () => { const one = () => pick(!often(8) && old.length ? old : !often(6) && drafts.length ? drafts : chat.length ? chat : [FIRST]), t = pick([[0], [0], [0, 1], [0, 1, 2]]).map(one).map(t => often(4) ? t : t.replace(/\n\n✏️.*$/, '')); return often(4) ? t : [...t, ...hand()]; };
    day = L.empty(L.dateOf(date)); if (!paste([FIRST])) assert.fail(); respond();
    for (let i = 0; i < 60; i++) {
      date = new Date(+date + 6e4); const ids = Object.keys(day.kids).map(Number), id = pick(ids), run = pick(day.runs), w = id && names([day.kids[id].text])[0], waits = day.copied || L.asking(day).length;
      if (!day.runs.length) { paste(texts()); continue; } if (waits && often(3)) { respond(); if (day.before && !often(4)) { step('untold', L.untold(day)); respond(); } continue; }
      if (!honest && !waits && !often(6)) { for (const r of day.runs) { copy([r.id], true); step('told true', L.told(day, true)); } check(true); did('healed'); continue; }
      const act = pick(['off', 'one', 'on', 'on', 'move', 'swap', 'add', 'stop', 'go', 'time', ...(waits ? [] : ['undo', 'undo', 'send', 'send', 'send', 'send', 'one van', 'paste', 'paste', 'paste']), ...(often(3) ? [] : ['lose', 'morrow'])]);
      if (act === 'send') { const { ids } = L.toSend(day); if (ids.length) copy(ids, often(4)); } else if (act === 'one van') copy([run.id], often(4)); else if (act === 'paste') paste(!often(3) ? hand() : texts());
      else if (act === 'lose') { trail.push('lose'); did('lose'); day = L.empty(L.dateOf(date)); while (!day.runs.length) paste(texts()); }
      else if (act === 'morrow') { const next = new Date(+date + pick([1, 7]) * 864e5); next.setHours(13, 0); date = next; old.push(...chat, ...drafts); chat = []; drafts = []; const items = L.onlyThen(day).map(o => o.key).filter(() => often(2)); if (day.base.length) step('morrow', L.start(L.empty(L.dateOf(date)), day, items)); else day = L.empty(L.dateOf(date)); }
      else {
        const was = known(day), next = { off: () => L.off(day, id), one: () => L.off(day, id, [w]), on: () => L.on(day, id), move: () => L.move(day, id, run.id, pick(run.kids.concat(null)), pick([undefined, [w]])), swap: () => L.edit(day, id, w + ' 새' + i + '(정문)', true), add: () => ids.length < 14 && L.add(day, run.id, pick(SOME), null), stop: () => L.stop(day, run.id, true), go: () => L.stop(day, run.id, false), time: () => L.head(day, run.id, pick(VANS[vanOf(run.head)])), undo: () => L.undo(day) }[act];
        if (id == null && !['stop', 'go', 'time', 'undo', 'add'].includes(act)) continue; if (step(act + ' ' + (['stop', 'go', 'time'].includes(act) ? run.head : w ?? ''), next()) && act !== 'undo') for (const n of was) assert.ok(known(day).has(n), 'LOST A NAME ' + n + '\n' + about());
      }
    }
  }
  return count;
}
