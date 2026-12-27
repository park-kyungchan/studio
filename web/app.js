// The first scene: joins the line to the server, the rules of the day, the mobile and the parts. What she presses arrives here, once each.
// One grammar for everything: press a child, then where it goes; or pull it there in one touch. Pressing a van only shows who is in it.
// For many corrections in a row there is the wall of names: "not today" or "put on this van" says once what a name press does, and a van pressed THERE changes it.
import { DEFAULT_PAINT, MOVE, SIZE, dress } from './kit/kit.js';
import { h } from './kit/dom.js';
import { pressed, pressedUsual, readDay } from './day/rules.js';
import { textFor } from './day/text.js';
import { addDays, momentIn, oddTime } from './day/time.js';
import { same } from './day/names.js';
import { WEEKDAYS, dayIn, entryOut, receiveOut, rideOut, wayIn, wayOut } from './day/wire.js';
import { layout } from './scene/layout.js';
import { createMobile } from './scene/mobile.js';
import { flatPainter } from './scene/flat.js';
import { metalPainter } from './scene/metal.js';
import { hand } from './scene/hand.js';
import { createAim } from './scene/aim.js';
import { header } from './parts/header.js';
import { dock } from './parts/dock.js';
import { askStrip, awayLine, choiceStrip, lateStrip, holidayStrip, sameStrip, sentStrip } from './parts/strips.js';
import { restSign } from './parts/rest.js';
import { inRow, offState, turns, weekend, weeksFrom } from './day/off.js';
import { door, doorOf } from './parts/door.js';
import { SHEETS, preview, standing } from './parts/sheets.js';
import { vanSide } from './parts/van.js';
import { boards } from './parts/boards.js';
import { missedNote } from './parts/missed.js';
import * as K from './words/ko.js';

const WORDS = { receiver: K.receiver, quietCall: K.quietCall, marks: K.app.marks, came: K.app.came, notKnown: K.app.notKnown, due: K.app.due, fetched: K.app.fetched, readyLate: K.readyList.late, short: K.short, homeBy: K.app.homeBy, noWay: K.app.noWay, selfPlate: K.app.selfPlate, notToday: K.app.notToday, inOrder: K.inOrder, initial: K.initial };
const wait = ms => new Promise(r => setTimeout(r, ms));

export async function start(root, { contract, line, clock, store, practice = null, solid = true, late = false, lib = globalThis.THREE }) {
  const still = matchMedia('(prefers-reduced-motion: reduce)').matches, saved = (() => { try { return JSON.parse(store.getItem('studio-paint')); } catch { return null; } })();
  const place = { top: h('div'), away: h('div'), door: h('div', { class: 'doorway' }), stage: h('main', { class: 'stage' }), sheet: h('div', { class: 'sheets' }), ask: h('div'), dock: h('div'), voice: h('div', { class: 'sr', 'aria-live': 'polite' }) };
  root.classList.add('studio'); root.replaceChildren(place.top, place.away, place.stage, place.door, h('aside', { class: 'side' }, place.sheet, place.ask, place.dock), place.voice);

  let data = null, other = null, sayTimer = 0, holdTimer = 0, date = null, memory = {}, stuck = new Set(), touch = [], over = false, touched = 0;      // date: null follows the clock; stuck: presses the server would not take back; touch: the presses of this touch of hers
  const ui = { held: null, van: null, sheet: null,                         // held: { kind: 'child' | 'absent' | 'put' | 'came', id }; van: the run whose van is open
    say: null, undoing: null, pull: null, slip: null, clash: null, again: null, preview: null, sides: new Map(),
    work: null, every: false, only: null, beginVan: null,                  // work: one child after the other, { kind: 'look' | 'calls', later, last }; every, only: "on every day it comes", said once for the children nobody is known for, or for one child
    born: null, into: null, twin: null, time: null, off: { page: 0, ask: null, lost: false }, odd: null };          // off: the calendar of the days off: its page, days that hold today and are asked about, and whether the server could not be read; odd: { m, why, take }: a time she typed that is asked about
                                                                          // born: the child just typed in, until its way home, its stop and who is called are said; into: the van it was typed for
  const app = {
    ui, line, practice, paint: { ...DEFAULT_PAINT, ...saved }, pc: false, day: null, now: () => clock.minute(data ? data.base.date : clock.date()), get data() { return data; }, get looking() { return !!other; },
    pulls: () => { try { return !!store.getItem('studio-pulled'); } catch { return true; } },      // has she ever pulled a child? Until then the calm line tells her that she can
    nextWeek: () => addDays(data.base.date, 7),
    get names() { return !other && ui.held && (ui.held.kind === 'absent' ? 'absent' : ui.held.kind === 'put' ? ui.held.id : null); },      // the wall of names hangs, and what a name press does there

    // ---- holding
    hold(kind, id = null) {
      const same = ui.held && ui.held.kind === kind && ui.held.id === id; app.quiet(); ui.work = ui.only = null; if (id !== ui.born) ui.born = null; ui.held = same ? null : { kind, id }; const k = kind === 'child' && !same ? app.day.kid(id) : null;
      ui.sheet = k && !other ? app.paper(k) : null; ui.van = kind === 'put' ? (app.day.run(id) ? id : null) : kind === 'child' && ui.van && app.day.list(ui.van).some(e => e.child === id) ? ui.van : null;
      clearTimeout(holdTimer); if (ui.held) holdTimer = setTimeout(app.letGo, MOVE.holdMs); refresh(); if (k) mobile.reveal(id);
    },
    paper: k => app.day.unsure().includes(k.child) ? 'look' : k.receive.unknown && !k.home.none && !k.absent ? 'who' : null,      // what a selected child asks by itself
    release() { ui.work = ui.only = null; ui.born = null; ui.held = null; ui.sheet = null; ui.van = null; clearTimeout(holdTimer); refresh(); },
    keepHolding() { clearTimeout(holdTimer); holdTimer = setTimeout(app.letGo, MOVE.holdMs); }, letGo() { if (typing()) return app.keepHolding(); ui.work = ui.only = null; ui.born = null; ui.held = null; ui.sheet = null; ui.van = null; app.refresh(); },
    openVan(run) { app.quiet(); ui.work = ui.only = null; ui.born = null; ui.held = null; ui.sheet = null; ui.van = ui.van === run ? null : run; clearTimeout(holdTimer); refresh(); },      // looking changes nothing
    closeVan() { ui.van = null; app.release(); },
    pick(id) { app.hold('child', id); },                                    // a child in a window: selected, and the van stays open
    put(run) { app.hold('put', run); },
    quiet() { ui.say = null; ui.odd = null; ui.again = null; clearTimeout(sayTimer); },
    // words about the presses of this very touch (on) say that something is done only when the service has answered them all; until then the header says that they are on their way
    say(words, about = null, on = touch) { ui.say = { words, about, on: new Set(on.filter(line.waits)) }; touch = []; if (!ui.say.on.size) app.said(); else stay(); },
    said() { const { words } = ui.say; stay(); place.voice.textContent = words[0] + '. ' + (words[2] || (words[1] === 'today' ? K.onlyToday : '')); },
    get sending() { return ui.say && ui.say.on.size ? line.away != null || line.trouble || line.stopped ? 'later' : 'now' : null; }, get far() { return line.away != null || !!line.trouble || line.stopped; },
    open(sheet) { if (ui.sheet === 'clash' && sheet !== 'clash') app.clashRead(); ui.odd = null; clearTimeout(holdTimer); ui.sheet = sheet; if (sheet === 'confirm') app.ask(); if (sheet && !['who', 'look', 'tell'].includes(sheet)) { ui.work = ui.only = null; ui.born = null; ui.held = null; ui.van = null; } if (ui.held) app.keepHolding(); refresh(); if (sheet === 'who') mobile.reveal(ui.held.id); },

    // ---- what she decides. One touch of hers is one press to the server; where the contract needs two (a person nobody knew, a child that was out), they go together
    send(action, input, was = null, more = {}) { const { base } = data, p = line.press({ press: contract.number(), action, input, was, date: base.date, saw: { gen: base.gen, day: base.version }, ...more }); if (!touch.length) queueMicrotask(() => { touch = []; }); touch.push(p.press); app.current = app.day = read(); return p; },
    done(words, keep = false) { if (!keep) { ui.held = null; clearTimeout(holdTimer); } else app.keepHolding(); ui.sheet = null; if (words) app.say(words); app.grow(); if (ui.work) app.next(words); else ui.only = null; refresh(); if (ui.work) mobile.reveal(ui.held.id); },
    // ---- one child after the other: she answers, and the next one stands there. Closing the sheet ends it
    work(kind) { app.quiet(); ui.work = { kind, later: new Set(), last: null }; app.next(); refresh(); if (ui.held) mobile.reveal(ui.held.id); },
    workLeft: () => (ui.work.kind === 'look' ? app.day.unsure() : app.day.noReceiver()).filter(id => !ui.work.later.has(id)),
    next(words = null) { const [id] = app.workLeft(); if (words) ui.work.last = words[0]; ui.only = ui.van = null; if (!id) { ui.work = ui.held = ui.sheet = null; clearTimeout(holdTimer); return; } ui.held = { kind: 'child', id }; ui.sheet = ui.work.kind === 'look' ? 'look' : 'who'; app.keepHolding(); },
    skip() { ui.work.later.add(ui.held.id); app.next(); refresh(); if (ui.held) mobile.reveal(ui.held.id); },
    weekday: () => WEEKDAYS[data.base.weekday],
    right(id) { const k = app.day.kid(id), b = data.base; app.send('ride_set', { children: [id], way: 'home', ...rideOut(k.usual.home.ride), scope: 'from_date', date: b.date, weekdays: [app.weekday()] }, pressedUsual(k, 'ride_set', 'home'), { act: 'right ' + contract.number() }); app.done(K.told.right(k)); },
    decide(state) { const { date } = data.base; app.send('day_closed', { date, state }, app.day.holiday); app.done(K.told.off([date], state, true)); },
    // ---- the days off (parts/off.js, parts/rest.js). The service says of one day whether it is closed, so the calendar reads its days week by week and shows at once what it saw last
    offAt(date) { const wish = line.waitingFor('day_closed').filter(p => p.input.date === date).at(-1), b = data.base; return offState(date, date === b.date ? b.holiday ? { kind: b.closedKind || 'own', state: b.holiday } : null : line.closed[date], wish && wish.input.state); },
    openOff() { ui.off = { page: 0, ask: null, lost: false }; app.quiet(); app.open('off'); app.readOff(); }, offPage(by) { ui.off.page = Math.max(0, ui.off.page + by); refresh(); app.readOff(); }, offAsk(days) { ui.off.ask = days; refresh(); },
    async readOff(only = null) {
      const mine = ui.off, { page } = mine, today = data.base.date, weeks = only ? [only] : weeksFrom(today, page); mine.lost = false;
      for (const week of weeks) { try { await Promise.all(week.filter(d => d > today && !weekend(d)).map(async d => { const a = await line.now(c => c.day(d)); line.learn(d, a.closed); })); } catch { mine.lost = true; app.refresh(); return; } if (!only && (ui.off !== mine || mine.page !== page || ui.sheet !== 'off')) return; app.refresh(); }
    },
    turnOff(date) { const s = app.offAt(date); if (!s.known) { app.say(ui.off.lost || app.far ? K.told.needsLine : K.told.stillReads); return refresh(); } app.setOff([date], s.closed ? 'open' : 'closed'); },
    // one press for each day, all of one act. Today is asked about first: its lists come down at once
    setOff(dates, state, sure = false) {
      const { date } = data.base, days = turns(dates, state, date, app.offAt); if (!days.length) return refresh(); if (state === 'closed' && !sure && days.includes(date)) return app.offAsk(days); const was = d => d === date ? data.base.holiday : (line.closed[d] || {}).state || null, act = days.length > 1 ? { act: 'off ' + contract.number() } : {};
      app.quiet(); for (const d of days) { const s = app.offAt(d); app.send('day_closed', { date: d, state }, s.waits ? s.closed ? 'closed' : 'open' : was(d), act); } app.say(K.told.off(days, state, inRow(days)), { back: () => app.setOff(days, state === 'closed' ? 'open' : 'closed', true) }); ui.off.ask = null; refresh();
    },
    nextOpen: after => data.base.ahead.find(d => d.date > after && !app.offAt(d.date).closed) || null,
    nextSame() { let d = app.nextWeek(); for (let i = 0; i < 8 && app.offAt(d).closed; i++) d = addDays(d, 7); return d; },
    sure: e => aim.sure(e), carried: () => aim.left(),
    // ---- two of one name: the word that tells them apart. No way back; another press corrects it
    telling(id) { app.quiet(); ui.work = null; ui.van = null; ui.held = { kind: 'child', id }; ui.sheet = 'tell'; app.keepHolding(); refresh(); mobile.reveal(id); app.write(); },
    tell(id, tell) { const k = app.day.kid(id); app.send('child_tell', { child: id, tell }, k.tell || null); app.done(K.told.tell(app.day.kid(id))); },
    // ---- a weekday that has no van home: vans of its own, for every such weekday from now on
    addVans(rows) { const b = data.base, act = 'new_van ' + contract.number(); for (const r of rows) app.send('run_set', { run: contract.number(), kind: 'usual', date: b.date, van: r.vanId, way: 'home', leaves: r.leavesAt, ends: r.endsAt, period: b.period, weekday: app.weekday() }, null, { act }); app.done(K.told.begun(b.weekdayName, rows.length)); },
    beginLike(d) { app.addVans(data.base.week[d].runs); }, beginOne(vanId, leavesAt) { app.addVans([{ vanId, leavesAt, endsAt: null }]); },
    // ---- for today only, or for every day on which this child comes home. She says it once for the children nobody is known for; a known one is asked each time
    forAll(id) { const days = app.day.daysOf(id); return !!days.length && (days.some(d => !d.receive.unknown) ? ui.only === id : ui.every); },
    setForAll(id, on) { if (app.day.daysOf(id).some(d => !d.receive.unknown)) ui.only = on ? id : null; else ui.every = on; app.keepHolding(); refresh(); },
    receiveAll(id, r) {
      const k = app.day.kid(id), to = receiveOut(r), want = JSON.stringify(to), act = 'receiver_all ' + contract.number(), days = app.day.daysOf(id), by = new Map(); let n = 0;
      for (const d of days) { const was = JSON.stringify(receiveOut(d.receive)); if (was !== want) by.set(was, [...(by.get(was) || []), d.weekday]); }      // the server compares one earlier value with every weekday of a press
      for (const [was, weekdays] of by) { n++; app.send('receiver_set', { child: id, way: 'home', receive: to, scope: 'from_date', date: data.base.date, weekdays }, JSON.parse(was), { act }); }
      const now = app.day.kid(id).receive; if (k.home.run && JSON.stringify(receiveOut(now)) !== want) { n++; app.send('receiver_set', app.today(id, { way: 'home', receive: to }), receiveOut(now), { act }); }      // today had an answer or a van of its own
      ui.again = null; if (!n) { app.say(K.told.sameReceiver(k)); return app.release(); } app.done(K.told.receiverAll(k, r, days.map(d => d.weekday)));
    },
    today: (child, more) => ({ child, ...more, scope: 'today', date: data.base.date }), rode: (id, way) => { const k = app.day.kid(id), more = way === 'to' ? k.toMore : k; return [{ child: id, ...rideOut(k[way]), stop: more.stop, receive: receiveOut(more.receive), ...(more.at ? { at: more.at } : {}) }]; },
    // ---- a child she has never had. The name is typed, everything after it is pressed as with every other child: the van, then who is called, then the stop
    askChild() { ui.into = ui.held; ui.twin = null; app.open('child'); app.write(); }, write() { const f = place.sheet.querySelector('input'); if (f) f.focus({ preventScroll: true }); },
    named: name => app.day.everybody.map(app.day.kid).filter(k => same(k.name, name)),
    newChild(name, tell = null) {
      const there = app.named(name); if (tell == null && there.length) { ui.twin = name; return refresh(); } const id = contract.number(), known = tell != null && there.find(k => same(k.tell, tell)); if (known) return app.isKnown(known.child);
      app.send('child_new', { child: id, label: name, tell, birth_year: null, preschool: false }); ui.born = id; app.enter(id, K.told.born(app.day.kid(id)));
    },
    isKnown(id) { app.enter(id, null); },                                   // it is the one who is there: as if its name had been pressed on the wall
    enter(id, words) {
      const to = ui.into, k = app.day.kid(id); ui.into = ui.twin = ui.sheet = null; if (to && to.kind === 'came') return k.came == null ? app.came(id) : app.hold('child', id);
      if (to && to.kind === 'put') return app.day.run(to.id) ? app.ride(id, to.id) : app.walk(id, 'home'); if (!words) return app.hold('child', id); app.done(words);
    },
    grow() { const k = ui.born && app.day.kid(ui.born); if (!k || k.absent || !(k.home.none || k.home.run && (k.receive.unknown || !k.stop))) { ui.born = null; return; } ui.held = { kind: 'child', id: k.child }; ui.van = null; ui.sheet = k.home.none ? null : 'who'; app.keepHolding(); },
    apart(pair) { line.setApart(pair); app.done(K.told.apart); },
    async join([keep, merge]) {
      const b = data.base; root.dataset.busy = '1'; try { await line.push(); if (line.waiting) throw 0; await line.now(c => c.press({ press: contract.number(), action: 'same_child', input: { keep, merge, decided: true }, was: null, saw: { gen: b.gen, day: b.version }, line: true, ...clock.real() })); } catch { /* read below whether it was done */ }
      await load(); await aim.free(); delete root.dataset.busy; if (data) app.done(app.day.kid(keep) && !app.day.kid(merge) ? K.told.joined(app.day.kid(keep)) : K.told.needsLine);
    },
    // a stop is known by its word: typed twice it is one, whatever the spaces
    stops: now => app.day.places.filter((p, i, all) => p.id === now || !all.some((q, j) => same(q.label, p.label) && (q.id === now || j < i))),
    newStop(id, label) { const there = app.day.places.find(p => same(p.label, label)), stop = there ? there.id : contract.number(); if (!there) app.send('place_new', { place: stop, label }); app.stop(id, stop); },
    // ---- a van today
    // a time she typed is asked about when it is past, or no time at which a van leaves; the buttons with times need no such question
    typed(m, take, { now = null, was = null } = {}) { const why = oddTime(m, { now, was }); if (!why) return take(m); ui.odd = { m, why, take, pm: m < 720 && !['early', 'late', 'past'].includes(oddTime(m + 720, { now })) }; refresh(); },
    askTime(run) { ui.time = run; app.open('time'); },
    runSet(run, kind, m, words) { const r = app.day.run(run), two = n => String(n).padStart(2, '0'), at = n => two(n / 60 | 0) + ':' + two(n % 60), ends = r.endsAt && Math.min(1439, Math.round(r.ends + m - r.leaves)); app.send('run_set', { run, kind, date: data.base.date, van: r.vanId, way: wayOut(r.way), leaves: at(m), ends: ends ? at(ends) : null }, { van: r.vanId, way: wayOut(r.way), leaves: r.leavesAt, ends: r.endsAt || null, cancelled: !!r.cancelled }); app.done(words); },
    leaves(run, m) { const r = app.day.run(run); if (m === r.leaves && !r.cancelled) { app.say(K.told.sameTime(r)); return app.open(null); } app.runSet(run, 'time_today', m, m === r.leaves ? K.told.goes(r) : K.told.leaves(r, m)); },
    runsNot(run) { const r = app.day.run(run); app.runSet(run, 'cancelled', r.leaves, K.told.cancelled(r)); },
    // the driver was told, she goes on: who is here already counts as here, so "not today" takes the arrival back first
    absent(id, keep) { const k = app.day.kid(id), act = k.came != null && k.camePress ? { act: 'child_absent ' + contract.number() } : {}, runs = [k.to.run, k.home.run].filter(r => r && app.day.phase(r) !== 'over').map(app.day.run); ui.fell = app.names ? null : id; if (k.came != null && k.camePress) app.send('came_undo', { child: id, date: data.base.date, arrival_press: k.camePress }, null, act); if (!app.day.kid(id).absent) app.send('child_absent', { child: id, date: data.base.date }, pressed(app.day, id), act); app.done(K.told.absent(k, runs), keep); ui.fell = null; },
    comes(id, more = {}) { const k = app.day.kid(id); if (k.absent || k.here) app.send('child_back', { child: id, date: data.base.date }, pressed(app.day, id), more); },
    back(id, keep) { app.comes(id); app.done(K.told.back(app.day.kid(id)), keep); },
    set(id, way, input, words, keep) { const k = app.day.kid(id), act = k.absent || k.here ? { act: 'ride_set ' + contract.number() } : {}; app.comes(id, act); ui.again = null; const p = app.send('ride_set', { children: [id], way: wayOut(way), run: null, ...input, scope: 'today', date: data.base.date }, app.rode(id, way), act); app.done(words, keep); ui.again = p; refresh(); },
    // a van that has left is taken too: it may leave late, and only she knows. The warning and the question to the driver follow from the list
    ride(id, run, keep) {
      const k = app.day.kid(id), r = app.day.run(run); if (app.day.phase(run) === 'over') { app.say(K.told.over(r)); return refresh(); }
      if (!k.absent && k[r.way].run === run) { app.say(K.told.same(k, r)); return keep ? refresh() : app.release(); }
      app.set(id, r.way, { mode: 'run', run }, K.told.ride(k, r), keep);
    },
    takeOff(id, run) { return app.walk(id, app.day.run(run).way, true); },
    walk(id, way, keep) { app.set(id, way, { mode: 'self', ...(way === 'home' ? { receive: { kind: 'alone' } } : {}) }, K.told.self(app.day.kid(id), way), keep); },
    fetched(id) { const k = app.day.kid(id), who = k.receive.call ? k.receive : app.person(id, { relation: K.RECEIVERS[0] }); app.set(id, 'home', { mode: 'fetched', receive: receiveOut(who) }, K.told.fetched(k, who)); },
    // whom she means: somebody this child has already, or a new person, for whom the relation is enough
    person(id, { person, relation = 'other', name = null }) { const all = app.day.people(id), g = person ? all.find(g => g.person === person) : all.filter(g => g.relation === relation && (relation !== 'other' || g.label === name)).sort((a, b) => (b.may_call !== false) - (a.may_call !== false))[0], n = g ? g.person : contract.number(); if (!g) app.send('person_new', { person: n, label: name, phone: null, child: id, relation, is_contact: false, may_call: true }); return { call: n, word: K.relationWord(relation === 'other' && g ? g.relation : relation, g ? g.label : name) }; },
    receive(id, who, keep) {
      const every = ui.sheet === 'who' && app.forAll(id), k = app.day.kid(id), now = k.receive, r = who.alone ? { alone: true } : app.person(id, who); if (every) return app.receiveAll(id, r); if (!k.receive.unknown && (r.call || 'alone') === (now.call || 'alone')) { app.say(K.told.sameReceiver(k)); return keep ? refresh() : app.release(); }
      const p = app.send('receiver_set', app.today(id, { way: 'home', receive: receiveOut(r) }), receiveOut(now)); app.done(K.told.receiver(k, r), keep); ui.again = p; refresh();
    },
    stop(id, stop) { const k = app.day.kid(id); if (k.stop === stop) { app.say(K.told.sameReceiver(k)); return app.release(); } const p = app.send('stop_set', app.today(id, { way: 'home', stop }), k.stop); app.done(K.told.stop(k, app.day.places.find(x => x.id === stop).label)); ui.again = p; refresh(); },
    came(id) { const k = app.day.kid(id), d = data.base.date; if (k.came == null) { app.send('came', { child: id, date: d }); app.done(K.told.came(k, app.now()), true); } else { app.send('came_undo', { child: id, date: d, arrival_press: k.camePress }); app.done(K.told.uncame(k), true); } },
    canBeWeekly: () => !!ui.again && !app.day.draft && data.base.period != null,                // what she has just said for today may hold for every such weekday
    weekly() { const p = ui.again, b = data.base, id = p.input.child || p.input.children[0]; app.send(p.action, { ...p.input, scope: 'from_date', weekdays: [WEEKDAYS[b.weekday]] }, pressedUsual(app.day.kid(id), p.action, wayIn(p.input.way))); app.done(K.told.weekly(app.day.kid(id), b.weekdayName, app.nextSame())); ui.again = null; },
    lists: runs => ({ date: data.base.date, runs: runs.map(run => { const r = app.day.run(run); return { run, leaves: r.leavesAt, van: r.vanId }; }), entries: runs.flatMap(run => app.day.list(run).map(e => entryOut(run, e))) }),
    knows(run, how) { const issue = app.day.lastText(run); app.send('driver_knows', issue ? { issue, run, how } : { ...app.lists([run]), how }); app.done(K.told.known(app.day.run(run)), !!ui.held); },
    given() { app.mark('list_given', app.day.lyingTexts()); },
    mark(action, issues) { app.send(action, { issues }); const on = touch; app.done(null); app.say(action === 'list_given' ? K.told.given : K.told.notSent(app.day.give().length), 'mark', on); refresh(); },      // "sent" or "not sent", for the texts it names; the line on top offers the way back
    takeBack(press) { const was = line.find(press); return app.send('undo', { press }, null, { back: was && { press, action: was.action, input: was.input, was: was.was, at: momentIn(was.made, data.base.date) } }); },
    // the server refuses to take back "for every day" as a whole when ONE of the rides was changed since, and also when nothing was, but a ride is marked
    // "please look" (002_van.sql, current_usual_rides_for_target leaves the mark out). The weekdays that still hold exactly what she pressed go back by the
    // opposite press, and the server compares once more. Returns what went back and what did not
    pressBack(p, u) {
      if (!p || p.action !== 'receiver_set' || p.input.scope !== 'from_date' || !data) return [null, p]; const now = read().daysOf(p.input.child), said = JSON.stringify(p.input.receive), same = p.input.weekdays.filter(d => now.some(x => x.weekday === d && JSON.stringify(receiveOut(x.receive)) === said)), rest = p.input.weekdays.filter(d => !same.includes(d)), part = weekdays => weekdays.length ? { ...p, input: { ...p.input, weekdays } } : null;
      if (same.length) { const { press } = app.send('receiver_set', { ...part(same).input, receive: p.was }, p.input.receive, { back: true }); stuck.add(press); u.left.set(press, part(same)); app.refresh(); } return [part(same), part(rest)];
    },
    lateRead(presses) { line.read(presses); app.refresh(); }, clashRead() { if (ui.clash) line.read([ui.clash.press]); ui.clash = null; },
    unmark(press) { app.takeBack(press); app.done(K.told.unmarked); },
    // takes back exactly the press that was drawn on the button. Several presses of one touch (act) go back together. An arrival that "not today" had deleted cannot be brought back by the
    // service: it is written anew, and the words say so
    undo(drawn) {
      const p = app.day.lastPress; if (!p || p.press !== drawn) return refresh(); const id = app.about(p), full = line.find(p.press), act = full && full.act, what = act ? K.undoes[act.split(' ')[0]] : full && full.input.scope === 'from_date' ? K.undoes.weekly : K.undoes[p.action], k = id && app.day.kid(id); let words = K.told.undone(k, what);
      ui.again = null; app.quiet(); const u = ui.undoing = { id, left: new Map(), back: [], not: [], words: null };
      for (const press of act ? line.acts(act).reverse() : [p.press]) { const was = line.find(press); if (was && was.action === 'came_undo') { u.left.set(app.send('came', { child: was.input.child, date: was.input.date }).press, was); words = K.told.cameAgain(k); } else u.left.set(app.takeBack(press).press, was); }
      u.words = words; app.done(words, !!ui.held);
    },
    about: p => { const i = p.action === 'undo' ? p.back && p.back.input : p.input, id = p.children ? p.children[0] : i && (i.child || (i.children || [])[0]); return id && app.current && app.current.kid(id) ? id : null; },      // an entry that was joined with another one is gone
    // one touch of hers can be several presses, and the server answers each: when the last answer is there, she hears which weekdays (or vans) went back. What did not stands
    // in the strip "late". A refusal means that the day here is an older one: it is read anew before anything is said or pressed back
    async undid(p, r) {
      const u = ui.undoing && ui.undoing.left.has(p.press) ? ui.undoing : { id: app.about(p), left: new Map([[p.press, null]]), back: [], not: [], words: null }, was = u.left.get(p.press) || p.action === 'undo' && line.find(p.input.press); if (r.code === 'changed_since') await load(); u.left.delete(p.press);
      if (r.result === 'done') { if (was) u.back.push(was); }
      else if (p.action === 'undo' && r.result === 'refused') {
        stuck.add(p.input.press); const [back, not] = r.code === 'changed_since' ? app.pressBack(was, u) : [null, was]; if (not) u.not.push(not);
        if (back) u.detour = true; if (back && !not) line.read([p.press]); else if (back) line.note(p.press, { back: { ...p.back, input: not.input } });      // what goes back another way needs no word; of the rest she reads
      } else if (was) u.not.push(was);
      app.refresh(); if (u.left.size || !u.words) return; const k = u.id && app.day.kid(u.id);
      if (!u.not.length) { if (u.detour && !ui.say) { app.say(u.words, null, []); app.refresh(); } } else if (K.partOf(u.back, app.vanOf) && K.partOf(u.not, app.vanOf)) { app.say(K.told.undonePart(k, K.partOf(u.back, app.vanOf), K.partOf(u.not, app.vanOf)), null, []); app.refresh(); }
    },
    vanOf: id => data.base.vanNo(id),
    // the answer carries the "now" that stood before her; if it no longer holds, the server asks again instead of guessing
    choose(c, pick) { app.send('choice_set', { press: c.press, child: c.child, aspect: c.aspect, ...(c.weekday ? { weekday: c.weekday } : {}), pick }, c.current); app.done(null); },
    // one press: the text goes to the clipboard and counts as handed over; whether it was pasted nobody knows yet
    async copy(runs, whole = false) {
      const day = app.day, text = textFor(day, runs), issue = contract.number(), input = { issue, ...app.lists(runs), text }; ui.slip = { text, whole }; app.clashRead(); root.dataset.busy = '1';
      const ok = await toClipboard(text); await aim.free(); delete root.dataset.busy; ui.van = null; ui.held = null; if (!ok) app.say(K.told.blocked); else { app.quiet(); app.send('list_handed', input); } ui.sheet = 'slip'; refresh();
    },
    copyDay() { return app.copy(app.day.whole(), true); },
    // the text she copied was older than the list: "I have sent it all the same" makes it what the driver has, and what differs asks for a new one
    sentOld() { const { input } = ui.clash; app.clashRead(); app.send('list_given', { date: input.date, runs: input.runs, entries: input.entries, without_text: true }); app.done(K.told.given); },

    // what the server said to a press of hers. Only now it is done, or it is not: what is not stays in line.late, over a reload too, until she has read it (parts/strips.js)
    heard(p, r) {
      const id = data && app.about(p), k = id ? app.day.kid(id) : null, on = ui.say && ui.say.on.has(p.press);
      if (on && r.result === 'done') { ui.say.on.delete(p.press); if (!ui.say.on.size) app.said(); } else if (on) ui.say = null;
      if (p.action === 'day_closed') { const { date, state } = p.input; if (r.result === 'done') line.learn(date, { kind: (line.closed[date] || {}).kind || (data && data.base.date === date && data.base.closedKind) || 'own', state }); else if (data) app.readOff([date]); if (other && other.base.date === date) seeOther(date).then(app.refresh); }
      if (r.result === 'refused') ui.again = null;
      if (r.result === 'stale' && p.action === 'list_handed' && !document.hidden) { ui.clash = p; ui.slip = null; ui.held = ui.van = null; ui.sheet = 'clash'; clearTimeout(holdTimer); app.quiet(); }
      // her answer to a question met something newer: the server asks once more, with what holds now. One line says so; the strip asks
      if (p.action === 'choice_set' && (r.result === 'choose' || r.code === 'weekday_needed')) { line.read([p.press]); app.say(K.told.asksAgain(k), null, []); return load(); }
      if (data && (p.action === 'undo' || ui.undoing && ui.undoing.left.has(p.press))) app.undid(p, r);
      if (!line.waiting || r.result !== 'done') load();
    },

    // ---- a draft weekday becomes the usual: vans she changed go in, everything else stays today only, and she sees which is which
    differences() {
      const { day } = app; return day.order.flatMap(id => {
        const c = day.changed(id), k = day.kid(id), W = K.confirm.change;
        return c.absent ? [{ child: id, words: W.absent, fixed: true, weekly: false }] : !(c.home && !k.home.none || c.receive || c.stop) ? [] : [{ child: id, words: [c.home && W.home(k, k.home.run && day.run(k.home.run)), c.receive && W.receive(k), c.stop && W.stop(k)].filter(Boolean).join(', '), weekly: ui.sides.get(id) ?? (!c.receive && (c.stop ? !(k.usual.home && k.usual.home.stop) : c.home)) }];      // a stop where the draft had none fills a gap: it is meant to stay
      });
    },
side(r) { ui.sides.set(r.child, !r.weekly); app.ask(); },
    // the server says first what would become usual; the press that confirms carries the fingerprint of exactly that, so nothing can slip in between
    // a ride marked "please look" loses whom to call when the weekday is confirmed, unless it is said to be the usual one
    keeps: rows => app.waysDraft().includes('home') ? app.day.order.filter(id => { const k = app.day.kid(id); return k.usual.home && k.usual.home.look && !k.usual.home.receive.unknown && !rows.some(r => r.child === id); }) : [],
    wish: preview => { const b = data.base, rows = app.differences(), moves = [...rows.map(r => ({ child: r.child, way: 'home', to: r.weekly ? 'usual' : 'only_today' })), ...app.keeps(rows).map(child => ({ child, way: 'home', to: 'usual' }))]; return { press: contract.number(), action: 'weekday_confirm', input: { period: b.period, weekday: WEEKDAYS[b.weekday], ways: app.waysDraft(), first_day: b.date, moves, preview, digest: preview ? null : ui.preview.digest }, was: null, saw: { gen: b.gen, day: b.version }, line: true, ...clock.real() }; },
    waysDraft: () => ['to', 'home'].filter(way => app.day.runs(way).some(r => app.day.runState(r) === 'draft')).map(wayOut),
    async ask() { const mine = ui.preview = { digest: null }; refresh(); try { await line.push(); if (line.waiting) throw 0; const a = await line.now(c => c.press(app.wish(true))); if (ui.preview !== mine) return; if (a.preview) mine.digest = a.preview.digest; else mine.away = true; } catch { mine.away = true; } app.refresh(); },
    async confirm() { const name = data.base.weekdayName; root.dataset.busy = '1'; let a = null; try { a = await line.now(c => c.press(app.wish(false))); } catch { /* said below */ } if (a && a.result === 'done') { ui.sides.clear(); ui.preview = null; await load(); await aim.free(); delete root.dataset.busy; return app.done(K.told.confirmed(name)); } delete root.dataset.busy; app.say(a && a.result === 'stale' ? K.told.changedMeanwhile : K.told.needsLine); await load(); app.ask(); },

    // ---- looking at another day
async look(day) { app.quiet(); ui.held = null; ui.sheet = null; ui.van = null; if (!day) other = null; else { root.dataset.busy = '1'; await line.push(); const found = await seeOther(day); delete root.dataset.busy; if (!found) app.say(K.told.needsLine); } refresh(); },
    repaint(van, id) { app.paint[van] = id; try { store.setItem('studio-paint', JSON.stringify(app.paint)); } catch { /* for this time only */ } dress(root, app.paint); painter && painter.repaint(app.paint); refresh(); },
    // a new version may take the place of this page now (server/renew.js). A press of an older contract has to wait for the new page: it does not hold it up
    get calm() { return !aim.holding && !ui.held && !ui.sheet && !ui.van && !ui.pull && !ui.say && !other && !root.dataset.busy && (line.idle || line.trouble === 'version_mismatch') && (document.hidden || Date.now() - touched > MOVE.calmMs); }, reopen: () => location.reload(),
    get aimed() { return aim.last; },                                       // whether the last press counted, and if not, why: for the checks
    get solid() { return painter && !painter.flat; }, setSolid(on) { paintWith(on && 'always'); refresh(); }, refresh: () => { if (aim.holding) waits = true; else refresh(); }, current: null,
  };

  const stay = () => { clearTimeout(sayTimer); sayTimer = setTimeout(() => { ui.say = null; app.refresh(); }, MOVE.sayMs); }, typing = () => { const a = document.activeElement; return !!a && a.tagName === 'INPUT' && place.sheet.contains(a) && !!a.value; };      // a sheet in which she is writing does not close by itself
  // ---- a press on the mobile: on the wall of vans it looks and selects; on the wall of names it does what she has said once
  function pressPiece(p) {
    const id = p.child, held = ui.held; if (other) return app.hold('child', id); const k = app.day.kid(id);
    if (held && held.kind === 'came') return app.came(id);
    if (app.names === 'absent') return k.absent ? app.back(id, true) : app.absent(id, true);
    if (app.names === 'self-home') return !k.absent && k.home.self ? app.pick(id) : app.walk(id, 'home', true);
    if (app.names) return !k.absent && k[app.day.run(held.id).way].run === held.id ? app.pick(id) : app.ride(id, held.id, true);
    app.hold('child', id);
  }
  function pressPlate(a) {
    if (other) return; const held = ui.held; if (held && held.kind === 'came') return;
    if (app.names) return app.names === a.id ? null : app.put(a.id);
    if (held && held.kind === 'child') { if (a.run) return app.ride(held.id, a.run); if (a.kind === 'self') return app.walk(held.id, a.id === 'self-to' ? 'to' : 'home'); return; }
    if (a.run) app.openVan(a.run);
  }

  // ---- how a van and a child look now
  const van = run => 'van' + app.day.run(run).van;
  function plateLook(a) {
    const { day } = app, held = app.names ? app.names === a.id : !!a.run && ui.van === a.run, kid = ui.held && ui.held.kind === 'child' ? day.kid(ui.held.id) : null;
    if (!a.run) { const lost = a.kind === 'noway', words = lost ? K.app.noWayPlate : K.app.selfPlate[a.id === 'self-to' ? 'to' : 'home']; return { sig: [a.id, a.kind, held, day.holiday].join(), look: (lost && day.holiday !== 'undecided' ? 'on-warn' : 'on-soot') + (held ? ' held' : ''), paint: lost && day.holiday !== 'undecided' ? 'warn' : 'soot', held, say: words.join(' '), kids: () => words.map(w => h('small', {}, w)) }; }
    const r = day.run(a.run), ph = day.phase(a.run), hollow = day.runState(a.run) === 'draft', asks = !other && day.mustKnow(a.run), sent = !other && !asks ? day.sent(a.run) : null, known = sent && sent.known != null && !sent.waits, onWay = sent && sent.waits ? K.app.marks[app.far ? 'written' : 'waits'] : null, mine = !!kid && !kid.absent && [kid.to.run, kid.home.run].includes(a.run), under = r.cancelled ? K.app.marks.cancelled : K.app.marks[ph] || (r.leaves < 720 ? K.at(r.leaves).split(' ')[0] + ' ' : '') + K.van(r);      // 'ready' is a small word on its van: teachers call from the chat, not from this screen
    return { sig: [a.kind, a.side, K.short(r.leaves), under, hollow, asks, held, mine, sent && sent.known, !!sent, onWay, van(a.run), ph].join('|'), look: 'on-' + van(a.run) + (hollow ? ' hollow' : '') + (asks ? ' asks' : '') + (known ? ' known' : '') + (held ? ' held' : '') + (mine ? ' mine' : ''), paint: van(a.run), hollow, held, say: K.vanSaid(r) + (r.way === 'to' ? ' ' + K.app.toCaption : '') + (known ? ', ' + K.app.knows + ' ' + K.short(sent.known) : onWay ? ', ' + onWay : sent ? ', ' + K.app.sentMark : '') + (asks ? ', ' + K.ask.title(r, ph, 0)[1] : ''), kids: () => [h('b', {}, K.short(r.leaves)), h('small', { class: asks ? 'asks' : sent && !known ? 'sent' : null }, known ? '✓ ' + K.short(sent.known) : asks ? '? ' + under : onWay || (sent ? '✓ ' + under : under)), known && h('em', {}, K.app.knows)] };      // the state stands in the small line: nothing ever lies over the time
  }
  function pieceLook(p) {
    const { day } = app, way = p.key.split(':')[0], k = day.kid(p.child), came = way === 'to' && day.presence(p.child) === 'came', open = way === 'home' && !app.names && p.mark !== 'out' && ((k.receive.unknown && day.loud && !!k.home.run) || (k.home.run && day.isUncalled(p.child))), filled = app.names ? (app.names === 'self-home' ? !k.absent && !!k.home.self : app.names !== 'absent' && !k.absent && k[day.run(app.names).way].run === app.names) : !!ui.van && !k.absent && k[day.run(ui.van).way].run === ui.van;
    const paint = p.mark === 'absent' || came || p.run === 'noday' || p.run === 'noway' && !app.names && (day.noVanHome || day.holiday === 'undecided') ? 'paper' : p.run === 'noway' || open ? 'warn' : app.names ? (p.by ? van(p.by) : 'soot') : day.run(p.run) ? van(p.run) : 'soot';
    return { paint, flip: came || p.mark === 'absent', held: !!ui.held && ui.held.kind === 'child' && ui.held.id === p.child, member: filled, sending: !other && !!k.waits, say: p.badge === 'ask' ? K.app.notKnown : p.badge === 'came' ? K.app.came(k.came) : '' };
  }

  const mobile = createMobile({ stage: place.stage, still, onPiece: pressPiece, onPlate: pressPlate, board: boards(app), drawn: () => aim.picture() });
  let painter = null;
  // this device draws the metal too slowly to press what one sees: the flat wall takes its place, with all that is held and open, and this device remembers it
  async function tooSlow(ms) { try { store.setItem('studio-flat', String(Date.now())); } catch { /* for this time only */ } await aim.free(); app.slowed = ms; paintWith(false); refresh(); }
  function paintWith(on) { try { painter = on && lib ? metalPainter(lib, app.paint, () => { paintWith(false); refresh(); }, on === 'always' ? null : tooSlow) : flatPainter(); } catch { painter = flatPainter(); } mobile.use(painter); }

  hand({
    stage: place.stage, mobile, sure: e => aim.sure(e), may: p => !other && !(ui.held && ui.held.kind === 'came') && !app.day.kid(p.child).absent && p.mark !== 'out',
    begin(p) { aim.left(); app.quiet(); if (!app.names) ui.held = null; ui.sheet = null; ui.pull = p.child; ui.way = p.key.split(':')[0]; refresh(); },
    over(cx, cy, x, y) {
      const under = document.elementFromPoint(cx, cy), field = under && under.closest('[data-field]'); root.querySelectorAll('.field').forEach(f => f.classList.toggle('target', f === field)); if (field) { mobile.mark(null); return { field: field.dataset.field }; }
      const open = under && under.closest('[data-look]'); if (open) { mobile.mark(null); return { arm: { run: open.dataset.look } }; }
      const a = under && place.stage.contains(under) ? mobile.runAt(x, y) : null; mobile.mark(a && a.id); return a && { arm: a };
    },
    drop(p, goal) {
      try { store.setItem('studio-pulled', '1'); } catch { /* the tip shows once more */ }
      ui.pull = null; mobile.mark(null); const id = p.child, keep = !!app.names;
      if (goal.field === 'absent') return app.absent(id, keep); if (goal.field === 'alone') return app.receive(id, { alone: true }, keep); if (goal.field === 'who') { ui.held = { kind: 'child', id }; ui.sheet = 'who'; return refresh(); }
      if (goal.arm.run) return app.ride(id, goal.arm.run, keep); return app.walk(id, goal.arm.id === 'self-to' ? 'to' : 'home', keep);
    },
    cancel() { ui.pull = null; mobile.mark(null); refresh(); },
  });

  // ---- drawing it all again after anything changed; the focus of a keyboard stays where it was
  // What happens by itself (the server answers, the time goes on) never takes a button away from under a finger: it waits until the finger is up and its
  // press is done. What a press means at all is decided by scene/aim.js; a button and the name in the header count only together (stand).
  const missed = missedNote(root, still, () => aim.picture());
  let waits = false, coming = []; const stand = () => { const wall = JSON.stringify([ui.held && ui.held.kind !== 'child' ? ui.held : null, !!other]); return { wall, all: JSON.stringify([wall, ui.held, ui.sheet, ui.van]) }; };
  const aim = createAim({ root, stage: place.stage, slack: MOVE.seenMs, nobody: (x, y, beside) => missed.show(x, y, beside), note: () => missed.box(), quick: () => !!painter && painter.flat, boxes: s => mobile.boxes(s), stand, lifted: () => { if (waits) { waits = false; refresh(); } } });
  for (const what of ['pointerdown', 'keydown']) addEventListener(what, () => { touched = Date.now(); }, true);

  const measure = () => { aim.controls(still ? [] : coming); for (const e of coming.splice(0)) e.classList.add('fresh'); };      // the buttons are measured where they will stand, before they slide in
  let printed = '';
  // a field in which she is writing is left alone as long as its sheet stays
  const writing = (host, kids) => { const a = document.activeElement, s = a && a.tagName === 'INPUT' && a.type !== 'range' && host.contains(a) && a.closest('[data-sheet]'); return !!s && kids.some(k => k && k.dataset && k.dataset.sheet === s.dataset.sheet); };
  function swap(host, ...kids) { if (writing(host, kids)) return; const typed = [...host.querySelectorAll('[data-sheet] input[data-act]')].filter(e => e.value).map(e => [e.closest('[data-sheet]').dataset.sheet, e.dataset.act, e.value]), f = host.contains(document.activeElement) && document.activeElement.dataset.act, name = e => e.dataset.sheet || e.dataset.look || e.dataset.next || e.dataset.ask, stood = [...host.children].map(name); kids = kids.filter(Boolean); kids.forEach(e => { if (name(e) && !stood.includes(name(e))) coming.push(e); }); host.replaceChildren(...kids); for (const [s, a, v] of typed) { const e = host.querySelector(`[data-sheet="${s}"] input[data-act="${a}"]`); if (e && !e.value) e.value = v; } if (f) { const e = host.querySelector(`[data-act="${f}"]`); if (e) e.focus({ preventScroll: true }); } }
  function refresh() {
    if (data && line.trouble === 'device_cut_off') { data = other = null; memory = {}; app.day = app.current = null; Object.assign(ui, { held: null, van: null, sheet: null, say: null, pull: null, slip: null, clash: null, again: null, preview: null, born: null, into: null, twin: null, time: null, odd: null, work: null, only: null }); place.voice.textContent = ''; for (const p of [place.sheet, place.ask, place.dock]) p.replaceChildren(); mobile.clear(); }
    const shut = doorOf(app); root.classList.toggle('shut', !!shut); if (!data) { root.classList.remove('resting'); swap(place.door, door(app)); }
    if (!data) { root.classList.toggle('pc', root.clientWidth >= SIZE.wide); swap(place.top, h('header', { class: 'top' }, h('div', { class: 'word', role: 'status' }, h('b', {}, K.app.title), !shut && h('small', {}, K.app.noDay)))); swap(place.away, shut ? null : awayLine(app)); if (practice) practice.draw(); measure(); aim.picture(); return; }
    app.current = read(); app.day = other || app.current; if (ui.held && ui.held.kind === 'child' && !app.day.kid(ui.held.id)) ui.held = ui.sheet = ui.born = null; if (ui.held && ui.held.kind === 'put' && app.day.run(ui.held.id) && app.day.phase(ui.held.id) === 'over') ui.held = ui.van = null;
    app.pc = root.clientWidth >= SIZE.wide; root.classList.toggle('pc', app.pc); root.dataset.held = ui.held ? ui.held.kind : ''; root.classList.toggle('looks', !!other); root.classList.toggle('names', !!app.names); root.classList.toggle('draft', app.day.draft); root.classList.toggle('pulling', !!ui.pull);
    swap(place.top, header(app)); swap(place.away, lateStrip(app), awayLine(app)); swap(place.ask, holidayStrip(app), choiceStrip(app), ...(app.day.rest ? [] : [sentStrip(app), askStrip(app), sameStrip(app)])); swap(place.dock, dock(app)); { const s = place.dock.querySelector('.strip'), words = s ? s.textContent : ''; if (s && words !== printed) s.classList.add('fresh'); printed = words; }
    // on a phone one thing at a time over the road; on a PC the paper hangs above and the van stands below
    const { day } = app, give = day.give(), who = app.pc && ui.held && ui.held.kind === 'child' && !other, open = ui.van && vanSide(app, ui.van);
    if (!app.pc) swap(place.sheet, ui.sheet ? SHEETS[ui.sheet](app) : open);
    else swap(place.sheet, ui.sheet || who ? SHEETS[ui.sheet || 'who'](app) : !other && give.length && day.urgent() ? preview(textFor(day, give)) : null, open || (!other && !ui.sheet && !who ? standing(app) : null));
    if (practice) practice.draw();
    // a day without lessons: no wall, one sign
    root.classList.toggle('resting', !!day.rest); swap(place.door, restSign(app)); if (day.rest) { mobile.clear(); measure(); aim.picture(); return; }
    const came = !!ui.held && ui.held.kind === 'came', rest = app.pc ? 0 : (app.names ? place.sheet.offsetHeight : 0) + place.ask.offsetHeight + place.dock.offsetHeight;
    measure();
    const plan = layout(day, { width: place.stage.clientWidth - (app.pc ? SIZE.side : 0), height: root.clientHeight - place.top.offsetHeight - place.away.offsetHeight - rest, pc: app.pc, came, names: app.names, words: WORDS });
    mobile.show(plan, { now: other ? 720 : app.now(), fell: ui.fell, left: run => !!run && !other && !!day.run(run) && ['gone', 'over'].includes(day.phase(run)), plate: plateLook, piece: pieceLook }); aim.picture();
  }
  async function seeOther(day) { const a = await line.day(day); await aim.free(); if (!a) return false; const base = based(a); other = readDay(base, line.presses(base), 720); return true; }
  const based = a => dayIn(a.day, { ...a, seen: momentIn(a.seen, a.day.date) }), read = () => readDay(data.base, line.presses(data.base), app.now(), { ...memory, stuck, born: line.born(data.base.date), apart: line.apart });
  // the newest day of the server takes the place of the one that is shown; what this page alone saw (the lists of 20 minutes before) goes with it
  let loading = null, more = false;
  function load() {
    if (loading) { more = true; return loading; }
    loading = (async () => { do { more = false; const day = date || clock.date(), a = await line.day(day); await aim.free(); if (a && !(a.old && data)) { const base = based(a), last = data && data.base; memory = last && last.date === base.date && last.gen === base.gen ? read().remember() : {}; data = { base, practice: a.practice, old: !!a.old }; } refresh(); } while (more); })().finally(() => { loading = null; });
    return loading;
  }
  // the other device pressed something: the server answers as soon as it did
  async function watch() { while (!over) { if (!data || data.old || line.away != null || line.trouble) { await wait(1500); continue; } const { base } = data; try { const a = await line.watch(base.date, base.gen, base.version); if (!over && data && a.changed && data.base === base) { await load(); if (data.base === base) await wait(1500); } } catch { await wait(3000); } } }

  // the server did not answer in time: what this device keeps stands there at once, and the server is asked all the same
  if (late) { const a = line.kept(clock.date()); if (a) data = { base: based(a), practice: a.practice, old: true }; }
  if (practice) practice.join(app); dress(root, app.paint); if (data) { paintWith(solid); refresh(); load(); } else { const day = load(); paintWith(solid); await day; } refresh(); watch();      // the painter stands before the first day does: a wall without places would be a picture in which no name can be pressed
  new ResizeObserver(app.refresh).observe(root);
  document.addEventListener('visibilitychange', () => { if (document.visibilityState === 'visible') { beatNow(); if (ui.sheet === 'slip') ui.sheet = null; refresh(); } });     // back from the chat: the slip folds, the question stays
  root.addEventListener('keydown', e => { if (e.key === 'Escape') { if (other) app.look(null); else app.release(); } });
  // while the line is gone or the day is an old one, every beat tries again; past midnight the next day begins
  async function beatNow() { const was = line.away != null || !!line.trouble || line.stopped; await line.beat(); if (!data || data.old && line.away == null && !line.trouble || was && line.away == null && !line.trouble || !date && data.base.date !== clock.date()) await load(); app.refresh(); }
  const beat = setInterval(beatNow, 5000);
  return Object.assign(app, { beat: beatNow, async reload(d = null) { date = d; other = null; data = null; memory = {}; stuck.clear(); Object.assign(ui, { held: null, van: null, sheet: null, say: null, slip: null, clash: null, again: null, preview: null, born: null, work: null, only: null }); ui.sides.clear(); await load(); }, end() { over = true; clearInterval(beat); } });      // not "stop": that is where a child gets off
}

async function toClipboard(text) {
  try { await navigator.clipboard.writeText(text); return true; } catch { /* inside a frame the short way can be shut: the old way */ }
  const a = document.createElement('textarea'); a.value = text; a.setAttribute('readonly', ''); a.style.cssText = 'position:fixed;top:0;opacity:0'; document.body.append(a); a.select(); a.setSelectionRange(0, text.length); let ok = false; try { ok = document.execCommand('copy'); } catch { ok = false; } a.remove(); return ok;
}
