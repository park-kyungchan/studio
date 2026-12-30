// The van lists of one day. Pure: no screen, no clock of its own. README.md beside this file says how to extend it.
// day = { v: 1, date, from, next, kids: { id: { text, state, of?, then? } }, runs: [{ id, head, off, kids: [id] }], base, sent, copied, before, past }
//   kids    one line as she wrote it. state: 'on' | 'off' (does not ride today; then: rode only on the day this one started from) | 'lost' (fell out of a list, she has not decided). Every kid stands in exactly one run, whatever its state
//   base    the lists before the changes of today: [{ id, head, kids: [[id, text]] }]. The next same weekday starts from these; who only stays away stands in them too
//   sent    { run id: snap() } what the chat says, because she said that she sent it; copied: the text on the clipboard of which she has not said it yet
export const KEY = 'studio-list/', DRAFT = 'studio-list-draft', BROKEN = 'studio-list-broken/';

// ---- her text: a line with a time and a van is a heading, every other line is one kid, nothing is dropped without being named
const clean = s => String(s ?? '').normalize('NFC').replace(/[\u200b\u200e\u200f\u2060\ufeff]/g, '').trim();
const FROM_PC = /^\[[^\]]+\] \[(?:오전|오후) \d{1,2}:\d\d\] ?/;               // what KakaoTalk on a PC puts before each message
const NOBODY = '(타는 아이 없어요)', OURS = /^(?:\[(?:늦게 )?바뀜\]|❌|⭕|✏️|⏰|⛔|↕️|\(타는 아이 없어요\)|-{5,})/u, TOP = /^\[(?:늦게 )?바뀜\]\s*(.+)/, GONE = /^❌ 빠짐:\s*(.+)/u;     // what textOf() wrote on top of an earlier text
const TIME = /(\d{1,2})(?:\s*시(?:\s*(\d{1,2})\s*분|\s*(반))?|:(\d\d))/, HALF_HEAD = line => /\d\s*호차/.test(line) && !/[(（]/.test(line);
export const isHead = line => line.length <= 20 && !/[(（]/.test(line) && TIME.test(line) && (/\d\s*호/.test(line) || !clean(line.replace(TIME, '')));
// two texts pasted one behind the other without a line break: 가온(정문)5시 2호차 is a child and the heading of the next van
const apiece = raw => { const m = /^(.*[)）])(\d[^()（）]*)$/.exec(raw); return m && isHead(clean(m[2])) && van(m[2]) ? [m[1], m[2]] : [raw]; };
// -> { runs: [{ head, lines, away? }], stray: [line], changed: [{ head, away, list }] }; stray: lines above the first heading, or under one whose time cannot be read: nobody knows their van
//   away     only in a correction of this page: whoever its top says was taken out. A correction comes behind the plain text of its van, however she pasted them
//   changed  corrections without the plain text of that van: what was changed before them nobody can read here. list: false, its van has no list at all (it did not go)
export function parse(text) {
  const runs = [], stray = [], tops = []; let run = null;
  for (const raw of String(text ?? '').split(/\r\n|[\n\r\u2028\u2029]/).flatMap(apiece)) {
    let line = clean(raw); if (FROM_PC.test(line)) { run = null; line = clean(line.replace(FROM_PC, '')); }
    const [, head] = TOP.exec(line) ?? [], [, gone] = GONE.exec(line) ?? [];
    if (head) tops.push({ head, away: [], open: true }); else if (gone) (tops.at(-1)?.away ?? stray).push(gone); else if (/^⛔/.test(line) && tops.length) tops.at(-1).open = false;
    if (!line || OURS.test(line)) continue;
    if (isHead(line)) { const top = tops.find(t => t.open && sameRun(t.head, line)); runs.push(run = { head: line, lines: [], ...(top && { away: top.away }) }); if (top) top.open = false; } else { if (HALF_HEAD(line)) run = null; (run ? run.lines : stray).push(line); }
  }
  const of = (t, plain) => runs.some(r => sameRun(r.head, t.head) && !(plain && r.away));
  return { runs: runs.sort((a, b) => !!a.away - !!b.away), stray, changed: tops.filter(t => !of(t, true)).map(t => ({ head: t.head, away: t.away, list: of(t) })) };
}
// minutes after midnight; the vans go from noon to the evening, so 1 to 7 is the afternoon. null: no time in it
export function minutes(head) { const m = TIME.exec(head); return m && (m[1] % 12 + (m[1] % 12 < 8 ? 12 : 0)) * 60 + (m[3] ? 30 : +(m[2] ?? m[4] ?? 0)); }
export const retimed = (head, at) => head.replace(TIME, (...m) => (Math.floor(at / 60) % 12 || 12) + (m[4] ? ':' + String(at % 60).padStart(2, '0') : '시' + (at % 60 ? at % 60 + '분' : '')));
const van = head => /(\d+)\s*호/.exec(head)?.[1] ?? '';
const sameRun = (a, b) => a === b || (minutes(a) != null && minutes(a) === minutes(b) && van(a) === van(b));
export { van };

// ---- the words of a line before the bracket. They are never called a name: what they are, she knows
export const front = text => clean(text.split(/[(（]/)[0]) || text;
export const words = text => front(text).split(/[\s,]+/).filter(Boolean);
const tail = text => text.slice(text.startsWith(front(text)) ? front(text).length : 0);
const without = (text, some) => words(text).filter(w => !some.includes(w)).join(/,/.test(front(text)) ? ', ' : ' ') + tail(text);
const only = (text, some) => some.length === words(text).length ? text : without(text, words(text).filter(w => !some.includes(w)));
export const missing = (old, now) => words(old).filter(w => !words(now).includes(w));

// ---- the day and what can be done to it: every act gives a new day, or null when it is not possible
export const empty = date => ({ v: 1, date, from: null, next: 1, kids: {}, runs: [], base: [], sent: {}, copied: null, before: null, past: [] });
const LISTS = ['from', 'kids', 'runs', 'base'], STEPS = 30;
const change = (day, label, act) => {
  const d = structuredClone(day); if (act(d) === false) return null;
  return { ...d, before: null, past: [...day.past.slice(1 - STEPS), { label, ...Object.fromEntries(LISTS.map(k => [k, day[k]])) }] };
};
// What was sent stays sent: an undo changes the lists and never what the chat says. A run that the chat knows cannot vanish. -> the label, or null
export const undoable = day => { const last = day.past.at(-1); return last && Object.keys({ ...day.sent, ...day.copied?.runs }).every(id => last.runs.some(r => r.id === +id)) ? last.label : null; };
export const undo = day => { if (undoable(day) == null) return null; const { label, ...lists } = day.past.at(-1); return { ...day, ...lists, before: null, past: day.past.slice(0, -1) }; };

export const holder = (day, id) => day.runs.find(r => r.kids.includes(id));
const put = (d, id, run, before) => {
  for (const r of d.runs) r.kids = r.kids.filter(k => k !== id);
  const to = d.runs.find(r => r.id === run), i = before == null ? -1 : to.kids.indexOf(before); to.kids.splice(i < 0 ? to.kids.length : i, 0, id);
};
const born = (d, text, run, before, state = 'on') => { const id = d.next++; d.kids[id] = { text, state }; put(d, id, run, before); return id; };
// Two children on one line, one of them stays away: that one gets a line of its own behind it, with the same bracket
const apart = (d, id, some) => {
  const kid = d.kids[id], rest = missing(kid.text, some?.join(' ') ?? ''); if (!some?.length || !rest.length || rest.length === words(kid.text).length) return id;
  const run = holder(d, id), one = born(d, without(kid.text, rest), run.id, run.kids[run.kids.indexOf(id) + 1]), was = kid.text;
  kid.text = without(was, some); d.kids[one].of = { id, was, rest: kid.text }; return one;
};
const ride = (d, id) => { d.kids[id].state = 'on'; delete d.kids[id].then; };
const called = (day, id, some) => some?.length ? some.join(' ') : front(day.kids[id].text);
export const off = (day, id, some) => change(day, called(day, id, some) + ' 안 타요', d => { d.kids[apart(d, id, some)].state = 'off'; });
// The two become one line again only when neither half has changed since and the chat does not have them on two lines
export const on = (day, id) => change(day, called(day, id) + ' 다시 타요', d => {
  const { of, text } = d.kids[id], first = d.kids[of?.id], told = Object.values({ ...d.sent, ...d.copied?.runs }).some(s => s.kids.some(k => k[0] === id));
  if (!told && first?.state === 'on' && first.text === of.rest && of.rest === without(of.was, words(text)) && text === without(of.was, words(of.rest)) && holder(d, id) === holder(d, of.id)) { first.text = of.was; const r = holder(d, id); r.kids = r.kids.filter(k => k !== id); delete d.kids[id]; } else ride(d, id);
});
export const move = (day, id, run, before, some) => change(day, called(day, id, some) + ' 옮기기', d => { const one = apart(d, id, some); if (before === one) return false; ride(d, one); put(d, one, run, before); });
// all who lost their van go the same way: into one van, or nowhere (run: null)
export const together = (day, ids, run) => change(day, run ? '모두 옮기기' : '모두 안 타요', d => { for (const id of ids) if (run) { ride(d, id); put(d, id, run); } else d.kids[id].state = 'off'; });
// the same words before the bracket on another van of today: the same child fetched and brought home, or another one. She is asked
export const others = (day, text, id) => day.runs.filter(r => !r.off).flatMap(r => r.kids).filter(k => k !== id && day.kids[k].state === 'on' && front(day.kids[k].text) === front(text));
export const add = (day, run, text, before) => clean(text) ? change(day, front(clean(text)) + ' 넣기', d => {
  const again = Object.keys(d.kids).map(Number).find(id => d.kids[id].text === clean(text) && (d.kids[id].state !== 'on' || holder(d, id).off));      // she does not ride, or fell out: the same child comes back
  if (again) { ride(d, again); put(d, again, run, before); } else born(d, clean(text), run, before);
}) : null;
// away: the words that left the line are another child and wait for her decision
export const edit = (day, id, text, away) => clean(text) && clean(text) !== day.kids[id].text ? change(day, called(day, id) + ' 고치기', d => {
  const old = d.kids[id].text, now = clean(text), gone = missing(old, now), run = holder(d, id);
  if (away && gone.length === words(old).length) { born(d, now, run.id, id); d.kids[id].state = 'lost'; return; }
  d.kids[id].text = now; if (away && gone.length) d.kids[born(d, without(old, words(now)), run.id, run.kids[run.kids.indexOf(id) + 1], 'lost')].of = { id, was: old, rest: now };
}) : null;
export const head = (day, id, text) => isHead(clean(text)) ? change(day, '차 시각', d => { d.runs.find(r => r.id === id).head = clean(text); }) : null;
export const stop = (day, id, off) => change(day, day.runs.find(r => r.id === id).head + (off ? ' 안 가요' : ' 다시 가요'), d => { d.runs.find(r => r.id === id).off = off; });
// The texts she pasted. A run that is here already takes the new text; whoever stood in it and is not in the text is lost until she decides;
// so is whoever the top of a correction names and no pasted list holds, and the usual list keeps that child
export const paste = (day, runs) => runs.length ? change(day, '글 붙여 넣기', d => {
  for (const { head, lines } of runs) {
    let run = d.runs.find(r => sameRun(r.head, head)); const fresh = !run; if (fresh) d.runs.push(run = { id: d.next++, head, off: false, kids: [] });
    const old = run.kids.slice(), find = ok => { const i = old.findIndex(id => ok(d.kids[id].text)); return i < 0 ? null : old.splice(i, 1)[0]; }, now = lines.map(t => [t, find(o => o === t)]);
    for (const n of now) n[1] ??= find(o => front(o) === front(n[0]));
    old.filter(id => d.kids[id].state === 'on').forEach(id => { d.kids[id].state = 'lost'; }); Object.assign(run, { head, off: false, kids: old });
    for (const [text, id] of now) {
      const again = id ?? Object.keys(d.kids).map(Number).find(k => d.kids[k].text === text && d.kids[k].state !== 'on');
      if (again) { d.kids[again].text = text; ride(d, again); put(d, again, run.id); } else born(d, text, run.id);
    }
    if (fresh && !d.from) d.base.push(whole(d, run));
  }
  for (const { head, away = [] } of runs) for (const line of away) {
    const [text, to] = line.split(' → '), run = d.runs.find(r => sameRun(r.head, head)); if ((to ? Object.values(d.kids) : run.kids.map(id => d.kids[id])).some(k => k.text === text)) continue;
    const id = born(d, text, run.id, null, 'lost'); if (!d.from) d.base.find(r => r.id === run.id)?.kids.push([id, text]);
  }
}) : null;

// who stands in no list and is not marked as staying away
export const lost = day => day.runs.flatMap(r => r.kids.filter(id => day.kids[id].state === 'lost' || (r.off && day.kids[id].state === 'on')));
export const sorted = day => [...day.runs].sort((a, b) => (minutes(a.head) ?? 0) - (minutes(b.head) ?? 0));

// ---- the chat: what it says, how today differs from it, the text
const riders = (day, run) => run.off ? [] : run.kids.filter(id => day.kids[id].state === 'on');
const whole = (day, run) => ({ id: run.id, head: run.head, kids: run.kids.filter(id => !day.kids[id].then).map(id => [id, day.kids[id].text]) });
const snap = (day, run) => ({ head: run.head, off: run.off, kids: riders(day, run).map(id => [id, day.kids[id].text]) });
const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
// 'new' (the chat has no text of it), 'same', 'changed', 'none' (does not go, and nobody was told of it)
export const status = (day, run) => { const s = day.sent[run.id]; return !s ? run.off ? 'none' : 'new' : same(s, snap(day, run)) ? 'same' : 'changed'; };
export const toSend = day => { const of = s => sorted(day).filter(r => status(day, r) === s).map(r => r.id), changed = of('changed'); return changed.length ? { changed: true, ids: changed } : { changed: false, ids: of('new') }; };
const cameOff = (day, id) => Object.keys(day.kids).map(Number).filter(k => { for (let { of } = day.kids[k]; of; of = day.kids[of.id]?.of) if (of.id === id) return true; return false; });
// what stands on top: whoever was taken out, was added or reads otherwise since the text she last sent
export const LATE = 20;                                                        // minutes before the departure
export function top(day, run, now) {
  const s = day.sent[run.id], n = snap(day, run); if (!s || same(s, n)) return [];
  const left = now ? minutesTo(run, now) : null, mark = left != null && left < LATE ? '[늦게 바뀜] ' : '[바뀜] '; if (n.off) return [mark + s.head, '⛔ 오늘 안 가요'];
  const was = new Map(s.kids), is = new Map(n.kids), out = [], more = [], other = [], parted = new Set(), order = [];
  const gone = (text, some, id) => { const to = day.kids[id]?.state === 'on' && holder(day, id); out.push('❌ 빠짐: ' + only(text, some) + (to && !to.off && to !== run ? ' → ' + to.head : '')); };
  const reads = (old, now) => {                                                // one line, then and now
    if (old === now) return; const left = missing(old, now), came = missing(now, old);
    if (tail(old) !== tail(now) || !left.length === !came.length) other.push('✏️ 고침: ' + old + ' → ' + now); else if (left.length) gone(old, left); else more.push('⭕ 추가: ' + only(now, came));
  };
  for (const [id, text] of was) {                                              // whoever left a shared line is compared with that part of it, and goes by the van of its own
    const now = is.get(id), here = []; let rest = words(text);
    for (const k of now === text ? [] : cameOff(day, id)) {
      const some = rest.filter(w => words(day.kids[k].text).includes(w) && !words(now ?? '').includes(w)); if (!some.length) continue;
      rest = rest.filter(w => !some.includes(w)); if (!is.has(k)) { gone(text, some, k); continue; }
      parted.add(k); here.push([k, words(text).indexOf(some[0])]); reads(only(text, some), is.get(k));
    }
    if (now == null) { if (rest.length) gone(text, rest, id); } else { here.push([id, words(text).indexOf(rest[0])]); if (rest.length) reads(only(text, rest), now); else more.push('⭕ 추가: ' + now); }
    order.push(...here.sort((a, b) => a[1] - b[1]).map(h => h[0]));
  }
  for (const [id, text] of is) if (!was.has(id) && !parted.has(id)) more.push('⭕ 추가: ' + text);
  for (const line of [...more]) { const i = out.indexOf(line.replace('⭕ 추가', '❌ 빠짐')); if (i >= 0) { out.splice(i, 1); more.splice(more.indexOf(line), 1); } }       // the same words and place, only on another line
  const names = v => v.kids.flatMap(([, text]) => words(text)), once = (w, v) => names(v).filter(x => x === w).length === 1, row = (a, b) => names(a).filter(w => once(w, a) && once(w, b));      // a line put in anew has a new id: the names tell the order too
  const says = [...(s.off ? ['⭕ 다시 가요'] : []), ...(s.head !== n.head ? ['⏰ 시각: ' + s.head + ' → ' + n.head] : []), ...out, ...more, ...other, ...(same(order, [...is.keys()].filter(id => was.has(id) || parted.has(id))) && same(row(s, n), row(n, s)) ? [] : ['↕️ 순서가 바뀌었어요'])];
  return [mark + n.head, ...(says.length ? says : ['✏️ 줄만 나누거나 합쳤어요. 타는 아이는 같아요'])];
}
export function textOf(day, ids, now) {
  const runs = sorted(day).filter(r => ids.includes(r.id)), tops = runs.map(r => top(day, r, now)).filter(t => t.length);
  return [...tops, ...runs.filter(r => !r.off).map(r => { const kids = snap(day, r).kids.map(k => k[1]); return [r.head, ...(kids.length ? kids : [NOBODY])]; })].map(b => b.join('\n')).join('\n\n');
}
export const copied = (day, ids, now) => ({ ...day, before: null, copied: { at: now.toISOString(), text: textOf(day, ids, now), runs: Object.fromEntries(day.runs.filter(r => ids.includes(r.id)).map(r => [r.id, snap(day, r)])) } });
export const told = (day, yes) => day.copied && { ...day, sent: yes ? { ...day.sent, ...day.copied.runs } : day.sent, copied: null, before: yes ? { sent: day.sent, copied: day.copied } : null };
// she pasted what stands in the chat already
export const heard = (day, ids) => ({ ...day, before: { sent: day.sent, copied: null }, sent: { ...day.sent, ...Object.fromEntries(day.runs.filter(r => ids.includes(r.id)).map(r => [r.id, snap(day, r)])) } });
export const untold = day => day.before && { ...day, ...day.before, before: null };
export const minutesTo = (run, now) => { const at = minutes(run.head); return at == null ? null : at - now.getHours() * 60 - now.getMinutes(); };

// ---- the next same weekday: from the lists before the changes of that day; what was changed only then is named, and she says what holds again
const inBase = (day, id) => day.base.find(r => r.kids.some(k => k[0] === id)), root = (day, id) => { const of = day.kids[id].of; return of && day.kids[of.id] ? root(day, of.id) : id; };
// What is so today is so from now on: the usual list takes the child as it is. Not for half a line, and only onto a van that goes every week
export function keep(day, id) {
  const kid = day.kids[id], run = holder(day, id), from = inBase(day, id); if (kid.state === 'lost' || kid.of || Object.values(day.kids).some(k => k.of?.id === id) || !day.base.some(r => r.id === run.id)) return null;
  if (kid.state === 'off' ? !from : from?.id === run.id && from.kids.some(k => k[0] === id && k[1] === kid.text)) return null;
  return change(day, called(day, id) + ' 앞으로도', d => {
    for (const r of d.base) r.kids = r.kids.filter(k => k[0] !== id); if (kid.state === 'off') return;
    const to = d.base.find(r => r.id === run.id), next = run.kids.slice(run.kids.indexOf(id) + 1).map(n => to.kids.findIndex(k => k[0] === n)).find(i => i >= 0); to.kids.splice(next ?? to.kids.length, 0, [id, kid.text]);
  });
}
// -> [{ key, head, name?, say }]; one line that became two is one item: half of it chosen would lose a child or double it
export function onlyThen(day) {
  const items = new Map(), put = (key, head, name, say) => { const i = items.get(key) ?? { key, head, name, say: [] }; i.say.push(...say); if (i.say.length) items.set(key, i); };
  for (const run of sorted(day)) {
    const was = day.base.find(r => r.id === run.id); put('r' + run.id, (was ?? run).head, undefined, [...(was ? [] : ['이날만 간 차']), ...(run.off ? ['안 갔어요'] : []), ...(was && was.head !== run.head ? [was.head + ' → ' + run.head] : [])]);
    const usual = (was?.kids ?? []).map(k => k[0]).filter(id => run.kids.includes(id)); if (!same(usual, run.kids.filter(id => usual.includes(id)))) put('o' + run.id, was.head, undefined, ['다른 순서로 탔어요']);
    for (const id of run.kids) {
      const kid = day.kids[id], from = inBase(day, id), first = root(day, id), source = inBase(day, first), old = from?.kids.find(k => k[0] === id)[1];
      if (kid.state === 'lost') continue;
      if (from) put('k' + id, from.head, old, [...(kid.state === 'off' ? ['안 탔어요'] : from.id !== run.id ? [run.head + '에 탔어요'] : []), ...(old !== kid.text && (missing(kid.text, old).length || !Object.values(day.kids).some(k => k.of?.id === id)) ? ['고침: ' + kid.text] : [])]);
      else if (source && first !== id) put('k' + first, source.head, source.kids.find(k => k[0] === first)[1], [front(kid.text) + (kid.state === 'off' ? ' 안 탔어요' : ' ' + run.head + '에 탔어요')]);
      else if (was && kid.state === 'on') put('k' + id, run.head, kid.text, ['추가']);
    }
  }
  return [...items.values()].map(i => ({ ...i, say: i.say.join(', ') }));
}
export const start = (day, old, chosen = []) => change(day, '명단으로 시작', d => {
  if (d.runs.length) return false;
  Object.assign(d, { from: old.date, next: Math.max(d.next, old.next), kids: {}, runs: old.base.map(({ id, head, kids }) => ({ id, head, off: false, kids: kids.map(k => k[0]) })) });
  for (const r of old.base) for (const [id, text] of r.kids) d.kids[id] = { text, state: 'on' };
  const at = run => d.runs.find(r => r.id === run.id) ?? d.runs[d.runs.push({ ...run, kids: [] }) - 1];
  for (const run of old.runs) {
    const all = chosen.includes('r' + run.id) && !old.base.some(r => r.id === run.id); if (chosen.includes('r' + run.id)) Object.assign(at(run), { head: run.head, off: run.off });
    run.kids.forEach((id, i) => {
      const { text, state } = old.kids[id], fresh = state === 'on' && !d.kids[id], picked = chosen.includes('k' + root(old, id)) || (all && fresh);
      if (!(picked || (fresh && !inBase(old, root(old, id)) && old.base.some(r => r.id === run.id)))) return;
      const to = at(run); d.kids[id] = picked ? { text, state } : { text, state: 'off', then: true };        // who was added only then hangs there as a hook, in sight
      put(d, id, run.id, run.kids.slice(i + 1).find(k => to.kids.includes(k)));
    });
  }
  for (const run of old.runs.filter(r => chosen.includes('o' + r.id))) { const to = at(run), row = run.kids.filter(id => to.kids.includes(id)); let i = 0; to.kids = to.kids.map(id => row.includes(id) ? row[i++] : id); }
  d.base = d.runs.map(r => whole(d, r));
});

// ---- what the phone keeps: one record for each day, so that a broken one takes no other with it
export const dateOf = now => now.getFullYear() + '-' + String(now.getMonth() + 1).padStart(2, '0') + '-' + String(now.getDate()).padStart(2, '0');
const STATES = ['on', 'off', 'lost'], ids = d => d.runs.flatMap(r => r.kids);
const sound = (d, date) => d?.v === 1 && d.date === date && [d.runs, d.base, d.past].every(Array.isArray) && Number.isInteger(d.next) && !!d.sent && Object.values(d.kids).every(k => typeof k.text === 'string' && STATES.includes(k.state))
  && d.runs.every(r => typeof r.head === 'string') && new Set(ids(d)).size === ids(d).length && ids(d).length === Object.keys(d.kids).length && ids(d).every(id => d.kids[id]);
// -> { day } (null: nothing kept) or { broken: true }: something is there and nobody may take it for "nothing"
export function load(store, date) { try { const s = store.getItem(KEY + date); if (s == null) return { day: null }; const day = JSON.parse(s); return sound(day, date) ? { day } : { broken: true }; } catch { return { broken: true }; } }
// true only when the store gives back what was written
export function save(store, day) { try { const s = JSON.stringify(day); store.setItem(KEY + day.date, s); return store.getItem(KEY + day.date) === s; } catch { return false; } }
// a record nobody can read gets a copy of its own before anything is written in its place; false: it has none, so it stays
export function aside(store, date, name) { try { const s = store.getItem(KEY + date); store.setItem(BROKEN + name, s); return s != null && store.getItem(BROKEN + name) === s; } catch { return false; } }
// the earlier days, the newest first
export const earlier = (store, date) => { try { return store.keys().filter(k => k.startsWith(KEY)).map(k => k.slice(KEY.length)).filter(k => k < date).sort().reverse(); } catch { return []; } };
export const weekday = date => new Date(date + 'T12:00').getDay();
