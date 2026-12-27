// The painter in 3D: cut and painted sheet metal on wires, in front of a wall on which the afternoon light wanders. Drawn only when something moves.
import { COLOR, DAYLIGHT, PAINTS, SIZE } from '../kit/kit.js';
import { corners } from './mobile.js';

const SLOW = 100;                                                          // ms for one picture: from here on the names under a finger change slower than she presses
const FAR = 1400, WALL = -34, FRONT = 8, BEHIND = -20;                      // distance of the eye; where the wall stands; where the metal hangs; where it flies when the wall hangs itself anew

export function metalPainter(T, paint, lost, tooSlow = null) {      // tooSlow(ms): this device needs that long for a picture, also with the coarsest one
  const surface = document.createElement('canvas'); surface.className = 'surface'; surface.setAttribute('aria-hidden', 'true');
  const R = new T.WebGLRenderer({ canvas: surface, antialias: true, powerPreference: 'low-power' }); surface.addEventListener('webglcontextlost', e => { e.preventDefault(); lost(); });
  let ratio = Math.min(devicePixelRatio || 1, 2), slow = 0, pace = [], ended = false, W = 1, H = 1; R.setPixelRatio(ratio); R.shadowMap.enabled = true; R.shadowMap.type = T.PCFShadowMap; R.toneMapping = T.NoToneMapping;
  const scene = new T.Scene(), eye = new T.PerspectiveCamera(40, 1, 100, 3000); eye.position.z = FAR;
  const pm = new T.PMREMGenerator(R), air = new T.RoomEnvironment(); scene.environment = pm.fromScene(air, .04).texture; scene.environmentIntensity = .07; pm.dispose();
  const sun = new T.DirectionalLight(0xffffff, 2.05), sky = new T.HemisphereLight(0xffffff, 0xd6cfc4, 1.12); sun.castShadow = true; sun.shadow.mapSize.set(2048, 2048); sun.shadow.radius = 4; sun.shadow.bias = -.0006; sun.shadow.intensity = .46; scene.add(sun, sun.target, sky);
  const wall = new T.Mesh(new T.PlaneGeometry(1, 1), new T.MeshStandardMaterial({ roughness: 1, envMapIntensity: 0 })); wall.position.z = WALL; wall.receiveShadow = true; scene.add(wall);

  const skin = hex => new T.MeshStandardMaterial({ color: hex, roughness: .82, metalness: 0 }), skins = { soot: skin(COLOR.soot), paper: skin(COLOR.paper), warn: skin(COLOR.warn), ink: skin(COLOR.ink) };
  function repaint(p) { for (const v of [1, 2]) (skins['van' + v] ||= skin('#fff')).color.set(PAINTS[p[v]].hex); } repaint(paint);

  // ---- the cuts
  const shapes = new Map(), box = (q, w, h, r) => {                          // edges swell a little, as a hand cuts them
    const [a, b, c, d] = r.map(n => Math.min(n, w / 2 - 1, h - 3)), x = w / 2, y = h / 2, s = Math.min(1.6, h * .03);
    q.moveTo(-x + a, y); q.quadraticCurveTo(0, y + s, x - b, y); q.quadraticCurveTo(x, y, x, y - b); q.lineTo(x, -y + c); q.quadraticCurveTo(x, -y, x - c, -y); q.quadraticCurveTo(0, -y - s, -x + d, -y); q.quadraticCurveTo(-x, -y, -x, -y + d); q.lineTo(-x, y - a); q.quadraticCurveTo(-x, y, -x + a, y); return q;
  };
  const vanOutline = (q, w, h) => { const x = w / 2, y = h / 2, low = -y + h * .04, nose = Math.min(w * .2, h * .22); q.moveTo(-x + 3, low); q.lineTo(-x, low + 4); q.lineTo(-x, h * .02); q.quadraticCurveTo(-x + nose * .3, y * .9, -x + nose, y); q.lineTo(x - 6, y); q.quadraticCurveTo(x, y, x, y - 6); q.lineTo(x, low + 3); q.quadraticCurveTo(x, low, x - 3, low); q.closePath(); return q; };
  function shape(kind, w, h, hollow, thick, r = [12, 12, 12, 12]) {
    const key = [kind, r.map(Math.round), Math.round(w), Math.round(h), hollow, thick].join('|'); if (shapes.has(key)) return shapes.get(key);
    const draw = (q, w, h) => kind === 'van' ? vanOutline(q, w, h) : box(q, w, h, r), q = draw(new T.Shape(), w, h); if (hollow) q.holes.push(draw(new T.Path(), w - 5, h - 5));
    const g = new T.ExtrudeGeometry(q, { depth: hollow ? 3 : thick, bevelEnabled: true, bevelThickness: hollow ? .6 : 1.5, bevelSize: hollow ? .4 : 1.3, bevelOffset: hollow ? 0 : -1.3, bevelSegments: 2, curveSegments: 9 }); shapes.set(key, g); return g;
  }
  const wheel = new T.CylinderGeometry(1, 1, 1, 20); wheel.rotateX(Math.PI / 2);

  // ---- wires: one mesh of thin ribbons, rebuilt while something moves
  const MAX = 1600, spots = new Float32Array(MAX * 12), index = []; for (let i = 0; i < MAX; i++) index.push(i * 4, i * 4 + 1, i * 4 + 2, i * 4 + 2, i * 4 + 1, i * 4 + 3);
  const net = new T.BufferGeometry(), at = new T.BufferAttribute(spots, 3); net.setAttribute('position', at); net.setIndex(index); const wire = new T.Mesh(net, new T.MeshBasicMaterial({ color: COLOR.ink, side: T.DoubleSide })); wire.frustumCulled = false; wire.castShadow = true; scene.add(wire);
  // ---- the light of a window on the wall
  const glow = new T.MeshBasicMaterial({ color: 0xffffff, transparent: true, opacity: .4, depthWrite: false, side: T.DoubleSide }), panes = [0, 1, 2, 3, 4, 5].map(() => { const m = new T.Mesh(new T.BufferGeometry(), glow); m.geometry.setAttribute('position', new T.BufferAttribute(new Float32Array(12), 3)); m.geometry.setIndex([0, 1, 2, 2, 1, 3]); m.frustumCulled = false; scene.add(m); return m; });

  const deep = (x, y, z) => [(x - W / 2) * (FAR - z) / FAR, -(y - H / 2) * (FAR - z) / FAR, z];      // a point of the page -> the point in space that the eye sees there
  const ribbon = (to, n, a, b, w, z) => { const p = deep(a[0], a[1], z), q = deep(b[0], b[1], z), dx = q[0] - p[0], dy = q[1] - p[1], l = Math.hypot(dx, dy) || 1, nx = -dy / l * w, ny = dx / l * w; to.set([p[0] + nx, p[1] + ny, z, p[0] - nx, p[1] - ny, z, q[0] + nx, q[1] + ny, z, q[0] - nx, q[1] - ny, z], n * 12); };
  function mesh(o, geometry, material) { if (!o.mesh) { o.mesh = new T.Mesh(geometry, material); o.mesh.castShadow = true; scene.add(o.mesh); } if (o.mesh.geometry !== geometry) o.mesh.geometry = geometry; if (o.mesh.material !== material) o.mesh.material = material; return o.mesh; }
  const c1 = new T.Color(), c2 = new T.Color();
  function daylight(m) { let i = 1; while (i < DAYLIGHT.length - 1 && m > DAYLIGHT[i][0]) i++; const [a, b] = [DAYLIGHT[i - 1], DAYLIGHT[i]], u = Math.max(0, Math.min(1, (m - a[0]) / (b[0] - a[0]))); wall.material.color.set(a[1]).lerp(c2.set(b[1]), u); sun.color.set(a[2]).lerp(c2.set(b[2]), u); glow.color.copy(c1.set('#ffffff')).lerp(c2.set(b[2]), u * .7); }

  // how long a picture really takes on this device, from its beginning to the next one: the middle of twelve, or of fewer when they already took a second and a half
  function paced(ms) {
    pace.push(ms); if (pace.length < 12 && !(pace.length >= 4 && pace.reduce((a, b) => a + b) > 1500)) return; const mid = pace.sort((a, b) => a - b)[pace.length >> 1]; pace = [];
    if (mid <= SLOW) return; if (ratio > 1) { ratio = 1; R.setPixelRatio(ratio); R.setSize(W, H, false); return; } ended = true; tooSlow(mid);
  }
  return {
    flat: false, surface, repaint,
    size(w, h) { if (w === W && h === H) return; W = w; H = h; R.setSize(W, H, false); surface.style.height = H + 'px'; eye.fov = 2 * Math.atan(H / 2 / FAR) * 180 / Math.PI; eye.aspect = W / H; eye.updateProjectionMatrix(); wall.scale.set(W * 1.5, H * 1.5, 1); const c = sun.shadow.camera, r = Math.max(W, H) / 2 + 60; c.left = -r; c.right = r; c.top = r; c.bottom = -r; c.near = 200; c.far = 2200; c.updateProjectionMatrix(); for (const g of shapes.values()) g.dispose(); shapes.clear(); },
    draw(s) {
      const began = performance.now();
      if (s.dt > .033 && ++slow > 10 && ratio > 1) { ratio = Math.max(1, ratio - .5); slow = 0; R.setPixelRatio(ratio); R.setSize(W, H, false); }
      const u = Math.max(0, Math.min(1, (s.light - 750) / 375)); daylight(s.light); sun.position.set(150 - u * 800, 430 - u * 60, 1200);
      const x0 = W * (.02 + u * .42), w = Math.min(190, W * .26), hh = Math.min(170, H * .2), lean = .16 + u * .5; panes.forEach((p, i) => { const q = p.geometry.attributes.position, X = (i % 2) * (w + 13), Y = (i / 2 | 0) * (hh + 13) + H * .1, put = (px, py, n) => { const v = deep(x0 + px - py * lean + H * .3 * lean, py + px * .14, WALL); q.setXYZ(n, v[0], v[1], WALL + 1); }; put(X, Y, 0); put(X + w, Y, 1); put(X, Y + hh, 2); put(X + w, Y + hh, 3); q.needsUpdate = true; });

      for (const b of s.bodies) {
        const p = b.to, m = mesh(b, shape('leaf', p.w, p.h, b.hollow, SIZE.thick, corners(b.cut, p)), skins[b.hollow ? (b.paint === 'paper' ? 'ink' : b.paint) : b.paint]), v = deep(b.x, b.y, b.fly ? BEHIND : FRONT + b.lift);
        m.position.set(...v); m.rotation.set(-.05, b.fly ? b.fly.spin : Math.max(-.55, Math.min(.55, b.yaw)) + (b.cut % 3 - 1) * .05 + b.turn, 0);
      }
      for (const a of s.plates) {
        const p = a.to.plate, kind = a.to.kind === 'self' || a.to.kind === 'noway' || a.to.sign ? 'sign' : 'van', m = mesh(a, shape(kind, p.w, p.h, a.hollow, SIZE.thick + 2), skins[a.hollow && a.paint === 'paper' ? 'ink' : a.paint]), v = deep(a.x, a.py, FRONT + 4);
        m.position.set(...v); m.rotation.set(0, 0, -(a.rz || 0)); m.scale.x = a.to.side === 'right' && kind === 'van' ? -1 : 1; if (kind !== 'van') continue;      // each van looks to the side to which it will drive off
        if (!a.wheels) { a.wheels = [0, 1].map(() => { const o = new T.Mesh(wheel, skins.ink); o.castShadow = true; m.add(o); return o; }); } a.wheels.forEach((o, i) => { const r = Math.min(9, p.h * .125); o.scale.set(r, r, 9); o.position.set((i ? .3 : -.3) * p.w, -p.h / 2 + p.h * .02, 6); });
      }
      for (const f of s.falling) { if (!f.mesh) continue; const v = deep(f.x, f.y, f.drives ? FRONT - 16 : FRONT + 40); f.mesh.position.set(...v); if (f.drives) f.mesh.rotation.set(0, 0, 0); else f.mesh.rotation.set(f.a * .4, f.a, f.a); }
      let n = 0; for (const l of s.wires) for (let i = 1; i < l.length && n < MAX; i++) ribbon(spots, n++, l[i - 1], l[i], l.w || 1, FRONT + 2); net.setDrawRange(0, n * 6); at.needsUpdate = true;
      R.render(scene, eye); if (tooSlow) { const t0 = performance.now(); requestAnimationFrame(() => { if (!ended && !document.hidden) paced(performance.now() - t0 + spent); }); const spent = t0 - began; }
    },
    drop(o) { if (o.mesh) { scene.remove(o.mesh); o.mesh = null; o.wheels = null; } },
    end() { ended = true; surface.remove(); R.dispose(); },
  };
}
