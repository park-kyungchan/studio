// What hangs on the wall when there is no day to show: a sign on two wires that says what happened, and one thing to do. The number is what her brother needs.
import { h } from '../kit/dom.js';
import { button } from '../kit/parts.js';
import { door as W, short } from '../words/ko.js';
import { momentOfDay } from './strips.js';

// which sign, or null: then the scene stands there (a phone that keeps its day goes on, and the line under the header says the same in a few words)
export const doorOf = app => { const l = app.line; return app.data ? null : l.trouble ? (W.signs[l.trouble] ? l.trouble : 'other') : l.away != null ? 'away' : null; };
export function door(app) {
  const what = doorOf(app), l = app.line; if (!what) return null; const s = W.signs[what], n = l.number, [big, small] = s.words(n, l.away && short(momentOfDay(l.away))), wait = l.waiting ? W.waits(l.waiting) : null;
  return h('section', { class: 'door', role: 'status', 'data-door': what, 'data-away': what }, h('p', { class: 'sign ' + s.look }, n && s.numbered ? [h('b', {}, String(n)), h('small', {}, W.number)] : h('b', {}, s.sign)),
    h('div', { class: 'slip' }, h('h1', {}, big), h('p', {}, small), what === 'away' && l.kind === 'pc' && h('p', {}, W.pc), wait && h('p', {}, wait), what === 'version_mismatch' && button('fill big', W.reopen, 'reopen', app.reopen)));
}
