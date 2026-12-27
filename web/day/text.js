// The text she sends in the chat, which drivers and teachers read alike: on top who was taken out and who was added, then every run with its time and van
// first and one child in a line below it. "Taken out" and "added" count against what the driver HAS, never against a text of which nobody knows whether it was sent.
// It has to pass studio/contract/cases/text.json (test/text.test.mjs).
import { message as M, label } from '../words/ko.js';

export function textFor(day, runs) {
  const out = new Map(), into = new Map(), other = new Map(), still = new Map(), not = new Map(), unknown = new Map(), add = (map, id, run) => map.set(id, [...(map.get(id) || []), run]), way = run => day.run(run).way, turned = [];
  let changes = 0, lasting = 0;
  for (const run of runs) {
    const d = day.difference(run), put = (rows, map) => rows.forEach(e => add(map, e.child, run));
    if (!d.first) { if (day.differs(run)) { changes++; if (day.lastingOnly(run)) lasting++; } if (d.moved) { const h = day.has(run); turned.push(M.turned(M.when(day.run(run)), M.when({ leavesAt: h.leavesAt, van: day.base.vanNo(h.vanId) }))); } put(d.out, out); put(d.added, into); put(d.other, other); } put(d.still, still); put(d.not, not);
    if (way(run) === 'home') put(day.list(run).filter(e => e.receive.unknown), unknown);
  }
  const when = run => M.when(day.run(run)), line = (word, id, what) => word + ': ' + label(day.kid(id)) + ' (' + what + ')', each = (word, map) => [...map].map(([id, at]) => line(word, id, at.map(when).join(', '))), gone = [], moved = [], fresh = [];
  for (const [id, from] of out) {                                           // off one van and on another of the same way: one line, from -> to
    const to = into.get(id) || [], pairs = from.map(f => [f, to.find(t => way(t) === way(f))]), left = pairs.filter(p => !p[1]).map(p => p[0]);
    pairs.filter(p => p[1]).forEach(([f, t]) => { moved.push(line(M.moved, id, when(f) + ' → ' + when(t))); into.set(id, into.get(id).filter(x => x !== t)); });
    if (left.length) gone.push(line(M.out, id, left.map(when).join(', ')));
  }
  for (const [id, to] of into) if (to.length) fresh.push(line(M.added, id, to.map(when).join(', ')));
  const row = (e, run) => [e.at, e.place || (way(run) === 'home' && M.noStop), way(run) === 'to' && e.receive.unknown ? '' : M.who(e.receive)].filter(Boolean).join(', '), entry = (id, run) => day.list(run).find(e => e.child === id);
  const lines = [...gone, ...moved, ...fresh, ...turned, ...[...other].map(([id, at]) => line(M.other, id, at.map(when).join(', ') + ', ' + row(entry(id, at[0]), at[0]))), ...each(M.still, still), ...each(M.not, not), ...(unknown.size > 3 ? [M.manyUnknown(unknown.size)] : each(M.unknown, unknown))];      // of many the top says how many, and every one says it at its name
  const blocks = runs.map(run => M.run(day.run(run)) + '\n' + (day.cancelled(run) ? M.cancelled : day.list(run).sort((a, b) => (a.at || '') < (b.at || '') ? -1 : (a.at || '') > (b.at || '') ? 1 : 0).map(e => label(day.kid(e.child)) + (row(e, run) ? ' (' + row(e, run) + ')' : '')).join('\n') || M.empty));      // the entry, not the child: whom nobody calls never stands in a text
  return [lines.join('\n'), ...blocks, M.end(day.base.date, day.base.weekdayName, !changes ? 'plain' : lasting === changes ? 'weekly' : lasting ? 'plain' : 'today')].filter(Boolean).join('\n\n');
}
