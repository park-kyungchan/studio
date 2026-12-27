// The great mobile: takes the places from layout.js, lets everything hang and come to rest, and gives the painter its bodies and wires.
// Letters and targets are ordinary buttons over the picture, so they stay sharp, upright and reachable without a mouse or without 3D.
//
// When the wall hangs itself anew (vans <-> names), the LETTERS stand in their new place at once, each on a slip of paper, and may be pressed at once.
// Only the metal flies: behind the letters, one leaf after the other in the order of 가나다, and clips itself on. So no name ever moves, crosses another or waits.
import { h } from '../kit/dom.js';
import { CUTS, MOVE } from '../kit/kit.js';
import { nameOf } from './aim.js';

const cut = id => ([...id].reduce((n, c) => (n * 10 + c.charCodeAt(0) - 48) % 9973, 0) * 7) % CUTS.length;      // a child keeps its cut of metal for good, whatever its number looks like
const filled = a => a.flat().filter(x => x != null && x !== false && x !== '');
const ease = u => 1 - (1 - u) ** 3;
// corner radii of one piece: the narrower the room around the letters, the rounder corners have to give way
export const corners = (n, p) => CUTS[n].map(c => c * p.h * Math.max(.4, Math.min(1, (p.w - p.ink) / (p.h * .8))));

export function createMobile({ stage, still, onPiece, onPlate, board, drawn = () => {} }) {      // drawn: after every change of places
  const room = h('div', { class: 'room' }), bodies = new Map(), arms = new Map(), boards = new Map(), falling = [];
  let lying = [], plan = null, painter = null, raf = 0, before = 0, pulled = null, light = 720, first = true, width = 0;
  stage.append(room);
  const moves = () => !still && !first && painter && !painter.flat;

  function use(next) { if (painter) { for (const o of [...bodies.values(), ...arms.values(), ...falling]) painter.drop(o); painter.end(); } painter = next;      // the metal belongs to the picture that ends: the next one cuts its own
     room.prepend(painter.surface); stage.closest('.studio').classList.toggle('flat', painter.flat); for (const B of bodies.values()) land(B); if (plan) painter.size(room.clientWidth, plan.tall); wake(); }
  function land(B) { if (B.fly) { B.fly = null; B.e.classList.remove('landing'); } }
  const gust = by => { if (moves()) [...arms.values()].forEach((A, i) => { A.v += (i % 2 ? by : -by); }); };      // a draught goes through the mobile

  // nothing may stay: a device that was cut off shows no name any more
  function clear() { for (const o of [...bodies.values(), ...arms.values(), ...falling]) { if (o.e) o.e.remove(); if (painter) painter.drop(o); } for (const e of boards.values()) e.remove(); lying = []; bodies.clear(); arms.clear(); boards.clear(); falling.length = 0; pulled = null; if (plan) plan = { ...plan, arms: [], pieces: [], boards: [], beams: [] }; wake(); }

  // ---- bring what stands there in line with the plan
  function show(next, state) {
    const anew = !!plan && plan.names !== next.names, resized = width !== stage.clientWidth, again = !!plan && !anew && !!next.names; width = stage.clientWidth;
    plan = next; light = state.now; room.style.height = plan.tall + 'px'; stage.classList.toggle('still', plan.tall <= stage.clientHeight + 1); if (anew) stage.scrollTop = 0;
    if (painter) painter.size(stage.clientWidth, plan.tall);
    const seen = new Set(), order = [];
    for (const b of plan.boards) { let e = boards.get(b.id); if (!e) { e = h('div', { class: 'board ' + b.id.split(':')[0] }); boards.set(b.id, e); } e.style.cssText = `left:${b.x}px;top:${b.y}px;width:${b.w}px;height:${b.h}px`; const s = board(b.id); if (e.sig !== s.sig) { e.sig = s.sig; e.replaceChildren(...filled(s.kids())); e.classList.toggle('says', !!s.says); } seen.add('board ' + b.id); order.push([b.y - 1, b.x, e]); }
    for (const [id, e] of boards) if (!seen.has('board ' + id)) { e.remove(); boards.delete(id); }

    const armSeen = new Set();
    for (const a of plan.arms) {
      const key = a.id; armSeen.add(key); let A = arms.get(key);
      if (!A) { A = { e: a.bare ? null : h('button', { type: 'button', class: 'plate' }), th: 0, v: 0, y: first || anew ? a.y : a.y - 30, x: a.plate.x }; if (A.e) A.e.addEventListener('click', () => onPlate(A.to)); arms.set(key, A); }
      if (anew || resized || again) { A.y = a.y; A.x = a.plate.x; }                                     // letters never wander across other letters
      A.to = a; if (a.bare) continue;
      const s = state.plate(a); if (A.sig !== s.sig) { A.sig = s.sig; A.e.className = 'plate ' + a.kind + ' ' + a.side + ' ' + s.look; A.e.disabled = !!s.off; A.e.dataset.run = a.run || a.id; A.e.setAttribute('aria-label', s.say); A.e.replaceChildren(...filled(s.kids())); } A.paint = s.paint; A.hollow = s.hollow;
      A.e.setAttribute('aria-pressed', String(!!s.held)); const ph = Math.max(44, a.plate.h + 4), pw = Math.max(44, a.plate.w); A.bw = pw; A.bh = ph; A.e.style.width = pw + 'px'; A.e.style.height = ph + 'px'; A.e.style.setProperty('--pf', Math.round(Math.min(34, a.kind === 'van' && a.plate.h < 50 ? 16 : a.plate.h * (a.stands ? .4 : .5))) + 'px'); A.e.style.setProperty('--ps', Math.round(Math.max(12, Math.min(18, a.plate.h * .27))) + 'px'); order.push([a.y, a.side === 'right' && a.kind !== 'van' ? 1e4 : a.x, A.e, A]);
    }
    // a van whose time has come drives off, to its own side, and takes its children along; anything else that goes just goes
    const drives = new Map(); for (const [k, A] of arms) if (!armSeen.has(k)) { if (A.e) A.e.remove(); arms.delete(k); if (!anew && state.left && state.left(A.to.run) && moves()) { const way = A.to.side === 'right' ? 1 : -1; drives.set(A.to.id, way); falling.push(Object.assign(A, { vx: 60 * way, vy: 0, drives: way, y: A.py, rz: 0, life: 0 })); } else if (painter) painter.drop(A); }

    const now = new Set(), flock = anew && moves() ? [...plan.pieces].sort((a, b) => a.child < b.child ? -1 : 1).map(p => p.key) : [];      // numbers of children follow their names
    for (const p of plan.pieces) {
      now.add(p.key); let B = bodies.get(p.key); const newcomer = !B;
      if (!B) { B = { e: h('button', { type: 'button', class: 'piece' }), x: p.x, y: first || still || anew ? p.y : p.y - 24, yaw: still ? 0 : .6, w: 0, turn: 0, turned: 0, cut: cut(p.child) }; B.e.addEventListener('click', () => onPiece(B.to)); bodies.set(p.key, B); }
      const s = state.piece(p), was = B.to; B.to = p; B.paint = s.paint; B.hollow = p.hollow; B.held = s.held;
      if (flock.length && !(pulled && pulled.body === B)) { B.fly = { x: newcomer ? p.x : B.x, y: newcomer ? -40 : B.y, wait: flock.indexOf(p.key) * MOVE.flock, from: null, spin: 0 }; B.e.classList.add('landing'); } else if (anew || resized) { land(B); if (!moves() || resized) { B.x = p.x; B.y = p.y; } }
      else if (again && was && !(pulled && pulled.body === B) && Math.hypot(was.x - p.x, was.y - p.y) > 3) { if (moves()) { B.fly = { x: B.x, y: B.y, wait: 0, from: null, slides: true }; B.e.classList.add('landing'); } else { land(B); B.x = p.x; B.y = p.y; } }      // the wall of names closes up for an open van: here too the names stand at once and only the metal moves
      if (was && B.flip !== s.flip && !still) B.turned = Math.PI * 2, B.turn = 0; B.flip = s.flip;
      const sig = [p.name, p.tell, p.tag, p.tagKind, p.badge, p.mark, s.paint, p.hollow, p.font, s.held, s.member, s.sending, s.say].join('|');
      if (B.sig !== sig) {
        B.sig = sig; B.e.className = ['piece', 'on-' + s.paint, p.hollow && 'hollow', p.mark && 'is-' + p.mark, s.held && 'held', s.member && 'member', s.sending && 'sending', B.fly && 'landing'].filter(Boolean).join(' '); B.e.dataset.child = p.child; B.e.dataset.name = p.name; B.e.dataset.as = [p.mark, p.badge].filter(Boolean).join('+'); B.e.dataset.way = p.key.split(':')[0].replace('-was', ''); B.e.dataset.tag = p.tag; B.e.setAttribute('aria-label', [p.name + (p.tell ? ' ' + p.tell : ''), p.tag, s.say].filter(Boolean).join(', '));
        B.e.replaceChildren(h('i', { class: 'metal' }), h('span', {}, h('b', {}, p.name), (p.tell || p.tag) && h('small', { class: 'tag ' + p.tagKind }, [p.tell, p.tag].filter(Boolean).join(' '))), p.badge ? h('u', { class: 'badge ' + p.badge }, p.badge === 'came' ? '✓' : '?') : '');
      }
      B.e.dataset.run = p.run || p.arm; B.e.setAttribute('aria-pressed', String(!!s.held));
      B.bw = p.slot; B.bh = Math.max(44, Math.min(p.row, p.h + 14)); for (const [k, v] of Object.entries({ width: B.bw + 'px', height: B.bh + 'px', '--mw': p.w + 'px', '--mh': p.h + 'px', '--f': p.font + 'px', '--tf': p.tagFont + 'px', '--r': corners(B.cut, p).map(r => r.toFixed(1) + 'px').join(' ') })) B.e.style.setProperty(k, v);      /* one by one: the place, which tick() sets, must stay */ order.push([p.top, p.x, B.e, B]);
    }
    for (const [k, B] of bodies) if (!now.has(k)) { bodies.delete(k); B.e.remove(); if (drives.has(B.to.arm)) falling.push(Object.assign(B, { vx: 60 * drives.get(B.to.arm), vy: 0, drives: drives.get(B.to.arm), a: 0, life: 0 })); else if (moves() && state.fell === B.to.child) falling.push(Object.assign(B, { vx: (Math.random() - .5) * 120, vy: -90, a: 0, va: (Math.random() - .5) * 5, life: 0 })); else if (painter) painter.drop(B); }
    // the order in the page is the order of reading, for whoever comes with a keyboard or has it read out
    order.sort((a, b) => a[0] - b[0] || a[1] - b[1]); let at = null; for (const [, , e] of order) { if (at ? at.nextElementSibling !== e : e.parentNode !== room) { const f = document.activeElement === e; if (at) at.after(e); else if (e.parentNode !== room) room.append(e); if (f) e.focus({ preventScroll: true }); } at = e; } lying = order.map(o => o[3]).filter(Boolean); for (const o of lying) o.name = nameOf(o.e);
    if (anew) gust(MOVE.gust); if (first && !still) [...arms.values()].forEach((A, i) => { A.v = i % 2 ? MOVE.gust : -MOVE.gust; }); first = false; if (still || painter && painter.flat) settle(); wake(); if (painter) { cancelAnimationFrame(raf); tick(performance.now()); }      // sizes and places change in the same moment: the names stand there before the finger can come down again
  }
  function settle() { for (const A of arms.values()) { A.y = A.to.y; A.x = A.to.plate.x; } }

  // ---- one frame; when everything hangs still, no more frames are asked for
  function wake() { if (!raf) raf = requestAnimationFrame(tick); }
  function tick(t) {
    raf = 0; if (!plan || !painter) return; const dt = Math.max(0, Math.min(.034, before ? (t - before) / 1000 : .016)), k = still ? 1 : 1 - Math.exp(-dt * MOVE.follow); before = Math.max(before, t); let busy = false;      // a frame may carry an earlier time than the tick that show() made: time never runs backwards, or the arms are thrown about
    const wires = [], near = (o, p, to) => { const d = to - o[p]; if (Math.abs(d) > .3) { o[p] += d * k; busy = true; } else o[p] = to; };
    const curve = (A, w, x) => { const n = (x - w.x0) / Math.max(1, w.x1 - w.x0), a = A.to; return A.y - a.y + w.y - Math.sin(Math.PI * Math.max(0, Math.min(1, n))) * 2.5 + (x - a.pivot) * Math.sin(A.th); };
    for (const A of arms.values()) {
      const a = A.to; near(A, 'y', a.y); near(A, 'x', a.plate.x);
      if (still) A.th = a.tilt; else { A.v += ((a.tilt - A.th) * MOVE.spring - A.v * MOVE.damp) * dt; A.th += A.v * dt; if (Math.abs(A.v) > .002 || Math.abs(a.tilt - A.th) > .0008) busy = true; else { A.th = a.tilt; A.v = 0; } }
      const van = a.kind === 'van'; A.py = A.y - a.y + a.plate.y + (van ? 0 : (a.plate.x - a.pivot) * Math.sin(A.th)); A.rz = van ? A.th : 0;
    }
    for (const A of arms.values()) {
      const a = A.to; if (A.e) { A.left = A.x - A.bw / 2; A.top = A.py - A.bh / 2; A.e.style.transform = `translate(${A.left.toFixed(1)}px,${A.top.toFixed(1)}px)`; }
      if (a.kind === 'van' && !a.stands) wires.push([[A.x, plan.beams[a.beam].y], [A.x, A.py - a.plate.h / 2 + 3]]);
      a.wires.forEach((w, i) => { const pts = []; for (let q = 0; q <= 12; q++) { const x = w.x0 + (w.x1 - w.x0) * q / 12; pts.push([x, curve(A, w, x)]); } wires.push(Object.assign(pts, { w: 1.5 * Math.min(1.6, a.k) })); if (i) wires.push([[w.join, curve(A, a.wires[i - 1], w.join)], [w.join, curve(A, w, w.join)]]); });
      const up = a.cord && arms.get(a.cord.to); if (up) wires.push([[a.cord.x, curve(up, up.to.wires[a.cord.wire], a.cord.x)], [a.cord.x, curve(A, a.wires[0], a.cord.x)]]);
    }
    for (const b of plan.beams) wires.push(Object.assign([[b.x0, b.y + 2], [(b.x0 + b.x1) / 2, b.y - 1], [b.x1, b.y + 2]], { w: 1.6 }));
    for (const B of bodies.values()) {
      const p = B.to, A = arms.get(p.arm), line = A && A.to.wires.reduce((m, w) => Math.abs(w.y - p.wire) < Math.abs(m.y - p.wire) ? w : m), hook = A ? curve(A, line, p.x) : p.wire, drag = pulled && pulled.body === B, ox = B.x, home = p.y + hook - p.wire;
      let lx, ly;                                                          // where the letters stand; the metal is where B.x and B.y are
      if (drag) { land(B); lx = B.x = pulled.x; ly = B.y = pulled.y; busy = true; }
      else if (B.fly) {
        const f = B.fly; f.from ??= t; const u = Math.max(0, Math.min(1, (t - f.from - f.wait) / MOVE.flight)), e = ease(u), bow = Math.sin(Math.PI * e) * Math.min(60, Math.abs(home - f.y) * .3) * (f.slides ? 0 : B.cut % 2 ? 1 : -1);
        B.x = f.x + (p.x - f.x) * e + bow; B.y = f.y + (home - f.y) * e; f.spin = f.slides ? 0 : (1 - e) * Math.PI * 2; lx = p.x; ly = home; busy = true; if (u >= 1) { land(B); if (!f.slides) B.w += (B.cut % 2 ? 1 : -1) * 2.4; }
      } else { near(B, 'x', p.x); near(B, 'y', home); lx = B.x; ly = B.y; }
      if (!still && !B.fly) { B.w += (-B.yaw * MOVE.twist - B.w * MOVE.twistDamp + (B.x - ox) * 2.2 + (A ? A.v * 5 : 0)) * dt; B.yaw += B.w * dt; if (Math.abs(B.w) > .012 || Math.abs(B.yaw) > .012) busy = true; else B.yaw = B.w = 0; if (B.turned - B.turn > .02) { B.turn += (B.turned - B.turn) * k * .7; busy = true; } else B.turn = B.turned = 0; }
      B.lift = drag ? 60 : B.held ? 22 : 0; B.left = lx - B.bw / 2; B.top = ly - B.bh / 2; B.e.style.transform = `translate(${B.left.toFixed(1)}px,${B.top.toFixed(1)}px)`; if (!drag) wires.push([[p.x, hook], [lx, ly - p.h / 2 + 1]]);
    }
    for (let i = falling.length; i--;) { const f = falling[i]; if (f.drives) f.vx += f.drives * MOVE.drive * dt; else { f.vy += MOVE.fall * dt; f.a += f.va * dt; } f.x += f.vx * dt; f.y += f.vy * dt; if ((f.life += dt) > (f.drives ? 1.5 : 1)) { falling.splice(i, 1); painter.drop(f); } else busy = true; }
    painter.draw({ bodies: [...bodies.values()], plates: [...arms.values()].filter(A => !A.to.bare), falling, wires, light, dt }); drawn(); if (busy) wake(); else before = 0;
  }
  return {
    show, use, wake, clear, room, gust, get plan() { return plan; },
    body: e => [...bodies.values()].find(b => b.e === e), pull(p) { pulled = p; wake(); },
    // where every name and plate stands, cut off at the edge of the stage, in the order in which they lie on each other
    boxes(s) { const x = s.left, y = s.top - stage.scrollTop; return lying.map(o => [o.name, x + o.left, Math.max(s.top, y + o.top), x + o.left + o.bw, Math.min(s.bottom, y + o.top + o.bh)]).filter(b => b[4] > b[2]); },
    // the run under a point of the room, for a child that is carried there
    runAt(x, y) { const a = plan.arms.find(a => !a.bare && (a.kind === 'van' ? Math.abs(x - a.plate.x) < a.w / 2 : x >= a.x && x <= a.x + a.w) && y >= a.y && y <= a.y + a.h); return a && a.kind !== 'noway' ? a : null; },
    mark(id) { for (const A of arms.values()) if (A.e) A.e.classList.toggle('target', !!id && A.to.id === id); },
    reveal(child, way = 'home') { const p = plan.pieces.find(p => p.key === way + ':' + child); if (p) this.scrollTo(p.top, p.row); }, scrollTo(top, h = 60) { const s = stage.scrollTop, v = stage.clientHeight; if (top < s + 4 || top + h > s + v - 4) stage.scrollTo({ top: Math.max(0, top - Math.max(8, (v - h) / 2)), behavior: still ? 'auto' : 'smooth' }); },
  };
}
