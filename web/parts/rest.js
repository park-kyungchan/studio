// A day on which the academy is closed: the vans and names are taken down and one sign hangs there. It says why, and when the lessons go on. Nothing asks.
import { h } from '../kit/dom.js';
import { button } from '../kit/parts.js';
import { rest as W } from '../words/ko.js';

export function restSign(app) {
  const { day } = app, { date } = day.base, next = app.nextOpen(date); if (!day.rest) return null;
  return h('section', { class: 'door rest', 'data-rest': day.rest }, h('p', { class: 'sign ' + (day.rest === 'own' ? 'on-soot' : day.rest === 'weekend' ? 'on-paper' : 'on-van1') }, h('b', {}, W.sign)),
    h('div', { class: 'slip' }, h('h1', {}, W.why(date, day.rest)), next && h('p', {}, W.next(next)), h('div', { class: 'two' }, day.rest !== 'weekend' && button('line', app.looking ? W.openThat : W.openToday, 'day-on', () => app.setOff([date], 'open')), !app.looking && button('line', W.see, 'off-see', app.openOff))));
}
