// The van lists of one day. Pure: no screen, no clock of its own. README.md beside this file says how to extend it.
// day = { v: 1, date, from, next, kids: { id: { text, state, of?, then? } }, runs: [{ id, head, off, kids: [id] }], base, chat, copied, pasted, before, past }
//   kids    one line as she wrote it. state: 'on' | 'off' (does not ride today; then: rode only on the day this one started from) | 'lost' (fell out of a list, she has not decided). Every kid stands in exactly one run, whatever its state
//   base    the lists before the changes of today: [{ id, head, kids: [[id, text]] }]. The next same weekday starts from these; who only stays away stands in them too
//   chat    { run id: [snap() | null] } every text that may be the newest one of that van in the chat, letter for letter; null: one that this page has not seen, or none at all. A van without an entry has [null]. All that the page says about the chat comes from here, see may()
//   copied  { text, clock, runs }, pasted { vans, runs }: a text of which she has not said yet whether the chat has it. runs: { run id: { last: [snap()], all: [snap()] } }, what "it is the last one there" means, mostly one text, and all that she put in; vans: the vans it speaks of
//   clock   the time of the newest text; word, first and was of a run: see weigh()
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
export const empty = date => ({ v: 1, date, from: null, next: 1, kids: {}, runs: [], base: [], chat: {}, copied: null, before: null, past: [] });
const LISTS = ['from', 'kids', 'runs', 'base'], STEPS = 30;
const change = (day, label, act) => {
  const d = structuredClone(day); if (act(d) === false) return null;
  return { ...d, before: null, past: [...day.past.slice(1 - STEPS), { label, ...Object.fromEntries(LISTS.map(k => [k, day[k]])) }] };
};
// What was sent stays sent: an undo changes the lists and never what the chat says. A run that the chat knows cannot vanish. -> the label, or null
export const undoable = day => { const last = day.past.at(-1); return last && !asking(day).length && Object.keys({ ...day.chat, ...day.copied?.runs }).every(id => last.runs.some(r => r.id === +id)) ? last.label : null; };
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
  const { of, text } = d.kids[id], first = d.kids[of?.id], told = d.runs.flatMap(r => may(d, r)).some(s => s?.kids.some(k => k[0] === id));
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

// ---- the chat is the copy. The newest text of a van is its list, letter for letter. The page asks (weigh) when it cannot know which one that is, and when a name stands on two vans that no single text shows together
//   run.word   { at, timed, text }: the text that the list here comes from, if she pasted it; at 0: nobody knows when it was written. It says nothing about the chat
//   run.first  { at, top?, lines }: the oldest one, which the usual list comes from. run.was: the headings it had before
const named = head => minutes(head) == null ? head : minutes(head) + '|' + head.replace(TIME, '').replace(/\s/g, '');                     // 4:30 1호차 is 4시30분 1호차
const content = ({ head, off, lines }) => off ? 'off' : JSON.stringify([named(head), ...lines]), says = s => content({ ...s, lines: s.kids.map(k => k[1]) }), agree = (a, b) => says(a) === says(b);
const listed = (day, run) => ({ head: run.head, off: run.off, lines: riders(day, run).map(id => day.kids[id].text) });
const standing = (day, run) => { const is = listed(day, run), w = [run.word, ...chat(day, run).map(s => s?.at && { at: s.at, timed: true, text: says(s) })].filter(Boolean).sort((a, b) => b.at - a.at)[0]; return { ...is, here: true, stamp: w?.at ?? 0, sure: !!w?.timed && w.text === content(is) }; };
const has = (line, w) => words(line).includes(w), akin = (a, b) => tail(a) === tail(b) && words(a).some(w => has(b, w));
// each van with its texts, the oldest first: the van that has the heading a text names as the one before, or its heading, or had one of them. Two lists of one text are two vans, whatever their headings were
//   gone  a run that a text shows to be this van at an earlier time, while a later text of it hangs here already
function vansOf(day, texts) {
  const vans = day.runs.map(run => ({ run, head: run.head, was: run.was ?? [], stamp: standing(day, run).stamp, texts: [] }));
  for (const t of [...texts.filter(t => t.stamp).sort((a, b) => a.stamp - b.stamp), ...texts.filter(t => !t.stamp)]) {
    const free = vans.filter(v => !v.texts.some(o => t.stamp && o.stamp === t.stamp && content(o) !== content(t))), old = t.top?.was, at = (h, heads) => h && free.find(v => heads(v).some(x => sameRun(x, h))), now = v => [v.head], ever = v => v.was;
    const one = at(old, now), two = at(t.head, now); if (one && two && one !== two && two.stamp > t.stamp) { Object.assign(two, { gone: one.run, texts: [...one.texts, ...two.texts], was: [...one.was, one.head, ...two.was] }); vans.splice(vans.indexOf(one), 1); }
    const v = vans.includes(one) && one || two || at(t.head, ever) || at(old, ever) || vans[vans.push({ head: t.head, was: [], stamp: 0, texts: [] }) - 1];
    v.was = [...v.was, v.head, t.head, ...(old ? [old] : [])]; if (t.stamp > v.stamp) Object.assign(v, { head: t.head, stamp: t.stamp }); v.texts.push(t);
  }
  return vans;
}
// answers: { key: value } of her taps; the key names all options, so that no answer outlives its question. -> { vans, asks: [{ key, head | name, options: [{ value, ...}], answer }] }; open: an ask without an answer
export function weigh(day, texts, answers = {}) {
  const asks = [], ask = (about, options) => { const key = JSON.stringify([about, ...options.map(o => o.value).sort()]), a = { key, ...about, options, answer: options.find(o => o.value === answers[key])?.value }; asks.push(a); return a.answer; };
  const end = moment(+day.date.slice(5, 7), +day.date.slice(8), 1440), timed = texts.map(t => ({ ...t, stamp: !t.at ? 0 : t.at < end ? t.at + YEAR : t.at })), vans = vansOf(day, timed);
  for (const v of vans) {
    const here = v.run ? [standing(day, v.run)] : [], last = v.last = Math.max(0, ...[...here, ...v.texts].map(t => t.stamp)), options = new Map();
    for (const w of [...v.texts.filter(t => t.stamp && t.stamp === last), ...here.filter(h => !h.sure || h.stamp === last), ...v.texts.filter(t => !t.stamp)]) { const had = options.get(content(w)); if (had) had.loose ||= !w.stamp; else options.set(content(w), { ...w, value: content(w) }); }
    const all = v.all = [...options.values()], one = all.length === 1 ? all[0].value : ask({ head: all[0].head }, all); v.is = options.get(one); v.head = (v.is ?? all[0]).head; v.lines = v.is?.off ? [] : v.is?.lines ?? []; v.not = [];
  }
  const rides = vans.filter(v => v.is && !v.is.off), names = new Set(rides.filter(v => v.texts.length).flatMap(v => v.lines).flatMap(words));
  for (const w of names) {
    const on = rides.filter(v => v.lines.some(l => has(l, w))), rode = v => v.run && listed(day, v.run).lines.some(l => has(l, w)), at = v => v.texts.filter(t => t.stamp && t.lines.some(l => has(l, w))).map(t => t.stamp);
    if (on.length < 2 || on.every(rode) || at(on[0]).some(t => on.every(v => at(v).includes(t)))) continue;
    const only = ask({ name: w }, [...on.map(v => ({ value: v.head, head: v.head, line: v.lines.find(l => has(l, w)) })), { value: 'all' }]);
    if (only && only !== 'all') for (const v of on) if (v.head !== only) v.not.push(w);
  }
  return { vans, asks, open: asks.some(a => !a.answer) };
}
// what the van had before a correction, as far as its top says it
const before = t => { const lines = t.lines.flatMap(l => { const old = t.top?.other.find(o => o[1] === l)?.[0] ?? l, more = (t.top?.more ?? []).filter(m => m === old || akin(m, old)).flatMap(words); return !more.length ? old : missing(old, more.join(' ')).length ? without(old, more) : []; }); return { head: t.top?.was ?? t.head, lines, away: t.top?.away ?? [] }; };
// Every list goes in as its text stands in the chat; that a child does not ride there is then a change made here, like any other tap. Whoever stands in a pasted text and rides nowhere lies on the floor until she decides
// rough: also with open questions, for the picture under the box. While another text waits for her word (copied, asking) nothing goes in: nobody could say which of the two is the later one
export const paste = (day, texts, answers, rough) => { const { vans, open } = weigh(day, texts, answers); return !texts.length || day.copied || asking(day).length || (open && !rough) ? null : change(day, '글 붙여 넣기', d => {
  const filled = [], mine = vans.filter(v => v.is && v.texts.length), kids = () => Object.keys(d.kids).map(Number); d.pasted = { vans: [], runs: {} };
  for (const v of mine) {                                                      // first everybody leaves, then everybody gets a place: a child that was moved is the same child
    const was = v.run && standing(day, v.run), kept = v.is.here && !v.is.loose, same = !v.gone && (v.is.here || !!was && content(was) === v.is.value); let run = d.runs.find(r => r.id === v.run?.id);
    if (!run) d.runs.push(run = { id: d.next++, head: v.is.head, off: false, kids: [] }); v.run = run; d.pasted.vans.push(run.id);
    v.kept = kept; v.knew = chat(day, run);
    if (v.gone) {
      const { id, kids, first } = d.runs.find(r => r.id === v.gone.id), base = d.base.find(r => r.id === id); run.kids.push(...kids); d.runs = d.runs.filter(r => r.id !== id); if (first) run.first = first;
      if (base) d.base = [...d.base.filter(r => r !== base && r.id !== run.id), { ...base, id: run.id }]; v.knew = was ? joined(v.knew, chat(day, v.gone)) : chat(day, v.gone); delete d.chat[id];
    }
    if (run.first && !run.first.at && !run.first.top && v.knew.some(s => s?.at > (run.word?.at ?? 0))) delete run.first;           // a text went out from here: she began the day with this list
    if (!kept) run.word = { at: v.last, timed: !!v.is.stamp && !v.is.loose, text: v.is.value }; else if (v.last > was.stamp) run.word = { at: v.last, timed: false, text: run.word?.text ?? '' };
    if (was && !was.stamp && v.last && same && run.first && !run.first.top) run.first.at = v.last + .5;           // her list without a time is later than a text of this page: it is not the first of the day
    if (!same) Object.assign(run, { head: v.is.head, off: !!v.is.off }); run.was = [...new Set(v.was)].filter(h => h !== run.head); if (same || run.off) continue;
    const old = run.kids.slice(), find = ok => { const i = old.findIndex(id => ok(d.kids[id].text)); return i < 0 ? null : old.splice(i, 1)[0]; }, row = v.lines.map(l => [l, find(o => o === l)]);
    for (const n of row) n[1] ??= find(o => front(o) === front(n[0])); for (const n of row) n[1] ??= find(o => akin(o, n[0]));
    for (const id of old.slice()) {
      const { text, state } = d.kids[id]; if (state === 'on') { d.kids[id].state = 'lost'; delete d.kids[id].then; }
      if (row.some(([l, one]) => one != null && tail(l) === tail(text) && !missing(text, l).length)) { old.splice(old.indexOf(id), 1); delete d.kids[id]; }       // rides already, on a shared line
    }
    run.kids = old; filled.push([run, row]);
  }
  const rows = filled.flatMap(([, row]) => row), again = text => kids().find(k => d.kids[k].text === text && d.kids[k].state !== 'on');
  for (const [run, row] of filled) for (const [text, id] of row) if (id != null) {
    const { text: was, state } = d.kids[id], gone = missing(was, text); d.kids[id].text = text; ride(d, id); if (gone.length) d.kids[born(d, only(was, gone), run.id, null, state === 'on' ? 'lost' : state)].of = { id, was, rest: text };       // the other one of a shared line
  }
  for (const n of rows) if (n[1] == null) { n[1] = again(n[0]) ?? d.next++; d.kids[n[1]] ??= { text: n[0] }; ride(d, n[1]); }
  for (const [run, row] of filled) for (const [, id] of row) put(d, id, run.id);
  for (const { run, texts } of mine) for (const line of texts.flatMap(t => [...t.lines, ...(t.top?.away ?? [])])) {
    const rest = words(line).filter(w => !kids().some(k => has(d.kids[k].text, w) && (run.kids.includes(k) || tail(d.kids[k].text) === tail(line)))); if (rest.length) born(d, only(line, rest), run.id, null, 'lost');
  }
  for (const v of mine) d.clock = Math.max(d.clock ?? 0, v.last);
  if (!d.from) usual(d, mine);
  const inUse = id => d.base.some(r => r.kids.some(k => k[0] === id));         // who lies on the floor and rides on another van as somebody new, or lies there twice, is one child
  for (const id of lost(d)) if (d.kids[id]) { const one = kids().find(k => k !== id && d.kids[k].text === d.kids[id].text && !inUse(k) && (d.kids[k].state === 'on' && !holder(d, k).off || d.kids[k].state === 'lost' && holder(d, k) === holder(d, id))); if (!one) continue; for (const r of d.base) for (const k of r.kids) if (k[0] === id) k[0] = one; for (const r of d.runs) r.kids = r.kids.filter(k => k !== id); delete d.kids[id]; }
  // a text of which nobody knows whether the chat has it, and since when, may be the newest one there. She is asked, unless the chat said so before; when she keeps what hangs here, it is only remembered
  for (const { run, texts, is, all, kept, knew } of mine) {
    const times = texts.filter(t => content(t) === is.value).map(t => t.stamp), put = { ...snap(d, run), at: times.includes(0) ? 0 : Math.max(0, ...times) }, more = (kept ? all.filter(o => !o.here) : texts).map(t => traced(d, run, t)), known = knew.every(s => s && agree(s, put));
    const set = !known ? kept ? union([...knew, ...more]) : knew : kept ? knew : [put]; if (set.some(Boolean)) d.chat[run.id] = set; 
    if (!known && !kept) d.pasted.runs[run.id] = { last: put.at || all.length > 1 ? [put] : union([put, ...more]), all: [put, ...more] };          // a list by hand and an older text of this page: she was not asked which one is later, so "the last one" can be either
  }
  for (const v of vans) for (const w of v.not) { const run = d.runs.find(r => r.id === v.run.id); for (const id of riders(d, run)) if (has(d.kids[id].text, w)) d.kids[apart(d, id, [w])].state = 'off'; }
}); };
// The usual list comes from the oldest text of the day. Out of a correction it is only what its top tells: a child who stands in the usual list of another van too was moved, not doubled
function usual(d, vans) {
  const next = [];
  for (const { run, texts, last, is } of vans) {
    const age = t => t.stamp || (is.value === content(t) && last ? last + .5 : 0), had = d.base.find(r => r.id === run.id); if (had && !run.first) continue;     // she began the day here with it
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
const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
// a pasted text as the chat has it, with the children that hang here behind its lines
const traced = (d, run, { head, off, lines, stamp, loose }) => {
  const left = new Set([...run.kids, ...Object.keys(d.kids).map(Number)]), take = (ids, ok) => { const id = ids.find(id => left.has(id) && ok(d.kids[id].text)); left.delete(id); return id; }, row = lines.map(l => [take([...left], t => t === l), l]);
  return { head, off: !!off, at: loose ? 0 : stamp, kids: row.map(([id, l], i) => [id ?? take(run.kids, t => akin(t, l)) ?? -1 - i, l]) };
};
// ---- what the chat may hold: one set for each van, and everything else follows from it. She says "sent": exactly that text; "not yet": the set as it was; "not all" or "later ones too": all of them, and one nobody has seen
const chat = (day, run) => day.chat[run.id] ?? [null], union = set => set.filter((s, i) => i === set.findIndex(o => o === s || (o && s && o.head === s.head && agree(o, s))));
export const may = (day, run) => [...chat(day, run), ...(day.copied?.runs[run.id]?.all ?? []), ...(day.pasted?.runs[run.id]?.all ?? [])];                 // while a question is open the chat may have that text too
const joined = (a, b) => { const left = (a, b) => a.filter(s => s ? !s.at || !b.every(o => o?.at > s.at) : b.includes(null)); return union([...left(a, b), ...left(b, a)]); };        // two vans are one: the newest of both. What one side has not seen the other knows
// 'same': whatever text it is, it says what hangs here. 'changed': one of them says something else. 'new': the page knows of none
export const status = (day, run) => { const now = snap(day, run), known = chat(day, run); return may(day, run).every(s => s && agree(s, now)) ? 'same' : known.some(Boolean) ? 'changed' : 'new'; };
export const toSend = day => { const of = s => sorted(day).filter(r => status(day, r) === s).map(r => r.id), changed = of('changed'); return changed.length ? { changed: true, ids: changed } : { changed: false, ids: of('new') }; };
const cameOff = (day, id) => Object.keys(day.kids).map(Number).filter(k => { for (let { of } = day.kids[k]; of; of = day.kids[of.id]?.of) if (of.id === id) return true; return false; });
// what stands on top: whoever was taken out, was added or reads otherwise than in a text that the chat may have
export const LATE = 20;                                                        // minutes before the departure
const heads = (day, run) => { const all = [...new Set(chat(day, run).filter(Boolean).map(s => s.head))].sort((a, b) => (b === run.head) - (a === run.head)); return all.length ? all : [run.head]; };       // the headings by which the chat may know a van
const clocked = (from, to) => '⏰ 시각: ' + from + ' → ' + to;
export function top(day, run, now) {
  const n = snap(day, run), left = now ? minutesTo(run, now) : null, mark = left != null && left < LATE ? '[늦게 바뀜] ' : '[바뀜] ', [head, ...others] = heads(day, run); if (n.off) return [mark + head, ...others.map(h => clocked(h, head)), '⛔ 오늘 안 가요'];
  if (status(day, run) !== 'changed') return []; const says = [...new Set(chat(day, run).flatMap(s => s ? unlike(day, run, s, n) : []))];
  return [mark + n.head, ...(says.length ? says : [chat(day, run).includes(null) ? '✏️ 이 명단으로 봐 주세요' : '✏️ 줄만 나누거나 합쳤어요. 타는 아이는 같아요'])];
}
function unlike(day, run, s, n) {
  if (agree(s, n)) return [];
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
  return [...(s.off ? ['⭕ 다시 가요'] : []), ...(named(s.head) !== named(n.head) ? [clocked(s.head, n.head)] : []), ...out, ...more, ...other, ...(same(order, [...is.keys()].filter(id => was.has(id) || parted.has(id))) && same(row(s, n), row(n, s)) ? [] : ['↕️ 순서가 바뀌었어요'])];
}
export function textOf(day, ids, now) {
  const runs = sorted(day).filter(r => ids.includes(r.id)), tops = runs.map(r => top(day, r, now)).filter(t => t.length);
  return [...tops, ...runs.filter(r => !r.off).map(r => { const kids = snap(day, r).kids.map(k => k[1]); return [r.head, ...(kids.length ? kids : [NOBODY])]; })].map(b => b.join('\n')).join('\n\n');
}
// a van that does not go is told with the time the chat knows. No two texts of a day have the same minute, so that their order can be read
export const copied = (day, ids, now) => {
  if (asking(day).length) return null;
  const clock = Math.max(moment(now.getMonth() + 1, now.getDate(), now.getHours() * 60 + now.getMinutes()) + YEAR, (day.clock ?? 0) + 1);
  return { ...day, before: null, clock, copied: { at: now.toISOString(), clock, text: signed(textOf(day, ids, now), clock), runs: Object.fromEntries(day.runs.filter(r => ids.includes(r.id)).map(r => { const s = { ...snap(day, r), head: r.off ? heads(day, r)[0] : r.head, at: clock }; return [r.id, { last: [s], all: [s] }]; })) } };
};
// she pasted a text: the vans of which she has to say whether the chat has it
export const asking = day => Object.keys(day.pasted?.runs ?? {}).map(Number);
// her word on the open text. true: it is the last one there; false: it is not there; 'part': there is a later one, or only some of them are there
const word = (day, of, yes) => day[of] && { ...day, [of]: null, before: yes ? { chat: day.chat, [of]: day[of] } : null, chat: !yes ? day.chat : { ...day.chat, ...Object.fromEntries(Object.entries(day[of].runs).map(([id, { last, all }]) => [id, yes === true ? last : union([null, ...(day.chat[id] ?? []), ...all])])) } };
export const told = (day, yes) => word(day, 'copied', yes), heard = (day, yes) => word(day, 'pasted', yes);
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
const sound = (d, date) => d?.v === 1 && d.date === date && [d.runs, d.base, d.past].every(Array.isArray) && Number.isInteger(d.next) && !!d.chat && Object.values(d.kids).every(k => typeof k.text === 'string' && STATES.includes(k.state))
  && d.runs.every(r => typeof r.head === 'string') && new Set(ids(d)).size === ids(d).length && ids(d).length === Object.keys(d.kids).length && ids(d).every(id => d.kids[id]);
// a record of the time when the page kept one text for each van (`sent`)
const renewed = d => { if (!d?.sent) return d; const { sent, marks, pasted, ...rest } = d, each = (o, to) => Object.fromEntries(Object.entries(o).map(([id, s]) => [id, to(s)])); return { ...rest, chat: each(sent, s => [s]), before: null, copied: d.copied && { ...d.copied, runs: each(d.copied.runs, s => ({ last: [s], all: [s] })) } }; };
// -> { day } (null: nothing kept) or { broken: true }: something is there and nobody may take it for "nothing"
export function load(store, date) { try { const s = store.getItem(KEY + date); if (s == null) return { day: null }; const day = renewed(JSON.parse(s)); return sound(day, date) ? { day } : { broken: true }; } catch { return { broken: true }; } }
// true only when the store gives back what was written
export function save(store, day) { try { const s = JSON.stringify(day); store.setItem(KEY + day.date, s); return store.getItem(KEY + day.date) === s; } catch { return false; } }
// a record nobody can read gets a copy of its own before anything is written in its place; false: it has none, so it stays
export function aside(store, date, name) { try { const s = store.getItem(KEY + date); store.setItem(BROKEN + name, s); return s != null && store.getItem(BROKEN + name) === s; } catch { return false; } }
// the earlier days, the newest first
export const earlier = (store, date) => { try { return store.keys().filter(k => k.startsWith(KEY)).map(k => k.slice(KEY.length)).filter(k => k < date).sort().reverse(); } catch { return []; } };
export const weekday = date => new Date(date + 'T12:00').getDay();
