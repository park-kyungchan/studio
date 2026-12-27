// Times are minutes since midnight, with seconds as a fraction. Dates are 'YYYY-MM-DD'. The academy lies in Korea: +09:00, no summer time.
export const minutes = hhmm => { const [h, m, s = 0] = hhmm.split(':').map(Number); return h * 60 + m + s / 60; };
const two = n => String(n).padStart(2, '0');
export const stamp = (date, m) => { const s = Math.round(m * 60); return date + 'T' + two(s / 3600 | 0) + ':' + two((s / 60 | 0) % 60) + ':' + two(s % 60) + '+09:00'; };
export const isoOf = ms => new Date(ms + 9 * 36e5).toISOString().slice(0, 19) + '+09:00';
export const addDays = (date, n) => new Date(Date.parse(date + 'T00:00:00Z') + n * 864e5).toISOString().slice(0, 10);

// The clock of the page: the server's time, carried on by the device. The difference is kept, so that a page opened without the line still knows the time.
// real(): what the contract wants of a press: the raw time of the device and the difference in seconds. An invented day lies further off than the contract
// allows (one day): then the time is the server's and the difference nought.
export function makeClock(store, tick = Date.now) {
  let off = 0, held = null; try { off = +store.getItem('studio-clock') || 0; } catch { /* the device's own time */ }
  const ms = () => held ?? tick() + off * 1000;
  return {
    learn(iso) { const s = Math.round((Date.parse(iso) - tick()) / 1000); if (Math.abs(s - off) > 1) { off = s; try { store.setItem('studio-clock', String(off)); } catch { /* for this time only */ } } },
    hold(iso) { held = iso ? Date.parse(iso) : null; },                       // an invented day stands still at its minute
    iso: () => isoOf(ms()), date: () => isoOf(ms()).slice(0, 10), minute: date => (Math.floor(ms() / 1000) * 1000 - Date.parse(date + 'T00:00:00+09:00')) / 6e4,
    real: () => held != null || Math.abs(off) > 86400 ? { pressed_at: isoOf(ms()), clock_off: 0 } : { pressed_at: isoOf(tick()), clock_off: off },
  };
}
export const momentIn = (iso, date) => iso == null ? null : Math.round((Date.parse(iso) - Date.parse(date + 'T00:00:00+09:00')) / 1000) / 60;
// a time she typed: is it one at which a van of the academy leaves? 'past' (today only: now), 'early' (before noon), 'late' (from ten in the evening), 'far' (two hours and more
// from where it stood), or null. It is asked about, never refused: a van may have left late, and on a holiday it may go in the morning
export const oddTime = (m, { now = null, was = null } = {}) => m < 720 ? 'early' : m >= 1320 ? 'late' : now != null && m <= now ? 'past' : was != null && Math.abs(m - was) >= 120 ? 'far' : null;
export const weekday = date => new Date(date + 'T00:00:00Z').getUTCDay();
