// One van run, as a list of what was pressed. Pure: no screen, no clock of its own. README.md beside this file says how to extend it.
// run = { v: 1, at, head, kids: [{ id, name, note }], events: [{ n, at, kind, id?, of?, name?, note? }] }   events are only ever appended
export const KEY = 'studio-run', LONGEST = 40;

// ---- the pasted list: every line that is not blank is one child; what cannot be read as one child is refused, never dropped or guessed
const SEVERAL = /[,/·+&，、ㆍ・]/, OPEN = /[(（]/, INSIDE = /[(（]([^()（）]*)[)）]?/;
export const tidy = s => String(s ?? '').normalize('NFC').replace(/\p{Cf}/gu, '').replace(/\s+/g, ' ').trim();
const plain = name => tidy(name).replace(/ /g, '').toLowerCase();
const whyNot = (name, taken) => !name ? 'empty' : SEVERAL.test(name) || OPEN.test(name) ? 'several' : [...name].length > LONGEST ? 'long' : taken.some(t => plain(t) === plain(name)) ? 'same' : null;

// one line -> { name, note, why }; why: null | 'empty' | 'several' | 'long' | 'same'
export function readLine(line, taken = []) {
  const s = tidy(line).replace(/^(\d{1,3} ?[.)]|[-•])\s*/, ''), at = s.search(OPEN), name = tidy(at < 0 ? s : s.slice(0, at)), rest = at < 0 ? '' : s.slice(at);
  const outside = rest.replace(INSIDE, ' '), note = tidy(rest.replace(INSIDE, ' $1 '));
  return { name, note, why: whyNot(name, taken) ?? (OPEN.test(outside) || SEVERAL.test(outside) ? 'several' : null) };
}
export function parseList(text) {
  const kids = [], wrong = [];
  for (const line of String(text ?? '').split(/\r\n|[\n\r\u2028\u2029]/)) {
    if (!tidy(line)) continue;
    const { name, note, why } = readLine(line, kids.map(k => k.name));
    if (why) wrong.push({ line: tidy(line), why }); else kids.push({ id: kids.length + 1, name, note });
  }
  return { kids, wrong };
}
// -> { run } or { why: 'none' | 'wrong' | 'count', lines }; count is what she counted in the chat, not here
export function begin(head, text, count, now) {
  const { kids, wrong } = parseList(text), lines = kids.length + wrong.length;
  const why = !lines ? 'none' : wrong.length ? 'wrong' : count !== lines ? 'count' : null;
  return why ? { why, lines } : { run: { v: 1, at: now.toISOString(), head: tidy(head) || hm(now) + ' 출발', kids, events: [] } };
}

// ---- where every child is
const MOVES = { in: ['waiting', 'in'], absent: ['waiting', 'absent'], out: ['in', 'out'] };        // press: [allowed when, becomes]
export const STATES = ['waiting', 'in', 'out', 'absent'];
const counting = run => { const back = new Set(run.events.filter(e => e.kind === 'undo').map(e => e.of)); return run.events.filter(e => e.kind !== 'undo' && !back.has(e.n)); };
// -> { kids: [{ id, name, note, state, since }], waiting, in, out, absent, ended }; everybody in the order of the chat, in exactly one of the four groups
export function fold(run) {
  const kids = run.kids.map(k => ({ ...k, state: 'waiting', since: null })); let ended = null;
  for (const e of counting(run)) {
    if (e.kind === 'add') kids.push({ id: e.id, name: e.name, note: e.note, state: 'waiting', since: null });
    else if (e.kind === 'end') ended = e.at;
    else Object.assign(kids.find(k => k.id === e.id), { state: MOVES[e.kind][1], since: e.at });
  }
  return { kids, ended, ...Object.fromEntries(STATES.map(s => [s, kids.filter(k => k.state === s)])) };
}
// The press that an undo takes back: the last one of the run, or of one child; after the end only the end. An added child is never taken back: nobody leaves the list.
export function undoable(run, id) {
  const last = counting(run).filter(e => e.kind !== 'add' && (id == null || e.id === id || e.kind === 'end')).at(-1);
  return last && !(id != null && last.kind === 'end') ? last : null;
}
// -> the run with one more event, or null when the press is not allowed
export function add(run, { kind, id, of, name, note }, now) {
  const all = fold(run), kid = all.kids.find(k => k.id === id); let more = null;
  if (kind === 'undo') more = of != null && [undoable(run), ...all.kids.map(k => undoable(run, k.id))].some(e => e?.n === of) ? { of } : null;
  else if (all.ended) return null;
  else if (kind === 'end') more = all.waiting.length || all.in.length ? null : {};
  else if (kind === 'add') more = whyNot(tidy(name), all.kids.map(k => k.name)) ? null : { id: Math.max(...all.kids.map(k => k.id)) + 1, name: tidy(name), note: tidy(note) };
  else if (Object.hasOwn(MOVES, kind)) more = kid?.state === MOVES[kind][0] ? { id } : null;
  return more && { ...run, events: [...run.events, { n: (run.events.at(-1)?.n ?? 0) + 1, at: now.toISOString(), kind, ...more }] };
}

// ---- the text for the chat: every name exactly once, groups without anybody left out
export const hm = at => { const d = new Date(at); return String(d.getHours()).padStart(2, '0') + ':' + String(d.getMinutes()).padStart(2, '0'); };
// the time, with the date before it when that is another day than the run began
export const when = (at, run) => { const d = new Date(at); return (d.toDateString() === new Date(run.at).toDateString() ? '' : (d.getMonth() + 1) + '/' + d.getDate() + ' ') + hm(at); };
export function textOf(run, now) {
  const all = fold(run), row = (word, kids, say = k => k.name) => kids.length ? [word + ' ' + kids.length + '명: ' + kids.map(say).join(', ')] : [];
  return [
    run.head + ' · ' + (all.ended ? when(all.ended, run) + ' 끝' : when(now, run) + ' 현재') + ' · 모두 ' + all.kids.length + '명',
    ...row('차 안', all.in), ...row('기다리는 중', all.waiting), ...row('인계함', all.out, k => k.name + ' ' + when(k.since, run)), ...row('안 탐', all.absent),
  ].join('\n');
}

// ---- what the phone keeps
const KINDS = [...Object.keys(MOVES), 'add', 'undo', 'end'];
const sound = r => r?.v === 1 && typeof r.head === 'string' && typeof r.at === 'string' && Array.isArray(r.kids) && r.kids.length > 0 && r.kids.every(k => Number.isInteger(k.id) && k.name) && Array.isArray(r.events) && r.events.every((e, i) => e.n === i + 1 && KINDS.includes(e.kind));
// -> { run } (null: nothing kept) or { broken: true }: something is there or the store is shut, and nobody may take that for "no run"
export function load(store) {
  try { const s = store.getItem(KEY); if (s == null) return { run: null }; const run = JSON.parse(s); if (!sound(run)) return { broken: true }; fold(run); return { run }; } catch { return { broken: true }; }
}
// true only when the store gives back what was written
export function save(store, run) {
  try { const s = JSON.stringify(run); store.setItem(KEY, s); return store.getItem(KEY) === s; } catch { return false; }
}
