// The van lists of one day. Pure: no screen, no clock of its own. README.md beside this file says how to extend it.
// day = { v: 1, date, from, next, kids: { id: { text, state, of?, then? } }, runs: [{ id, head, off, kids: [id] }], base, sent, copied, before, past }
//   kids    one line as she wrote it. state: 'on' | 'off' (does not ride today; then: rode only on the day this one started from) | 'lost' (fell out of a list, she has not decided). Every kid stands in exactly one run, whatever its state
//   base    the lists before the changes of today: [{ id, head, kids: [[id, text]] }]. The next same weekday starts from these; who only stays away stands in them too
//   sent    { run id: snap() } what the chat says, because she said that she sent it; copied: the text on the clipboard of which she has not said it yet
//   clock   the time of the newest text; marks, and word, first and was of a run: see weigh()
export const KEY = 'studio-list/', DRAFT = 'studio-list-draft', BROKEN = 'studio-list-broken/';

// ---- her text: a line with a time and a van is a heading, every other line is one kid, nothing is dropped without being named
const clean = s => String(s ?? '').normalize('NFC').replace(/[\u200b\u200e\u200f\u2060\ufeff]/g, '').trim();
const FROM_PC = /^\[[^\]]+\] \[(?:오전|오후) \d{1,2}:\d\d\] ?/;               // what KakaoTalk on a PC puts before each message
const NOBODY = '(타는 아이 없어요)', OURS = /^(?:\[(?:늦게 )?바뀜\]|❌|⭕|✏|⏰|⛔|↕|\(타는 아이 없어요\)|-{5,})/u, TOP = /^\[(?:늦게 )?바뀜\]\s*(.+)/;     // what textOf() and copied() wrote around the lists
const TIME = /(\d{1,2})(?:\s*시(?:\s*(\d{1,2})\s*분|\s*(반))?|:(\d\d))/, HALF_HEAD = line => /\d\s*호차/.test(line) && !/[(（]/.test(line);
export const isHead = line => line.length <= 20 && !/[(（]/.test(line) && TIME.test(line) && (/\d\s*호/.test(line) || !clean(line.replace(TIME, '')));
// two texts pasted one behind the other without a line break: 가온(정문)5시 2호차 is a child and the heading of the next van
const apiece = raw => { const m = /^(.*[)）])(\d[^()（）]*)$/.exec(raw); return m && isHead(clean(m[2])) && van(m[2]) ? [m[1], m[2]] : [raw]; };

// ---- when a text was written. The last line of every text of this page says it, with three letters that fit only the lines above it: a text that was changed by hand has no time any more
// a time is one number that grows from minute to minute; whatever lies after today is of last year
const YEAR = 13 * 32 * 1440, LETTERS = 'BCDFGHJKLMNPQRSTVWXYZ2345679', WROTE = /^✏\u{fe0f}? ((\d+)\/(\d+) (오전|오후) (\d+):(\d\d)에 쓴 글) \((\w{3})\)$/u;
const moment = (month, date, minute) => (month * 32 + date) * 1440 + minute;
export const wrote = at => { const m = at % 1440, d = Math.floor(at % YEAR / 1440); return Math.floor(d / 32) + '/' + d % 32 + ' ' + (m < 720 ? '오전 ' : '오후 ') + (Math.floor(m / 60) % 12 || 12) + ':' + String(m % 60).padStart(2, '0') + '에 쓴 글'; };
const letters = lines => { let n = 0x811c9dc5; for (const c of lines.join('\n').replace(/\u{fe0f}/gu, '').replace(/[^\S\n]+/g, ' ')) n = Math.imul(n ^ c.codePointAt(0), 0x01000193); n >>>= 0; return [1, 28, 784].map(k => LETTERS[Math.floor(n / k) % 28]).join(''); };
const signed = (text, at) => text + '\n\n✏️ ' + wrote(at) + ' (' + letters([...text.split('\n').map(clean).filter(Boolean), wrote(at)]) + ')';

// -> { runs: [{ head, lines, at?, off?, top? }], stray: [line], cut: [head] }: one entry for each van of each text; stray: lines above the first heading, or under one whose time cannot be read: nobody knows their van
//   at   when the text was written, if it is still as this page wrote it    off  the text says that the van does not go
//   top  only in a correction: { away: [line], more: [line], other: [[then, now]], was }, what it says of the text before it    cut: a correction without its list
export function parse(text) {
  const runs = [], stray = [], cut = []; let run = null, tops = [], since = 0, all = [];
  const close = () => { cut.push(...tops.filter(t => t.open).map(t => t.head)); tops = []; run = null; };
  const apart = String(text ?? '').replace(/(에 쓴 글 \(\w{3}\))(?=[^\r\n])/g, '$1\n').replace(/([^\s\]])[^\S\r\n]*(?=\[(?:늦게 )?바뀜\] )/g, '$1\n');
  for (const raw of apart.split(/\r\n|[\n\r\u{2028}\u{2029}]/u).flatMap(apiece)) {
    let line = clean(raw); if (FROM_PC.test(line)) { close(); line = clean(line.replace(FROM_PC, '')); if (line) all.push({ line, starts: true }); } else if (line) all.push({ line, starts: isHead(line) || TOP.test(line) || !all.length });
    const [, says, month, date, half, hour, minute, seal] = WROTE.exec(line) ?? [];
    if (says) {                                                                // the text begins where its lines fit the letters; what stands before it is another text, without a time
      const lines = all.slice(0, -1).map(a => a.line), from = all.slice(0, -1).findIndex((a, i) => a.starts && letters([...lines.slice(i), says]) === seal); close();
      if (from >= 0) for (const r of runs.slice(since)) if (r.line >= from) r.at = moment(+month, +date, (hour % 12 + (half === '오후' ? 12 : 0)) * 60 + +minute);
      since = runs.length; all = []; continue;
    }
    const [, head] = TOP.exec(line) ?? [], top = tops.at(-1), [, sign, rest] = /^(❌ 빠짐|⭕ 추가|✏\u{fe0f}? 고침|⏰ 시각): (.+)/u.exec(line) ?? [];
    if (head) { run = null; tops.push({ head, line: all.length - 1, open: true, says: { away: [], more: [], other: [] } }); }
    else if (sign && !top) { if (/^[❌⭕]/u.test(sign)) stray.push(rest); }
    else if (sign) { const [then, now] = rest.split(' → '); if (sign[0] === '❌') top.says.away.push(then); else if (sign[0] === '⭕') top.says.more.push(rest); else if (sign[0] === '⏰') top.says.was = then; else top.says.other.push([then, now]); }
    else if (/^⛔/.test(line) && top) { top.open = false; runs.push({ head: top.head, lines: [], off: true, top: top.says, line: top.line }); }
    if (!line || OURS.test(line)) continue;
    if (isHead(line)) { const t = tops.find(t => t.open && sameRun(t.head, line)); runs.push(run = { head: line, lines: [], ...(t && { top: t.says }), line: t ? t.line : all.length - 1 }); if (t) t.open = false; } else { if (HALF_HEAD(line)) run = null; (run ? run.lines : stray).push(line); }
  }
  close(); for (const r of runs) delete r.line; return { runs, stray, cut };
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
export const head = (day, id, text) => isHead(clean(text)) ? change(day, '차 시각', d => { const r = d.runs.find(r => r.id === id); r.was = [...new Set([...(r.was ?? []), r.head])]; r.head = clean(text); }) : null;
export const stop = (day, id, off) => change(day, day.runs.find(r => r.id === id).head + (off ? ' 안 가요' : ' 다시 가요'), d => { d.runs.find(r => r.id === id).off = off; });

// ---- the chat is the copy. The newest text of a van is its list. The page asks (weigh) when it cannot know which one that is, and when a name stands on two vans that no single text shows together
//   run.word   { at, timed, text }: the newest text she pasted for this van; at 0: nobody knows when it was written. day.marks[id]: the same of the newest text sent from here
//   run.first  { at, top?, lines }: the oldest one, which the usual list comes from. run.was: the headings it had before
const content = ({ head, off, lines }) => off ? 'off' : JSON.stringify([minutes(head) == null ? head : minutes(head) + '|' + van(head), ...lines]);
const listed = (day, run) => ({ head: run.head, off: run.off, lines: riders(day, run).map(id => day.kids[id].text) });
const standing = (day, run) => { const is = listed(day, run), w = [run.word, day.marks?.[run.id]].filter(Boolean).sort((a, b) => b.at - a.at)[0]; return { ...is, here: true, stamp: w?.at ?? 0, sure: !!w?.timed && w.text === content(is) }; };
// the list is what a text in the chat says, and nothing was changed here since
export const pasted = (day, run) => run.word?.text === content(listed(day, run));
const has = (line, w) => words(line).includes(w), akin = (a, b) => tail(a) === tail(b) && words(a).some(w => has(b, w));
// each van with its texts, those of an earlier time of departure among them
function vansOf(day, texts) {
  const vans = day.runs.map(run => ({ runs: [run], heads: [run.head], texts: [] })), at = h => { const now = vans.filter(v => v.heads.some(x => sameRun(x, h))); return now.length ? now : vans.filter(v => v.runs.some(r => r.was?.some(x => sameRun(x, h)))); };
  for (const t of texts) {
    const heads = [t.head, t.top?.was].filter(Boolean), mine = [...new Set(heads.flatMap(at))], v = mine[0] ?? vans[vans.push({ runs: [], heads: [], texts: [] }) - 1];
    for (const o of mine.slice(1)) { v.runs.push(...o.runs); v.heads.push(...o.heads); v.texts.push(...o.texts); vans.splice(vans.indexOf(o), 1); } v.heads.push(...heads); v.texts.push(t);
  }
  return vans;
}
export const touched = (day, texts) => vansOf(day, texts).filter(v => v.texts.length).flatMap(v => v.runs);
// answers: { key: value } of her taps. -> { vans, asks: [{ key, head | name, options: [{ value, ...}], answer }] }; open: an ask without an answer
export function weigh(day, texts, answers = {}) {
  const asks = [], ask = (key, more, options) => { const a = { key, ...more, options, answer: options.find(o => o.value === answers[key])?.value }; asks.push(a); return a.answer; };
  const end = moment(+day.date.slice(5, 7), +day.date.slice(8), 1440), timed = texts.map(t => ({ ...t, stamp: !t.at ? 0 : t.at < end ? t.at + YEAR : t.at })), vans = vansOf(day, timed);
  for (const v of vans) {
    const here = v.runs.map(r => standing(day, r)), known = Math.max(0, ...here.map(h => h.stamp)), last = v.last = Math.max(known, ...v.texts.map(t => t.stamp)), options = new Map();
    for (const w of [...v.texts.filter(t => t.stamp === last && last > known), ...here.filter(h => !h.sure || h.stamp === last), ...v.texts.filter(t => !t.stamp)]) { const had = options.get(content(w)); if (had) had.loose ||= !w.stamp; else options.set(content(w), { ...w, value: content(w) }); }
    const all = [...options.values()], head = v.head = all[0].head, one = all.length === 1 ? all[0].value : ask('van ' + (minutes(head) ?? head) + van(head), { head }, all); v.is = options.get(one); v.lines = v.is?.off ? [] : v.is?.lines ?? [];
  }
  const rides = vans.filter(v => v.is && !v.is.off), names = new Set(rides.filter(v => v.texts.length).flatMap(v => v.lines).flatMap(words));
  for (const w of names) {
    const on = rides.filter(v => v.lines.some(l => has(l, w))), rode = v => v.runs.some(r => listed(day, r).lines.some(l => has(l, w))), at = v => v.texts.filter(t => t.stamp && t.lines.some(l => has(l, w))).map(t => t.stamp);
    if (on.length < 2 || on.every(rode) || at(on[0]).some(t => on.every(v => at(v).includes(t)))) continue;
    const only = ask('kid ' + w + ' ' + on.map(v => v.head).sort(), { name: w }, [...on.map(v => ({ value: v.head, head: v.head, line: v.lines.find(l => has(l, w)) })), { value: 'all' }]);
    if (only && only !== 'all') for (const v of on) if (v.head !== only) v.lines = v.lines.flatMap(l => !has(l, w) ? l : words(l).length > 1 ? without(l, [w]) : []);
  }
  return { vans, asks, open: asks.some(a => !a.answer) };
}
// what the van had before a correction, as far as its top says it
const before = t => { const lines = t.lines.flatMap(l => { const old = t.top?.other.find(o => o[1] === l)?.[0] ?? l, more = (t.top?.more ?? []).filter(m => m === old || akin(m, old)).flatMap(words); return !more.length ? old : missing(old, more.join(' ')).length ? without(old, more) : []; }); return { head: t.top?.was ?? t.head, lines, away: t.top?.away ?? [] }; };
// Whoever stands in a pasted text and rides nowhere lies on the floor until she decides. rough: also with open questions, for the picture under the box
export const paste = (day, texts, answers, rough) => { const { vans, open } = weigh(day, texts, answers); return !texts.length || (open && !rough) ? null : change(day, '글 붙여 넣기', d => {
  const filled = [];
  for (const v of vans.filter(v => v.is)) {                                    // first everybody leaves, then everybody gets a place: a child that was moved is the same child
    const sorted = [...v.runs].sort((a, b) => !standing(day, a).stamp - !standing(day, b).stamp || (a.first?.at ?? 0) - (b.first?.at ?? 0)), was = sorted[0] && standing(day, sorted[0]); let run = d.runs.find(r => r.id === sorted[0]?.id);
    if (!run) d.runs.push(run = { id: d.next++, head: v.head, off: false, kids: [] }); v.run = run;
    for (const { id } of sorted.slice(1)) {                                    // two hung here, and a text says that they are one van at two times
      const o = d.runs.find(r => r.id === id); run.kids.push(...o.kids); run.was = [...(run.was ?? []), ...(o.was ?? []), o.head]; d.runs.splice(d.runs.indexOf(o), 1); d.base = d.base.filter(r => r.id !== id); for (const k of [id, run.id]) delete d.sent[k];
    }
    const now = { head: v.is.head, off: !!v.is.off, lines: v.lines }, same = was && sorted.length === 1 && content(was) === content(now), heads = [...(run.was ?? []), ...v.texts.flatMap(t => t.top?.was ?? []), ...(now.head !== run.head ? [run.head] : [])]; if (heads.length) run.was = [...new Set(heads)];
    if (!v.is.here || v.is.loose) run.word = { at: v.last, timed: !!v.is.stamp && !v.is.loose, text: content(now) }; else if (v.last > was.stamp) run.word = { at: v.last, timed: false, text: run.word?.text ?? '' }; else if (!same && run.word) run.word = { ...run.word, text: content(now) };
    if (was && !was.stamp && v.last && (same || v.is.here) && run.first && !run.first.top) run.first.at = v.last + .5;           // her list without a time is later than a text of this page: it is not the first of the day
    if (same) continue; Object.assign(run, { head: now.head, off: now.off }); if (now.off) continue;
    const old = run.kids.slice(), find = ok => { const i = old.findIndex(id => ok(d.kids[id].text)); return i < 0 ? null : old.splice(i, 1)[0]; }, row = v.lines.map(l => [l, find(o => o === l)]);
    for (const n of row) n[1] ??= find(o => front(o) === front(n[0])); for (const n of row) n[1] ??= find(o => akin(o, n[0]));
    for (const id of old.slice()) {
      const { text, state } = d.kids[id]; if (state === 'on') { d.kids[id].state = 'lost'; delete d.kids[id].then; }
      if (row.some(([l, one]) => one != null && tail(l) === tail(text) && !missing(text, l).length)) { old.splice(old.indexOf(id), 1); delete d.kids[id]; }       // rides already, on a shared line
    }
    run.kids = [...old, ...row.flatMap(n => n[1] ?? [])]; filled.push([run, row]);
  }
  for (const [run, row] of filled) for (const [text, id] of row) {
    const again = id ?? Object.keys(d.kids).map(Number).find(k => d.kids[k].text === text && d.kids[k].state !== 'on');
    if (again) { d.kids[again].text = text; ride(d, again); put(d, again, run.id); } else born(d, text, run.id);
  }
  const mine = vans.filter(v => v.run && v.texts.length), kids = () => Object.keys(d.kids).map(Number);
  for (const { run, texts } of mine) for (const line of texts.flatMap(t => [...t.lines, ...(t.top?.away ?? [])])) {
    const rest = words(line).filter(w => !kids().some(k => has(d.kids[k].text, w) && (run.kids.includes(k) || tail(d.kids[k].text) === tail(line)))); if (rest.length) born(d, only(line, rest), run.id, null, 'lost');
  }
  for (const v of mine) d.clock = Math.max(d.clock ?? 0, v.last);
  if (!d.from) usual(d, mine);
  const inUse = id => d.base.some(r => r.kids.some(k => k[0] === id));         // who lies on the floor and rides on another van as somebody new, or lies there twice, is one child
  for (const id of lost(d)) if (d.kids[id]) { const one = kids().find(k => k !== id && d.kids[k].text === d.kids[id].text && !inUse(k) && (d.kids[k].state === 'on' && !holder(d, k).off || d.kids[k].state === 'lost' && holder(d, k) === holder(d, id))); if (!one) continue; for (const r of d.base) for (const k of r.kids) if (k[0] === id) k[0] = one; for (const r of d.runs) r.kids = r.kids.filter(k => k !== id); delete d.kids[id]; }
}); };
// The usual list comes from the oldest text of the day. Out of a correction it is only what its top tells: a child who stands in the usual list of another van too was moved, not doubled
function usual(d, vans) {
  const next = [];
  for (const { run, texts, last, is } of vans) {
    const age = t => t.stamp || (is.value === content(t) && last ? last + .5 : 0), had = d.base.find(r => r.id === run.id); if (had && (!run.first || (!run.first.at && !run.first.top && d.marks?.[run.id]))) continue;     // she began the day here with it
    // the oldest text of this page if it is a whole list, else a list of hers that nobody knows the time of, else what the oldest correction tells
    const all = [...(had ? [{ ...run.first, had }] : []), ...texts.map(t => ({ ...before(t), off: !!t.off, top: !!t.top, at: age(t), picked: texts.length > 1 && is.value === content(t) }))].sort((a, b) => a.off - b.off || !a.at - !b.at || a.at - b.at || !!a.picked - !!b.picked);
    const t = all[0].top || !all[0].at ? all.find(t => !t.top && !t.at) ?? all[0] : all[0]; if (t.had) continue;
    if (had) d.base.splice(d.base.indexOf(had), 1); run.first = { at: t.at, top: t.top, off: t.off, lines: t.lines }; next.push({ run, had, t });
  }
  const first = id => d.runs.find(r => r.id === id)?.first, all = [...d.base.map(r => [r.id, r.kids.map(k => k[1])]), ...next.map(n => [n.run.id, [...n.t.lines, ...n.t.away]])];
  const doubled = (id, line) => first(id)?.top && first(id).lines.includes(line) && all.some(([o, lines]) => o !== id && (!first(o)?.top || first(o).at < first(id).at) && lines.some(l => akin(l, line)));
  for (const r of d.base) r.kids = r.kids.filter(k => !doubled(r.id, k[1])); for (const n of next) n.t.lines = n.t.lines.filter(l => !doubled(n.run.id, l));
  const used = new Set(d.base.flatMap(r => r.kids.map(k => k[0]))), ids = () => Object.keys(d.kids).map(Number), take = id => { if (id != null) used.add(id); return id; }, find = ok => take(ids().find(k => !used.has(k) && ok(d.kids[k].text, k)));
  for (const n of next) n.kids = [...n.t.lines, ...n.t.away].map(l => [take(n.had?.kids.find(k => k[1] === l && d.kids[k[0]] && !used.has(k[0]))?.[0]) ?? find((t, k) => t === l && n.run.kids.includes(k)), l]);
  for (const { run, kids } of next) for (const k of kids) {
    k[0] ??= find(t => t === k[1]) ?? find((t, id) => run.kids.includes(id) && words(t).some(w => has(k[1], w))) ?? find(t => akin(t, k[1])) ?? take(born(d, k[1], run.id, null, 'lost'));
    if (words(k[1]).length > 1) for (const id of ids()) if (id !== k[0] && !used.has(id) && !d.kids[id].of && root(d, k[0]) !== id && akin(d.kids[id].text, k[1]) && !missing(d.kids[id].text, k[1]).length) d.kids[id].of = { id: k[0], was: k[1], rest: d.kids[k[0]].text };
  }
  d.base.push(...next.map(({ run, t, kids }) => ({ id: run.id, head: t.head, kids })));
}

// who stands in no list and is not marked as staying away
export const lost = day => day.runs.flatMap(r => r.kids.filter(id => day.kids[id].state === 'lost' || (r.off && day.kids[id].state === 'on')));
export const sorted = day => [...day.runs].sort((a, b) => (minutes(a.head) ?? 0) - (minutes(b.head) ?? 0));

// ---- the chat: what it says, how today differs from it, the text
const riders = (day, run) => run.off ? [] : run.kids.filter(id => day.kids[id].state === 'on');
const whole = (day, run) => ({ id: run.id, head: run.head, kids: run.kids.filter(id => !day.kids[id].then).map(id => [id, day.kids[id].text]) });
const snap = (day, run) => ({ head: run.head, off: run.off, kids: riders(day, run).map(id => [id, day.kids[id].text]) });
const same = (a, b) => JSON.stringify(a) === JSON.stringify(b), agree = (a, b) => (a.off && b.off) || same(a, b);
// 'new' (the chat has no text of it), 'same', 'changed', 'none' (does not go, and nobody was told of it)
export const status = (day, run) => { const s = day.sent[run.id]; return !s ? run.off ? 'none' : 'new' : agree(s, snap(day, run)) ? 'same' : 'changed'; };
export const toSend = day => { const of = s => sorted(day).filter(r => status(day, r) === s).map(r => r.id), changed = of('changed'); return changed.length ? { changed: true, ids: changed } : { changed: false, ids: of('new') }; };
const cameOff = (day, id) => Object.keys(day.kids).map(Number).filter(k => { for (let { of } = day.kids[k]; of; of = day.kids[of.id]?.of) if (of.id === id) return true; return false; });
// what stands on top: whoever was taken out, was added or reads otherwise since the text she last sent
export const LATE = 20;                                                        // minutes before the departure
export function top(day, run, now) {
  const s = day.sent[run.id], n = snap(day, run); if (!s || agree(s, n)) return [];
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
// a van that does not go is told with the time the chat knows. No two texts of a day have the same minute, so that their order can be read
export const copied = (day, ids, now) => {
  const clock = Math.max(moment(now.getMonth() + 1, now.getDate(), now.getHours() * 60 + now.getMinutes()) + YEAR, (day.clock ?? 0) + 1);
  return { ...day, before: null, clock, copied: { at: now.toISOString(), clock, text: signed(textOf(day, ids, now), clock), runs: Object.fromEntries(day.runs.filter(r => ids.includes(r.id)).map(r => [r.id, { ...snap(day, r), ...(r.off && day.sent[r.id] && { head: day.sent[r.id].head }) }])) } };
};
export const told = (day, yes) => day.copied && { ...day, copied: null, before: yes ? { sent: day.sent, marks: day.marks ?? {}, copied: day.copied } : null, sent: yes ? { ...day.sent, ...day.copied.runs } : day.sent,
  marks: { ...day.marks, ...(yes && day.copied.clock && Object.fromEntries(Object.entries(day.copied.runs).map(([id, s]) => [id, { at: day.copied.clock, timed: true, text: content({ ...s, lines: s.kids.map(k => k[1]) }) }]))) } };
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
