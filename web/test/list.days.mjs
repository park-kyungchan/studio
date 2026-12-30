// The real world beside the page: the true chat, and a person with one phone. Every child here is invented.
// The page never sees the chat. This does, knows when each text was written, and looks after every step whether what the page says and offers is true. play() throws at the first step at which it is not. list.test.mjs runs it.
//   honest: she answers as the chat stands. She still forgets to send, answers late, puts in old texts, drafts and lists by hand, and loses the storage in the middle of the day.
//   exact: look also whether a text that was put in did exactly what she said of it
//   not honest: she answers anything. Then the page may be wrong, but nothing may be lost for good: one text of each van, truly sent, sets all right
import assert from 'node:assert/strict';
// every heading belongs to one van, so that the world knows which van a text speaks of, whatever the page thinks
const VANS = [['4시30분 1호차', '4시35분 1호차', '4시40분 1호차'], ['4시30분 2호차', '4시35분 2호차', '4시40분 2호차'], ['5시 1호차', '5시5분 1호차', '5시10분 1호차'], ['6시 1호차', '6시5분 1호차', '6시10분 1호차']], vanOf = head => VANS.findIndex(v => v.includes(head));
const FIRST = '4시30분 1호차\n누리(101동엄마)\n다솔(태권도)\n가온 소담(203동할머니)\n\n4시30분 2호차\n하람(정문)\n새론(105동)\n\n5시 1호차\n이든(공부방)', SOME = ['누리(101동엄마)', '하람(정문)', '소담(203동할머니)', '별하(정문)', '아라(태권도)'];
const names = lines => lines.flatMap(l => l.split('(')[0].trim().split(/[\s,]+/)), equal = (a, b) => a.off || b.off ? !!a.off === !!b.off : a.head === b.head && a.lines.join('\n') === b.lines.join('\n');
// how a driver reads a text: what is under [바뀜] tells only of the change, but a van that does not go stands nowhere else
const read = text => text.split('\n\n').map(b => b.split('\n')).flatMap(([first, ...rest]) => !/^\[/.test(first) ? [{ head: first, lines: rest.filter(l => l !== '(타는 아이 없어요)') }] : rest.includes('⛔ 오늘 안 가요') ? [{ head: first.replace(/^\[[^\]]+\] /, ''), off: true, lines: [] }] : []);

// the usual list of each van, as a day begins with it
const usualOf = d => d.runs.map(r => ({ id: r.id, van: vanOf(r.head), head: r.head, old: r.old, lines: r.kids.filter(k => !d.kids[k].then).map(k => d.kids[k].text) }));

export function play(L, { seed, rounds, honest = true, exact = true }) {
  const roll = n => (seed = seed * 48271 % 2147483647) % n, pick = a => a[roll(a.length)], often = n => roll(n) > 0, count = {}, did = what => { count[what] = (count[what] ?? 0) + 1; };
  for (let round = 0; round < rounds; round++) {
    // a text is { text, at }, at: when it was written. chat: those of today; old: of the days before; drafts: never sent. clip: is the copied text in the chat? since: when the list that hangs here became what it is, for each van
    let date = new Date(2027, 0, 5, 13), time = 0, day, chat = [], old = [], drafts = [], clip = null, since = {}, trail = [], usual;
    const lists = d => d.runs.map(r => ({ id: r.id, van: vanOf(r.head), head: r.head, off: r.off, lines: r.off ? [] : r.kids.filter(k => d.kids[k].state === 'on').map(k => d.kids[k].text) })), known = d => new Set(names(Object.values(d.kids).map(k => k.text)));
    const about = () => 'seed ' + seed + ', day ' + round + '\n' + trail.slice(-9).join('\n'), newest = van => chat.flatMap(t => read(t.text).map(b => ({ ...b, at: t.at }))).filter(b => vanOf(b.head) === van).at(-1), older = is => { const last = newest(is.van); return !!last && !equal(last, is) && !((since[is.van] ?? -1) >= last.at); };
    const check = sure => {
      const { changed, ids } = L.toSend(day), all = lists(day);
      assert.ok(!L.load({ getItem: () => JSON.stringify(day) }, L.dateOf(date)).broken, 'each child stands in one place\n' + about());
      for (const is of all) {
        const run = day.runs.find(r => r.id === is.id), status = L.status(day, run), last = newest(is.van), right = last && equal(last, is), offered = ids.includes(is.id), say = () => is.head + ' hangs ' + status + ': ' + (is.off ? 'off' : is.lines) + '\nthe chat: ' + (last ? last.head + ' ' + (last.off ? 'off' : last.lines) : 'nothing') + '\n' + about();
        if (all.filter(o => o.van === is.van).length > 1) { did('one van twice'); continue; } if (!honest && !sure) continue;           // two times of one van, and no text says that they are one: she sees both
        if (status === 'old') { did('waits for the text'); assert.ok(!sure && !offered && !L.copied(day, [is.id], date), 'OFFERED WITHOUT ITS LIST ' + say()); continue; }
        if (status === 'same') { did(is.off ? 'straight, off' : 'straight'); assert.ok(right, 'STRAIGHT AND WRONG ' + say()); continue; } assert.ok(!sure, 'not straight after a true word ' + say());
        if (!last || right) { did(!last ? 'nothing there' : day.copied ? 'question open' : 'needless'); continue; } assert.ok(is.off || !older(is), 'AN OLD LIST OVER A RIGHT CHAT ' + say());
        assert.ok(offered || (changed && status === 'new'), 'NOT OFFERED ' + say()); did(is.off ? 'wrong and offered, off' : 'wrong and offered');
        const text = L.textOf(day, [run.id]), told = read(text), sent = day.sent[run.id]; assert.ok(told.length === 1 && vanOf(told[0].head) === is.van && equal(told[0], is), 'THE TEXT IS NOT THE LIST ' + text + '\n' + say());
        if (day.copied || !sent || last.off || !equal(last, { ...sent, lines: sent.kids.map(k => k[1]) })) continue;                 // she cannot copy it now, or the page was not told what the chat has
        assert.ok(text.includes(last.head), 'SAYS NOT WHICH VAN ' + text + '\n' + say()); if (!is.off) for (const w of names(last.lines)) if (!names(is.lines).includes(w)) { did('named'); assert.match(text, new RegExp('(빠짐|고침): .*' + w), 'SAYS NOT WHO IS GONE ' + text + '\n' + say()); }
      }
    };
    const step = (what, next) => { if (!next) return false; day = JSON.parse(JSON.stringify(next)); trail.push(what); did(what.split(' ')[0]); check(); return true; };       // every step goes through the storage, as after a reload
    // her word on a text of the box: she looks into the chat. A text that is not there is newer than all of it, or older: then the chat has a later one
    const word = (t, at) => {
      const is = { ...t, van: vanOf(t.head) }, last = newest(is.van), run = L.hung(day, t); if (!honest) return pick(['last', 'new', 'later', run && !run.old ? 'here' : 'later']); if (last && equal(last, t)) return 'last'; if (!last || at > last.at) return 'new';
      return run && !run.old && L.differs(day, run, t) && since[is.van] >= last.at ? 'here' : 'later';
    };
    const paste = (texts, said) => {
      const blocks = texts.flatMap(t => L.parse(t.text).runs.map(r => ({ ...r, at: t.at }))), { runs } = L.parse(texts.map(t => t.text).join('\n')), answers = {}; if (!runs.length) return false;
      const age = t => Math.max(...blocks.filter(b => b.head === t.head && L.says(b) === L.says(t)).map(b => b.at));
      for (const v of L.vansIn(runs)) if (v.texts.length > 1) { assert.ok(!v.is, 'she says which one is later'); did('chosen'); answers[v.key] = L.says(honest ? v.texts.toSorted((a, b) => age(b) - age(a))[0] : pick(v.texts)); }
      const put = L.vansIn(runs, answers).map(v => v.is), words = put.map(t => said ?? word(t, age(t))), next = L.paste(day, put, words), into = put.filter((_, i) => ['last', 'new'].includes(words[i])); if (!next) return false;
      for (const w of [...known(day), ...names(into.flatMap(t => [...t.lines, ...t.top.filter(l => !t.off && l[0] === '❌').map(l => l.replace(/^❌[^:]*: /u, ''))]))]) assert.ok(known(next).has(w), 'LOST A NAME ' + w + '\n' + about());
      put.forEach((t, i) => { did('word:' + words[i]); if (words[i] === 'last') since[vanOf(t.head)] = newest(vanOf(t.head))?.at; if (words[i] === 'new') since[vanOf(t.head)] = ++time; });
      // waits: she said that there is a later one; or a van does not go, the chat has it not of today, and no list hangs here: it may be of last week
      const before = lists(day), places = put.map(t => L.hung(day, t, put)?.id), waits = put.map((t, i) => { const r = day.runs.find(r => r.id === places[i]); return words[i] === 'later' || (words[i] === 'new' && t.off && (!r || (r.old && !r.off))); }); step('paste ' + texts.map(t => t.at + ': ' + JSON.stringify(t.text)).join(' + ') + ' -> ' + put.map((t, i) => t.head + ' ' + words[i]), next);
      if (exact) put.forEach((t, i) => { const now = lists(day), is = now.find(l => l.id === places[i]) ?? now.find(l => l.head === t.head); if (!is) return assert.equal(words[i], 'here'); const run = day.runs.find(r => r.id === is.id), was = before.find(l => l.id === is.id); assert.ok(waits[i] ? run.old && !run.off : equal(is, words[i] === 'here' ? was : t), 'NOT WHAT SHE SAID ' + t.head + ' ' + words[i] + '\n' + about()); });
      return true;
    };
    const respond = () => step('told ' + clip, L.told(day, honest ? clip : pick([true, false])));
    const copy = (ids, sent) => { const next = L.copied(day, ids, date); if (!next) return false; const t = { text: next.copied.text, at: ++time }; clip = sent; (clip ? chat : drafts).push(t); for (const l of lists(day)) if (ids.includes(l.id)) since[l.van] = time; return step('copy ' + (clip ? 'and send ' : 'only ') + JSON.stringify(t.text), next); };
    const hand = (heads = pick(VANS), sent = often(3)) => { const is = lists(day).find(l => heads.includes(l.head)), lines = (is?.lines ?? []).filter(() => often(4)); for (const l of SOME) if (!often(4) && !names(lines).includes(names([l])[0])) lines.splice(pick([0, lines.length]), 0, l); const t = { text: [is?.head ?? heads[0], ...lines].join('\n'), at: ++time }; (sent ? chat : drafts).push(t); did(sent ? 'hand:sent' : 'hand:draft'); return [t]; };
    const texts = () => { const one = () => pick(!often(8) && old.length ? old : !often(6) && drafts.length ? drafts : chat.length ? chat : [{ text: FIRST, at: 0 }]), t = pick([[0], [0], [0, 1], [0, 1, 2]]).map(one); return often(4) ? t : [...t, ...hand()]; };
    day = L.empty(L.dateOf(date)); if (!paste([{ text: FIRST, at: 0 }], 'new')) assert.fail(); usual = usualOf(day);
    for (let i = 0; i < 60; i++) {
      date = new Date(+date + 6e4); const ids = Object.keys(day.kids).map(Number).filter(id => !L.holder(day, id).old || L.holder(day, id).off), id = pick(ids), run = pick(day.runs), w = id && names([day.kids[id].text])[0], waits = !!day.copied;
      if (!day.runs.length) { usual = []; paste(texts()); continue; } if (waits && often(3)) { respond(); if (day.before && !often(4)) { step('untold', L.untold(day)); respond(); } continue; }
      if (!honest && !waits && !often(6)) { for (const { id } of [...day.runs]) { const r = day.runs.find(r => r.id === id); if (r.old && !r.off) paste(hand([r.head], true), 'last'); else { copy([id], true); step('told true', L.told(day, true)); } } check(true); did('healed'); continue; }
      const act = pick(['off', 'one', 'on', 'on', 'move', 'swap', 'add', 'stop', 'go', 'time', 'drop', ...(waits ? [] : ['undo', 'undo', 'send', 'send', 'send', 'send', 'one van', 'paste', 'paste', 'paste', 'newest', 'newest']), ...(often(3) ? [] : ['lose', 'morrow'])]);
      if (act === 'send') { const { ids } = L.toSend(day); if (ids.length) copy(ids, often(4)); } else if (act === 'one van') copy([run.id], often(4)); else if (act === 'paste') paste(!often(3) ? hand() : texts());
      else if (act === 'newest') { const wants = L.having(day, 'old').map(id => vanOf(day.runs.find(r => r.id === id).head)), last = chat.findLast(t => read(t.text).some(b => wants.includes(vanOf(b.head)))); if (last) { paste([last]); did('asked for, and put in'); } }       // what the page asks for
      else if (act === 'lose') { trail.push('lose'); did('lose'); since = {}; usual = []; day = L.empty(L.dateOf(date)); while (!day.runs.length) paste(texts()); }
      else if (act === 'morrow') { const plain = usualOf(L.start(L.empty('2030-01-01'), day)); for (const u of usual) if (u.lines.length) { did('next week'); assert.deepEqual(plain.find(p => p.id === u.id), u, 'NOT THE LISTS BEFORE THE CHANGES\n' + about()); } const next = new Date(+date + pick([1, 7]) * 864e5); next.setHours(13, 0); date = next; old.push(...chat, ...drafts); chat = []; drafts = []; const items = L.onlyThen(day).map(o => o.key).filter(() => often(2)); if (day.base.length) step('morrow', L.start(L.empty(L.dateOf(date)), day, items)); else day = L.empty(L.dateOf(date)); usual = usualOf(day); }
      else {
        const was = known(day), before = lists(day), stale = new Set(before.filter(older).map(l => l.van)), next = { off: () => L.off(day, id), one: () => L.off(day, id, [w]), on: () => L.on(day, id), move: () => L.move(day, id, run.id, pick(run.kids.concat(null)), pick([undefined, [w]])), swap: () => L.edit(day, id, w + ' 새' + i + '(정문)', true), add: () => ids.length < 14 && L.add(day, run.id, pick(SOME), null), stop: () => L.stop(day, run.id, true), go: () => L.stop(day, run.id, false), time: () => !run.old && L.head(day, run.id, pick(VANS[vanOf(run.head)])), drop: () => L.drop(day, run.id), undo: () => L.undo(day) }[act];
        if (id == null && !['stop', 'go', 'time', 'undo', 'add', 'drop'].includes(act)) continue; const now = next(); if (!now) continue;
        for (const l of lists(now)) { const b = before.find(b => b.id === l.id); if (b && !equal(b, l) && !stale.has(l.van)) since[l.van] = ++time; }                        // a tap on a true list makes it the newest; a tap on an old list leaves it old
        step(act + ' ' + (['stop', 'go', 'time', 'drop'].includes(act) ? run.head : w ?? ''), now); if (act !== 'undo') for (const n of was) assert.ok(known(day).has(n), 'LOST A NAME ' + n + '\n' + about());
      }
    }
  }
  return count;
}

// A day that starts from last week's lists, with changes before and after the first text, the same text copied again, a list by hand. Then the phone loses everything, and she puts in the last texts: on that day, or on another weekday as those of last week.
// Today and a week later: whatever is not as in the lists before the changes, the sentence stands and names the van; and whoever a text names is on the page
export function weeks(L, { seed, rounds }) {
  const roll = n => (seed = seed * 48271 % 2147483647) % n, pick = a => a[roll(a.length)], count = {}, did = what => { count[what] = (count[what] ?? 0) + 1; };
  for (let round = 0; round < rounds; round++) {
    const chat = [], now = new Date(2027, 0, 5, 13), blocks = t => L.vansIn(L.parse(t).runs).map(v => v.is), about = () => 'week ' + round + '\n' + chat.join('\n----\n'); let day = L.start(L.empty('2027-01-05'), L.paste(L.empty('2026-12-29'), blocks(FIRST)));
    const usual = usualOf(day), copy = ids => { const c = L.copied(day, ids, now); chat.push(c.copied.text); day = L.told(c, true); }, send = alone => { for (let ids; (ids = L.toSend(day).ids).length;) copy(alone ? [ids[0]] : ids); };
    const some = n => { for (let i = n; i--;) {
      const id = pick(Object.keys(day.kids).map(Number)), run = pick(day.runs), w = names([day.kids[id].text])[0];
      day = { off: () => L.off(day, id), one: () => L.off(day, id, [w]), move: () => L.move(day, id, run.id, pick(run.kids.concat(null))), swap: () => L.edit(day, id, w + ' 새' + i + n + '(정문)', true), place: () => L.edit(day, id, day.kids[id].text.replace(/\(.*/, '(후문)')), add: () => L.add(day, run.id, pick(SOME), pick(run.kids.concat(null))), stop: () => L.stop(day, run.id, true), time: () => L.head(day, run.id, pick(VANS[vanOf(run.head)])) }[pick(['off', 'one', 'move', 'move', 'swap', 'place', 'add', 'stop', 'time'])]() ?? day;
    } };
    assert.deepEqual(L.inside(day), [], 'the sentence ends with the start'); some(pick([0, 1, 2])); send(false); for (let n = pick([0, 1, 2]); n--; send(pick([true, false]))) some(pick([1, 2, 4]));
    if (!roll(3)) { did('copied again'); copy([pick(day.runs).id]); } if (!roll(3)) { did('by hand'); const r = pick(day.runs); chat.push([r.head, ...r.kids.map(k => day.kids[k].text).filter(() => roll(3)), pick(SOME)].join('\n')); }
    // the last text of each van, one by one in any order; sometimes one van is left out
    const last = van => chat.findLast(t => read(t).some(b => vanOf(b.head) === van)), is = t => read(last(vanOf(t.head))).some(b => equal(b, t)), out = pick([0, 1, 2, null, null, null]), other = !roll(3); day = L.empty(other ? '2027-01-06' : '2027-01-05'); if (other) did('another weekday');
    for (const van of [0, 1, 2].sort(() => roll(3) - 1).filter(v => v !== out)) { const texts = blocks(last(van)); day = L.paste(day, texts, texts.map(t => is(t) ? other ? 'new' : 'last' : L.hung(day, t, texts) && !L.hung(day, t, texts).old ? 'here' : 'later')); }
    const here = names(Object.values(day.kids).map(k => k.text)); for (const r of day.runs.filter(r => !r.old && !r.off && vanOf(r.head) !== out)) for (const line of L.parse(last(vanOf(r.head))).runs.find(b => vanOf(b.head) === vanOf(r.head)).top.filter(l => l[0] === '❌')) for (const w of names([line.replace(/^❌[^:]*: /u, '')])) { did('taken out'); assert.ok(here.includes(w), 'NAMED IN THE TEXT AND NOWHERE ON THE PAGE ' + w + '\n' + about()); }
    if (other) assert.ok(!day.runs.some(r => r.off), 'CALLED OFF LAST WEEK, OFFERED TODAY\n' + about());
    const said = L.inside(day).map(r => vanOf(r.head)), next = L.start(L.empty('2027-01-13'), day), today = day.runs.map(r => ({ van: vanOf(r.head), head: r.head, old: r.old || r.off, lines: r.kids.filter(k => day.kids[k].state === 'on').map(k => day.kids[k].text) }));
    for (const [when, lists] of [['today', today], ['next week', usualOf(next)]]) for (const l of lists) {
      const u = usual.find(u => u.van === l.van); if (l.old) { did('asked for the list'); continue; } if (equal(u, l)) { did('as before'); continue; } did(when + ' is other'); assert.ok(said.includes(l.van), 'OTHER WITHOUT A WORD, ' + when + ': ' + l.head + ' ' + l.lines + '\n' + about());
    }
  }
  return count;
}
