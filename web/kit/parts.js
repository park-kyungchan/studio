// The small parts, each made once and used by its name. Looks are in kit.css under the same name.
import { h } from './dom.js';

// button('fill' | 'line' | 'warn' | 'quiet', words, act, press, more): act is the name by which tests and agents find it
export const button = (look, words, act, press, more = {}) => h('button', { type: 'button', class: 'btn ' + look, 'data-act': act, on: press, ...more }, words);
// one big word with a small line under it, inside a button
export const twoLines = (big, small) => [h('b', {}, big), small && h('small', {}, small)];
// a sheet of paper that slides in beside the mobile and never lies over it
export const sheet = (name, title, close, ...body) => h('section', { class: 'sheet', 'data-sheet': name, 'aria-label': title }, h('header', {}, h('h2', {}, title), close && button('quiet', '닫기', 'close', close)), ...body);
// a grid of choices; the one that holds now is pressed in and carries a tick
// items: { id, word, sign }; sign: a word of warning under one of them; it can be chosen all the same
export const choices = (act, items, now, pick) => h('div', { class: 'choices' }, items.map(v => h('button', { type: 'button', 'data-act': act, 'data-value': v.word, 'aria-pressed': String(v.id === now), class: v.sign && 'signed', on: () => pick(v.id) }, v.id === now ? '✓ ' + v.word : v.word, v.sign && h('small', {}, v.sign))));
export const note = (...words) => h('p', { class: 'note' }, ...words);
