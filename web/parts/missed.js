// A press that counted for nobody (scene/aim.js) says so where the finger is: a ring where she pressed, and beside it a slip of paper that shakes its head
// once and says what to do. It never lies on the place she pressed, takes no press itself, and goes with the next touch.
import { h } from '../kit/dom.js';
import { MOVE } from '../kit/kit.js';
import { twoLines } from '../kit/parts.js';
import { missed as words } from '../words/ko.js';

const RING = 30, GAP = 10;                                                 // half the ring; between ring and slip
export function missedNote(root, still, changed) {
  let note = null, timer = 0; const away = () => { clearTimeout(timer); if (note) { note.remove(); note = null; changed(); } };
  addEventListener('pointerdown', () => { const old = note; if (old) setTimeout(() => { if (note === old) away(); }, 0); }, true);      // the old one only: a quick tap may have made a new one by then
  return {
    box() { if (!note) return null; const r = note.lastChild.getBoundingClientRect(); return [r.left, r.top, r.right, r.bottom]; },
    show(cx, cy, beside) {
      away(); const r = root.getBoundingClientRect(), x = cx - r.left, y = cy - r.top, ring = h('i', { class: 'ring' }), slip = h('p', { class: 'slip-note' + (still ? '' : ' shakes'), role: 'alert' }, twoLines(...(beside ? words.beside : words.changed))); note = h('div', { class: 'missed', 'data-missed': '' }, ring, slip); root.append(note);
      const w = slip.offsetWidth, t = slip.offsetHeight, up = y - RING - GAP - t, place = (e, left, top) => { e.style.left = Math.round(left) + 'px'; e.style.top = Math.round(top) + 'px'; };
      place(ring, x - RING, y - RING); place(slip, Math.max(6, Math.min(r.width - w - 6, x - w / 2)), up > 4 ? up : y + RING + GAP); changed(); timer = setTimeout(away, MOVE.missedMs);
    },
  };
}
