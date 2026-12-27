// The days on which the academy is closed. Pure. Three kinds: 'weekend' (always, nobody decides it), 'public_holiday' (the service holds them) and 'own' (she closes them).
// A state here: { kind, closed, known, waits }; known: false = this device has not read that day yet; waits: her press is still on its way.
import { addDays, weekday } from './time.js';

export const WEEKS = 5;                                                    // so many weeks hang on one page of the calendar
export const weekend = date => [0, 6].includes(weekday(date));
// the weeks of a page, from Sunday to Saturday; the first page begins with the week of today
export const weeksFrom = (today, page) => { const first = addDays(today, -weekday(today) + page * WEEKS * 7); return Array.from({ length: WEEKS }, (_, w) => Array.from({ length: 7 }, (_, d) => addDays(first, w * 7 + d))); };
// seen: { kind, state } as the service said it, null = an ordinary day, undefined = not read; wish: what she pressed and the service has not answered
export function offState(date, seen, wish) {
  if (weekend(date)) return { kind: 'weekend', closed: true, known: true, waits: false };
  const state = wish || (seen ? seen.state : null), kind = seen ? seen.kind : state === 'closed' ? 'own' : null; return { kind, closed: state === 'closed', known: !!wish || seen !== undefined, waits: !!wish };
}
export const between = (a, b) => { const [from, to] = a < b ? [a, b] : [b, a], out = []; for (let d = from; d <= to; d = addDays(d, 1)) out.push(d); return out; };
// which of these days a press changes. Closing: every open one. Opening several at once: only days she had closed herself; a holiday is opened by a press on it alone
export const turns = (dates, state, today, at) => dates.filter(d => { const s = at(d); return d >= today && !weekend(d) && s.known && s.closed !== (state === 'closed') && (state === 'closed' || dates.length === 1 || s.kind === 'own'); });
// one stretch of days off, weekends in between left out of the count: then it is said from ... to ...
export const inRow = dates => dates.every((d, i) => !i || between(dates[i - 1], d).slice(1, -1).every(weekend));
