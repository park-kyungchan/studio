// The line at the thumb. At rest: tools at the left, and at the right the one next step for the drivers' text. While a child is carried it turns into fields to let go over.
import { h } from '../kit/dom.js';
import { button, twoLines } from '../kit/parts.js';
import { act, label, undoes } from '../words/ko.js';

// Corrections are collected: while no van that has to hear of it is near, what waits is one quiet line that only counts, and nothing moves or turns yellow.
// From 20 minutes before a departure the text comes out of its slot as a strip of paper. The whole day can be copied at any time.
function next(app) {                                                        // collected -> copy -> sent -> does he know? -> the whole day
  const { day } = app, give = day.give(), lying = day.lying(), diff = give.map(run => [run, day.difference(run)]), who = [...new Set(diff.flatMap(([, d]) => [...(d.first ? [] : [...d.out, ...d.added, ...d.other]), ...d.still, ...d.not].map(e => e.child)))];
  if (give.length && day.urgent()) return button('main strip', h('span', {}, twoLines(...act.copy(give.length, who.length ? label(day.kid(who[0])) : '', who.length - 1))), 'copy', () => app.copy(give));
  if (give.length) { const weekly = give.filter(day.lastingOnly); return button('main gathered', twoLines(...(weekly.length === give.length ? act.weeklyChange(weekly.length) : act.gathered(who.length, give.length))), 'copy', () => app.copy(give)); }
  if (lying.length) return button('main' + (day.unconfirmed().some(t => !t.stale) ? ' warn' : ''), twoLines(...act.pasted(lying.length)), 'pasted', app.given);
  if (day.ask().length || day.unconfirmed().length) return h('div', { class: 'main quiet asks', 'data-act': 'asks' }, twoLines(...(day.unconfirmed().length ? act.asksSent : act.asks)));
  return day.whole().length ? button('main whole', twoLines(...act.whole), 'copy-day', app.copyDay) : h('div', { class: 'main quiet', 'data-act': 'nothing' }, twoLines(...act.quiet));
}

export function dock(app) {
  const { day, ui } = app, box = (...kids) => h('nav', { class: 'dock' + (ui.pull ? ' fields' : '') }, kids);
  if (app.looking) return box(ui.held ? button('line', act.close, 'release', app.release) : h('span', {}), button('main', act.toToday, 'today-dock', () => app.look(null)));
  if (ui.pull) return box(...[['absent', act.absentLong], ['alone', act.alone], ['who', act.who]].map(([id, words]) => h('div', { class: 'field', 'data-field': id }, words)));
  const held = ui.held && ui.held.kind;
  if (held === 'child') {
    const k = day.kid(ui.held.id);
    return box(k.absent || k.here ? button('main', act.back, 'back', () => app.back(k.child)) : button('main', act.absentLong, 'absent-child', () => app.absent(k.child)),
      !k.absent && button('line', act.alone, 'alone', () => k.home.none ? app.walk(k.child, 'home') : app.receive(k.child, { alone: true })), !k.absent && !app.pc && button('line' + (k.receive.unknown || day.isUncalled(k.child) ? ' warn' : ''), act.who, 'who', () => app.open('who')), button('line', act.close, 'release', app.release));
  }
  if (day.rest) return box(button('line', twoLines(...act.daysOff), 'off-open', app.openOff), h('div', { class: 'main quiet', 'data-act': 'nothing' }, twoLines(...act.dayOff)));
  const out = day.absent().length, last = day.lastPress, child = last && app.about(last), full = last && app.line.find(last.press), what = last && (full && full.act && !child ? undoes[full.act.split(' ')[0]] : full && full.input.scope === 'from_date' && !full.act ? undoes.weekly : child ? label(day.kid(child)) : undoes[last.action]), undo = button('tool', twoLines(act.undo, what), 'undo', () => app.undo(last.press), { disabled: !last, 'data-value': last && last.press });
  if (held) return box(button('line', act.done, 'release', app.release), undo, held !== 'absent' && button('line', act.newChild, 'new-child', app.askChild), next(app));      // a name she looks for on this wall and does not find
  if (ui.van) return box(button('line', act.close, 'release', app.closeVan), button('line', twoLines(...act.put), 'put', () => app.put(ui.van), { disabled: day.phase(ui.van) === 'over' }), button('line', twoLines(...act.copyOne), 'copy-one', () => app.copy(day.complete([ui.van]))), next(app));
  return box(button('tool', out ? twoLines(act.absent, act.people(out)) : act.absent, 'absent', () => app.hold('absent')), button('tool', act.came, 'came', () => app.hold('came')), undo, next(app));
}
