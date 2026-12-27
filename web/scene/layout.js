// What hangs where. A pure function: the day and the size of the room -> places. It draws nothing and can be tested without a browser.
//
// Two walls, one set of pieces:
//   the wall of vans   every child hangs ONCE, from the van that brings it home. Van 1 hangs at the left, van 2 at the right, so the arms balance each
//                      other as in a real mobile, and the side says which van it is. The arms share the height there is: what has left falls away, the rest grows.
//   the wall of names  (view.names) the same children in the order of 가나다, for a mother who gives a name; the vans stand on the road below, as targets.
//
// Result: { arms[], pieces[], boards[], beams[], tall, row, names }
//   arm    { id, kind, run, side, stands, x, y, w, h, plate{x,y,w,h}, wires[{x0,x1,y,gaps,join}], cord{to,wire,x}, pivot, tilt, bare, sign }     kind: van (parked) | run | self | noway | row
//   piece  { key, child, arm, run, by, x, y, w, h, hang, font, tagFont, mark, tag, tagKind, badge }  x,y = middle of the metal; mark: null | out | added | other | absent
//   board  { id, x, y, w, h }                                                              plain words: beam label, caption, draft band, the letter a group of names begins with
//   cord   the wire by which an arm hangs from the arm above. It always runs through a gap between two pieces: no wire crosses a letter (test/kit.test.mjs)
import { SIZE, TYPE } from '../kit/kit.js';

const wide = s => [...s].reduce((n, c) => n + (c > 'ᄀ' ? .94 : c === ' ' ? .26 : c === '·' ? .3 : .6), 0);      // width of words in em
export const sideOf = r => r.van === 2 ? 'right' : 'left';

export function layout(day, view) {
  if (view.names) return hangUp(day, { ...view, absent: true });
  // Who does not come today hangs at the very end when there is room; when there is none, one press on "not today" shows them.
  const all = hangUp(day, { ...view, absent: true }); if (view.pc || all.fits || !day.absent().length) return all;
  const without = hangUp(day, { ...view, absent: false }); return without.fits ? without : all;
}

function hangUp(day, view) {
  const { width, height, pc, came, words } = view, out = { arms: [], pieces: [], boards: [], beams: [], tall: height, row: SIZE.row, names: !!view.names };
  const board = (id, x, y, w, h) => out.boards.push({ id, x, y, w, h });

  // ---- who hangs on an arm, in which state
  const tagOf = k => ({ tag: k.receive.unknown && !day.loud ? words.quietCall : words.receiver(k.receive), tagKind: k.receive.unknown && !day.loud ? 'plain' : k.receive.unknown || day.isUncalled(k.child) ? 'ask' : k.receive.alone ? 'alone' : 'call' });
  const soon = new Map(day.ready().map(r => [r.run, r]));                 // from ten minutes before departure: who changed after they got ready, with the minute
  function hung(run) {
    const d = day.difference(run), near = soon.get(run), home = day.run(run).way === 'home';
    const kids = day.list(run).map(e => { const k = day.kid(e.child), mark = d.first ? null : d.added.some(a => a.child === e.child) ? 'added' : d.other.some(a => a.child === e.child) ? 'other' : null; const late = near && near.is.find(x => x.child === e.child).late; return item(e.child, home ? 'home' : 'to', { mark, ...(home ? tagOf(k) : seen(e.child)), ...(late != null ? { mark: 'added', tag: words.readyLate.added + ' ' + words.short(late), tagKind: 'ask', badge: null } : {}) }); });
    if (near) near.out.forEach(e => kids.push({ ...item(e.child, run + '-was', {}), mark: 'out', badge: null, tag: words.readyLate.out + ' ' + words.short(e.late), tagKind: 'out' }));
    if (!d.first && day.phase(run) !== 'over') d.out.filter(e => !near || !near.out.some(x => x.child === e.child)).forEach(e => kids.push({ ...item(e.child, run + '-was', {}), mark: 'out', badge: null, tag: words.marks.out, tagKind: 'out' }));     // by name on its hook until the driver has the new list
    return kids;
  }
  const seen = id => { const p = day.presence(id), k = day.kid(id); return p === 'came' ? { tag: words.came(k.came), tagKind: 'came' } : p === 'not_known' && (came || day.arrivals) ? { tag: words.notKnown, tagKind: 'ask' } : p === 'on_the_way' && (came || day.arrivals) ? { tag: words.due, tagKind: 'plain' } : { tag: '', tagKind: 'plain' }; };
  const item = (child, way, more) => { const k = day.kid(child), p = day.presence(child); return { key: way + ':' + child, child, name: k.name, tell: k.tell || '', badge: way === 'home' && day.arrivals ? (p === 'came' ? 'came' : p === 'not_known' ? 'ask' : null) : null, mark: null, ...more }; };
  const fetchedTag = k => ({ tag: words.receiver(k.receive) + ' ' + words.fetched, tagKind: 'call' });
  const selfKids = way => [...day.self(way).map(id => { const k = day.kid(id); return way === 'to' ? item(id, 'to', seen(id)) : item(id, 'home', k.home.fetched ? fetchedTag(k) : tagOf(k)); }),
    ...(way === 'home' && view.absent ? day.absent().map(id => item(id, 'home', { mark: 'absent', tag: words.marks.absent, tagKind: 'out', badge: null })) : [])];

  // ---- one group of arms in one column; the height of a row is the largest that fits
  const inkOf = (k, f, tf) => Math.max(wide(k.name) * f, wide((k.tell ? k.tell + ' ' : '') + k.tag) * tf);
  const widthOf = (k, f, tf) => Math.max(46, wide(k.name) * f + 13, wide((k.tell ? k.tell + ' ' : '') + k.tag) * tf + (k.tagKind === 'call' ? 14 : 7));
  function lines(kids, room, f, tf, later = room) {                       // later: the room of the second line on, where no van stands in the way
    const rows = [[]]; let sum = 0;
    kids.forEach(k => { const w = widthOf(k, f, tf); if (rows.at(-1).length && sum + w > (rows.length > 1 ? later : room)) { rows.push([]); sum = 0; } rows.at(-1).push({ ...k, w, ink: inkOf(k, f, tf) }); sum += w; });
    return rows;
  }
  const fonts = (row, most = TYPE.nameMost) => { const f = Math.round(Math.min(most, Math.max(TYPE.name, row * .33))); return [f, Math.round(Math.min(16, Math.max(TYPE.tag, f * .72)))]; };
  const metal = row => Math.min(row - 8, 44 + (row - 44) * .42);           // how high a piece is in a row
  const place = (p, x, slot, top, row, j) => { const ph = metal(row), drop = (row - ph - 6) * (j % 2 ? .82 : .5); return { ...p, x, y: top + 6 + Math.max(0, drop) + ph / 2, w: Math.min(slot - 5, p.w + row * .34), h: ph, slot, row, top, wire: top + 4 }; };
  function column(groups, x, w, top, room) {
    const pw = row => Math.min(84, SIZE.plate + (row - SIZE.row) * .5); let row = SIZE.rowMost, set;
    for (; ; row -= 1) { const [f, tf] = fonts(row); set = groups.map(g => lines(g.kids, w - pw(row) - 14, f, tf, g.kind === 'self' ? w - 8 : undefined)); if (row <= SIZE.row || set.reduce((n, l) => n + l.length, 0) * row <= room) break; }
    const [f, tf] = fonts(row); let y = top, above = null;
    groups.forEach((g, gi) => { above = hang(g, set[gi], { x, y, w, row, f, tf, plate: pw(row), above, roomy: pc }); y += set[gi].length * row; });
    out.row = Math.min(row, out.row === SIZE.row ? row : out.row); return y;
  }
  function hang(g, rows, { x, y, w, row, f, tf, plate, above = null, k = 1, roomy = false }) {
    const side = g.run && g.kind === 'run' ? sideOf(day.run(g.run)) : 'left', right = side === 'right', high = Math.min(metal(row) + 2, row - 9), px = right ? x + w - 4 - plate / 2 : x + 4 + plate / 2;
    const from0 = right ? x + 4 : x + 4 + plate + 6, to = right ? x + w - 4 - plate - 6 : x + w - 4, link = right ? to + 3 : from0 - 3;      // link: the gap between the van and its first child
    const arm = { id: g.id, kind: g.kind, run: g.run || null, side, x, y, w, h: rows.length * row, plate: { x: px, y: y + 6 + high / 2, w: plate, h: high }, wires: [], tilt: 0, cord: null, pivot: link, link, k }, mine = [];
    rows.forEach((line, i) => {
      const from = i && g.kind === 'self' ? x + 4 : from0, sum = line.reduce((n, p) => n + p.w, 0), grow = Math.min(Math.max(0, to - from - sum) / Math.max(1, line.length), row * (roomy ? 1.1 : .42)), ly = y + i * row, under = i && g.kind === 'self', gaps = under ? [] : [link], up = i ? arm.wires[i - 1].gaps : null, join = up ? (up.length ? up : [link]).reduce((a, b) => Math.abs(b - link) < Math.abs(a - link) ? b : a) : px;      // join: where this line hangs from the line above
      let at = right ? to - sum - grow * line.length : from;
      const set = line.map((p, j) => { const slot = p.w + grow, q = place({ ...p, arm: g.id, run: g.run || g.id, font: f, tagFont: tf, hollow: g.hollow || ['out', 'absent'].includes(p.mark) }, at + slot / 2, slot, ly, row, j); at += slot; if (j < line.length - 1) gaps.push(at); return q; });
      const ends = [...set.map(p => p.x), join], bar = { join, x0: Math.min(...ends), x1: Math.max(...ends), y: ly + 4, gaps }; if (!set.length) right ? bar.x0 = to - 20 : bar.x1 = from + 20;
      arm.wires.push(bar); mine.push(...set);
    });
    if (above) {                                                           // hang it from the arm above, through the gap nearest to where it balances
      const bar = arm.wires[0], from = above.wires.at(-1), n = rows[0].length, middle = (px * 2 + mine.slice(0, n).reduce((s, p) => s + p.x, 0)) / (n + 2), far = c => Math.abs(c - middle) + 2 * Math.max(0, bar.x0 - c, c - bar.x1);
      const c = (from.gaps.length ? from.gaps : [above.link]).reduce((a, b) => far(b) < far(a) ? b : a); arm.cord = { to: above.id, wire: above.wires.length - 1, x: c }; arm.pivot = c; bar.x0 = Math.min(bar.x0, c); bar.x1 = Math.max(bar.x1, c);
    }
    if (g.run && day.phase(g.run) !== 'over' && day.differs(g.run) && !day.difference(g.run).first) {       // the driver has another list: the side that lost a child rises, the side that got one sinks
      const lost = mine.find(p => p.mark === 'out'), got = mine.find(p => p.mark), at = lost || got, way = !at ? 1 : (at.x > arm.pivot ? 1 : -1) * (lost ? -1 : 1);
      arm.tilt = way * Math.min(row * .085, 10) / Math.max(120, ...arm.wires.flatMap(b => [arm.pivot - b.x0, b.x1 - arm.pivot]));      // never so far that a name comes under the wheels of the van above it
    }
    out.arms.push(arm); out.pieces.push(...mine); return arm;
  }
  const runGroup = run => ({ id: run, kind: 'run', run, kids: hung(run), hollow: day.runState(run) === 'draft' });

  // ---- vans side by side: the ones that bring children hang from the beam on top; in the wall of names all of them stand on the road below the names
  function park(id, vans, top, { per, high, label, stands = false }) {
    const w = Math.min(96, (width - label - 4) / per), shelves = Math.ceil(vans.length / per); board(id, 0, top, label, shelves * high);
    for (let s = 0; s < shelves; s++) {
      const row = vans.slice(s * per, (s + 1) * per), y = top + s * high, beam = out.beams.push({ x0: label + 2 + w / 2 - 14, x1: label + 2 + (row.length - .5) * w + 14, y: stands ? y + high - 1 : y + 4 }) - 1;
      row.forEach((run, i) => { const r = day.run(run); out.arms.push({ id: run, kind: 'van', run: r ? run : null, sign: !r, side: r ? sideOf(r) : 'left', x: label + 2 + i * w, y, w, h: high, plate: stands ? { x: label + 2 + (i + .5) * w, y: y + high / 2 - 1, w: Math.min(74, w - 3), h: high - 10 } : { x: label + 2 + (i + .5) * w, y: y + high - 24, w: Math.min(64, w - 3), h: high - 14 }, wires: [], beam, stands, tilt: r && day.differs(run) && !day.difference(run).first ? .13 : 0, cord: null, pivot: 0, k: 1 }); });
    }
    return top + shelves * high;
  }

  // ---- the wall of names
  if (view.names) {
    const way = (day.run(view.names) || { way: 'home' }).way, label = pc ? 58 : 42;
    const high = pc ? SIZE.shelfWide : SIZE.shelf, homes = [...day.live('home'), 'self-home'], perHome = pc ? 13 : 6, road = (day.live('to').length ? high : 0) + Math.ceil(homes.length / perHome) * high + 4, top = 2, most = pc ? SIZE.rowNames : SIZE.rowMost, big = pc ? TYPE.nameWide : TYPE.nameMost;
    const today = new Set(day.order), comes = k => today.has(k.child);       // who does not come on this weekday stands on the wall too, and asks for nothing
    const tag = k => { const ride = k[way], r = ride.run && day.run(ride.run); return k.absent ? { mark: 'absent', tag: words.marks.out, tagKind: 'out', badge: null } : { by: r ? r.run : null, tagKind: ride.none && comes(k) ? 'ask' : 'plain', tag: r ? words.homeBy(r) : ride.none ? comes(k) ? words.noWay : words.notToday : way === 'to' ? words.selfPlate.to[0] : ride.fetched ? words.fetched : words.receiver(k.receive) }; };
    const kids = (view.names === 'absent' ? day.order : day.everybody).filter(id => !day.leftFor(id) || way === 'to')      /* to put on a van: also who is not expected today */
      .map(id => { const k = day.kid(id); return item(id, 'home', { ...tag(k), run: k.absent ? 'absent' : k.home.run || (k.home.none ? comes(k) ? 'noway' : 'noday' : 'self-home') }); }).sort((a, b) => words.inOrder(a.name + a.tell, b.name + b.tell));
    const letter = SIZE.initial, flow = row => { const [f, tf] = fonts(row, big), rows = [[]]; let sum = 0, last = ''; for (const k of kids) { const i = words.initial(k.name), w = widthOf(k, f, tf), need = w + (i !== last ? letter : 0); if (rows.at(-1).length && sum + need > width - 8) { rows.push([]); sum = 0; } rows.at(-1).push({ ...k, w, ink: inkOf(k, f, tf), letter: i !== last ? i : null, font: f, tagFont: tf }); sum += need; last = i; } return rows; };
    let row = most, rows; do rows = flow(row); while (rows.length * row > height - top - road && --row >= SIZE.row); row = Math.max(row, SIZE.row); rows = flow(row);
    let above = null; rows.forEach((line, i) => {
      const y = top + i * row, sum = line.reduce((n, p) => n + p.w + (p.letter ? letter : 0), 0), grow = Math.min((width - 8 - sum) / line.length, row * .5), gaps = []; let at = (width - sum - grow * line.length) / 2;
      const set = line.map((p, j) => { if (j) gaps.push(at); const from = at; if (p.letter) at += letter; const slot = p.w + grow, q = place({ ...p, arm: 'row' + i, hollow: p.mark === 'absent' || (p.by && day.runState(p.by) === 'draft') }, at + slot / 2, slot, y, row, j); if (p.letter) board('initial:' + p.letter, from + 1, q.y - q.h / 2, letter, q.h); at += slot; return q; });
      const bar = { x0: Math.min(...set.map(p => p.x)), x1: Math.max(...set.map(p => p.x)), y: y + 4, gaps }, arm = { id: 'row' + i, kind: 'row', bare: true, run: null, side: 'left', x: 0, y, w: width, h: row, plate: { x: width / 2, y, w: 0, h: 0 }, wires: [bar], tilt: 0, cord: null, pivot: width / 2, k: 1 };
      if (above) { const g = above.wires[0].gaps, c = g.length ? g.reduce((a, b) => Math.abs(b - width / 2 - (i % 2 ? 60 : -60)) < Math.abs(a - width / 2 - (i % 2 ? 60 : -60)) ? b : a) : above.wires[0].x0; arm.cord = { to: above.id, wire: 0, x: c }; arm.pivot = c; bar.x0 = Math.min(bar.x0, c); bar.x1 = Math.max(bar.x1, c); }
      out.arms.push(arm); out.pieces.push(...set); above = arm;
    });
    out.row = row; out.tall = Math.max(height, top + rows.length * row + road); let y = out.tall - road + 2;
    if (day.live('to').length) y = park('beam-to', day.live('to'), y, { per: pc ? 13 : Math.max(5, day.live('to').length), high, label, stands: true }); park('beam-home', homes, y, { per: perHome, high, label, stands: true });
    out.fits = out.tall <= height + 1; return out;
  }

  let top = 0;
  if (day.draft && !came && !pc) { board('draft', 0, top, width, 56); top += 58; }

  const lost = day.noWay().map(id => item(id, 'home', { tag: '', tagKind: 'ask', mark: null })), live = day.live('home'), homeRuns = [...live.filter(r => soon.has(r)), ...live.filter(r => !soon.has(r))];      // who gets ready now hangs first, as small as the rest
  const home = [...(lost.length ? [{ id: 'noway', kind: 'noway', kids: lost }] : []), ...homeRuns.map(runGroup), ...(selfKids('home').length ? [{ id: 'self-home', kind: 'self', kids: selfKids('home') }] : [])];
  const fetch = [...day.runs('to').map(runGroup), ...(selfKids('to').length ? [{ id: 'self-to', kind: 'self', kids: selfKids('to') }] : [])];

  if (pc) {
    const left = Math.round(width * .455), band = day.draft ? 58 : 0; if (band) board('draft', 0, top, left, 56);      // the band hangs over the shorter column, so that the long one keeps its last line
    board('caption-to', 0, top + band, left, SIZE.caption + 6); board('caption-home', left + 14, top, width - left - 14, SIZE.caption + 6); top += SIZE.caption + 9;
    out.tall = Math.max(column(fetch, 0, left, top + band, height - top - band - 4), column(home, left + 14, width - left - 14, top, height - top - 4)) + 4;
  } else if (came) {
    board('caption-to', 0, top, width, SIZE.caption + 4); top += SIZE.caption + 6; out.tall = column(fetch, 0, width, top, height - top - 3) + 3;
  } else {
    const vans = day.live('to'); if (vans.length) top = park('beam-to', vans, top, { per: vans.length > 7 ? Math.ceil(vans.length / 2) : Math.max(5, vans.length), high: SIZE.beam, label: 42 });
    board('caption-home', 0, top, width, SIZE.caption); top += SIZE.caption; out.tall = column(home, 0, width, top, height - top - 2) + 2;
  }
  out.tall = Math.max(out.tall, height); out.fits = out.tall <= height + 1;
  return out;
}
