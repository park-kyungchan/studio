// The sheets of paper: who is called before arrival, which day, the text that was copied, a text that was older than the list, and making a draft the usual one.
import { h } from '../kit/dom.js';
import { PAINTS } from '../kit/kit.js';
import { button, choices, note, sheet, twoLines } from '../kit/parts.js';
import { RECEIVERS, act, app as W, at, begin, chain, child as C, clash, confirm, dayName, days, everyOf, label, look, receiver, relationWord, short, slip, tell, time, van, vanSide as V, who } from '../words/ko.js';
import { nameOf, placeOf, same } from '../day/names.js';
import { WEEKDAYS, entryOut } from '../day/wire.js';
import { minutes } from '../day/time.js';
import { nextVan, vanSide } from './van.js';
import { offSheet } from './off.js';

const receiverOf = (app, k) => [at(app.day.run(k.home.run).leaves), k.place, k.receive.unknown ? null : receiver(k.receive)].filter(Boolean).join(' · ');
// the text on its strip of paper; what changed stands in heavy letters on top
const strip = text => { const [top, ...lists] = text.split('\n\n'); return h('pre', { tabindex: 0, 'data-text': '' }, h('b', {}, top), '\n\n' + lists.join('\n\n')); };
// a field and its button. read() says what the words are, or why not: then that stands under the field in words, and what she typed stays
const writes = (hint, act, words, give, { read = v => v.trim() ? { ok: v.trim() } : null, why = {}, look = 'line', ...more } = {}) => {
  const field = h('input', { placeholder: hint, 'aria-label': hint, 'data-act': act, autocomplete: 'off', enterkeyhint: 'done', ...more }), wrong = h('p', { class: 'wrong', role: 'alert' }), form = h('form', { class: 'write', novalidate: true }, field, button(look, words, act + '-write', null, { type: 'submit' }), wrong);
  form.addEventListener('submit', e => { e.preventDefault(); const r = read(field.value); if (!r) return; if (!r.ok) { wrong.textContent = why[r.why]; field.focus(); return; } field.value = ''; field.blur(); give(r.ok); }); field.addEventListener('input', () => { wrong.textContent = ''; }); return form;
};

// a time that is past, or none at which a van leaves: she says whether she means it. The afternoon stands first when it is likely what she meant
const clockOf = m => String(m / 60 | 0).padStart(2, '0') + ':' + String(m % 60).padStart(2, '0');
function oddSheet(app, name) {
  const { m, why, take, pm } = app.ui.odd, go = to => () => { app.ui.odd = null; take(to); };
  return sheet(name, time.ask(m), () => app.open(null), h('p', { class: 'fact' }, time.odd[why](why === 'past' ? app.now() : why === 'far' ? app.day.run(app.ui.time) : null)), pm && button('fill big', time.pm(m), 'time-pm', go(m + 720)), h('div', { class: 'two' }, button('line', time.again, 'time-again', () => { app.ui.odd = null; app.refresh(); }), button('line', time.asIs, 'time-as-is', go(m))));
}
// two persons of one word (two aunts) carry what else is known of them
const named = all => all.map(u => u.g && u.g.label && all.some(o => o !== u && o.g && o.word === u.word) && !u.word.includes(u.g.label) ? { ...u, word: u.word + ' ' + u.g.label } : u);
// one child after the other: how many are left, what was just said and its way back, and "later" for a child she cannot answer now
const onward = app => { const { work } = app.ui; if (!work) return null; return [note(chain.left(app.workLeft().length) + (work.last ? ' · ' + chain.last(work.last) : '')), h('div', { class: 'two' }, work.last && app.day.lastPress && button('line', act.undo, 'undo', () => app.undo(app.day.lastPress.press), { 'data-value': app.day.lastPress.press }), button('line', chain.skip, 'skip', app.skip))]; };
export const SHEETS = {
  // a ride home that the draft was not sure of: right, or another van
  look(app) {
    const { day } = app, k = day.kid(app.ui.held.id), r = k.home.run && day.run(k.home.run), has = [r ? at(r.leaves) + ' ' + van(r) : look.self, k.place || clash.noStop, r && (k.receive.unknown ? look.noCall : receiver(k.receive))].filter(Boolean).join(' · ');
    return sheet('look', look.title(k), app.release, h('p', { class: 'fact' }, has), button('fill big', look.right, 'right', () => app.right(k.child)), note(look.note), button('line', look.who, 'who', () => app.open('who')), onward(app));
  },
  // two of one name: the word goes to the one she means, so both stand here with what they do today
  tell(app) {
    const { day } = app, k = day.kid(app.ui.held.id), all = day.everybody.map(day.kid).filter(o => o.name === k.name), where = o => [o.home.run ? at(day.run(o.home.run).leaves) + ' ' + van(day.run(o.home.run)) : o.home.none ? clash.none : clash.self, o.place || clash.noStop, o.to.run && at(day.run(o.to.run).leaves) + ' ' + V.way(day.run(o.to.run)).split(' ')[0]].filter(Boolean).join(' · ');
    return sheet('tell', all.length > 1 ? tell.title(k.name) : tell.one(k), app.release, all.length > 1 && h('div', { class: 'choices pair' }, all.map(o => h('button', { type: 'button', 'data-act': 'tell-whom', 'data-child': o.child, 'aria-pressed': String(o.child === k.child), on: () => app.telling(o.child) }, h('b', {}, (o.child === k.child ? '✓ ' : '') + label(o)), h('small', {}, where(o))))), note(tell.lead),
      writes(tell.hint, 'tell', tell.write, w => app.tell(k.child, w), { read: v => { const r = nameOf(v); return r.ok && all.some(o => o !== k && same(o.tell, r.ok)) ? { why: 'taken' } : r; }, why: tell.why, look: 'fill', maxlength: 20 }));
  },
  // a weekday without a van home: the vans and times of another weekday, or one van
  begin(app) {
    if (app.ui.odd) return oddSheet(app, 'begin'); const { day } = app, week = day.base.week, here = app.weekday(), like = Object.keys(week).filter(d => d !== here && week[d].runs.length), v = app.ui.beginVan || day.base.vans[0].vanId, read = t => !/^\d\d:\d\d$/.test(t) ? { why: 'empty' } : day.runs('home').some(r => day.run(r).leavesAt === t && day.run(r).vanId === v) ? { why: 'there' } : { ok: t };
    return sheet('begin', begin.title(dayName(day.base.weekday)), () => app.open(null), note(begin.lead), !day.runs('home').length && h('div', { class: 'likes' }, like.map(d => button('line', twoLines(begin.like(dayName(WEEKDAYS.indexOf(d)), week[d].runs.length), week[d].runs.map(r => at(minutes(r.leavesAt))).join(' · ')), 'begin-like', () => app.beginLike(d), { 'data-day': d }))), h('h3', {}, begin.one),
      h('div', { class: 'two' }, day.base.vans.map(x => button(x.vanId === v ? 'fill' : 'line', (x.vanId === v ? '✓ ' : '') + van(x), 'begin-van', () => { app.ui.beginVan = x.vanId; app.refresh(); }, { 'aria-pressed': String(x.vanId === v), 'data-van': x.vanId }))), writes(begin.time, 'begin-time', begin.write, t => app.typed(minutes(t), m => app.beginOne(v, clockOf(m))), { type: 'time', read, why: { empty: begin.why, there: begin.there } }));
  },
  who(app) {
    const { day } = app, k = day.kid(app.ui.held.id), people = day.people(k.child), now = k.receive.unknown ? null : k.receive.alone ? 'alone' : k.receive.call;
    // the usual relations, each standing for the person this child has, and behind them whoever else belongs to it
    const usual = RECEIVERS.map(relation => { const g = people.filter(g => g.relation === relation).sort((a, b) => (b.person === now) - (a.person === now) || (b.may_call !== false) - (a.may_call !== false))[0]; return { id: g ? g.person : relation, word: relationWord(relation), who: g ? { person: g.person, relation } : { relation }, g }; }), rest = people.filter(g => !usual.some(u => u.id === g.person)).map(g => ({ id: g.person, word: relationWord(g.relation, g.label), who: { person: g.person, relation: g.relation }, g })), all = [...named([...usual, ...rest]), { id: 'alone', word: who.alone, who: { alone: true } }];
    // for today, or for every day on which this child comes home: she says which, once for the whole row of children nobody is known for
    const days = app.looking ? [] : day.daysOf(k.child).map(d => d.weekday), all4 = app.forAll(k.child), span = days.length > 0 && h('div', { class: 'two span', role: 'group' }, button(all4 ? 'line' : 'fill', (all4 ? '' : '✓ ') + who.today, 'for-today', () => app.setForAll(k.child, false), { 'aria-pressed': String(!all4) }), button(all4 ? 'fill' : 'line', (all4 ? '✓ ' : '') + everyOf(days), 'for-all', () => app.setForAll(k.child, true), { 'aria-pressed': String(all4) }));
    const calls = [span, choices('receiver', all.map(u => ({ id: u.id, word: u.word, sign: u.g && u.g.may_call === false && who.uncalled })), now, id => app.receive(k.child, all.find(u => u.id === id).who)), note(who.hint), writes(who.other, 'other', who.write, name => app.receive(k.child, { name }), { maxlength: 10 }),
      !k.home.fetched && button('line', who.fetched, 'fetched', () => app.fetched(k.child))], stops = [choices('stop', app.stops(k.stop).map(p => ({ id: p.id, word: p.label })), k.stop, id => app.stop(k.child, id)), writes(who.newStop, 'new-stop', who.write, label => app.newStop(k.child, label), { read: placeOf, why: who.whyStop })];
    // of a child just typed in the two questions come one after the other, the open one first
    return app.ui.born === k.child && !k.receive.unknown && !k.stop ? sheet('who', who.where(k), app.release, stops) : sheet('who', who.title(k), app.release, onward(app), calls, h('h3', {}, who.stop), stops, (k.tell || day.everybody.some(id => id !== k.child && day.kid(id).name === k.name)) && button('line', tell.open, 'open-tell', () => app.telling(k.child)));
  },
  // a new child: the name and nothing else. When a child of this name is there, she says whether it is the same; if not, the word that tells the two apart
  child(app) {
    const name = app.ui.twin, twins = name ? app.named(name) : []; if (!name) return sheet('child', C.title, () => app.open(null), writes(C.name, 'child-name', C.write, app.newChild, { read: nameOf, why: C.why, look: 'fill' }));
    return sheet('child', C.twin(name), () => app.open(null), twins.map(k => button('fill', twoLines(C.known(k), k.home.run ? receiverOf(app, k) : k.place), 'is-known', () => app.isKnown(k.child))), note(C.other), writes(C.tell, 'child-tell', C.write, tell => app.newChild(name, tell), { read: nameOf, why: C.whyTell }));
  },
  // a van today: another time, or not at all
  time(app) {
    if (app.ui.odd) return oddSheet(app, 'time'); const { day } = app, r = day.run(app.ui.time), off = day.cancelled(r.run), steps = [-10, 0, 5, 10, 20, 30].map(d => r.leaves + d).filter(m => m === r.leaves || m > app.now() && m < 1440);
    return sheet('time', time.title(r), () => app.open(null), note(time.lead), choices('leave-at', steps.map(m => ({ id: m, word: at(m) })), off ? null : r.leaves, m => app.leaves(r.run, m)), writes(time.other, 'other-time', time.write, v => app.typed(minutes(v), m => app.leaves(r.run, m), { now: app.now(), was: r.leaves }), { type: 'time', value: r.leavesAt, read: v => /^\d\d:\d\d$/.test(v) ? { ok: v } : { why: 'empty' }, why: { empty: time.why } }), button('line', off ? time.go : time.not, off ? 'runs' : 'runs-not', () => off ? app.leaves(r.run, r.leaves) : app.runsNot(r.run)));
  },
  days(app) {
    const { date, weekdayName } = app.day.base, next = app.nextWeek();
    return sheet('days', days.title, () => app.open(null), h('div', { class: 'two' }, button('fill', twoLines(...days.today(weekdayName)), 'stay', () => app.open(null)), button('line', twoLines(...days.next(next, weekdayName)), 'next-week', () => app.look(next))),
      !app.looking && button('line', twoLines(...days.off), 'off-open', app.openOff), !app.looking && app.day.whole().length > 0 && button('line', act.wholeLong, 'copy-day', app.copyDay), !app.looking && app.day.base.plan && app.day.base.plan.home === 'draft' && app.day.holiday !== 'closed' && button('line', begin.add, 'add-van', () => app.open('begin')), h('h3', {}, days.paint), ...[1, 2].map(v => h('div', { class: 'pots', role: 'group', 'aria-label': days.paintOf(v) }, h('span', {}, days.paintOf(v)), Object.entries(PAINTS).map(([id, p]) => h('button', { type: 'button', class: 'pot', paint: p.hex, 'data-act': 'paint', 'data-van': v, 'data-value': id, 'aria-pressed': String(app.paint[v] === id), 'aria-label': days.paintOf(v) + ' ' + p.word, disabled: app.paint[3 - v] === id, on: () => app.repaint(v, id) }, app.paint[v] === id ? '✓' : p.word)))));
  },
  off: offSheet,
  slip: app => sheet('slip', slip.title, app.release, strip(app.ui.slip.text), note(app.ui.slip.whole ? slip.whole : app.day.handed().length ? slip.next : slip.same), !app.ui.slip.whole && button('line', act.wholeLong, 'copy-day', app.copyDay)),
  // while she copied, the list had become another one: what is true now, what she copied, and she says which it is to be
  clash(app) {
    // a child whose name stands on both sides says what is different: whom to call, where to get off, the time
    const { day } = app, { input } = app.ui.clash, key = e => JSON.stringify([e.stop || null, e.receive.kind, e.receive.who || null, e.at || null]), person = (id, r) => { const g = r.kind === 'call' && day.people(id).find(g => g.person === r.who); return receiver(r.kind === 'call' ? { word: relationWord(g ? g.relation : 'other', g && g.label) } : { alone: r.kind === 'alone', unknown: r.kind !== 'alone' }); };
    const all = input.runs.filter(x => day.run(x.run)).map(x => {
      const r = day.run(x.run), is = day.list(x.run).map(e => entryOut(x.run, e)), was = input.entries.filter(e => e.run === x.run && day.kid(e.child)), told = (mine, theirs) => mine.map(e => { const o = theirs.find(o => o.child === e.child), more = !o || key(o) === key(e) ? [] : [e.at !== o.at && e.at, (e.stop || null) !== (o.stop || null) && (day.places.find(p => p.id === e.stop)?.label || clash.noStop), JSON.stringify(e.receive) !== JSON.stringify(o.receive) && person(e.child, e.receive)].filter(Boolean); return { differs: !o || more.length > 0, words: label(day.kid(e.child)) + (more.length ? '(' + more.join(', ') + ')' : '') }; });
      const left = told(is, was), right = told(was, is), moved = x.leaves !== r.leavesAt || x.van !== r.vanId, side = (list, leaves, vanId) => [moved && at(minutes(leaves)) + ' ' + van({ van: day.base.vanNo(vanId) }), list.map(e => e.words).join(', ') || clash.nobody].filter(Boolean).join(' · '); return { r, differs: moved || [...left, ...right].some(e => e.differs), is: side(left, r.leavesAt, r.vanId), was: side(right, x.leaves, x.van) };
    }), rows = all.filter(x => x.differs), show = rows.length ? rows : all.slice(0, 2);
    return sheet('clash', clash.text, () => app.open(null), note(clash.lead), h('ul', {}, show.map(x => h('li', {}, h('span', {}, h('b', {}, clash.row(x.r)), h('small', {}, h('i', {}, clash.is), ' ' + x.is), h('small', {}, h('i', {}, clash.was), ' ' + x.was))))), button('fill', clash.again, 'copy-again', () => { const runs = [...new Set([...day.give(), ...input.runs.map(r => r.run)])].filter(r => day.run(r) && day.phase(r) !== 'over'); app.copy(day.complete(runs)); }), button('line', clash.sent, 'sent-old', app.sentOld));
  },
  confirm(app) {
    const { day } = app, d = dayName(day.base.weekday), rows = app.differences(), open = day.noWay().length + day.noReceiver().length, move = r => h('li', {}, h('span', {}, h('b', {}, label(day.kid(r.child))), h('small', {}, r.words)), !r.fixed && button('line', r.weekly ? confirm.toToday : confirm.toWeekly, 'side', () => app.side(r), { 'data-child': r.child })), only = rows.filter(r => !r.weekly), every = rows.filter(r => r.weekly);
    return sheet('confirm', confirm.title(d), () => app.open(null), note(confirm.lead(d)), h('h3', {}, confirm.only), only.length ? h('ul', { 'data-list': 'only' }, only.map(move)) : note(confirm.none), every.length > 0 && [h('h3', {}, confirm.every(d)), h('ul', { 'data-list': 'every' }, every.map(move))], open > 0 && note(confirm.open(open)), app.ui.preview && app.ui.preview.away ? note(confirm.away) : button('fill big', app.ui.preview && app.ui.preview.digest ? confirm.go(d) : confirm.wait, 'confirm', app.confirm, { disabled: !(app.ui.preview && app.ui.preview.digest) }));
  },
};
// On a PC the wall goes on to the right edge. There hangs the paper with the text for the drivers, before it is copied ...
export const preview = text => h('section', { class: 'sheet paper', 'data-sheet': 'preview' }, h('header', {}, h('h2', {}, slip.before)), strip(text));
// ... and when nothing waits, the next van stands on the road, with its children in the windows
const under = app => { const all = [...app.day.runs('to'), ...app.day.runs('home')].filter(r => app.day.phase(r) === 'gone' && !app.day.cancelled(r)).map(app.day.run).sort((a, b) => a.leaves - b.leaves); return all.length ? V.under(all) : null; };
export const standing = app => { const r = nextVan(app), { day } = app; return day.rest ? null : r ? vanSide(app, r.run, { waits: true }) : h('p', { class: 'road-end', 'data-sheet': 'calm' }, day.runs('to').length + day.runs('home').length ? [V.none, h('small', {}, under(app))] : V.noneYet); };
