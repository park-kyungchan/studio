// The line to the server. A press counts here at once, is kept on the device, and goes up in order until the server has answered it.
// Lost answers do no harm: the same number is sent again, and the server gives its first answer again. Nothing is ever dropped in silence:
// what the server did not take is told (told), what it cannot read is laid aside on the device for him to see.
import { momentIn } from '../day/time.js';

const DAY = 864e5, KEEP = { presses: 35 * DAY, names: 4 * DAY };              // DESIGN.md 11.4
export function openLine({ contract, store, clock, door = null, changed = () => {}, told = () => {}, tick = Date.now }) {
  const read = (k, or) => { try { return JSON.parse(store.getItem('studio-' + k)) ?? or; } catch { return or; } }, write = (k, v) => { try { v == null ? store.removeItem('studio-' + k) : store.setItem('studio-' + k, JSON.stringify(v)); } catch { /* a full store: it still counts on the page */ } };
  let waiting = read('waiting', []), sent = read('sent', []).filter(p => tick() - p.kept < KEEP.presses), aside = read('aside', []), answered = [], gen = read('gen', null), kind = read('kind', 'phone');
  let away = null, trouble = null, stopped = false, halted = false, contact = read('contact', null), busy = null, again = false, over = false, reads = 0, shown = 0;
  const NEW = new Set(['person_new', 'place_new', 'child_new']);            // no day counts these: they are laid over it until the lists of persons, places and children were read again
  const names = () => { for (const k of read('days', [])) write('day-' + k, null); write('days', null); write('keep', null); }; if (contact && tick() - contact.ms > KEEP.names) names();

  const reached = () => { contact = { ms: tick(), iso: clock.iso() }; write('contact', contact); if (door) door.opened(); if (away != null || trouble) { away = trouble = null; changed(); } };
  function missed(code) {
    if (code === 'device_cut_off') wipe(); const was = [away, trouble].join(); trouble = code === 'away' ? null : code; if (code === 'away' && away == null) away = contact ? contact.iso : clock.iso(); if (was !== [away, trouble].join()) changed();
  }
  function wipe() { waiting = []; sent = []; aside = []; answered = []; contact = null; for (const k of ['waiting', 'sent', 'aside', 'contact', 'apart']) write(k, null); names(); }      // a device that was cut off keeps nothing, not even presses (11.2)
  const word = async e => { const c = e.code || 'away'; return c === 'denied' && door ? door.why(e.state) : c; };
  const ask = async f => { try { const a = await f(); reached(); return a; } catch (e) { const c = await word(e); missed(c); throw c === e.code ? e : Object.assign(new Error(c), { code: c }); } };

  // a restored copy lacks what came after it: the device asks for its own numbers and sends the missing ones again (11.5, 2 and 6)
  async function again_after(next) {
    if (gen != null && gen !== next && sent.length) { const a = await contract.held(sent.map(p => p.press)), lost = new Set(a.held.filter(h => h.state === 'unknown').map(h => h.press)), back = sent.filter(p => lost.has(p.press)).map(p => ({ ...p, line: false })); sent = sent.filter(p => !lost.has(p.press)); waiting = [...back, ...waiting.filter(p => !lost.has(p.press))]; answered = []; write('sent', sent); write('waiting', waiting); }
    gen = next; write('gen', gen);
  }
  async function push() {
    if (busy) { again = true; return busy; }
    busy = (async () => {
      do {
        again = false;
        while (waiting.length && !over) {
          const p = waiting[0]; let a;
          try { a = await contract.press(p); } catch (e) {
            if (waiting[0] !== p) continue; for (const w of waiting) w.line = false; write('waiting', waiting);         // whether it arrived is not known: from now on it, and what stands behind it, are presses made without the line
            if (e.code === 'invalid_input') { waiting.shift(); aside.push(p); write('waiting', waiting); write('aside', aside); told(p, { result: 'refused', code: 'invalid_input' }); changed(); continue; }
            missed(await word(e)); return;
          }
          if (waiting[0] !== p) continue; const r = a.result === 'already' ? a.first : a;
          if (r.result === 'later') { stopped = true; reached(); changed(); return; } stopped = halted = false;
          if (r.result === 'refused' && ['device_not_approved', 'device_cut_off', 'unauthenticated'].includes(r.code)) { missed(r.code); return; }
          reached(); waiting.shift();
          if (['done', 'choose', 'gone'].includes(r.result)) { sent.push({ ...p, kept: tick() }); if (r.day != null) answered.push({ ...p, version: r.day, reads }); write('sent', sent); }
          if (r.code === 'press_conflict') { aside.push(p); write('aside', aside); }
          write('waiting', waiting); told(p, r); changed();
        }
      } while (again);
    })().finally(() => { busy = null; });
    return busy;
  }
  const line = {
    get away() { return away; }, get trouble() { return trouble; }, get stopped() { return stopped || halted; }, get number() { return door && door.number; }, get contact() { return contact; }, get waiting() { return waiting.length; }, get aside() { return aside.length; }, get idle() { return !busy && !waiting.length; }, get kind() { return kind; },
    // what the day of the server does not hold yet: answered after it was read, or not answered at all
    presses(base) { return [...answered.filter(p => NEW.has(p.action) ? p.reads >= shown : p.date === base.date && p.version > base.version), ...waiting.filter(p => !base.presses.some(b => b.press === p.press))].map(p => ({ ...p, at: momentIn(p.made, base.date) })); },
    acts: act => [...sent, ...waiting].filter(p => p.act === act).map(p => p.press),      // one touch of hers that had to be several presses
    find: press => waiting.find(p => p.press === press) || sent.find(p => p.press === press) || null,
    // the children typed in here on that day: they stay in sight on this device until they have a way home
    born: date => [...sent, ...waiting].filter(p => p.action === 'child_new' && p.date === date).map(p => p.input.child),
    // two of one name of whom she has said that they are two. The contract has no place for that, so it holds on this device
    get apart() { return read('apart', []); }, setApart(pair) { write('apart', [...read('apart', []), pair]); },
    press(p) { const { pressed_at, clock_off } = clock.real(), made = clock.iso(), full = { was: null, ...p, made, pressed_at, clock_off, line: away == null && !trouble && waiting.every(w => w.line) }; waiting.push(full); write('waiting', waiting); push(); return full; },
    push,
    async session() { const s = await ask(() => contract.session()); clock.learn(s.now); halted = !!(s.stop && s.stop.active); if (s.device.kind !== kind) { kind = s.device.kind; write('kind', kind); } await again_after(s.generation); return s; },
    // the day with what is needed to read it; from the device when the server does not answer. A PC keeps no lists (11.4)
    async day(date) {
      const mine = ++reads;
      try {
        const s = await line.session(), day = await ask(() => contract.day(date)), [usual, keep] = await Promise.all([day.period ? contract.usual(day.period, day.weekday) : null, contract.keep()]), a = { day, usual, keep, seen: s.now, clocks: { late: s.late_minutes, ready: s.ready_minutes }, practice: s.practice }; shown = mine;
        if (kind === 'phone') { write('day-' + date, { day, usual, seen: a.seen, clocks: a.clocks, practice: a.practice }); write('keep', keep); write('days', [...new Set([...read('days', []), date])]); } return a;
      } catch (e) { missed(await word(e)); return line.kept(date); }
    },
    // what this device keeps of a day: the last answer about it, or what the server gave along for the days ahead
    kept(date) {
      const old = read('day-' + date, null), keep = read('keep', null); if (!keep) return null; if (old) return { ...old, keep, old: true };
      const day = (keep.days || []).find(d => d.date === date); return day ? { day, usual: (keep.usual || []).find(u => u.period === day.period && u.weekday === day.weekday) || null, keep, seen: keep.generated_at, clocks: { late: keep.late_minutes, ready: keep.ready_minutes }, practice: false, old: true } : null;
    },
    async now(f) { return ask(() => f(contract)); },                           // for what needs the line: an answer or a Fault
    async watch(date, gen, version) { return ask(() => contract.changes(date, gen, version)); },
    async beat() { if (waiting.length) return push(); try { return await line.session(); } catch { return null; } },
    forget() { waiting = []; sent = []; answered = []; gen = null; write('waiting', null); write('sent', null); write('gen', null); names(); }, close() { over = true; },
  };
  return line;
}
