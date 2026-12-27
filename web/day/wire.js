// Contract 2 (studio/contract/api.schema.json) -> what the page holds, and back. Pure; the only place besides server/contract.js that knows the
// shape of an answer. Presses stay in the words of the contract from the moment they are made (day/rules.js lays them over the day).
//
// In the page: way 'to' (brings children to the academy; 'in' on the wire) or 'home'; a ride is { run } | { self } | { fetched } | { none };
// a receiver is { call: person, word } (is called before arrival) | { alone } | { unknown }; a time is minutes since midnight of the day shown.
import { minutes, momentIn } from './time.js';
import { dayName, relationWord } from '../words/ko.js';

export const wayIn = way => way === 'in' ? 'to' : 'home', wayOut = way => way === 'to' ? 'in' : 'home';
export const rideIn = r => r.mode === 'run' ? { run: r.run } : { [r.mode]: true };
export const rideOut = r => r.run ? { mode: 'run', run: r.run } : { mode: r.self ? 'self' : r.fetched ? 'fetched' : 'none', run: null };
export const receiveOut = r => r.call ? { kind: 'call', who: r.call } : { kind: r.alone ? 'alone' : 'not_known' };
// people: who a number stands for, by child, because one woman is the mother of one child and the aunt of another
export function receiveIn(r, child, people) {
  if (!r || r.kind === 'not_known') return { unknown: true }; if (r.kind === 'alone') return { alone: true };
  const id = r.who.id || r.who, known = people.get(child + ' ' + id) || (r.who.id && { relation: r.who.relation, label: r.who.label });
  return { call: id, word: known ? relationWord(known.relation, known.label) : relationWord('other', null) };
}
export const entryOut = (run, e) => ({ child: e.child, run, stop: e.stop, receive: receiveOut(e.receive), ...(e.at ? { at: e.at } : {}) });
export const WEEKDAYS = ['sun', 'mon', 'tue', 'wed', 'thu', 'fri', 'sat'];
export const peopleOf = keep => new Map((keep ? keep.children : []).flatMap(c => c.guardians.map(g => [c.child + ' ' + g.person, g])));

// day: GET /api/day; usual: GET /api/usual of its period and weekday, or null; keep: GET /api/keep; clocks: the minutes 20 and 10; seen: the minute at which the server said it
export function dayIn(day, { usual, keep, clocks, seen }) {
  const { date } = day, n = WEEKDAYS.indexOf(day.weekday), at = iso => momentIn(iso, date), people = peopleOf(keep);
  const places = (keep ? keep.places : []).map(p => ({ id: p.place, label: p.label })), place = id => places.find(p => p.id === id)?.label ?? null, vans = (keep ? keep.vehicles : []).map(v => v.van), van = id => vans.includes(id) ? vans.indexOf(id) + 1 : +(id.match(/\d+/) || [1])[0];
  const entry = e => { const stop = e.stop && (e.stop.id || e.stop); return { child: e.child, stop: stop || null, place: e.stop && e.stop.label || place(stop), receive: receiveIn(e.receive, e.child, people), at: e.at || null }; };
  const rides = new Map(); if (usual) for (const r of usual.rides) if (r.from <= date && (!r.to || date <= r.to)) { const key = r.child + ' ' + wayIn(r.way), old = rides.get(key); if (!old || r.from >= old.from) rides.set(key, r); }
  const now = new Map(day.runs.flatMap(r => r.entries.map(e => [e.child + ' ' + wayIn(r.way), entry(e)]))), usualOf = (child, way) => { const r = rides.get(child + ' ' + way); return r ? { ride: rideIn(r), ...entry(r), look: !!r.please_look } : null; }, lost = new Set(day.attention.filter(a => a.code === 'no_way_home').map(a => a.child));
  // the ways home of the whole week, for "on every day it comes" and for beginning a weekday that has no van home yet
  const week = Object.fromEntries([...(keep ? keep.usual || [] : []).filter(u => usual == null || u.weekday !== usual.weekday), ...(usual ? [usual] : [])].filter(u => u.period === day.period).map(u => [u.weekday, { runs: u.runs.filter(r => wayIn(r.way) === 'home' && r.from <= date && (!r.to || date <= r.to)).map(r => ({ van: van(r.van), vanId: r.van, leavesAt: r.leaves, endsAt: r.ends })).sort((a, b) => a.leavesAt < b.leavesAt ? -1 : 1), home: Object.fromEntries(u.rides.filter(r => wayIn(r.way) === 'home' && r.from <= date && (!r.to || date <= r.to)).map(r => [r.child, { ride: rideIn(r), receive: receiveIn(r.receive, r.child, people) }])) }]));
  return {
    week, plan: day.plan ? { to: day.plan.in, home: day.plan.home } : null, holiday: day.closed ? day.closed.state : null, closedKind: day.closed ? day.closed.kind : null, ahead: (keep ? keep.days || [] : []).map(d => ({ date: d.date, first: d.runs.filter(r => !r.cancelled).map(r => minutes(r.leaves)).sort((a, b) => a - b)[0] ?? null })), vans: (keep ? keep.vehicles : []).map(v => ({ vanId: v.van, van: van(v.van) })),
    date, weekday: n, weekdayName: dayName(n), minutes: clocks, seen, period: day.period, closed: day.closed && day.closed.state === 'closed', gen: day.gen, version: day.version, places, people, vanNo: van,
    runs: day.runs.map(r => { const way = wayIn(r.way), stops = new Set(r.entries.map(e => e.stop && e.stop.label)), leaves = minutes(r.leaves); return {
      run: r.run, van: van(r.van), vanId: r.van, way, leaves, leavesAt: r.leaves, ends: r.ends ? minutes(r.ends) : leaves + 20, endsAt: r.ends, state: r.state, cancelled: r.cancelled, place: way === 'to' && stops.size === 1 ? [...stops][0] : null,
      has: r.has && { id: r.has.issue, vanId: r.has.van, leavesAt: r.has.leaves, entries: r.has.entries.map(entry), at: at(r.has.time), today: r.has.from_date === date }, asks: r.needs.includes('ask_driver'),
      ready: r.ready_snapshot && r.ready_snapshot.children.map(c => c.child), gone: day.attention.filter(a => a.code === 'van_gone' && a.run === r.run).map(a => a.child) }; }),
    children: day.children.map(c => { const to = usualOf(c.child, 'to'), home = usualOf(c.child, 'home'), inn = now.get(c.child + ' to') || to || {}; return {
      child: c.child, name: c.label, tell: c.tell || '', fresh: c.fresh, provisional: c.provisional, absent: c.presence === 'absent', here: c.attention.includes('here_but_absent'), came: at(c.came_at), camePress: c.came_press,
      to: rideIn(c.in), home: rideIn(c.home), stop: c.stop ? c.stop.id : null, place: c.stop ? c.stop.label : null, receive: receiveIn(c.receive, c.child, people), at: (now.get(c.child + ' home') || home || {}).at || null,
      toMore: { stop: inn.stop || null, place: inn.place || null, receive: inn.receive || { unknown: true }, at: inn.at || null }, usual: { to, home }, only: c.today_only,
      expected: !!to || !!home || c.today_only.length > 0 || c.came_at != null || lost.has(c.child) }; }),
    issues: day.issues.map(i => ({ id: i.issue, runs: i.runs.map(r => ({ run: r.run, vanId: r.van, leavesAt: r.leaves })), entries: i.entries.map(e => ({ run: e.run, ...entry(e) })), text: i.text, handed: at(i.handed_at), given: at(i.given_at), known: i.known.map(k => ({ vanId: k.van, at: at(k.at), how: k.how })) })),
    presses: day.presses.map(p => ({ press: p.press, action: p.action, children: p.children, at: at(p.pressed_at), undone: p.undone, undo: p.undo })),
    proposals: (day.proposals || []).filter(p => p.kind === 'same_child' && p.outcome == null).map(p => [p.child, p.other_child]),
    choices: day.choices.map(c => ({ ...c, way: c.way && wayIn(c.way) })),
  };
}
