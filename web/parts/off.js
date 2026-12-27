// The calendar of the days off: every week hangs on its wire. A day on which there are lessons is a leaf of paper; one she has closed is taken down to dark metal; a public holiday is a red
// frame, a weekend only a number on the wire. One press turns a day; the button at the end of the wire takes the whole week; a finger that slides over days takes them all.
import { h } from '../kit/dom.js';
import { button, note, sheet, twoLines } from '../kit/parts.js';
import { between, turns, weekend, weeksFrom } from '../day/off.js';
import { off as W } from '../words/ko.js';

export function offSheet(app) {
  const { off } = app.ui, today = app.current.base.date, weeks = weeksFrom(today, off.page), at = app.offAt;
  if (off.ask) return sheet('off', W.askToday, () => app.offAsk(null), h('p', { class: 'fact' }, W.todayFact), button('fill big', W.yesToday, 'off-today', () => { const days = off.ask; off.ask = null; app.setOff(days, 'closed', true); }), button('line', W.noToday, 'off-not-today', () => app.offAsk(null)));
  const cell = (d, first) => {
    const s = at(d), [, m, n] = d.split('-').map(Number), month = first || n === 1, number = month ? m + '/' + n : String(n), narrow = [month && h('small', {}, W.month(m)), String(n)];      // a weekend is narrower than 12/27
    if (s.kind === 'weekend') return h('span', { class: 'off-end' + (d < today ? ' past' : ''), 'aria-label': W.said(d, s) }, narrow);
    if (d < today) return h('span', { class: 'off-end past' }, narrow);
    return h('button', { type: 'button', class: ['off-day', !s.known ? 'unread' : s.closed ? s.kind === 'own' ? 'own' : 'holiday' : 'open', s.waits && 'waits', d === today && 'today'].filter(Boolean).join(' '), 'data-act': 'off-day', 'data-value': d, 'aria-pressed': String(s.closed), 'aria-label': W.said(d, s), on: () => app.turnOff(d) }, h('b', {}, number), h('small', {}, W.mark(s, d === today)));
  };
  const row = (week, i) => {
    const close = turns(week, 'closed', today, at), open = close.length ? [] : turns(week, 'open', today, at), days = close.length ? close : open, go = close.length ? 'closed' : 'open';
    return h('div', { class: 'off-week' }, week.map((d, k) => cell(d, !i && !k)), days.length > 1 ? h('button', { type: 'button', class: 'off-all', 'data-act': 'off-week', 'data-value': week[0], 'data-name': go, 'aria-label': W.weekSaid(days, go), on: () => app.setOff(days, go) }, twoLines(...W.week[go])) : h('i', {}));
  };
  const grid = h('div', { class: 'off-weeks' }, h('div', { class: 'off-week heads', 'aria-hidden': 'true' }, W.heads.map(x => h('span', {}, x)), h('i', {})), weeks.map(row)); slide(app, grid);
  return sheet('off', W.title, () => app.open(null), note(W.lead), grid, off.lost && note(W.lost), h('div', { class: 'two' }, button('line', W.before, 'off-before', () => app.offPage(-1), { disabled: !off.page }), button('line', W.after, 'off-after', () => app.offPage(1), { disabled: off.page >= 10 })));
}
// sideways over the days: from where the finger came down to where it is lifted. What the first day becomes, all become. Up and down scrolls, as everywhere
function slide(app, grid) {
  let g = null; const cells = () => [...grid.querySelectorAll('.off-day')], under = e => { const el = document.elementFromPoint(e.clientX, e.clientY), c = el && el.closest('.off-day'); return c && grid.contains(c) ? c.dataset.value : null; };
  const end = take => { if (!g) return; const w = g; g = null; cells().forEach(c => c.classList.remove('marked')); if (take && w.far) app.setOff(w.days, w.state); };
  grid.addEventListener('pointerdown', e => { const c = e.target.closest('.off-day'); if (g || e.button || !c) return; g = { id: e.pointerId, from: c.dataset.value, cell: c, state: app.offAt(c.dataset.value).closed ? 'open' : 'closed', days: [], far: false }; });
  grid.addEventListener('pointermove', e => {
    if (!g || e.pointerId !== g.id) return; const to = under(e); if (!to || !g.far && to === g.from) return;
    if (!g.far) { if (!app.sure(g.cell)) { g = null; return; } g.far = true; app.carried(); try { grid.setPointerCapture(g.id); } catch { /* the finger is gone already */ } }
    g.days = between(g.from, to).filter(d => !weekend(d)); cells().forEach(c => c.classList.toggle('marked', g.days.includes(c.dataset.value)));
  });
  grid.addEventListener('pointerup', () => end(true)); grid.addEventListener('pointercancel', () => end(false));
}
