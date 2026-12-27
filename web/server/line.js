// The line to the server. A press counts here at once, is kept on the device, and goes up in order until the server has answered it.
// Lost answers do no harm: the same number is sent again, and the server gives its first answer again. Nothing is ever dropped in silence:
// what the server did not do is told (told) AND kept as "late" until she has read it; what it cannot read is laid aside on the device for him to see besides.
//
// Every press is ONE record of its own in the storage, under its number: { state: 'waiting' | 'sent' | 'late' | 'aside', n, ...press, r: the answer }. Two pages
// of one device never write over each other's presses that way, and a press never lies between two lists: that it was refused is written in the same moment in which it stops waiting.
import { momentIn } from '../day/time.js';

const DAY = 864e5, KEEP = { presses: 35 * DAY, names: 4 * DAY }, SURE = 15e3, TURN = 15e3;              // DESIGN.md 11.4; SURE: for how long it is known which copy of the data the server holds; TURN: how long another page may keep the line to itself
export const PRESS = 'studio-press-';
const keysOf = store => typeof store.keys === 'function' ? store.keys() : Array.from({ length: store.length }, (_, i) => store.key(i));
// locks: the browser's own (navigator.locks): of several pages of one device one sends at a time
export function openLine({ contract, store, clock, door = null, changed = () => {}, told = () => {}, tick = Date.now, locks = null }) {
  const read = (k, or) => { try { return JSON.parse(store.getItem('studio-' + k)) ?? or; } catch { return or; } }, write = (k, v) => { try { v == null ? store.removeItem('studio-' + k) : store.setItem('studio-' + k, JSON.stringify(v)); return true; } catch { return false; /* a full store: it still counts on the page */ } };
  const all = new Map(), raws = new Map(), unsaved = new Set(), mine = new Set(), readAt = new Map();      // the records; how each one stands in the storage; those a full store did not take; the presses of this page; how often the day had been read when it was answered
  let gen = read('gen', null), kind = read('kind', 'phone'), away = null, trouble = null, stopped = false, halted = false, contact = read('contact', null), busy = null, again = false, over = false, reads = 0, shown = 0, last = 0, sure = 0, era = 0;
  const NEW = new Set(['person_new', 'place_new', 'child_new']);            // no day counts these: they are laid over it until the lists of persons, places and children were read again
  const names = () => { for (const k of read('days', [])) write('day-' + k, null); write('days', null); write('keep', null); }; if (contact && tick() - contact.ms > KEEP.names) names();

  // ---- the records
  const next = () => (last = Math.max(tick(), last + 1));
  function save(p, more = {}) { Object.assign(p, more); all.set(p.press, p); const raw = JSON.stringify(p); raws.set(p.press, raw); try { store.setItem(PRESS + p.press, raw); unsaved.delete(p.press); } catch { unsaved.add(p.press); } return p; }
  function drop(press) { all.delete(press); raws.delete(press); unsaved.delete(press); try { store.removeItem(PRESS + press); } catch { /* it is gone here */ } }
  const of = state => [...all.values()].filter(p => p.state === state).sort((a, b) => a.n - b.n || (a.press < b.press ? -1 : 1));
  // what another page of this device wrote meanwhile. A press of this page that the other one has sent is told here too
  function heed() {
    const there = new Set(), heard = []; let keys = []; try { keys = keysOf(store).filter(k => k.startsWith(PRESS)); } catch { return; }
    for (const k of keys) {
      const press = k.slice(PRESS.length), raw = store.getItem(k), old = all.get(press); there.add(press); if (raw == null || raws.get(press) === raw) continue; let p; try { p = JSON.parse(raw); } catch { continue; }
      const waited = old && old.state === 'waiting'; raws.set(press, raw); if (old) Object.assign(old, p); else all.set(press, p); last = Math.max(last, p.n || 0); if (waited && p.state !== 'waiting') { readAt.set(press, reads); if (mine.delete(press) && p.r) heard.push(all.get(press)); }
    }
    for (const press of [...all.keys()]) if (!there.has(press) && !unsaved.has(press)) { all.delete(press); raws.delete(press); } for (const p of heard) told(p, p.r);
  }
  for (const [k, state] of [['waiting', 'waiting'], ['sent', 'sent'], ['aside', 'aside']]) { const old = read(k, null); if (old) { for (const p of old) save(p, { state, n: next() }); write(k, null); } }      // as the page before this one kept them
  heed(); readAt.clear(); for (const p of of('sent')) if (tick() - p.kept >= KEEP.presses) drop(p.press);

  const reached = () => { contact = { ms: tick(), iso: clock.iso() }; write('contact', contact); if (door) door.opened(); if (away != null || trouble) { away = trouble = null; changed(); } };
  function missed(code) {
    sure = 0; if (code === 'device_cut_off') wipe(); const was = [away, trouble].join(); trouble = code === 'away' ? null : code; if (code === 'away' && away == null) away = contact ? contact.iso : clock.iso(); if (was !== [away, trouble].join()) changed();
  }
  // a device that was cut off keeps nothing, not even presses (11.2). era: an answer that was still on its way writes nothing back
  function wipe() { era++; for (const press of [...all.keys()]) drop(press); try { for (const k of keysOf(store).filter(k => k.startsWith(PRESS))) store.removeItem(k); } catch { /* none are left on the page */ } mine.clear(); readAt.clear(); contact = null; for (const k of ['contact', 'apart', 'closed']) write(k, null); names(); }
  const word = async e => { const c = e.code || 'away'; return c === 'denied' && door ? door.why(e.state) : c; };
  const ask = async f => { try { const a = await f(); reached(); return a; } catch (e) { const c = await word(e); missed(c); throw c === e.code ? e : Object.assign(new Error(c), { code: c }); } };
  const without = () => { for (const p of of('waiting')) if (p.line) save(p, { line: false }); };      // whether it arrived is not known: from now on it, and what stands behind it, are presses made without the line

  // a restored copy lacks what came after it: the device asks for its own numbers and sends the missing ones again (11.5, 2 and 6). They keep their place: before everything she pressed later
  async function again_after(now) {
    const sent = of('sent'); if (gen != null && gen !== now && sent.length) { const a = await ask(() => contract.held(sent.map(p => p.press))), lost = new Set(a.held.filter(h => h.state === 'unknown').map(h => h.press)); for (const p of sent) if (lost.has(p.press)) save(p, { state: 'waiting', line: false, r: undefined, day: undefined, gen: undefined }); }
    if (gen !== now) { write('closed', null); gen = now; write('gen', gen); }
  }
  // first which copy of the data the server holds, then the presses: else a newer press would arrive before an older one that a restored server lacks
  const surely = async () => { if (sure && tick() - sure < SURE && away == null && !trouble) return true; try { await line.session(); return true; } catch { without(); return false; } };
  const alone = async f => { if (!locks) return f(); let mine = false; try { return await locks.request('studio-line', { signal: AbortSignal.timeout(TURN) }, () => { mine = true; return f(); }); } catch (e) { if (mine) throw e; return f(); } };      // the server counts every number once, so two at a time do no harm; waiting for ever would
  async function send() {
    do {
      again = false; heed(); if (!of('waiting').length || !await surely()) return;
      for (let p; !over && (p = of('waiting')[0]);) {
        let a; try { a = await contract.press(p); } catch (e) {
          if (all.get(p.press) !== p) continue; if (e.code === 'invalid_input') { settle(p, { result: 'refused', code: 'invalid_input' }); continue; }
          without(); missed(await word(e)); return;
        }
        if (all.get(p.press) !== p) continue; const r = a.result === 'already' ? a.first : a;
        if (r.result === 'later') { stopped = true; reached(); changed(); return; } stopped = halted = false;
        if (r.result === 'refused' && ['device_not_approved', 'device_cut_off', 'unauthenticated'].includes(r.code)) { missed(r.code); return; }
        reached(); settle(p, r); heed();
      }
    } while (again);
  }
  // the server has answered. "Done", or a question that it keeps itself and asks on the day that is shown: sent (a question about an earlier day would stand where nobody looks). Everything else: late, until she has read it
  function settle(p, r) {
    mine.delete(p.press); readAt.set(p.press, reads); const short = { result: r.result, ...(r.code ? { code: r.code } : {}) };
    if (r.result === 'done' || r.result === 'choose' && p.date === clock.date()) save(p, { state: 'sent', kept: tick(), r: short, day: r.day ?? null, gen }); else save(p, { state: 'late', r: short, ...(['invalid_input', 'press_conflict'].includes(r.code) ? { aside: true } : {}) });
    told(p, r); changed();
  }
  function push() { if (busy) { again = true; return busy; } if (!of('waiting').length) return Promise.resolve(); busy = alone(send).finally(() => { busy = null; }); return busy; }
  const line = {
    get away() { return away; }, get trouble() { return trouble; }, get stopped() { return stopped || halted; }, get number() { return door && door.number; }, get contact() { return contact; }, get waiting() { return of('waiting').length; }, get aside() { return [...all.values()].filter(p => p.aside || p.state === 'aside').length; }, get idle() { return !busy && !of('waiting').length; }, get kind() { return kind; },
    // what the day of the server does not hold yet: answered after it was read, or not answered at all (waits)
    presses(base) { return [...of('sent').filter(p => NEW.has(p.action) ? readAt.get(p.press) >= shown : p.day != null && p.date === base.date && (p.gen == null || p.gen === base.gen) && p.day > base.version), ...of('waiting').filter(p => !base.presses.some(b => b.press === p.press)).map(p => ({ ...p, waits: true }))].map(p => ({ ...p, at: momentIn(p.made, base.date) })); },
    waits: press => all.get(press)?.state === 'waiting',
    get late() { return of('late'); },                                      // what the server did not do, and she has not read yet: also after a reload, and on every page of this device
    read(presses) { for (const x of presses) { const p = all.get(x); if (p && p.state === 'late') p.aside ? save(p, { state: 'aside' }) : drop(x); } }, note(press, more) { const p = all.get(press); if (p) save(p, more); },
    acts: act => [...all.values()].filter(p => p.act === act && ['sent', 'waiting'].includes(p.state)).sort((a, b) => a.n - b.n).map(p => p.press),      // one touch of hers that had to be several presses
    find: press => all.get(press) || null,
    // the children typed in here on that day: they stay in sight on this device until they have a way home
    born: date => [...of('sent'), ...of('waiting')].filter(p => p.action === 'child_new' && p.date === date).map(p => p.input.child),
    // which days are closed, as this device last read it: { date: { kind, state }, or null for an ordinary day }. No names, so a PC keeps it too
    get closed() { return read('closed', {}); }, learn(date, c) { const from = clock.date(); write('closed', Object.fromEntries([...Object.entries(read('closed', {})), [date, c ? { kind: c.kind, state: c.state } : null]].filter(([d]) => d >= from))); },
    waitingFor: action => of('waiting').filter(p => p.action === action),
    // two of one name of whom she has said that they are two. The contract has no place for that, so it holds on this device
    get apart() { return read('apart', []); }, setApart(pair) { write('apart', [...read('apart', []), pair]); },
    press(p) { const { pressed_at, clock_off } = clock.real(), made = clock.iso(), full = { was: null, ...p, made, pressed_at, clock_off, line: away == null && !trouble && of('waiting').every(w => w.line), state: 'waiting', n: next() }; mine.add(full.press); save(full); push(); return full; },
    push, heed() { heed(); changed(); push(); },
    async session() { const s = await ask(() => contract.session()); clock.learn(s.now); halted = !!(s.stop && s.stop.active); if (s.device.kind !== kind) { kind = s.device.kind; write('kind', kind); } await again_after(s.generation); sure = tick(); return s; },
    // the day with what is needed to read it; from the device when the server does not answer. A PC keeps no lists (11.4)
    async day(date) {
      const mine = ++reads, then = era;
      try {
        const s = await line.session(), day = await ask(() => contract.day(date)), [usual, keep] = await Promise.all([day.period ? contract.usual(day.period, day.weekday) : null, contract.keep()]), a = { day, usual, keep, seen: s.now, clocks: { late: s.late_minutes, ready: s.ready_minutes }, practice: s.practice }; shown = mine; if (era === then) for (const d of [day, ...keep.days || []]) line.learn(d.date, d.closed);
        if (kind === 'phone' && era === then) { write('day-' + date, { day, usual, seen: a.seen, clocks: a.clocks, practice: a.practice }); write('keep', keep); write('days', [...new Set([...read('days', []), date])]); } return a;
      } catch (e) { missed(await word(e)); return line.kept(date); }
    },
    // what this device keeps of a day: the last answer about it, or what the server gave along for the days ahead
    kept(date) {
      const old = read('day-' + date, null), keep = read('keep', null); if (!keep) return null; if (old) return { ...old, keep, old: true };
      const day = (keep.days || []).find(d => d.date === date); return day ? { day, usual: (keep.usual || []).find(u => u.period === day.period && u.weekday === day.weekday) || null, keep, seen: keep.generated_at, clocks: { late: keep.late_minutes, ready: keep.ready_minutes }, practice: false, old: true } : null;
    },
    async now(f) { return ask(() => f(contract)); },                           // for what needs the line: an answer or a Fault
    async watch(date, was, version) { const a = await ask(() => contract.changes(date, was, version)); if (a.gen != null && a.gen !== gen) sure = 0; return a; },
    async beat() { if (of('waiting').length) return push(); try { return await line.session(); } catch { return null; } },
    forget() { wipe(); gen = null; write('gen', null); }, close() { over = true; },      // the practice begins anew. She has no such button: only a device that was cut off is wiped (wipe)
  };
  return line;
}
