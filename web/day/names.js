// What she types by hand: the name of a child, the word that tells two apart, a stop. Pure. The same words typed twice are one thing.
export const LONGEST = 12, LONGEST_PLACE = 20;
export const tidy = s => String(s ?? '').normalize('NFC').replace(/\s+/g, ' ').trim();
export const same = (a, b) => tidy(a).replace(/ /g, '').toLowerCase() === tidy(b).replace(/ /g, '').toLowerCase();
// -> { ok } or { why: 'empty' | 'long' | 'signs' }
const read = (s, longest, signs) => { const ok = tidy(s); return !ok ? { why: 'empty' } : !signs.test(ok) ? { why: 'signs' } : [...ok].length > longest ? { why: 'long' } : { ok }; };
export const nameOf = s => read(s, LONGEST, /^[\p{L}\p{M}\p{N} .·'’()-]+$/u);
export const placeOf = s => read(s, LONGEST_PLACE, /^[\p{L}\p{M}\p{N} .,·'’()/#&+-]+$/u);
