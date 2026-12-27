// Strips that come only when needed: two devices said two things, a copied text is no longer true, the driver has to know (stays until he does, or the run
// is over), and the server does not answer or does not take what is pressed.
import { h } from '../kit/dom.js';
import { button, twoLines } from '../kit/parts.js';
import { act, ask, clash, everyOf, holiday, late as lateWords, label, line, receiver, relationWord, same } from '../words/ko.js';

// a copied text that says something that is no longer so: only she knows whether it went out. "Sent" makes a new text wait; "not sent" ends the matter
export function sentStrip(app) {
  const { day } = app, t = app.looking ? null : day.unconfirmed().find(t => t.stale); if (!t) return null; const who = [...new Set(t.runs.flatMap(run => day.difference(run)).flatMap(d => [...d.still, ...d.not]).map(e => e.child))];
  return h('section', { class: 'asking', role: 'alert', 'data-ask': 'text' }, h('p', {}, twoLines(...ask.sent(t.at, who.length ? label(day.kid(who[0])) : '', who.length - 1))), h('div', { class: 'two' }, button('fill', act.sent, 'sent', () => app.mark('list_given', [t.text])), button('line', act.notSent.join(' '), 'not-sent', () => app.mark('list_withdrawn', [t.text]))));
}
// the way she reached him ends the question: he answered in the chat, or she told him on the telephone
export function askStrip(app) {
  const runs = app.looking ? [] : app.day.ask(); if (!runs.length) return null; const run = runs[0], r = app.day.run(run);
  return h('section', { class: 'asking', role: 'alert', 'data-ask': run }, h('p', {}, twoLines(...ask.title(r, app.day.phase(run), runs.length - 1))),
    h('div', { class: 'two' }, button('fill', act.answered[0], 'knows', () => app.knows(run, 'he_answered'), { 'aria-label': act.answered.join(', ') }), button('line', act.phoned[0], 'phoned', () => app.knows(run, 'i_called'), { 'aria-label': act.phoned.join(', ') })));
}
// what was pressed on this device and what the server holds do not go together: both stand here, on every device, until she presses one (DESIGN.md 11.5, 8).
// "From now on" asks once for each weekday: the strip names it, the answer carries it, and the next question of the same press comes right behind it
export function choiceStrip(app) {
  const { day } = app, c = app.looking ? null : day.choices.find(c => c.child && day.kid(c.child)); if (!c) return null; const k = day.kid(c.child);
  // a ride may carry whom to call and where to get off: what is the same on both sides is not said
  const differs = f => c.mine && c.current && JSON.stringify(c.mine[f] ?? null) !== JSON.stringify(c.current[f] ?? null), stopped = v => day.places.find(p => p.id === v)?.label || clash.noStop, called = v => receiver(v && v.kind === 'call' ? { word: wordOf(day, k.child, v.who.id || v.who) } : { alone: !!v && v.kind === 'alone', unknown: !v || v.kind !== 'alone' });
  const word = v => c.aspect === 'presence' ? clash.presence[v] : c.aspect === 'tell' ? v || clash.noTell : c.aspect === 'stop' ? stopped(v) : c.aspect === 'receiver' ? called(v) : !v ? clash.none : [v.run && day.run(v.run) ? clash.ride(day.run(v.run)) : clash[v.mode] || clash.none, differs('receive') && v.receive && called(v.receive), differs('stop') && stopped(v.stop)].filter(Boolean).join(' · ');
  return h('section', { class: 'asking', role: 'alert', 'data-ask': 'choice', 'data-about': [c.press, c.child, c.aspect, c.weekday].filter(Boolean).join(' ') }, h('p', {}, twoLines(...clash.title(k, day.choices.length - 1, c.weekday && everyOf([c.weekday])))), h('div', { class: 'two' }, button('line', twoLines(...clash.now(word(c.current)).reverse()), 'keep-now', () => app.choose(c, 'current')), button('fill', twoLines(...clash.mine(word(c.mine)).reverse()), 'take-mine', () => app.choose(c, 'mine'))));
}
// presses made without the line that the server did not take, because the other device had said something newer: which they were and what holds now. Stays until she has read it
export function lateStrip(app) {
  const { late } = app.ui, { day } = app; if (app.looking || !late.length) return null;
  const rows = late.slice(-3).map(({ press, child, why }) => { const { input: i, action } = press, r = action === 'run_set' && day.run(i.run); return h('li', {}, h('b', {}, lateWords.what(press, child, app.vanOf)), h('small', {}, why + (r ? ' · ' + lateWords.now(r) : action === 'day_closed' && i.date === day.base.date && day.holiday ? ' · ' + lateWords.day(day.holiday) : ''))); });
  return h('section', { class: 'asking', role: 'alert', 'data-ask': 'late' }, h('p', {}, twoLines(...lateWords.title(late.length))), h('ul', {}, rows), button('fill', lateWords.read, 'late-read', app.lateRead));
}
// a public holiday that nobody has decided: one press, and the day is one or the other
export function holidayStrip(app) {
  const { day } = app; if (app.looking || day.holiday !== 'undecided') return null;
  return h('section', { class: 'asking', role: 'alert', 'data-ask': 'holiday' }, h('p', {}, twoLines(...holiday.ask(day.base.date))), h('div', { class: 'two' }, button('fill', holiday.off, 'day-off', () => app.decide('closed')), button('line', holiday.on, 'day-on', () => app.decide('open'))));
}
// two entries of one name, at least one typed in here: she says whether they are one child. Joining needs the server and is for good, so the strip says both
export function sameStrip(app) {
  const { day } = app, pair = app.looking ? null : day.twins()[0]; if (!pair) return null; const [keep, merge] = pair.map(day.kid), off = app.line.away != null || !!app.line.trouble;
  return h('section', { class: 'asking', role: 'alert', 'data-ask': 'same' }, h('p', {}, twoLines(...same.title(keep))), h('ul', {}, [keep, merge].map(k => h('li', {}, h('b', {}, label(k)), ' ' + same.row(k.home.run && day.run(k.home.run), k)))), h('p', { class: 'note' }, off ? line.needs : same.note),
    h('div', { class: 'two' }, button('line', twoLines(...same.apart), 'apart', () => app.apart(pair)), button('fill', twoLines(...same.join), 'join', () => app.join(pair), { disabled: off })));
}
const wordOf = (day, child, id) => { const g = day.people(child).find(g => g.person === id); return relationWord(g ? g.relation : 'other', g && g.label); };
export function awayLine(app) {
  const l = app.line, words = l.trouble ? (line.trouble[l.trouble] || line.trouble.other)(l.number) + line.kept(l.waiting) : l.away != null ? line.away(momentOfDay(l.away), l.waiting) : l.stopped ? line.stopped(l.waiting) : l.aside ? line.aside(l.aside) : null;
  return words && h('div', { class: 'away', role: 'status', 'data-away': l.trouble || (l.away != null ? 'away' : l.stopped ? 'stopped' : 'aside') }, h('p', {}, words), l.trouble === 'version_mismatch' && button('line', act.reopen, 'reopen', app.reopen));
}
export const momentOfDay = iso => +iso.slice(11, 13) * 60 + +iso.slice(14, 16);
