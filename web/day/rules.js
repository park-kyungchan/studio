// What is true now. One pure function: the day as the server gave it + the presses it has not taken in yet + the time -> what the screen shows.
// Nothing is stored that can be computed: a list is the day of the server with those presses laid over it, and is compared with what the driver HAS.
//
//   base     day/wire.js dayIn(): runs, children, what was told, open choices, as the server knew them at minute base.seen
//   presses  [{ press, action, input, was, date, at, back }]   as they travel (contract 2), in the order in which they were made; back: what an "undo" takes back
//   memory   what this page saw of the day before (remember()): the lists at 20 minutes before departure and at departure
//
// What the driver has (DESIGN.md 4.4) is the last text of today that she marked as sent or that he was known to know. Without one he goes by the usual
// table as he knows it: the server says which that is. "Last" is the text that was copied last, so an answer to an older text moves nothing.
// What a run asks for is needs(run) below: "The table of telling", word for word, and with the meaning of studio/fake/rules.py: test/agree.test.mjs
// plays every case of the contract against both. The server's word about its own list always holds; the page goes on from there without the line.
import { minutes } from './time.js';
import { receiveIn, receiveOut, rideIn, rideOut, wayIn, WEEKDAYS } from './wire.js';

const who = r => r.call || (r.alone ? '-' : '?'), key = e => [e.child, e.stop || '', who(e.receive), e.at || ''].join('|');
const sameRide = (a, b) => (a.run || '') === (b.run || '') && !!a.self === !!b.self && !!a.fetched === !!b.fetched;
export const same = (a, b) => a.length === b.length && [...a.map(key)].sort().join() === [...b.map(key)].sort().join();       // order is no difference
const FACTS = new Set(['list_handed', 'list_given', 'list_withdrawn', 'undo', 'choice_set', 'person_new', 'place_new', 'child_new', 'same_child', 'weekday_confirm', 'child_tell', 'day_closed']);      // no decision of hers about a child: "undo" steps over them
const lasting = p => p.input.scope === 'from_date', NEW = new Set(['child_new', 'person_new', 'place_new']), concerns = (base, p) => NEW.has(p.action) ? true : lasting(p) ? base.date >= p.input.date && (p.input.weekdays || []).includes(WEEKDAYS[base.weekday]) : p.date === base.date;

// a question is one press, one child, one matter and, "from now on", one weekday. The questions of one press stand one after another, in the order of the week
const question = c => [c.press, c.child, c.aspect, c.weekday || ''].join(), inRow = all => { const first = c => all.findIndex(o => o.press === c.press), day = c => (WEEKDAYS.indexOf(c.weekday) + 6) % 7; return [...all].sort((a, b) => first(a) - first(b) || day(a) - day(b)); };
// the presses laid over the day of the server, one after the other; what was told is taken as it was and never touched again
function fold(base, presses) {
  const gone = new Set(presses.filter(p => p.action === 'undo').map(p => p.input.press)), taken = new Set(base.presses.map(p => p.press)), undone = new Set(base.presses.filter(p => p.undone).map(p => p.press));
  const kids = new Map(base.children.map(c => [c.child, { ...c, toMore: { ...c.toMore }, only: new Set(c.only) }])), runs = new Map(base.runs.map(r => [r.run, { ...r }])), issues = base.issues.map(i => ({ ...i, known: [...i.known] })), settled = new Set(), put = new Map(); let people = base.people, places = base.places, week = base.week || {}, holiday = base.holiday || null;
  // "from now on" reaches the other weekdays too
  const lasts = p => { for (const id of p.input.children || [p.input.child]) for (const d of p.input.weekdays || []) { const day = week[d], r = day && day.home[id]; if (day && (r || p.action === 'ride_set')) week = { ...week, [d]: { ...day, home: { ...day.home, [id]: { ride: p.action === 'ride_set' ? rideIn(p.input) : r.ride, receive: p.input.receive ? receive(p.input.receive, id) : r ? r.receive : { unknown: true } } } } }; } };
  const place = id => places.find(p => p.id === id)?.label ?? null, receive = (r, child) => receiveIn(r, child, people), entry = e => ({ run: e.run, child: e.child, stop: e.stop, place: place(e.stop), receive: receive(e.receive, e.child), at: e.at || null }), telling = i => ({ runs: i.runs.map(r => ({ run: r.run, vanId: r.van, leavesAt: r.leaves })), entries: i.entries.map(entry) });
  const ride = (k, way, v) => { k[way] = rideIn(v); const more = way === 'to' ? k.toMore : k; if ('stop' in v) { more.stop = v.stop; more.place = place(v.stop); } if (v.receive) more.receive = receive(v.receive, k.child); if ('at' in v) more.at = v.at || null; };
  const back = (b, at) => {                                                // what an undo of a press restores that the server has already taken in: the value from before
    const i = b.input, k = i.child && kids.get(i.child);
    if (b.action === 'receiver_set' && i.scope === 'from_date') { lasts({ ...b, input: { ...i, receive: b.was } }); if (k && k.usual.home && (i.weekdays || []).includes(WEEKDAYS[base.weekday])) { k.usual = { ...k.usual, home: { ...k.usual.home, receive: receive(b.was, k.child) } }; if (!k.only.has('receiver')) k.receive = receive(b.was, k.child); } return; }
    if (b.action === 'run_set' && i.kind === 'usual') { if (!b.was) runs.delete(i.run); return; }
    if (i.scope === 'from_date') return;                      // any other usual from before is the server's to say
    if (k && (b.action === 'child_absent' || b.action === 'child_back')) { const out = b.was === 'absent'; k.absent = out && k.came == null; k.here = out && k.came != null; }
    if (b.action === 'ride_set') b.was.forEach(w => { const c = kids.get(w.child); if (c) { ride(c, wayIn(i.way), w); put.set(w.child + ' ' + w.run, at); } });
    if (k && b.action === 'receiver_set') k.receive = receive(b.was, k.child); if (k && b.action === 'stop_set') { k.stop = b.was; k.place = place(b.was); }
    if (k && b.action === 'came') { k.came = null; k.absent = k.here; k.here = false; }
    if (b.action === 'run_set' && b.was && runs.has(i.run)) runs.set(i.run, { ...runs.get(i.run), vanId: b.was.van, leaves: minutes(b.was.leaves), leavesAt: b.was.leaves, ends: b.was.ends ? minutes(b.was.ends) : minutes(b.was.leaves) + 20, endsAt: b.was.ends, cancelled: b.was.cancelled }), kids.forEach(c => { for (const w of ['to', 'home']) if (c[w].none && c.usual[w]?.ride.run === i.run) c[w] = c.usual[w].ride; });
    if (b.action === 'list_given') { if (i.issues) issues.forEach(l => { if (i.issues.includes(l.id)) l.given = null; }); else issues.splice(0, issues.length, ...issues.filter(l => l.id !== b.press)); }
    if (b.action === 'driver_knows') { if (i.issue) issues.forEach(l => { if (l.id === i.issue) l.known = l.known.filter(x => Math.abs(x.at - b.at) > .02); }); else issues.splice(0, issues.length, ...issues.filter(l => l.id !== b.press)); }
  };
  for (const p of presses) {
    if (gone.has(p.press) || taken.has(p.press)) continue; if (lasting(p) && p.input.way === 'home' && (p.action === 'ride_set' || p.action === 'receiver_set')) lasts(p); if (!concerns(base, p)) continue; const i = p.input, k = i.child && kids.get(i.child), way = i.way && wayIn(i.way);
    if (p.waits) { const q = p.action === 'undo' ? p.back || presses.find(x => x.press === i.press) : p; for (const id of q ? q.input.children || [q.input.child] : []) if (kids.has(id)) kids.get(id).waits = true; }      // her wish is shown at once, and that it is still on its way
    if (p.action === 'undo') { if (p.back && taken.has(i.press) && !undone.has(i.press)) back(p.back, p.at); continue; }
    if (p.action === 'child_absent' && k) { if (k.came != null) k.here = true; else k.absent = true; k.only.add('presence'); }
    if (p.action === 'child_back' && k) { k.absent = k.here = false; k.only.add('presence'); put.set(k.child, p.at); }
    if (p.action === 'came' && k) { k.came = p.at; k.camePress = p.press; k.here = k.absent; k.absent = false; put.set(k.child, p.at); }
    if (p.action === 'came_undo' && k) { k.came = null; k.absent = k.here; k.here = false; }
    if (p.action === 'ride_set') i.children.map(id => kids.get(id)).filter(Boolean).forEach(c => {
      const aspect = way === 'to' ? 'way_in' : 'way_home', on = c.only.has(aspect);
      if (lasting(p)) { const old = c.usual[way] || { stop: null, place: null, receive: { unknown: true }, at: null }, u = { ...old, child: c.child, ride: rideIn(i), look: false }; if ('stop' in i) { u.stop = i.stop; u.place = place(i.stop); } if (i.receive) u.receive = receive(i.receive, c.child); if ('at' in i) u.at = i.at || null; c.usual = { ...c.usual, [way]: u }; c.expected = true; if (on) return; } else c.only.add(aspect);
      ride(c, way, i); if (way === 'to') c.back = true; put.set(c.child + ' ' + i.run, p.at);
    });
    if (p.action === 'receiver_set' && k && way === 'home') { if (lasting(p)) { if (k.usual.home) k.usual = { ...k.usual, home: { ...k.usual.home, receive: receive(i.receive, k.child) } }; } else k.only.add('receiver'); if (!lasting(p) || !k.only.has('receiver')) k.receive = receive(i.receive, k.child); }
    if (p.action === 'stop_set' && k && way === 'home') { if (lasting(p)) { if (k.usual.home) k.usual = { ...k.usual, home: { ...k.usual.home, stop: i.stop, place: place(i.stop) } }; } else k.only.add('stop'); if (!lasting(p) || !k.only.has('stop')) { k.stop = i.stop; k.place = place(i.stop); } }
    if (p.action === 'child_new' && !kids.has(i.child)) kids.set(i.child, { child: i.child, name: i.label, tell: i.tell || '', fresh: false, provisional: true, absent: false, here: false, came: null, camePress: null, to: { none: true }, home: { none: true }, stop: null, place: null, receive: { unknown: true }, at: null, toMore: { stop: null, place: null, receive: { unknown: true }, at: null }, usual: { to: null, home: null }, only: new Set(), expected: false });
    if (p.action === 'place_new' && !places.some(x => x.id === i.place)) places = [...places, { id: i.place, label: i.label }];
    if (p.action === 'person_new' && i.child) { people = new Map(people); people.set(i.child + ' ' + i.person, i); }
    if (p.action === 'person_set' && i.child) { people = new Map(people); people.set(i.child + ' ' + i.person, i); }
    if (p.action === 'run_set' && i.kind !== 'usual') { const r = runs.get(i.run) || { run: i.run, state: 'usual', has: null, gone: [], ready: null, asks: false, place: null, van: +(i.van.match(/\d+/) || [1])[0] }; const twin = base.runs.find(x => x.vanId === i.van); runs.set(i.run, { ...r, vanId: i.van, van: twin ? twin.van : r.van, way, leaves: minutes(i.leaves), leavesAt: i.leaves, ends: i.ends ? minutes(i.ends) : minutes(i.leaves) + 20, endsAt: i.ends, cancelled: i.kind === 'cancelled' }); if (r.cancelled && i.kind !== 'cancelled') kids.forEach(c => { for (const w of ['to', 'home']) if (c[w].none && c.usual[w]?.ride.run === i.run) c[w] = c.usual[w].ride; }); }
    if (p.action === 'run_set' && i.kind === 'usual' && i.weekday === WEEKDAYS[base.weekday]) runs.set(i.run, { state: base.plan ? base.plan[way] : 'draft', has: null, gone: [], ready: null, asks: false, place: null, cancelled: false, ...runs.get(i.run), run: i.run, vanId: i.van, van: base.vanNo(i.van), way, leaves: minutes(i.leaves), leavesAt: i.leaves, ends: i.ends ? minutes(i.ends) : minutes(i.leaves) + 20, endsAt: i.ends });
    if (p.action === 'child_tell' && k) k.tell = i.tell || '';
    if (p.action === 'day_closed' && i.date === base.date) holiday = i.state;
    if (p.action === 'choice_set') settled.add(question(i));
    if (p.action === 'list_handed') issues.push({ id: i.issue, ...telling(i), text: i.text, handed: p.at, given: null, known: [], mine: true });
    if (p.action === 'list_given') { if (i.issues) issues.forEach(l => { if (i.issues.includes(l.id) && l.given == null) { l.given = p.at; l.waits = p.waits; } }); else issues.push({ id: p.press, ...telling(i), text: null, handed: null, given: p.at, waits: p.waits, known: [], mine: true }); }
    if (p.action === 'list_withdrawn') issues.splice(0, issues.length, ...issues.filter(l => !(i.issues.includes(l.id) && l.given == null && !l.known.length)));
    if (p.action === 'driver_knows') { const known = run => ({ vanId: runs.get(run)?.vanId, at: p.at, how: i.how, mine: true, waits: p.waits }); if (i.issue) issues.forEach(l => { if (l.id === i.issue) l.known.push(known(i.run)); }); else issues.push({ id: p.press, ...telling(i), text: null, handed: null, given: null, known: [...new Map(i.runs.map(r => [r.van, { ...known(r.run) }])).values()], mine: true }); }
  }
  // a van that does not go takes nobody
  kids.forEach(k => { for (const way of ['to', 'home']) if (k[way].run && runs.get(k[way].run)?.cancelled) k[way] = { none: true }; });
  if (holiday === 'closed') { kids.clear(); runs.clear(); }                 // nobody is expected on a day off
  return { week, holiday, kids, runs, issues, people, places, settled, put };
}

export function readDay(base, presses, now, memory = {}) {
  const { late, ready } = base.minutes, memo = new Map();
  const world = (t = Infinity) => { const seen = presses.filter(p => p.at <= t); if (!memo.has(seen.length)) memo.set(seen.length, fold(base, seen)); return memo.get(seen.length); };      // an undone press counts until the moment it was undone
  const W = world(), R = W.runs, kid = id => W.kids.get(id), every = [...W.kids.keys()], born = new Set(memory.born || []), order = every.filter(id => kid(id).expected || born.has(id) || presses.some(p => touches(p, id)));
  const line = run => R.get(run).leaves - late, readyAt = run => R.get(run).leaves - ready, just = 1e-4;
  const phase = run => { const r = R.get(run); return now >= r.ends ? 'over' : now >= r.leaves ? 'gone' : r.way === 'home' && now >= readyAt(run) ? 'ready' : now >= line(run) ? 'late' : 'open'; };

  // ---- the list. Whom she marked "not to be called" for a child stands in no list: there the person is unknown until she names another
  const uncalledIn = (w, k) => { const g = k.receive.call && w.people.get(k.child + ' ' + k.receive.call); return !!g && g.may_call === false; }, isUncalled = k => uncalledIn(W, k);
  function listAt(run, w) {
    const r = w.runs.get(run); if (!r || r.cancelled) return [];
    const rows = every.map(id => w.kids.get(id)).filter(k => k && !k.absent && !(r.way === 'to' && k.here && !k.back) && k[r.way].run === run).map(k => r.way === 'to' ? { child: k.child, ...k.toMore } : { child: k.child, stop: k.stop, place: k.place, receive: uncalledIn(w, k) ? { unknown: true } : k.receive, at: k.at });
    if (r.way === 'home') rows.sort((a, b) => !a.receive.unknown - !b.receive.unknown);         // whom nobody is known to be called for stands first
    return rows;
  }
  const list = run => listAt(run, W), view = (run, w) => { const r = w.runs.get(run); return r ? { vanId: r.vanId, leavesAt: r.leavesAt, cancelled: r.cancelled, entries: listAt(run, w), then: true } : null; }, is = run => view(run, W);

  // ---- what the driver has, and the texts of which nobody knows whether they were sent
  // two lists are one when names, stops, persons, times, the departure and the van are; a run that does not go is known only by a list of today without anybody
  function other(a, b) {
    if (!b) return a.cancelled || a.entries.length > 0; if (a.cancelled) return b.then ? !(b.cancelled && !b.entries.length) : !(b.today && !b.entries.length); if (b.cancelled) return true;
    return b.vanId !== a.vanId || b.leavesAt !== a.leavesAt || !same(a.entries, b.entries);
  }
  const knownBy = (i, run) => { const v = R.get(run).vanId, k = i.known.filter(k => k.vanId === v); return k.length ? k.reduce((a, b) => b.at >= a.at ? b : a) : null; }, open = (i, run) => i.given == null && !knownBy(i, run), when = i => i.handed ?? i.given ?? (i.known[0] || {}).at ?? 0;
  const first = (i, run) => { const v = R.get(run).vanId; return Math.min(i.given ?? Infinity, ...i.known.filter(k => k.vanId === v).map(k => k.at)); };      // the moment at which it was told
  const texts = new Map(), of = run => { if (!texts.has(run)) texts.set(run, W.issues.filter(i => i.runs.some(r => r.run === run)).map((i, n) => ({ i, n })).sort((a, b) => when(a.i) - when(b.i) || a.n - b.n).map(x => x.i)); return texts.get(run); };
  const part = (i, run) => { const h = R.get(run).has; if (h && h.id === i.id && h.today) return h; const r = i.runs.find(r => r.run === run); return { id: i.id, vanId: r.vanId, leavesAt: r.leavesAt, entries: i.entries.filter(e => e.run === run), today: true }; };
  const morning = run => { const h = R.get(run).has; return h && !h.today ? h : (memory.morning || {})[run] || null; };      // the usual table as he knows it
  function told(run) { const all = of(run), n = all.findLastIndex(i => !open(i, run)); return { last: n < 0 ? null : all[n], unsure: all.slice(n + 1) }; }
  const has = run => { const { last } = told(run); return last ? part(last, run) : morning(run); }, differs = run => other(is(run), has(run)), another = run => i => other(is(run), part(i, run));
  const doubt = run => told(run).unsure.some(another(run));                // copied with another list and perhaps sent: he may have read it
  function difference(run) {
    const mine = list(run), h = has(run), was = h ? h.entries : [], find = (a, id) => a.find(e => e.child === id), maybe = told(run).unsure.map(i => part(i, run));
    const d = { first: !h, moved: !!h && !R.get(run).cancelled && (h.vanId !== R.get(run).vanId || h.leavesAt !== R.get(run).leavesAt), added: mine.filter(e => !find(was, e.child)), out: was.filter(e => !find(mine, e.child) && kid(e.child)), other: mine.filter(e => { const w = find(was, e.child); return w && key(w) !== key(e); }) };
    d.still = mine.filter(e => { const w = find(was, e.child); return w && key(w) === key(e) && maybe.some(i => { const m = find(i.entries, e.child); return !m || key(m) !== key(e); }); });      // rides as he has it, although a copied text said something else
    d.not = maybe.flatMap(i => i.entries).filter((e, n, a) => a.findIndex(x => x.child === e.child) === n && !find(mine, e.child) && !find(was, e.child) && kid(e.child));      // the other way round
    return d;
  }

  // ---- the table of telling: four comparisons of lists and the place of the van decide what a run asks for, never what was pressed
  const all = [...R.values()].sort((a, b) => a.leaves - b.leaves || (a.run < b.run ? -1 : 1)).map(r => r.run), over = run => phase(run) === 'over';
  const copyOf = run => { const i = of(run).at(-1); return i && i.handed != null && open(i, run) ? i : null; };        // the last text with this run, copied and neither confirmed nor withdrawn
  const fits = run => !another(run)(copyOf(run));
  // the list of 20 minutes before departure: computed, remembered, or read off the server's own word about its list. 'any': it is not known, but it was another one
  // `seen` is read before the day: a line and a change may lie in between. When the service itself asks, or says who came on after the van had left, its day is from behind that line
  const srv = run => base.runs.find(r => r.run === run), beforeLine = run => base.seen <= line(run) && !(srv(run) || {}).asks, beforeLeft = run => base.seen < R.get(run).leaves && !((srv(run) || {}).gone || []).length;
  function cut(run) {
    const t = line(run); if (beforeLine(run)) return view(run, world(t)); const m = (memory.cut || {})[run]; if (m && m.line === t) return m.view;
    const r = base.runs.find(r => r.run === run); return !r ? null : r.asks ? 'any' : view(run, world(t));      // a press made in time and still on its way counts from its own minute
  }
  const since = run => of(run).filter(i => { const t = first(i, run); return t !== Infinity && t >= line(run); });      // told inside those 20 minutes
  const isLate = run => { const c = cut(run); return c === 'any' || other(is(run), c) || since(run).some(another(run)); };
  // settled: he is known to know exactly this list and was told nothing else afterwards; or he had it before those 20 minutes and was told nothing since
  function settled(run) {
    const wrong = since(run).filter(another(run)).map(i => first(i, run)), known = of(run).map(i => ({ i, k: knownBy(i, run) })).filter(x => x.k).sort((a, b) => a.k.at - b.k.at).at(-1), h = has(run), last = known ? { view: part(known.i, run), at: known.k.at } : h && !h.today ? { view: h, at: h.at } : null;
    if (last && !other(is(run), last.view) && !wrong.some(t => t > last.at)) return true; if (since(run).length) return false;
    const early = of(run).filter(i => first(i, run) < line(run)).sort((a, b) => first(a, run) - first(b, run)).at(-1), then = early ? part(early, run) : morning(run); return !!then && !other(is(run), then);
  }
  // children on the list now who were not on it when the van left. The warning outlives the run, until he is known to know: the child may still be standing there
  // who was on it then: computed, remembered, or, on a page opened later, read off what the server warns about, what the driver was told and who was touched since
  function left(run) {
    const r = R.get(run), srv = base.runs.find(x => x.run === run), kept = (memory.left || {})[run], h = has(run); if (beforeLeft(run)) return listAt(run, world(r.leaves - just)).map(e => e.child);
    return [...listAt(run, world(r.leaves - just)).map(e => e.child).filter(id => !(srv ? srv.gone : []).includes(id)), ...(kept || [...(h ? h.entries.map(e => e.child) : []), ...base.presses.filter(p => p.at >= r.leaves).flatMap(p => p.children)].filter(id => !(srv ? srv.gone : []).includes(id)))];
  }
  function jumped(run) {
    const r = R.get(run); if (now < r.leaves || r.cancelled) return [];
    const then = new Set(left(run));
    return list(run).filter(e => !then.has(e.child) && !of(run).some(i => i.entries.some(x => x.run === run && x.child === e.child) && i.known.some(k => k.vanId === r.vanId && (k.mine || base.seen < r.leaves) && k.at >= Math.max(r.leaves, W.put.get(e.child + ' ' + run) ?? 0, W.put.get(e.child) ?? 0))));
  }
  function needs(run) {
    if (over(run)) return jumped(run).length && !settled(run) ? ['ask_driver'] : [];
    const near = phase(run) !== 'open', copy = copyOf(run), asks = [];
    if (differs(run)) { if (!copy || !fits(run)) asks.push('give'); else if (near) asks.push('confirm_pasted'); } else if (copy && !fits(run)) asks.push('confirm_pasted');
    if (near && isLate(run) && !settled(run)) asks.push('ask_driver');
    return asks;
  }
  const kept = new Map(), needed = run => { if (!kept.has(run)) kept.set(run, needs(run)); return kept.get(run); }, asking = what => all.filter(run => needed(run).includes(what));
  // every text is complete by itself: it holds each run that differs from what he has, and corrects each one of which he may have read something else
  const complete = (also = []) => all.filter(run => !over(run) && (differs(run) || doubt(run)) || also.includes(run));
  // the copied texts of which she is asked whether she sent them; "stale" ones say something that is no longer so
  function unconfirmed() {
    const by = new Map(); for (const run of asking('confirm_pasted')) { const c = copyOf(run); if (!by.has(c.id)) by.set(c.id, { text: c.id, at: c.handed, runs: [], stale: !fits(run) }); by.get(c.id).runs.push(run); }
    return [...by.values()].sort((a, b) => b.at - a.at);
  }
  const waiting = all.filter(run => !over(run) && differs(run) && copyOf(run) && fits(run));
  const lying = all.filter(run => !over(run) && copyOf(run) && fits(run));      // the same, and also the whole day copied although nothing differs: one press still says that it went out
  // what stands on the van: the last thing he heard today, as long as it still is the list
  const sent = run => { const { last } = told(run); if (!last || differs(run)) return null; const k = knownBy(last, run); return { at: Math.max(last.given ?? -1, k ? k.at : -1), known: k ? k.at : null, how: k && k.how, waits: !!(k ? k.waits : last.waits) }; };

  // ---- the ten minutes before a run home: who gets ready, and what changed after they got ready
  function touches(p, id) { const q = p.action === 'undo' ? p.back || presses.find(x => x.press === p.input.press) : p; return !!q && !!q.input && (q.input.child === id || (q.input.children || []).includes(id)); }
  function readyList(run) {
    const at = readyAt(run), r = R.get(run), before = base.seen <= at || !r.ready ? listAt(run, world(at)).map(e => e.child) : r.ready, rows = list(run), last = id => Math.max(-1, ...presses.filter(p => p.at >= at && touches(p, id)).map(p => p.at), ...base.presses.filter(p => p.at >= at && p.children.includes(id)).map(p => p.at)), moment = id => { const t = last(id); return t < 0 ? now : t; };
    return { run, is: rows.map(e => ({ ...e, late: before.includes(e.child) ? null : moment(e.child) })), out: before.filter(id => kid(id) && !rows.some(e => e.child === id)).map(child => ({ child, late: moment(child) })) };
  }

  // ---- children: came, absent, or not known yet. "Not known yet" never becomes anything by itself.
  const due = k => k.to.run ? R.get(k.to.run)?.ends ?? null : null;
  const presence = id => { const k = kid(id); if (k.absent) return 'absent'; if (k.came != null) return 'came'; const d = due(k); return d == null ? 'expected' : d <= now ? 'not_known' : R.get(k.to.run).leaves <= now ? 'on_the_way' : 'expected'; };
  const live = way => all.filter(r => R.get(r).way === way && !over(r)), leftFor = id => { const k = kid(id); return !!k.home.run && over(k.home.run); };

  // ---- what stands out by itself (DESIGN.md 4.2); every one warns, none blocks
  const rides = k => !k.absent && !!k.home.run, noWay = () => order.filter(id => !kid(id).absent && kid(id).home.none);
  const noReceiver = () => order.filter(id => { const k = kid(id); return rides(k) && k.receive.unknown && !leftFor(id); }), uncalled = () => order.filter(id => { const k = kid(id); return rides(k) && isUncalled(k) && !leftFor(id); });      // for the way home by van only
  // Whom to call is not known: of a few that is something to do now, and it stands out. Of many (the first weeks) it is a stock to work off: each child still
  // says so, the text for the driver says it at every name, and everywhere else one quiet number counts
  const FEW = 3, unknown = noReceiver(), loud = unknown.length <= FEW, rank = id => R.get(kid(id).home.run)?.leaves ?? 0, byVan = ids => [...ids].sort((a, b) => rank(a) - rank(b));
  const WEEK = WEEKDAYS.slice(1).concat(WEEKDAYS[0]), daysOf = id => WEEK.filter(d => W.week[d] && W.week[d].home[id] && W.week[d].home[id].ride.run).map(d => ({ weekday: d, receive: W.week[d].home[id].receive }));
  const homeDraft = all.some(r => R.get(r).way === 'home' && R.get(r).state === 'draft'), unsure = () => homeDraft ? byVan(order.filter(id => { const k = kid(id); return !k.absent && k.usual.home && k.usual.home.look && !k.only.has('way_home') && !leftFor(id); })) : [];
  const notKnown = () => order.filter(id => presence(id) === 'not_known'), vanGone = () => all.flatMap(run => jumped(run).map(e => ({ child: e.child, run })));
  const sameName = () => { const bare = every.map(kid).filter(k => !k.tell.trim()); return bare.filter(k => bare.some(o => o !== k && o.name.trim() === k.name.trim())).map(k => k.child); };

  // two entries that may be one child: the server found one name and one telephone number, or one of two bare names was typed in and nobody has compared it
  // yet. Both have to be known to the server. The entry that was there first is kept, the same one on every device
  function twins() {
    const known = base.children.map(c => kid(c.child)).filter(Boolean), pairs = [], one = (a, b) => [a, b].sort().join(' '), apart = new Set((memory.apart || []).map(p => one(...p))), add = (a, b) => { if (a !== b && !apart.has(one(a.child, b.child)) && !pairs.some(p => one(...p) === one(a.child, b.child))) pairs.push([a, b].sort((x, y) => !!x.provisional - !!y.provisional || (x.child < y.child ? -1 : 1)).map(k => k.child)); };
    for (const [a, b] of base.proposals || []) if (kid(a) && kid(b)) add(kid(a), kid(b));
    known.forEach((a, i) => known.slice(i + 1).forEach(b => { if ((a.provisional || b.provisional) && !a.tell.trim() && !b.tell.trim() && a.name.trim() === b.name.trim()) add(a, b); })); return pairs;
  }

  // ---- undo: the newest decision of hers that can still be taken back, on whichever device she made it
  const undone = new Set(presses.filter(p => p.action === 'undo').map(p => p.input.press)), stuck = memory.stuck || new Set(), may = p => !FACTS.has(p.action) && !undone.has(p.press) && !stuck.has(p.press);
  const mine = presses.filter(p => p.date === base.date && !base.presses.some(b => b.press === p.press)), fromServer = base.presses.filter(p => p.undo && !p.undone);
  const lastPress = [...mine].reverse().find(p => may(p) && p.action !== 'came_undo') || [...fromServer].reverse().find(may) || null;
  const marks = p => p.action === 'list_given' && !undone.has(p.press), change = run => has(run) && !has(run).today;

  return {
    base, now, order, everybody: every, places: W.places, twins, kid, run: id => R.get(id), runs: way => all.filter(r => R.get(r).way === way), live, phase, list, difference, differs, has, needs: needed, mustKnow: run => needed(run).includes('ask_driver'), sent, line, cancelled: run => R.get(run).cancelled,
    runState: run => R.get(run).state, draft: all.some(r => R.get(r).state === 'draft'),             // a draft stays one until she confirms the weekday, whatever was sent
    arrivals: every.some(id => kid(id).came != null), presence, due: id => due(kid(id)),
    give: () => asking('give').length ? complete() : [],                                          // the runs of the text that has to go out
    urgent: () => asking('give').some(run => phase(run) !== 'open'),                              // not before that does anything push her: corrections are collected
    lastingOnly: run => { const d = difference(run), r = R.get(run), usual = (W.week[WEEKDAYS[base.weekday]] || { runs: [] }).runs; return !!change(run) && !r.cancelled && (!d.moved || r.way === 'home' && usual.some(u => u.vanId === r.vanId && u.leavesAt === r.leavesAt)) && [...d.out, ...d.added, ...d.other].every(e => !kid(e.child).only.size); },            // nothing was changed today, neither a child nor the van: the usual itself is another one than he knows. In doubt (the week holds no vans that bring children) it is said to be for today
    whole: () => all.filter(run => !over(run) && (list(run).length > 0 || differs(run))),            // the whole day as one text
    complete,                                                                                     // what waits, with a run she asks for
    handed: () => waiting,                                                                        // copied, still right, and not yet marked as sent
    lying: () => lying, lyingTexts: () => [...new Set(lying.map(run => copyOf(run).id))],
    lastText: run => of(run).find(i => i === of(run).at(-1) && !another(run)(i))?.id || null,           // the text that says what is true, for "he answered"
    unconfirmed,                                                                                  // where it asks "did you send it?"
    lastMark: ([...mine].reverse().find(marks) || [...fromServer].reverse().find(marks) || {}).press || null,      // "sent", to take back a slip
    ask: () => asking('ask_driver'),                                                              // where it is not known that the driver knows
    ready: () => all.filter(r => phase(r) === 'ready').map(readyList),
    self: way => order.filter(id => { const k = kid(id); return !k.absent && !k[way].run && !(way === 'home' && k.home.none); }), absent: () => order.filter(id => kid(id).absent),
    noWay, noReceiver: () => byVan(unknown), loud, daysOf, openCalls: () => every.reduce((n, id) => n + daysOf(id).filter(d => d.receive.unknown).length, 0), unsure, holiday: W.holiday,
    rest: W.holiday === 'closed' ? base.closedKind || 'own' : [0, 6].includes(base.weekday) && W.holiday !== 'open' && !all.length ? 'weekend' : null,      // no lessons on this day, and why. A Saturday for which the service holds vans is a day like any other
    noVanHome: !all.some(r => R.get(r).way === 'home') && noWay().length > 0,                         // a weekday whose way home nobody has made yet
    notKnown, uncalled, isUncalled: id => isUncalled(kid(id)), vanGone, sameName, here: () => order.filter(id => kid(id).here), lastPress, leftFor, people: child => [...W.people].filter(([k]) => k.startsWith(child + ' ')).map(([k, g]) => ({ ...g, person: k.slice(child.length + 1) })),
    choices: inRow(base.choices.filter(c => !W.settled.has(question(c)))),
    // where a child differs from the usual (or the draft) of this weekday
    changed(id) { const k = kid(id), u = k.usual, none = { none: true }, way = w => u[w] ? u[w].ride : none, plain = !u.home; return { absent: k.absent, to: !sameRide(k.to.none ? none : k.to, way('to')), home: !sameRide(k.home, way('home')), receive: !plain && who(k.receive) !== who(u.home.receive), stop: !plain && (k.stop || '') !== (u.home.stop || '') }; },
    // what the page has to keep before a newer answer of the server takes the place of this one
    remember() {
      const m = { cut: { ...memory.cut }, left: { ...memory.left }, morning: { ...memory.morning } }; for (const run of all) { const h = R.get(run).has, t = line(run); if (h && !h.today) m.morning[run] = h; if (beforeLine(run) && now >= t) m.cut[run] = { line: t, view: cut(run) }; if (beforeLeft(run) && now >= R.get(run).leaves) m.left[run] = left(run); } return m;
    },
  };
}
// the same for "every such weekday": there the server compares with the usual she saw, not with today
export function pressedUsual(k, action, way) { const u = k.usual[way]; if (action === 'stop_set') return u ? u.stop : null; if (action === 'receiver_set') return receiveOut(u ? u.receive : { unknown: true }); return [{ child: k.child, ...rideOut(u ? u.ride : { none: true }), stop: u ? u.stop : null, receive: receiveOut(u ? u.receive : { unknown: true }), ...(u && u.at ? { at: u.at } : {}) }]; }
// what a press saw, for the server to compare ("was", DESIGN.md 11.5): came | absent | none. Whichever of the two was pressed last counts
export function pressed(day, id) { const k = day.kid(id); if (k.came == null) return k.absent ? 'absent' : 'none'; if (!k.here) return 'came'; const last = [...day.base.presses].reverse().find(p => p.children.includes(id) && !p.undone && ['came', 'child_absent', 'child_back'].includes(p.action)); return last && last.action === 'child_absent' ? 'absent' : 'came'; }
