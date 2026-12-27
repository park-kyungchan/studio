// The invented service for the checks: started once for a file, spoken to as the page does.
import fs from 'node:fs'; import path from 'node:path'; import { fileURLToPath } from 'node:url';
import { service } from '../make/serve.mjs'; import { overHttp } from '../server/contract.js'; import { dayIn } from '../day/wire.js'; import { momentIn } from '../day/time.js'; import { academy, toldBefore } from '../practice/academy.js';
export const CONTRACT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../../studio/contract'), json = f => JSON.parse(fs.readFileSync(path.join(CONTRACT, f), 'utf8'));
export const memory = () => { const m = new Map(); return { getItem: k => m.get(k) ?? null, setItem: (k, v) => m.set(k, String(v)), removeItem: k => m.delete(k), keys: () => [...m.keys()] }; };
export async function far() {
  const s = await service(), post = async (what, body) => { const r = await fetch(s.url + '/test/' + what, { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify(body) }), a = await r.json(); if (!r.ok) throw new Error(what + ' ' + JSON.stringify(a)); return a; };
  const as = device => overHttp(s.url, () => device);
  return {
    ...s, as, reset: (academy, now) => post('reset', { academy, now }), at: time => post('at', { time }), restore: time => post('restore', { time }), host: act => post('host', act),
    async day(date, device = 'phone') { const send = as(device), who = await send('GET', '/api/session'), day = await send('GET', '/api/day/' + date), usual = day.period ? await send('GET', `/api/usual/${day.period}/${day.weekday}`) : null, keep = await send('GET', '/api/keep'); return { day, base: dayIn(day, { usual, keep, clocks: { late: who.late_minutes, ready: who.ready_minutes }, seen: momentIn(who.now, date) }) }; },
    async practice(date, at, more = {}) { await post('reset', { academy: academy(more), now: date + 'T08:00:00+09:00' }); const a = await as('phone')('POST', '/api/press', toldBefore(date)); if (a.result !== 'done') throw new Error(JSON.stringify(a)); await post('at', { time: date + 'T' + at + ':00+09:00' }); },
  };
}
