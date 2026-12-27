// The hand: a child is pulled off its hook and let go over a van, or over one of the fields at the bottom. One touch, one correction. It takes the child that was drawn under the finger, or none (sure: scene/aim.js).
// Where the mobile fits the screen nothing scrolls, so every movement pulls; where it is longer, up and down scrolls and sideways pulls.
const FAR = 10;
export function hand({ stage, mobile, may, sure, begin, over, drop, cancel }) {
  let g = null, quiet = false;
  stage.addEventListener('pointerdown', e => { if (e.button || g) return; const el = e.target.closest('button.piece'); g = { id: e.pointerId, x: e.clientX, y: e.clientY, body: el && mobile.body(el), pulls: false }; quiet = false; });
  stage.addEventListener('pointermove', e => {
    if (!g || e.pointerId !== g.id || !g.body) return; const dx = e.clientX - g.x, dy = e.clientY - g.y;
    if (!g.pulls) { if (Math.hypot(dx, dy) < FAR) return; const free = stage.classList.contains('still') || e.pointerType === 'mouse' || Math.abs(dx) > Math.abs(dy) * 1.1; if (!free || !sure(g.body.e) || !may(g.body.to)) { g.body = null; return; } g.pulls = quiet = true; try { stage.setPointerCapture(g.id); } catch { /* the finger is gone already */ } begin(g.body.to); g.body.e.classList.add('pulled'); }
    const r = mobile.room.getBoundingClientRect(), x = e.clientX - r.left, y = e.clientY - r.top; mobile.pull({ body: g.body, x, y: y - (e.pointerType === 'mouse' ? 0 : 34) });      // the piece hangs above the finger, so that the name stays in sight
    g.goal = over(e.clientX, e.clientY, x, y);
  });
  const end = e => { if (!g || e.pointerId !== g.id) return; const w = g; g = null; if (!w.pulls) return; w.body.e.classList.remove('pulled'); mobile.pull(null); if (e.type === 'pointerup' && w.goal) drop(w.body.to, w.goal); else cancel(); };
  stage.addEventListener('pointerup', end); stage.addEventListener('pointercancel', end);
  stage.addEventListener('click', e => { if (quiet && e.detail) { e.stopPropagation(); e.preventDefault(); } quiet = false; }, true);      // only the click that ends a pull is swallowed; a press by keyboard has detail 0
}
