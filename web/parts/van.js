// A van seen from its side: who is in it, by name, one child in each window. It parks on the road above the thumb when a van is pressed.
// Looking changes nothing: a window selects its child. What changes something is a button that says so: "→ 혼자" (goes alone), "take off this van".
import { h } from '../kit/dom.js';
import { button } from '../kit/parts.js';
import { act, at, label, receiver, short, van, vanSide as V } from '../words/ko.js';

export function vanSide(app, run, { waits = false } = {}) {                 // waits: nobody pressed it; on a PC the next van stands there by itself
  const { day, ui } = app, r = day.run(run), sent = day.sent(run), filling = ui.held && ui.held.kind === 'put', chosen = ui.held && ui.held.kind === 'child' ? ui.held.id : null, home = r.way === 'home';
  const list = day.list(run), full = filling && list.length > 5;                    // while names go to it the van keeps its height, so that the other vans stay in sight
  const seat = e => {
    const k = day.kid(e.child), open = home && (k.receive.unknown && day.loud || day.isUncalled(k.child));
    return h('div', { class: 'window' + (open ? ' open' : '') + (chosen === k.child ? ' chosen' : '') },
      h('button', { type: 'button', class: 'rider', 'data-act': 'rider', 'data-child': k.child, 'data-name': k.name, 'aria-pressed': String(chosen === k.child), on: () => app.pick(k.child) }, h('b', {}, k.name), (k.tell || home) && h('small', {}, [k.tell, home && receiver(k.receive)].filter(Boolean).join(' '))),
      home && !waits && !full && !k.receive.alone && h('button', { type: 'button', class: 'alone', 'data-act': 'rider-alone', 'data-name': k.name, 'aria-label': act.toAloneSaid(k), on: () => app.receive(k.child, { alone: true }, true) }, act.toAlone));
  };
  return h('section', { class: 'road' + (filling ? ' filling' : ''), ...(waits ? { 'data-next': run } : { 'data-look': run }), 'aria-label': at(r.leaves) + ' ' + van(r) }, h('div', { class: 'van-side on-van' + r.van + (r.van === 2 ? ' right' : '') + (day.runState(run) === 'draft' ? ' hollow' : '') },
    h('div', { class: 'roof' }, waits || filling || app.looking || day.phase(run) === 'over' ? h('b', {}, at(r.leaves)) : h('button', { type: 'button', class: 'leaves', 'data-act': 'van-time', 'aria-label': act.time(r), on: () => app.askTime(run) }, h('b', {}, at(r.leaves))), h('p', {}, h('strong', {}, van(r)), h('small', {}, waits ? V.next + ' · ' + V.way(r) : V.way(r)), sent && h('small', { class: 'sent' }, sent.waits ? V[app.far ? 'written' : 'sending'] : '✓ ' + (sent.known != null ? V.known(sent.known) : V.sent(sent.at)))), !waits && !filling && button('quiet', act.close, 'close-van', app.closeVan)),
    h('div', { class: 'windows' + (list.length > 6 ? ' many' : '') }, list.map(seat), !list.length && !filling && h('p', { class: 'nobody' }, day.cancelled(run) ? V.cancelled : V.nobody), filling && list.length < 5 && h('div', { class: 'window seat', 'aria-hidden': 'true' }, act.seat)),
    chosen && list.some(e => e.child === chosen) && button('fill take-off', act.off, 'take-off', () => app.takeOff(chosen, run)),
    h('i', { class: 'wheel' }), h('i', { class: 'wheel' })));
}
// the van that leaves next, or none
export const nextVan = app => { const { day } = app; return [...day.runs('to'), ...day.runs('home')].map(day.run).filter(r => r.leaves > app.now() && !r.cancelled).sort((a, b) => a.leaves - b.leaves)[0] || null; };
