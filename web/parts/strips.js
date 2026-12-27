// Strips that come only when needed: two devices said two things, a copied text is no longer true, the driver has to know (stays until he does, or the run
// is over), and the server does not answer or does not take what is pressed.
import { h } from '../kit/dom.js';
import { button, twoLines } from '../kit/parts.js';
import { act, ask, clash, everyOf, holiday, late as lateWords, label, line, receiver, relationWord, same, why } from '../words/ko.js';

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
// what the service did not do, whatever it was and however it was pressed: all of them by name, why, and what holds now. It hangs right under the header, over every wall and sheet, until
// she has read it, also after a reload and on every page of this device (server/line.js, late). The one that the open sheet "clash" is about stands there
export function lateStrip(app) {
  const day = app.current || app.day, late = app.line.late.filter(p => !(app.ui.sheet === 'clash' && app.ui.clash && app.ui.clash.press === p.press)); if (!late.length) return null;
  // a van or a ride that does not stand on that day: what she can do about it depends on what she pressed
  const unfound = p => { const { input: i, action } = p, days = i.scope === 'from_date'; return action === 'ride_set' && i.run || action === 'driver_knows' ? (days ? why.noVanThen : why.noVan) : ['receiver_set', 'stop_set'].includes(action) && days ? why.noRideThen : null; }, rides = run => !!day.run(run) && day.list(run).length > 0;
  const reason = p => { const { code, result } = p.r || {}; return code === 'not_found' && unfound(p) ? unfound(p) : code === 'changed_since' && p.action === 'undo' && p.back && p.back.action === 'run_set' && !p.back.was && rides(p.back.input.run) ? why.ridden : p.action === 'choice_set' && ['changed_since', 'not_found'].includes(code) ? why.settled : result === 'gone' ? why.gone : result === 'stale' ? why.stale : result === 'choose' ? why.choose : code === 'changed_since' && !p.line ? lateWords.newer : why[code] || why.other; }, one = late.every(p => reason(p) === reason(late[0])) && late.length > 1, title = lateWords.title(late.length);
  const rows = late.map(p => { const { input: i, action } = p, id = app.about(p), r = action === 'run_set' && day.run(i.run), now = r ? lateWords.now(r) : action === 'day_closed' && i.date === day.base.date && day.holiday ? lateWords.day(day.holiday) : null, small = [p.date !== day.base.date && p.date && lateWords.on(p.date), !one && reason(p), now].filter(Boolean).join(' · '); return h('li', {}, h('b', {}, lateWords.what(p, id && day.kid(id), app.vanOf, day.run) + (p.back === true ? ' ' + act.undo : '')), small && h('small', {}, small)); });
  return h('section', { class: 'asking late', role: 'alert', 'data-ask': 'late', 'data-about': late.map(p => p.press).join(' ') }, h('p', {}, twoLines(title[0], one ? reason(late[0]) : title[1])), h('ul', { tabindex: 0 }, rows), button('fill', lateWords.read, 'late-read', () => app.lateRead(late.map(p => p.press))));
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
    h('div', { class: 'two' }, button('line', twoLines(...same.apart), 'apart', () => app.apart(pair)), button('line', twoLines(...same.join), 'join', () => app.join(pair), { disabled: off })));
}
const wordOf = (day, child, id) => { const g = day.people(child).find(g => g.person === id); return relationWord(g ? g.relation : 'other', g && g.label); };
export function awayLine(app) {
  const l = app.line, words = l.trouble ? (line.trouble[l.trouble] || line.trouble.other)(l.number) + line.kept(l.waiting) : l.away != null ? line.away(momentOfDay(l.away), l.waiting) : l.stopped ? line.stopped(l.waiting) : l.aside ? line.aside(l.aside) : null;
  return words && h('div', { class: 'away', role: 'status', 'data-away': l.trouble || (l.away != null ? 'away' : l.stopped ? 'stopped' : 'aside') }, h('p', {}, words), l.trouble === 'version_mismatch' && button('line', act.reopen, 'reopen', app.reopen));
}
export const momentOfDay = iso => +iso.slice(11, 13) * 60 + +iso.slice(14, 16);
