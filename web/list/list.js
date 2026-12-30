// The van lists of one day. Pure: no screen, no clock of its own. README.md beside this file says how to extend it.
// day = { v: 1, date, from, next, kids: { id: { text, state, of?, then? } }, runs: [{ id, head, off, old?, top?, kids: [id] }], base, sent, copied, before, past }
//   kids    one line as she wrote it. state: 'on' | 'off' (does not ride today; then: rode only on the day this one started from) | 'lost' (fell out of a list, she has not decided). Every kid stands in exactly one run, whatever its state
//   old     the page has no list of this van that counts: she said that the chat has a later one, or none was ever put in. Only a text that she puts in ends it. Such a van shows no child, takes none, and its list is never offered as a text
//   top     the lines on top of the corrected text that the usual list of this van was read from: that list has the changes of that day in it, see inside()
//   base    the lists before the changes of today: [{ id, head, kids: [[id, text]] }]. The next same weekday starts from these; who only stays away stands in them too
//   sent    { run id: snap() } the last text of that van in the chat, because she said so; copied: the text on the clipboard of which she has not said it yet
export const KEY = 'studio-list/', DRAFT = 'studio-list-draft', BROKEN = 'studio-list-broken/';

// ---- her text: a line with a time and a van is a heading, every other line is one kid, nothing is dropped without being named
const clean = s => String(s ?? '').normalize('NFC').replace(/[\u200b\u200e\u200f\u2060\ufeff]/g, '').trim();
const FROM_PC = /^\[[^\]]+\] \[(?:오전|오후) \d{1,2}:\d\d\] ?/;               // what KakaoTalk on a PC puts before each message
const NOBODY = '(타는 아이 없어요)', TOP = /^\[(?:늦게 )?바뀜\]\s*(.+)/, OURS = /^(?:❌|⭕|✏|⏰|⛔|↕|\(타는 아이 없어요\)|-{5,})/u;     // what textOf() wrote around the lists
const TIME = /(\d{1,2})(?:\s*시(?:\s*(\d{1,2})\s*분|\s*(반))?|:(\d\d))/, HALF_HEAD = line => /\d\s*호차/.test(line) && !/[(（]/.test(line);
export const isHead = line => line.length <= 20 && !/[(（]/.test(line) && TIME.test(line) && (/\d\s*호/.test(line) || !clean(line.replace(TIME, '')));
// two texts pasted one behind the other without a line break: 가온(정문)5시 2호차 is a child and the heading of the next van
const apiece = raw => { const m = /^(.*[)）])(\d[^()（）]*)$/.exec(raw); return m && isHead(clean(m[2])) && van(m[2]) ? [m[1], m[2]] : [raw]; };
// -> { runs: [{ head, lines, off, was, top, n }], stray: [line], cut: [head] }, one run for each list in the box
//   off, was, top   what a corrected text says above its list: the van does not go; its time before; every line of it, as it stands    n  which text of the box it stands in
//   stray  lines above the first heading, or under one whose time cannot be read: nobody knows their van    cut  a top without its list
export function parse(text) {
  const runs = [], stray = [], cut = []; let run = null, tops = [], top = null, n = 0;
  const close = () => { cut.push(...tops.map(t => t.head)); tops = []; top = run = null; n++; };
  for (const raw of String(text ?? '').replace(/(\S)(?=\[(?:늦게 )?바뀜\] )/gu, '$1\n').split(/\r\n|[\n\r\u{2028}\u{2029}]/u).flatMap(apiece)) {
    let line = clean(raw); if (FROM_PC.test(line)) { close(); line = clean(line.replace(FROM_PC, '')); }
    const [, head] = TOP.exec(line) ?? [], [, sign, rest] = /^(❌|⏰)[^:]*: (.+?)(?: → .+)?$/u.exec(line) ?? [];
    if (head) { if (run) close(); tops.push(top = { head, top: [] }); continue; }
    if (sign === '⏰' && top) top.was = rest; if (sign === '❌' && !top) stray.push(rest); if (top && !run && /^[❌⭕✏⏰↕]/u.test(line)) top.top.push(line);
    if (/^⛔/u.test(line) && top) { runs.push({ head: top.head, lines: [], off: true, was: top.was, top: [], n }); tops = tops.filter(t => t !== top); }
    if (!line || OURS.test(line)) continue;
    if (!isHead(line)) { if (HALF_HEAD(line)) run = null; (run ? run.lines : stray).push(line); continue; }
    const own = tops.find(t => sameRun(t.head, line)); if (!own && top) close(); tops = tops.filter(t => t !== own);
    runs.push(run = { head: line, lines: [], off: false, was: own?.was, top: own?.top ?? [], n });
  }
  close(); return { runs, stray, cut };
}
// minutes after midnight; the vans go from noon to the evening, so 1 to 7 is the afternoon. null: no time in it
export function minutes(head) { const m = TIME.exec(head); return m && (m[1] % 12 + (m[1] % 12 < 8 ? 12 : 0)) * 60 + (m[3] ? 30 : +(m[2] ?? m[4] ?? 0)); }
export const retimed = (head, at) => head.replace(TIME, (...m) => (Math.floor(at / 60) % 12 || 12) + (m[4] ? ':' + String(at % 60).padStart(2, '0') : '시' + (at % 60 ? at % 60 + '분' : '')));
const van = head => /(\d+)\s*호/.exec(head)?.[1] ?? '';
const sameRun = (a, b) => a === b || (minutes(a) != null && minutes(a) === minutes(b) && van(a) === van(b));
export { van };
// what a list says, letter for letter; agree() is the only way in which two lists are compared
export const says = v => v.off ? 'off' : JSON.stringify([v.head, ...(v.lines ?? v.kids.map(k => k[1]))]);
const agree = (a, b) => says(a) === says(b);
// The lists of the box, van by van: the heading is the van, or the time before that a corrected text names. Of two lists of one van she says which one is later, the page never does. An answer belongs to the lists she saw
// -> [{ key, texts, is }]; is: the text that counts, undefined until she has said it
export function vansIn(runs, answers = {}) {
  const vans = [], of = (r, ok) => vans.find(v => v.texts.some(t => ok(t, r)));
  for (const r of runs) {
    const v = of(r, (t, r) => sameRun(t.head, r.head)) ?? of(r, (t, r) => t.n !== r.n && (sameRun(t.head, r.was) || sameRun(t.was, r.head))) ?? vans[vans.push({ texts: [], top: new Set() }) - 1];
    for (const line of r.top) v.top.add(line); if (!v.texts.some(t => agree(t, r))) v.texts.push({ ...r });
  }
  for (const v of vans) { v.key = JSON.stringify(v.texts.map(says).sort()); v.is = v.texts.length > 1 ? v.texts.find(t => says(t) === answers[v.key]) : v.texts[0]; for (const t of v.texts) Object.assign(t, { rival: v.texts.length > 1, top: [...v.top] }); }             // whichever counts, all that the tops say of the van is kept
  return vans;
}
// the van that hangs here already for a text
export const hung = (day, text, texts = []) => day.runs.find(r => sameRun(r.head, text.head)) ?? day.runs.find(r => sameRun(r.head, text.was) && !texts.some(t => t !== text && sameRun(t.head, text.was)));
export const differs = (day, run, text) => !agree(snap(day, run), text);

// ---- the words of a line before the bracket. They are never called a name: what they are, she knows
export const front = text => clean(text.split(/[(（]/)[0]) || text;
export const words = text => front(text).split(/[\s,]+/).filter(Boolean);
const tail = text => text.slice(text.startsWith(front(text)) ? front(text).length : 0);
const without = (text, some) => words(text).filter(w => !some.includes(w)).join(/,/.test(front(text)) ? ', ' : ' ') + tail(text);
const only = (text, some) => some.length === words(text).length ? text : without(text, words(text).filter(w => !some.includes(w)));
export const missing = (old, now) => words(old).filter(w => !words(now).includes(w));
const akin = (a, b) => tail(a) === tail(b) && words(a).some(w => words(b).includes(w));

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
const rides = (day, id) => { const r = holder(day, id); return day.kids[id].state === 'on' && !!r && !r.off && !r.old; }, closed = (day, run) => day.runs.some(r => r.id === run && r.old);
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
  if (closed(d, holder(d, id).id)) return false;
  const { of, text } = d.kids[id], first = d.kids[of?.id], told = Object.values({ ...d.sent, ...d.copied?.runs }).some(s => s.kids.some(k => k[0] === id));
  if (!told && first?.state === 'on' && first.text === of.rest && of.rest === without(of.was, words(text)) && text === without(of.was, words(of.rest)) && holder(d, id) === holder(d, of.id)) { first.text = of.was; const r = holder(d, id); r.kids = r.kids.filter(k => k !== id); delete d.kids[id]; } else ride(d, id);
});
export const move = (day, id, run, before, some) => change(day, called(day, id, some) + ' 옮기기', d => { if (closed(d, run)) return false; const one = apart(d, id, some); if (before === one) return false; ride(d, one); put(d, one, run, before); });
// all who lost their van go the same way: into one van, or nowhere (run: null)
export const together = (day, ids, run) => change(day, run ? '모두 옮기기' : '모두 안 타요', d => { if (closed(d, run)) return false; for (const id of ids) if (run) { ride(d, id); put(d, id, run); } else d.kids[id].state = 'off'; });
// the same words before the bracket on another van of today: the same child fetched and brought home, or another one. She is asked
export const others = (day, text, id) => day.runs.flatMap(r => r.kids).filter(k => k !== id && rides(day, k) && front(day.kids[k].text) === front(text));
export const add = (day, run, text, before) => clean(text) ? change(day, front(clean(text)) + ' 넣기', d => {
  if (closed(d, run)) return false;
  const again = Object.keys(d.kids).map(Number).find(id => d.kids[id].text === clean(text) && !rides(d, id));      // she does not ride, or fell out: the same child comes back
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
// a van without a list that nobody waits for, because it goes at another time now: it only leaves this page. Not one that the chat heard of from here
export const drop = (day, id) => day.runs.some(r => r.id === id && r.old && !r.kids.length) && !day.sent[id] && !day.copied?.runs[id] ? change(day, '차 빼기', d => { d.runs = d.runs.filter(r => r.id !== id); }) : null;
// The texts she puts in, one for each van (vansIn), and her word on each. A text goes in only as the newest one of its van:
//   'last'   it is the last one in the chat: from now on the chat says what hangs here
//   'new'    it is newer than the chat: nothing of the van was sent today, or she has just written it
//   'later'  the chat has a later one: this one stays out, and the van waits for that one (old)
//   'here'   what hangs here is later: this one stays out
// Whoever stood in the van and is not in its text is lost until she decides. No step back leads behind what she said of the chat
export const paste = (day, texts, said = []) => {
  if (!texts.length || day.copied) return null; if (texts.every((_, i) => said[i] === 'here')) return day;
  const next = change(day, '글 붙여 넣기', d => {
    const places = texts.map(t => hung(day, t, texts)?.id), into = [];
    texts.forEach((t, i) => {
      const word = said[i] ?? 'new'; let run = d.runs.find(r => r.id === places[i]); if (word === 'here') return;
      const fresh = !run; if (fresh) d.runs.push(run = { id: d.next++, head: t.head, off: false, kids: [] });
      if (word === 'later') { Object.assign(run, { off: false, old: true }); delete d.sent[run.id]; return; }
      Object.assign(run, { head: t.head, off: !!t.off }); if (!t.off) delete run.old; else if (fresh) run.old = true; into.push({ t, run, word });
    });
    // everybody gets down first, then everybody gets a place: a child that was moved is the same child
    const lists = into.filter(p => !p.t.off), down = new Map(lists.flatMap(({ run }) => run.kids.splice(0).map(id => [id, run]))), rows = lists.flatMap(({ t, run }) => t.lines.map(text => ({ text, run }))), parted = [];
    for (const ok of [(a, b) => a === b, (a, b) => front(a) === front(b), akin]) for (const row of rows) { row.id ??= [...down.keys()].find(id => down.get(id) === row.run && ok(d.kids[id].text, row.text)); down.delete(row.id); }
    for (const row of rows) {
      row.id ??= Object.keys(d.kids).map(Number).find(id => d.kids[id].text === row.text && (down.has(id) || (holder(d, id) && !rides(d, id)))); down.delete(row.id);
      if (row.id == null) { row.fresh = true; born(d, row.text, row.run.id); continue; }
      const kid = d.kids[row.id]; if (missing(kid.text, row.text).length) parted.push({ ...row, was: { ...kid } }); kid.text = row.text; ride(d, row.id); put(d, row.id, row.run.id);
    }
    // of a shared line only those fell out who ride on no other line of the texts
    const gone = (text, run) => words(text).filter(w => !rows.some(r => (r.run === run || r.fresh) && tail(r.text) === tail(text) && words(r.text).includes(w))), fell = state => state === 'on' ? 'lost' : state;
    for (const { id, run, text, was } of parted) { const some = gone(was.text, run); if (some.length) d.kids[born(d, only(was.text, some), run.id, null, fell(was.state))].of = { id, was: was.text, rest: text }; }
    for (const [id, run] of down) { const kid = d.kids[id], some = gone(kid.text, run); if (!some.length) { delete d.kids[id]; continue; } Object.assign(kid, { text: only(kid.text, some), state: fell(kid.state) }); run.kids.push(id); }
    // whom the top names as taken out: a hook in sight; who went over to a van whose list does not have the child: on the floor. Both are in the usual list
    for (const { t, run } of lists) for (const line of t.top ?? []) {
      const [, text, over] = /^❌[^:]*: (.+?)( → .+)?$/u.exec(line) ?? []; if (!text) continue; const is = Object.keys(d.kids).map(Number).filter(id => tail(d.kids[id].text) === tail(text) && !missing(text, d.kids[id].text).length), here = is.find(id => run.kids.includes(id) && d.kids[id].state === 'lost');
      if (!is.length) born(d, text, run.id, null, over ? 'lost' : 'off'); else if (here && !over) d.kids[here].state = 'off';
    }
    for (const { t, run, word } of into) {
      if (word === 'last') d.sent[run.id] = snap(d, run); else if (t.rival || (d.sent[run.id] && agree(d.sent[run.id], t))) delete d.sent[run.id];             // the one she did not choose may be the last one in the chat, or the page took this one for it
      const usual = d.base.find(r => r.id === run.id); if (usual ? !usual.kids.length : !d.from) { if (t.top?.length) run.top = t.top; d.base = d.base.filter(r => r !== usual); const list = whole(d, run); d.base.push({ ...list, kids: list.kids.filter(([id]) => !inBase(d, id)) }); }             // who came over from another usual list stays in that one
    }
  });
  return said.some(word => word === 'last' || word === 'later') ? { ...next, past: [] } : next;
};

// who stands in no list and is not marked as staying away
export const lost = day => day.runs.flatMap(r => r.kids.filter(id => day.kids[id].state === 'lost' || (r.off && day.kids[id].state === 'on')));
export const sorted = day => [...day.runs].sort((a, b) => (minutes(a.head) ?? 0) - (minutes(b.head) ?? 0));

// ---- the chat: what it says, how today differs from it, the text
const riders = (day, run) => run.off || run.old ? [] : run.kids.filter(id => day.kids[id].state === 'on');
const whole = (day, run) => ({ id: run.id, head: run.head, kids: run.kids.filter(id => !day.kids[id].then).map(id => [id, day.kids[id].text]) });
const snap = (day, run) => ({ head: run.head, off: run.off, kids: riders(day, run).map(id => [id, day.kids[id].text]) });
const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
// 'same': the last text in the chat says what hangs here. 'changed': it says something else. 'new': the page knows of none there today; so also a van that does not go is told, because people may wait for it. 'old': see above
export const status = (day, run) => { const s = day.sent[run.id], now = snap(day, run); return run.old && !run.off ? 'old' : !s ? 'new' : [s, day.copied?.runs[run.id] ?? s].every(t => agree(t, now)) ? 'same' : 'changed'; };             // as long as she has not said whether the copied text was sent, the chat may have either
export const having = (day, is) => sorted(day).filter(r => status(day, r) === is).map(r => r.id);
export const toSend = day => { const changed = having(day, 'changed'); return changed.length ? { changed: true, ids: changed } : { changed: false, ids: having(day, 'new') }; };
const cameOff = (day, id) => Object.keys(day.kids).map(Number).filter(k => { for (let { of } = day.kids[k]; of; of = day.kids[of.id]?.of) if (of.id === id) return true; return false; });
// what stands on top: whoever was taken out, was added or reads otherwise since the text she last sent
export const LATE = 20;                                                        // minutes before the departure
export function top(day, run, now) {
  const s = day.sent[run.id], n = snap(day, run); if (!n.off && (!s || agree(s, n))) return [];
  const left = now ? minutesTo(run, now) : null, mark = left != null && left < LATE ? '[늦게 바뀜] ' : '[바뀜] '; if (n.off) return [mark + (s ?? n).head, '⛔ 오늘 안 가요'];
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
export const copied = (day, ids, now) => having(day, 'old').some(id => ids.includes(id)) ? null : { ...day, before: null, copied: { at: now.toISOString(), text: textOf(day, ids, now), runs: Object.fromEntries(day.runs.filter(r => ids.includes(r.id)).map(r => [r.id, snap(day, r)])) } };
export const told = (day, yes) => day.copied && { ...day, sent: yes ? { ...day.sent, ...day.copied.runs } : day.sent, copied: null, before: yes ? { sent: day.sent, copied: day.copied } : null };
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
    const was = day.base.find(r => r.id === run.id); put('r' + run.id, (was ?? run).head, undefined, [...(was ? [] : [run.old ? '명단을 안 넣은 차' : '이날만 간 차']), ...(run.off ? ['안 갔어요'] : []), ...(was && was.head !== run.head ? [was.head + ' → ' + run.head] : [])]);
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
// The usual list of a van that was read from a corrected text has the changes of that day in it: the page only says which, and she decides after the start. Who was taken out is in the list again, but nobody knows at which place
export const inside = day => sorted(day).filter(r => r.top).map(r => ({ head: r.head, lines: r.top.map(l => l + (day.base.find(b => b.id === r.id)?.kids.some(k => l.startsWith('❌ 빠짐: ' + k[1])) ? ' (명단에 있어요. 자리를 봐 주세요)' : '')) }));
export const start = (day, old, chosen = []) => change(day, '명단으로 시작', d => {
  if (d.runs.length) return false;
  Object.assign(d, { from: old.date, next: Math.max(d.next, old.next), kids: {}, runs: old.base.map(({ id, head, kids }) => ({ id, head, off: false, kids: kids.map(k => k[0]) })) });
  for (const r of old.base) for (const [id, text] of r.kids) d.kids[id] = { text, state: 'on' };
  const at = run => d.runs.find(r => r.id === run.id) ?? d.runs[d.runs.push({ id: run.id, head: run.head, off: run.off, kids: [] }) - 1];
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
  for (const r of d.runs) if (r.kids.every(id => d.kids[id].then)) r.old = true;             // no list of this van was ever put in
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