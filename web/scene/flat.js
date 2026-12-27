// The painter without 3D: when the phone cannot draw it, or she switches it off. The metal is drawn by kit.css, only the wires are drawn here.
export function flatPainter() {
  const NS = 'http://www.w3.org/2000/svg', surface = document.createElementNS(NS, 'svg'), wire = document.createElementNS(NS, 'path');
  surface.setAttribute('class', 'surface'); surface.setAttribute('aria-hidden', 'true'); wire.setAttribute('class', 'wire'); surface.append(wire);
  const path = l => 'M' + l.map(p => p.map(n => n.toFixed(1)).join(' ')).join('L');
  return { flat: true, surface, size(w, h) { surface.setAttribute('viewBox', `0 0 ${w} ${h}`); surface.style.height = h + 'px'; }, draw(s) { wire.setAttribute('d', s.wires.map(path).join('')); }, drop() {}, repaint() {}, end() { surface.remove(); } };
}
