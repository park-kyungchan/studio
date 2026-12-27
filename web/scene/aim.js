// What a press means. It is decided when the finger comes down, by what was DRAWN under it at that moment, never by a newer order of the names and not
// once more when it is lifted. So the page keeps pictures of itself: where every button stood, and whose name the header showed.
//
// A press counts when every picture that may have stood before her from the moment the finger came down until it was lifted says the same: the same
// button under the finger, the same name in the header. Otherwise nothing is done, and a slip of paper beside the finger says so at once (nobody). So a press goes to what is seen or to nobody.
// And as long as the finger is down, nothing that happens by itself changes the page (holding, free): app.js waits with it.
const NEAR = 10, KEPT = 6000, CLICK = 400, LONG = 8000, FAR = 16, TWICE = 600, SAME = 24;                    // NEAR: beside a button of the bar or a sheet, never beside a child; CLICK: a finger that is up and presses nothing: the page goes on, but what the press meant is kept, because a slow device brings the click later than that; FAR: carried further than this it was no press; LONG: one whose end was never told; TWICE, SAME: a second tap so soon and so near is the same act of hers

export const nameOf = e => { const d = e.dataset; if (d.child && d.way) return ['piece', d.way, d.child, d.as, e.getAttribute('aria-pressed') === 'true' && 'held'].filter(Boolean).join(' '); if (e.classList.contains('plate')) return 'plate ' + d.run; const q = e.closest('[data-ask]'), v = e.closest('[data-look]'); return ['button', d.act, d.value, d.child, d.name, d.van, d.day, q && q.dataset.ask, q && q.dataset.about, v && v.dataset.look, e.textContent].join(' '); };
// a picture: { stand, list: [[name, left, top, right, bottom], ...] } in the order in which they lie on each other, seen: when it stood on the screen for certain
export function under(picture, x, y) {
  let near = null, far = NEAR; const { list } = picture;
  for (let i = list.length; i--;) { const [n, l, t, r, b] = list[i], d = Math.max(l - x, x - r, t - y, y - b); if (d < 0) return n; if (n.startsWith('button') && d < far) { far = d; near = n; } }
  return near;
}
// the pictures that may have stood there at that moment or later: all but those whose successor had been seen for longer than nobody can notice
export const stood = (pictures, at, slack) => pictures.filter((p, i) => { const next = pictures[i + 1]; return !next || !next.seen || next.seen + slack > at; });
// what a press depends on besides its place. A name on the wall is that child whoever is held just now: only the kind of wall counts (stand.wall). A van, the bar and
// a sheet act on the child in the header: for them all of it counts (stand.all). Asked of every name, a new header would block the whole wall until it was drawn
const goes = (stand, name) => name.startsWith('piece') ? stand.wall : stand.all;
export function meaning(pictures, at, x, y, slack) {
  const all = stood(pictures, at, slack); if (!all.length || pictures[0].cut > at) return null; const name = under(all[0], x, y); if (!name) return null; const stand = goes(all[0].stand, name);
  return all.every(p => under(p, x, y) === name && goes(p.stand, name) === stand) ? { name, stand } : null;
}

// why a press counts for nobody: 'beside' everything, the 'moved' name or button, another name in the 'header', or 'old': no picture is left of that moment
export function against(pictures, at, x, y, slack) {
  const all = stood(pictures, at, slack); if (!all.length || pictures[0].cut > at) return 'old'; const names = new Set(all.map(p => under(p, x, y))); return names.size > 1 ? 'moved' : names.has(null) ? 'beside' : new Set(all.map(p => goes(p.stand, [...names][0]))).size > 1 ? 'header' : null;
}

// boxes(stage rect): the names and plates of the mobile; stand(): what the page holds now; lifted(): the finger is up and its press is done
export function createAim({ root, stage, boxes, stand, slack, lifted, nobody, note, quick }) {      // nobody(x, y, how): a press that counted for nobody, how: 'changed', 'beside' (it met the wall next to a name) or 'twice'; note(): where the slip that says so lies, or null; quick(): the wall is drawn without 3D
  let pictures = [], buttons = [], shown = stand(), finger = null, holding = false, timer = 0, due = false, last = { n: 0, why: null }, counted = null; const waits = [], now = () => performance.now();
  function picture() {
    const s = stage.getBoundingClientRect(), t = now(), p = { stand: shown, seen: 0, cut: 0, list: [...boxes(s), ...buttons, ...(note() ? [['note', ...note()]] : [])] }; if (pictures.every(q => !q.list.length)) pictures = []; pictures.push(p); const seen = () => { p.seen = now(); };
    // made between two frames it is drawn at the end of the next one. Flat, a message sent from that frame comes right after it was drawn; in 3D the picture is still on its way through the graphics then, so the frame after it is awaited
    // (Before the page has drawn anything to press, there was nothing she could have meant: such an empty picture is forgotten, or the first press after opening would be lost)
    requestAnimationFrame(() => { if (!quick()) return requestAnimationFrame(seen); const c = new MessageChannel(); c.port1.onmessage = () => { c.port1.close(); seen(); }; c.port2.postMessage(0); });
    while (pictures.length > 2 && pictures[1].seen && pictures[1].seen + slack + KEPT < t) { const { seen } = pictures[1]; pictures.shift(); pictures[0].cut = seen + slack; }
    if (finger && finger.means && (goes(p.stand, finger.means.name) !== finger.means.stand || under(p, finger.x, finger.y) !== finger.means.name)) { finger.why = under(p, finger.x, finger.y) !== finger.means.name ? 'moved' : 'header'; finger.means = null; }
  }
  // the buttons around the mobile were made anew. One that is still sliding in is not to be pressed before it stands
  function controls(coming = []) {
    shown = stand(); buttons = [];
    for (const e of root.querySelectorAll('button:not(.piece):not(.plate)')) {
      if (coming.some(c => c.contains(e))) continue; const r = e.getBoundingClientRect(); if (!r.width) continue; let { left, top, right, bottom } = r;
      for (const q of [e.closest('.sheet'), e.closest('.sheets'), e.closest('.side')]) if (q) { const c = q.getBoundingClientRect(); left = Math.max(left, c.left); top = Math.max(top, c.top); right = Math.min(right, c.right); bottom = Math.min(bottom, c.bottom); }
      if (right > left && bottom > top) buttons.push([nameOf(e), left, top, right, bottom]);
    }
  }
  const again = () => { if (!due) { due = true; requestAnimationFrame(() => { due = false; controls(root.getAnimations ? arriving() : []); picture(); }); } }, arriving = () => [...root.querySelectorAll('.fresh')].filter(e => e.getAnimations({ subtree: true }).some(a => a.playState === 'running'));
  root.addEventListener('scroll', again, { capture: true, passive: true }); root.addEventListener('animationend', again);
  // a sheet can change without a new page: a line of warning under a field moves every button below it
  new MutationObserver(all => { if (all.some(m => !stage.contains(m.target))) again(); }).observe(root, { subtree: true, childList: true, characterData: true });

  const done = () => { clearTimeout(timer); if (!holding) return; holding = false; setTimeout(() => { if (holding) return; for (const f of waits.splice(0)) f(); lifted(); }, 0); };
  addEventListener('pointerdown', e => {
    clearTimeout(timer); holding = true; timer = setTimeout(done, LONG); const at = e.timeStamp, x = e.clientX, y = e.clientY;
    finger = { x, y, means: e.isPrimary ? meaning(pictures, at, x, y, slack) : null, why: against(pictures, at, x, y, slack), near: !!pictures.length && !pictures.at(-1).list.some(([, l, t, r, b]) => x >= l && x <= r && y >= t && y <= b), note: !!pictures.length && under(pictures.at(-1), x, y) === 'note' };
    // whatever stands there now, she has not answered it: a finger that taps twice taps twice at what stood there first
    if (counted && at - counted.at < TWICE && Math.hypot(x - counted.x, y - counted.y) < SAME) Object.assign(finger, { means: null, why: 'twice' });
  }, true);
  addEventListener('input', () => { counted = null; }, true);              // she has written something in between: the next press is a new act
  addEventListener('pointerup', () => { clearTimeout(timer); timer = setTimeout(done, CLICK); }, true); addEventListener('pointercancel', done, true);
  addEventListener('click', e => {
    if (!e.detail) return; const f = finger, b = e.target.closest && e.target.closest('button'), mine = b && root.contains(b); finger = null; done();                            // a press by keyboard has no place
    const why = !f ? 'forgotten' : !f.means ? f.why : !b || f.means.name !== nameOf(b) ? 'other' : f.means.stand !== goes(stand(), f.means.name) ? 'header' : null; last = { n: last.n + 1, why };
    if (!why) { counted = { at: e.timeStamp, x: e.clientX, y: e.clientY }; return; } if (mine) { e.stopImmediatePropagation(); e.preventDefault(); }
    if ((mine || f && root.contains(e.target) && why !== 'beside') && !(f && (f.left || f.note || Math.hypot(e.clientX - f.x, e.clientY - f.y) > FAR))) nobody(e.clientX, e.clientY, why === 'twice' ? 'twice' : why === 'beside' || why === 'other' && !!f && f.near ? 'beside' : 'changed');
  }, true);
  return { controls, picture, get holding() { return holding; }, get last() { return last; }, free: () => holding ? new Promise(r => waits.push(r)) : Promise.resolve(), left() { if (finger) finger.left = true; },                        // the finger carries a child: what follows is no press
    sure: e => !!(finger && finger.means && finger.means.name === nameOf(e)) };
}
