// The few words that hang between the arms: what the vans on the beam are, what the names mean, the draft, the letter a group of names begins with.
import { h } from '../kit/dom.js';
import { button, twoLines } from '../kit/parts.js';
import { app as W, dayName, head } from '../words/ko.js';

export const boards = app => id => {
  const { day, ui } = app, [kind, what] = id.split(':'), held = ui.held && ui.held.kind;
  if (kind === 'draft') { // it counts what is open; the button that makes the day the usual steps forward when nothing is left to look at
    const d = dayName(day.base.weekday), L = head.left, lost = day.noVanHome ? 0 : day.noWay().length, look = day.unsure().length, calls = day.noReceiver().length, open = [day.noVanHome && L.noVan, lost && L.noWay(lost), look && L.unsure(look), calls && L.calls(calls)].filter(Boolean), first = day.noVanHome || lost || look || day.holiday === 'undecided';
    return { sig: ['draft', d, ...open, !!first].join(), kids: () => [h('p', {}, twoLines(...head.draftBand(d, open))), button(first ? 'line' : 'fill', head.draftConfirm(d), 'to-confirm', () => app.open('confirm'))] }; }
  if (kind === 'beam-to' || kind === 'beam-home') return { sig: kind, kids: () => (kind === 'beam-to' ? W.toBeam : W.homeBeam).map(w => h('span', {}, w)) };
  if (kind === 'initial') return { sig: what, kids: () => [what] };
  // while a child is selected, the line over the vans says how it gets to another one
  if (day.holiday === 'closed') return { sig: 'off', kids: () => [] };
  const moves = held === 'child' && !app.looking && !day.kid(ui.held.id).absent, words = moves && kind === 'caption-home' ? W.moveCaption : id === 'caption-to' ? (held === 'came' ? W.cameCaption : W.toCaption) : app.pc || !app.narrowCaption ? W.homeCaption : W.homeCaptionShort;
  return { sig: words, says: moves && kind === 'caption-home', kids: () => [words] };
};
