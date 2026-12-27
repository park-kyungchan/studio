// The line on top: the clock, and one thing at a time, the most urgent first. It is where "only today" is said without being asked.
import { h } from '../kit/dom.js';
import { twoLines } from '../kit/parts.js';
import { act, app as W, dayName, head, onlyToday, onlyTodayShort, sending, short, vanShort } from '../words/ko.js';

export function message(app) {
  const { day, ui } = app, k = id => day.kid(id), more = a => a.length - 1, van = r => r && r.run ? vanShort(day.run(r.run)) : null, hold = id => () => app.hold('child', id);
  if (ui.pull) return { kind: 'pull', words: head.pull(k(ui.pull)) };
  if (ui.held) {
    const { kind, id } = ui.held; if (kind === 'put') return { kind: 'hold-put', words: day.run(id) ? head.put(day.run(id)) : head.putSelf }; if (kind !== 'child') return { kind: 'hold-' + kind, words: head[kind] };
    const c = k(id); return { kind: 'hold-child', words: c.absent ? head.childAbsent(c) : c.home.none ? head.childNoWay(c) : head.child(c, van(c.to), van(c.home)) };
  }
  const said = () => { const [what, how, under, wish] = ui.say.words, way = app.sending, { about } = ui.say; return { kind: 'said', sending: way, pill: how === 'today' && app.canBeWeekly() ? ['weekly', act.weekly(dayName(day.base.weekday)), app.weekly] : about === 'mark' && day.lastMark ? ['unmark', act.unmark, () => app.unmark(day.lastMark), day.lastMark] : about && about.back ? ['off-back', act.undo, about.back] : null, words: way ? [wish || what, sending[way]] : [what, under || (how === 'today' ? onlyToday : '')] }; };
  if (app.looking) return ui.say ? said() : { kind: 'look', words: head.look(day.base.date, dayName(day.base.weekday)) };
  if (day.holiday === 'undecided') return { kind: 'holiday', words: head.holiday(day.base.date, dayName(day.base.weekday)) };      // the strip asks; nothing else is asked before it is answered
  if (day.rest) return ui.say ? said() : { kind: 'calm', words: [head.today(dayName(day.base.weekday), day.base.date), W.closed] };
  // two warnings that a press of hers has just made come before the words about that press
  const uncalled = day.uncalled(), late = day.vanGone(), unsent = () => app.mark('list_withdrawn', day.lyingTexts());
  if (uncalled.length) return { kind: 'uncalled', warn: true, words: head.uncalled(k(uncalled[0]), more(uncalled)), go: () => { app.hold('child', uncalled[0]); app.open('who'); } };
  if (late.length) return { kind: 'van-gone', warn: true, words: head.vanGone(k(late[0].child), day.run(late[0].run), more(late)), go: () => app.openVan(late[0].run) };
  if (ui.say) return said();
  if (ui.van) return { kind: 'van', words: head.van(day.run(ui.van)) };
  const waits = day.unconfirmed().find(t => !t.stale);
  if (waits) return { kind: 'unsent', warn: true, words: head.unsent(day.run(waits.runs[0])), pill: ['not-sent', act.notSent, unsent] };
  const lost = day.noWay(), here = day.here(), twins = day.sameName(), who = day.noReceiver(), miss = day.arrivals ? day.notKnown() : [], handed = day.handed(), unsure = day.unsure();
  if (day.noVanHome) return { kind: 'no-van-home', warn: true, words: head.noVanHome(dayName(day.base.weekday)), go: () => app.open('begin') };
  if (lost.length) return { kind: 'noway', warn: true, words: head.noWay(k(lost[0]), more(lost)), go: hold(lost[0]) };
  if (here.length) return { kind: 'here', warn: true, words: head.here(k(here[0]), more(here)), go: hold(here[0]) };
  if (handed.length) return { kind: 'handed', words: head.handed, pill: ['not-sent', act.notSent, unsent] };
  if (who.length && day.loud) return { kind: 'receiver', warn: true, words: head.receiver(k(who[0]), more(who)), go: hold(who[0]) };
  if (miss.length) return { kind: 'notknown', warn: true, words: head.notKnown(k(miss[0]), more(miss)), go: () => app.hold('came') };
  if (twins.length && !day.twins().length) return { kind: 'same-name', warn: true, words: head.sameName(k(twins[0]), twins.filter(id => k(id).name === k(twins[0]).name).length), go: () => app.telling(twins[0]) };
  if (unsure.length) return { kind: 'unsure', warn: true, words: head.unsure(k(unsure[0]), more(unsure)), go: () => app.work('look') };
  const n = day.order.filter(id => { const c = day.changed(id); return c.absent || c.to || c.home || c.receive || c.stop; }).length;
  if (who.length) return { kind: 'calls', words: [head.today(dayName(day.base.weekday), day.base.date), head.calls(who.length, day.openCalls())], go: () => app.work('calls') };      // no warning: a stock that is worked off, one press for each child
  return { kind: 'calm', words: [head.today(dayName(day.base.weekday), day.base.date), day.draft ? head.draft : n ? head.changed(n) : app.pulls() ? head.usual : head.tip] };
}

export function header(app) {
  // beside an offer there is less room on the phone: then the day folds to its first letter, and a long line stands alone
  const m = message(app), { day, ui } = app, narrow = !!m.pill && !app.pc, [big, under] = m.words, words = narrow && !m.sending && big.length > 10 ? twoLines(big) : twoLines(big, narrow && under === onlyToday ? onlyTodayShort : narrow && m.sending ? sending.short[m.sending] : under), d = dayName(day.base.weekday);
  return h('header', { class: 'top' + (m.warn ? ' warned' : '') + (m.sending ? ' sending' : '') + (app.looking ? ' looking' : '') + (ui.held ? ' holding' : '') },
    h('button', { type: 'button', class: 'clock', 'data-act': 'clock', disabled: !app.practice || app.pc || app.looking, on: () => app.practice.toggle() }, app.looking ? act.nextWeek : short(app.now())),
    m.go ? h('button', { type: 'button', class: 'word', 'data-act': 'attend', 'data-msg': m.kind, on: m.go }, words) : h('div', { class: 'word', 'data-msg': m.kind, role: 'status' }, words),
    m.pill && h('button', { type: 'button', class: 'pill' + (Array.isArray(m.pill[1]) ? ' day' : ''), 'data-act': m.pill[0], 'data-value': m.pill[3], on: m.pill[2] }, Array.isArray(m.pill[1]) ? twoLines(...m.pill[1]) : m.pill[1]),
    app.looking ? h('button', { type: 'button', class: 'pill', 'data-act': 'today', on: () => app.look(null) }, act.toToday)
      : !ui.held && h('button', { type: 'button', class: 'pill day' + (narrow ? ' folded' : ''), 'data-act': 'days', 'aria-label': narrow ? d + ', ' + act.otherDay : null, on: () => app.open(ui.sheet === 'days' ? null : 'days') }, narrow ? h('b', {}, d[0]) : twoLines(d, day.draft ? act.isDraft : act.otherDay)));
}
