// One van run, as a list of what was pressed. Pure: no screen, no clock of its own. README.md beside this file says how to extend it.
// run = { v: 1, at, head, kids: [{ id, name, note }], events: [{ n, at, kind, id?, of?, name?, note? }] }   events are only ever appended; head is what she typed, '' for nothing (headOf)
export const KEY = 'studio-run', PAST = KEY + '-past-', LONGEST = 40;               // PAST + at: a run that is over, each under its own key

// ---- the pasted list: every line that is not blank is one child; what cannot be read as one child is refused, never dropped or guessed
const SEVERAL = /[,/·+&，、ㆍ・]|\p{N}{1,3} ?[.)]/u, OPEN = /[(（]/, INSIDE = /[(（]([^()（）]*)[)）]?/;
export const tidy = s => String(s ?? '').normalize('NFC').replace(/\p{Cf}/gu, '').replace(/\s+/g, ' ').trim();
const ODD = /[^\p{L}\p{M}]/u;                                                  // a gap, a digit, a sign: perhaps two children, perhaps a heading. She is asked, nothing is guessed
const plain = name => tidy(name).replace(/ /g, '').toLowerCase();
const whyNot = (name, taken) => !name ? 'empty' : SEVERAL.test(name) || OPEN.test(name) ? 'several' : [...name].length > LONGEST ? 'long' : taken.some(t => plain(t) === plain(name)) ? 'same' : null;

// one line -> { name, note, why, ask }; why: null | 'empty' | 'several' | 'long' | 'same'; ask: only she can say whether this is one child
export function readLine(line, taken = []) {
  const s = tidy(line).replace(/^(\d{1,3} ?[.)]|[-•])\s*/, ''), at = s.search(OPEN), name = tidy(at < 0 ? s : s.slice(0, at)), rest = at < 0 ? '' : s.slice(at);
  const outside = rest.replace(INSIDE, ' '), note = tidy(rest.replace(INSIDE, ' $1 '));
  const why = whyNot(name, taken) ?? (OPEN.test(outside) || SEVERAL.test(outside) ? 'several' : null);
  return { name, note, why, ask: !why && (ODD.test(name) || tidy(outside) !== '') };
}
// sure: the lines (tidy) of which she said that they are one child -> { kids, wrong: [{ line, why }], asked: [{ line, name, note, sure }] }; whoever is asked about is among the kids too
export function parseList(text, sure = []) {
  const kids = [], wrong = [], asked = [];
  for (const line of String(text ?? '').split(/\r\n|[\n\r\u2028\u2029]/)) {
    if (!tidy(line)) continue;
    const { name, note, why, ask } = readLine(line, kids.map(k => k.name));
    if (why) { wrong.push({ line: tidy(line), why }); continue; }
    kids.push({ id: kids.length + 1, name, note }); if (ask) asked.push({ line: tidy(line), name, note, sure: sure.includes(tidy(line)) });
  }
  return { kids, wrong, asked };
}
// -> { run } or { why: 'none' | 'wrong' | 'ask' | 'count', lines }; count is what she counted in the chat, not here
export function begin(head, text, count, now, sure) {
  const { kids, wrong, asked } = parseList(text, sure), lines = kids.length + wrong.length;
  const why = !lines ? 'none' : wrong.length ? 'wrong' : asked.some(a => !a.sure) ? 'ask' : count !== lines ? 'count' : null;
  return why ? { why, lines } : { run: { v: 1, at: now.toISOString(), head: tidy(head), kids, events: [] } };
}

// ---- where every child is
const MOVES = { in: ['waiting', 'in'], absent: ['waiting', 'absent'], out: ['in', 'out'] };        // press: [allowed when, becomes]
export const STATES = ['waiting', 'in', 'out', 'absent'];
const counting = run => { const back = new Set(run.events.filter(e => e.kind === 'undo').map(e => e.of)); return run.events.filter(e => e.kind !== 'undo' && !back.has(e.n)); };
// -> { kids: [{ id, name, note, state, since }], waiting, in, out, absent, ended, away }; away: when it was put away with children still open; everybody in the order of the chat, in exactly one of the four groups
export function fold(run) {
  const kids = run.kids.map(k => ({ ...k, state: 'waiting', since: null })); let ended = null, away = null;
  for (const e of counting(run)) {
    if (e.kind === 'add') kids.push({ id: e.id, name: e.name, note: e.note, state: 'waiting', since: null });
    else if (e.kind === 'end') ended = e.at;
    else if (e.kind === 'away') away = e.at;
    else Object.assign(kids.find(k => k.id === e.id), { state: MOVES[e.kind][1], since: e.at });
  }
  return { kids, ended, away, ...Object.fromEntries(STATES.map(s => [s, kids.filter(k => k.state === s)])) };
}
// The press that an undo takes back: the last one of the run, or of one child; after the end only the end. An added child is never taken back: nobody leaves the list.
export function undoable(run, id) {
  const last = counting(run).filter(e => e.kind !== 'add' && (id == null || e.id === id || e.kind === 'end')).at(-1);
  return last && !(id != null && last.kind === 'end') ? last : null;
}
// -> the run with one more event, or null when the press is not allowed
export function add(run, { kind, id, of, name, note }, now) {
  const all = fold(run), kid = all.kids.find(k => k.id === id); let more = null;
  if (all.away) return null;
  if (kind === 'undo') more = of != null && [undoable(run), ...all.kids.map(k => undoable(run, k.id))].some(e => e?.n === of) ? { of } : null;
  else if (all.ended) return null;
  else if (kind === 'end') more = all.waiting.length || all.in.length ? null : {};
  else if (kind === 'away') more = otherDay(run, now) && all.waiting.length + all.in.length ? {} : null;       // only a run of another day; it presses nothing for a child
  else if (kind === 'add') more = whyNot(tidy(name), all.kids.map(k => k.name)) ? null : { id: Math.max(...all.kids.map(k => k.id)) + 1, name: tidy(name), note: tidy(note) };
  else if (Object.hasOwn(MOVES, kind)) more = kid?.state === MOVES[kind][0] ? { id } : null;
  return more && { ...run, events: [...run.events, { n: (run.events.at(-1)?.n ?? 0) + 1, at: now.toISOString(), kind, ...more }] };
}

// ---- the text for the chat: every name exactly once, groups without anybody left out
export const hm = at => { const d = new Date(at); return String(d.getHours()).padStart(2, '0') + ':' + String(d.getMinutes()).padStart(2, '0'); };
const day = (at, on = 0) => { const d = new Date(at); d.setDate(d.getDate() + on); return d.toDateString(); }, date = at => { const d = new Date(at); return (d.getMonth() + 1) + '/' + d.getDate(); };
// the day the run began, when that is not today: '어제(12/28)', '12/27'; '' today
export const otherDay = (run, now) => day(run.at) === day(now) ? '' : day(run.at, 1) === day(now) ? '어제(' + date(run.at) + ')' : date(run.at);
// a time stands alone only when the run and the press are both of today; otherwise the date stands before it
export const when = (at, run, now) => (otherDay(run, now) || day(at) !== day(now) ? date(at) + ' ' : '') + hm(at);
export const headOf = run => run.head || hm(run.at) + ' 출발';
// Whoever is not handed over keeps the note in brackets: it may say whom to call.
export const full = k => k.name + (k.note && ' (' + k.note + ')');
export function textOf(run, now) {
  const all = fold(run), row = (word, kids, say = k => k.name) => kids.length ? [word + ' ' + kids.length + '명: ' + kids.map(say).join(', ')] : [];
  return [
    headOf(run) + ' · ' + (all.ended ? when(all.ended, run, now) + ' 끝' : all.away ? when(all.away, run, now) + ' 다 누르지 않고 닫음' : when(now, run, now) + ' 현재') + ' · 모두 ' + all.kids.length + '명',
    ...row(all.away ? '인계를 안 누름' : '차 안', all.in, full), ...row(all.away ? '태우기를 안 누름' : '기다리는 중', all.waiting, full), ...row('인계함', all.out, k => k.name + ' ' + when(k.since, run, now)), ...row('안 탐', all.absent, full),
  ].join('\n');
}

// ---- for the screen
// id -> the first word of the name where that can only be this child, otherwise the whole name
export function shortNames(kids) {
  const first = k => k.name.split(' ')[0], good = k => /^\p{L}{2}/u.test(first(k)) && kids.filter(o => plain(first(o)) === plain(first(k))).length === 1;
  return new Map(kids.map(k => [k.id, good(k) ? first(k) : k.name]));
}
// Two taps are one when they are on the same button, or on the same spot where the first has put another button; also nobody gets in and out within one tap.
// Two children one after the other are two, and so is an undo after the press it takes back. tap = { at, x, y, act, id }
const AGAIN = 600, SPOT = 24, LANE = ['in', 'out', 'look'];                       // ms, px, what stands in the lane of a child: no lane moves
export const sameButton = (a, b) => a.act === b.act && (a.id === b.id || a.act === 'undo');
export function sameTap(a, b) {
  if (!a || b.at - a.at >= AGAIN) return false;
  if (sameButton(a, b)) return true;
  if (LANE.includes(a.act) && LANE.includes(b.act) && (a.id !== b.id || (a.act === 'in' && b.act === 'out'))) return a.id === b.id;
  return Math.hypot(a.x - b.x, a.y - b.y) < SPOT;
}

// ---- what the phone keeps
const KINDS = [...Object.keys(MOVES), 'add', 'undo', 'end', 'away'];
const sound = r => r?.v === 1 && typeof r.head === 'string' && typeof r.at === 'string' && Array.isArray(r.kids) && r.kids.length > 0 && r.kids.every(k => Number.isInteger(k.id) && k.name) && Array.isArray(r.events) && r.events.every((e, i) => e.n === i + 1 && KINDS.includes(e.kind));
// What a start that was taken back leaves in place of the run: so "nothing kept" always means lost, and no other window brings an old run back
export const CANCELLED = { v: 1, cancelled: true };
// -> { run } (null: nothing kept), { run: null, cancelled: true } or { broken: true }: something is there or the store is shut, and nobody may take that for "no run"
export function load(store) {
  try { const s = store.getItem(KEY); if (s == null) return { run: null }; const run = JSON.parse(s); if (run?.v === 1 && run.cancelled === true) return { run: null, cancelled: true }; if (!sound(run)) return { broken: true }; fold(run); return { run }; } catch { return { broken: true }; }
}
// true only when the store gives back what was written
export function save(store, run, key = KEY) {
  try { const s = JSON.stringify(run); store.setItem(key, s); return store.getItem(key) === s; } catch { return false; }
}
// the runs that are over, the newest first
export function past(store) {
  try { return store.keys().filter(k => k.startsWith(PAST)).flatMap(k => { try { const r = JSON.parse(store.getItem(k)); return sound(r) && fold(r) ? [r] : []; } catch { return []; } }).sort((a, b) => (a.at < b.at ? 1 : -1)); } catch { return []; }
}
