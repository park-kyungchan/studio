// The page and the service mean the same (DESIGN.md 11.5, 8). Every case of studio/contract/cases is played against the invented service; at every look and
// after every press the page says from the same day what each list holds, what each run asks for and what stands out. And before a press is sent, the page
// lays it over the day it has: what it shows then must be what the service says afterwards.
import { after, describe, test } from 'node:test'; import assert from 'node:assert/strict'; import fs from 'node:fs'; import path from 'node:path';
import { CONTRACT, far, json } from './service.mjs'; import { readDay } from '../day/rules.js'; import { entryOut } from '../day/wire.js'; import { momentIn } from '../day/time.js';
const parts = fs.readdirSync(path.join(CONTRACT, 'cases')).filter(f => f !== 'text.json').flatMap(f => { const all = json('cases/' + f).cases, out = []; for (let i = 0; i < all.length; i += 5) out.push([f.replace('.json', '') + ' ' + (i / 5 + 1), all.slice(i, i + 5)]); return out; }), pool = await Promise.all(parts.map(() => far())); after(() => pool.forEach(s => s.stop()));      // five cases to a service, side by side
const ASKS = ['give', 'confirm_pasted', 'ask_driver'], WARN = { no_way_home: d => d.noWay(), receiver_unknown: d => d.noReceiver(), receiver_not_called: d => d.uncalled(), here_but_absent: d => d.here(), van_gone: d => d.vanGone().map(x => x.child), same_name: d => d.sameName() };
const row = e => [e.child, e.stop, e.receive.who || e.receive.kind, e.at || ''].join('|'), sorted = a => [...a].sort();
function says(day) {                                                       // the service's own words
  return { runs: Object.fromEntries(day.runs.map(r => [r.run, { list: sorted(r.entries.map(e => row({ child: e.child, stop: e.stop && e.stop.id, receive: e.receive.who ? { who: e.receive.who.id } : { kind: e.receive.kind }, at: e.at }))), asks: ASKS.filter(n => r.needs.includes(n)), phase: r.phase }])), warns: Object.fromEntries(Object.keys(WARN).map(c => [c, sorted(day.attention.filter(a => a.code === c && (c === 'no_way_home' || c === 'same_name' || c === 'here_but_absent' || c === 'van_gone' || day.runs.find(r => r.run === a.run)?.phase !== 'over')).map(a => a.child))])) };
}
const reads = d => ({ runs: Object.fromEntries([...d.runs('to'), ...d.runs('home')].map(run => [run, { list: sorted(d.list(run).map(e => row(entryOut(run, e)))), asks: ASKS.filter(n => d.needs(run).includes(n)), phase: d.phase(run) }])), warns: Object.fromEntries(Object.entries(WARN).map(([c, f]) => [c, sorted(f(d))])) });
const fill = (body, put, saved) => { const b = structuredClone(body); for (const { to, from } of put || []) { const keys = to.replace(/^\$\.?/, '').split(/[.[\]]+/).filter(Boolean); let o = b; keys.slice(0, -1).forEach(k => { o = o[k]; }); o[keys.at(-1)] = saved[from]; } return b; };
const get = (o, p) => p.replace(/^\$\.?/, '').split(/[.[\]]+/).filter(Boolean).reduce((x, k) => x?.[k], o);
let looks = 0, laid = 0;

describe('every case of the contract', { concurrency: true }, () => {
for (const [n, [name, cases]] of parts.entries()) test(name, async t => { const S = pool[n]; for (const c of cases) await t.test(c.id, async () => {
  await S.reset(json(c.start.academy), c.start.time); const saved = {}, off = new Set(), box = {};
  const look = async (date, device, where) => { const send = S.as(device); let d; try { d = await S.day(date, device); } catch { return null; } const now = d.base.seen; assert.deepEqual(reads(readDay(d.base, [], now)), says(d.day), where + ': the page reads the day'); looks++; return { ...d, now, send }; };
  async function press(step, body) {
    const send = S.as(step.device), date = body.input.date, before = date && await look(date, step.device, 'before ' + body.action), saw = body.action === 'undo' ? sent.get(body.input.press) : null; let a;
    try { a = await send('POST', '/api/press', body); } catch { return null; } (step.save || []).forEach(s => { saved[s.name] = get(a, s.path); }); sent.set(body.press, body);
    const day = before || (saw && saw.input.date && await S.day(saw.input.date, step.device).catch(() => null)); if (!before || a.result !== 'done' || body.input.preview !== undefined || ['weekday_confirm', 'period_open', 'enrolment_set', 'enrolment_end', 'child_new', 'day_closed', 'same_child', 'short_name_set'].includes(body.action) || body.input.kind === 'usual') return day && a;
    const after = await S.day(date, step.device), at = momentIn(body.pressed_at, date) + body.clock_off / 60; if (at > after.base.seen + .001) return a;
    assert.deepEqual(reads(readDay(before.base, [{ ...body, date, at }], after.base.seen)), says(after.day), body.action + ' ' + body.press + ': laid over the day here = taken in there'); laid++; return a;
  }
  const sent = new Map(); for (const s of c.start.presses) await S.as(s.device)('POST', '/api/press', s.press).then(a => { assert.equal(a.result, 'done'); sent.set(s.press.press, s.press); });
  for (const s of c.steps) {
    if (s.kind === 'offline') { off.add(s.device); box[s.device] = []; continue; } if (s.kind === 'request' && off.has(s.device) && s.path === '/api/press') { box[s.device].push(s); continue; }
    await S.at(s.at); if (s.kind === 'host') { const r = await S.host(s.act).catch(e => { if (!/"code":"not_open"/.test(e.message)) throw e; return {}; });      /* deletion is shut for now: the case expects that word */ (s.save || []).forEach(x => { saved[x.name] = get(r, x.path); }); continue; } if (s.kind === 'restore') { const r = await S.restore(s.to); (s.save || []).forEach(x => { saved[x.name] = get(r, x.path); }); continue; }
    if (s.kind === 'online') { off.delete(s.device); for (const q of box[s.device]) await press(q, fill(q.body, q.put, saved)); continue; }
    if (s.path === '/api/press') { if (!s.as || s.as === 'head') await press(s, fill(s.body, s.put, saved)); else await S.as(s.device)('POST', '/api/press', fill(s.body, s.put, saved)).catch(() => {}); continue; }
    const day = s.path.match(/^\/api\/day\/(.+)$/); if (day) { const d = await look(day[1], s.device, s.at); if (d) (s.save || []).forEach(x => { saved[x.name] = get(d.day, x.path); }); }
    else if (s.save) { const r = await S.as(s.device)('GET', s.path).catch(() => null); s.save.forEach(x => { saved[x.name] = get(r, x.path); }); }
  }
}); });
});
after(() => { console.log('looks ' + looks + ', presses laid over the day ' + laid); assert.ok(looks > 100 && laid > 40, looks + ' ' + laid); });
