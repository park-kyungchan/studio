// What stands AROUND the app as long as the service behind it is the invented one: the clock one can move, the draft weekday, the cable one can pull, the
// pretended chat. It lies outside the frame of the app and looks like a plain tool, so that nobody takes it for a part of hers. It speaks to /test/ of the
// invented service, which a real one does not have: there session.practice is false and none of this is made.
import { h } from '../kit/dom.js';
import { practice as P, short } from '../words/ko.js';
import { isoOf, minutes, stamp } from '../day/time.js';
import { DAYS, academy, toldBefore } from './academy.js';
import { FIRST, firstAcademy } from './first.js';

const post = async (path, body) => { const r = await fetch(path, { method: 'POST', headers: { 'content-type': 'application/json', 'X-Device': 'phone', 'X-Contract': '2' }, body: JSON.stringify(body) }); if (!r.ok) throw new Error(path + ' ' + r.status); return r.json(); };
const dateOf = d => d.startsWith('first-') ? FIRST[d.slice(6)] : DAYS[d];       // 'usual', 'draft', or a day of the first real week
export function makePractice({ cable, line, clock, store, place }) {
  let app = null, open = false, day = null; const date = () => clock.date(), at = () => app.now();
  async function set(m) { const iso = stamp(date(), m); clock.hold(iso); store.setItem('studio-practice', iso); app.quiet(); app.refresh(); try { await post('/test/at', { time: iso }); } catch { /* the service hears it when it is back */ } await app.beat(); }
  async function begin(d, t, more = {}) { cable.away = cable.lose = false; line.forget(); const first = d.startsWith('first-'), on = dateOf(d); await post('/test/reset', { academy: first ? firstAcademy() : academy(more), now: on + 'T08:00:00+09:00' }); if (!first) await post('/api/press', toldBefore(on)); const iso = stamp(on, minutes(t)); await post('/test/at', { time: iso }); clock.hold(iso); store.setItem('studio-practice', iso); store.setItem('studio-practice-day', d); day = d; }
  // the page was opened again in the middle of an invented day: it goes on at its minute
  { const iso = store.getItem('studio-practice'); if (iso) { clock.hold(iso); day = store.getItem('studio-practice-day'); } }
  addEventListener('practice-clock', async e => { if (e.detail.includes('T')) { await post('/test/at', { time: e.detail }); clock.hold(e.detail); store.setItem('studio-practice', e.detail); await app.reload(e.detail.slice(0, 10)); } else await set(minutes(e.detail)); document.documentElement.dataset.at = e.detail; });                            // a check sets the time to the second, or another day
  addEventListener('practice-start', async e => { const { day: d, at: t, n, ...more } = e.detail; await line.push(); await begin(d, t, more); await app.reload(dateOf(d)); document.documentElement.dataset.begun = n; });      // a check begins anew without loading the page again
  function panel() {
    const range = h('input', { type: 'range', min: 750, max: 1115, step: 5, value: at(), 'aria-label': P.time, 'data-act': 'time' }), out = h('b', {}, short(at())); range.addEventListener('input', () => { out.textContent = short(+range.value); }); range.addEventListener('change', () => set(+range.value));
    return h('section', { class: 'practice', 'aria-label': P.title }, h('header', {}, h('strong', {}, P.title), h('span', {}, P.lead), !app.pc && tool(P.close, 'close', false, toggle)),
      h('div', { class: 'time' }, out, range), h('div', { class: 'set' }, P.stops.map(([t, w]) => tool([short(minutes(t)), h('small', {}, w)], 'go-to', at() === minutes(t), () => set(minutes(t)), { 'data-value': t }))),
      h('div', { class: 'set' }, Object.entries(P.days).map(([id, w]) => tool(w, 'day-' + id, day === id, async () => { await begin(id, isoOf(Date.parse(clock.iso())).slice(11, 16)); app.reload(DAYS[id]); }))),
      h('div', { class: 'set' }, tool(cable.away ? P.server.off : P.server.on, 'server', cable.away, () => { cable.away = !cable.away; app.beat(); }), tool(app.solid ? P.solid.on : P.solid.off, 'solid', false, () => app.setSolid(!app.solid)), tool(P.chat, 'chat', false, chat), tool(P.restart, 'restart', false, async () => { await begin(day || 'usual', '12:40'); app.reload(dateOf(day)); })));
  }
  function toggle() { open = !open; app.refresh(); }
  function draw() { if (!app.data) return place.replaceChildren(); place.replaceChildren(...(app.pc || open ? [panel()] : [])); document.body.classList.toggle('practising', app.pc || open); }
  const chat = () => { open = false; openChat(app); };
  return { draw, toggle, begin, cable, join(a) { app = a; } };
}

const tool = (words, act, on, press, more) => h('button', { type: 'button', 'data-act': act, 'aria-pressed': String(on), on: press, ...more }, words);
// the pretended chat of the drivers: she pastes the copied text here, and a driver answers
let room = null;
export function openChat(app, shutToo = () => {}) {
  if (room) return; app.open(null);
  const R = P.room, field = h('textarea', { placeholder: R.type, 'aria-label': R.type, 'data-act': 'chat-field', rows: 4 }), talk = h('div', { class: 'talk' }), shut = () => { room.remove(); room = null; app.open(null); document.dispatchEvent(new Event('visibilitychange')); shutToo(); };
  const send = () => { const v = field.value.trim(); if (!v) return; talk.append(h('p', { class: 'mine', 'data-sent': '' }, v)); field.value = ''; setTimeout(() => talk.append(h('p', {}, h('small', {}, R.driver), R.reply)), 900); };
  room = h('section', { class: 'chat', 'aria-label': R.title }, h('header', {}, h('strong', {}, R.title), h('span', {}, R.lead)), talk, field, h('div', { class: 'set' }, tool(R.paste, 'chat-paste', false, async () => { try { field.value = await navigator.clipboard.readText(); } catch { field.placeholder = R.blocked; field.focus(); } }), tool(R.send, 'chat-send', false, send)), tool(R.home, 'chat-home', false, shut));
  document.body.append(room); field.focus();
}
