// The screen of the lists of one day: one great mobile. Every run is a van on a wire, every child a piece of metal that hangs from it.
// Solid = the chat says it. Paper = the chat does not say it yet. A bare hook = does not ride. A van that hangs crooked = its text in the chat is wrong.
// Every press goes through ACTS (below) and, if it changes the day, through press(): read what is kept, act, save, read back, and only then draw.
import * as L from './list.js';

const page = document.getElementById('page');
const store = { getItem: k => localStorage.getItem(k), setItem: (k, v) => localStorage.setItem(k, v), keys: () => Object.keys(localStorage) };
const today = () => L.dateOf(new Date());
// dock: what the thumb holds, { is: 'kid' | 'to' | 'place' | 'run' | 'add' | 'edit' | 'gone', ... }; view: 'day' | 'start' | 'other' | 'paste'; old: the day to start from; picked: what of that day holds again
const ui = { view: 'day', dock: null, say: null, look: '', old: null, picked: [] };
let day = L.empty(today()), broken = false, tilts = new Map();

// ---- the words
const DAYS = '일월화수목금토'.split('').map(d => d + '요일');
const short = date => +date.slice(5, 7) + '/' + +date.slice(8) + ' ' + DAYS[L.weekday(date)];
const ago = date => { const n = Math.round((new Date(today() + 'T12:00') - new Date(date + 'T12:00')) / 864e5); return n === 1 ? '어제' : n % 7 ? n + '일 전' : n / 7 + '주 전'; };
const SAYS = { new: '아직 안 보냄', same: '보냄', changed: '채팅과 달라요', none: '오늘 안 가요' };
const MOVED = '다른 창에서 바뀌었어요. 화면을 보고 다시 눌러 주세요', UNSAVED = '저장이 안 됐어요. 이번에는 채팅에서 고쳐 주세요', NOT = '지금은 할 수 없어요. 화면을 다시 봐 주세요';

// ---- making elements
function h(tag, props = {}, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) if (v != null && v !== false) { if (k === 'value') e.value = v; else if (k.startsWith('--')) e.style.setProperty(k, v); else e.setAttribute(k, v === true ? '' : v); }
  e.append(...kids.flat(9).filter(x => x != null && x !== false)); return e;
}
// data-do names the act, data-a what it is about
const button = (act, about, look, ...kids) => h('button', { type: 'button', 'data-do': act, 'data-a': about == null ? null : JSON.stringify(about), class: look }, ...kids);
const main = (act, about, ...kids) => button(act, about, 'main', ...kids);
const input = (id, value, label, hint) => h('input', { id, value, 'aria-label': label, placeholder: hint, maxlength: 90, autocomplete: 'off', enterkeyhint: 'done' });

// ---- the mobile
const COLOUR = { 1: 'one', 2: 'two', 3: 'three' }, colour = run => COLOUR[L.van(run.head)] ?? 'ink';
const bracket = text => text.slice(text.startsWith(L.front(text)) ? L.front(text).length : 0).trim().replace(/^[(（]([^()（）]*)[)）]$/, '$1');
function piece(run, id, sent, of = day) {
  const kid = of.kids[id], away = kid.state === 'on' && L.holder(of, id), gone = away ? away !== run : kid.state !== 'on';
  const look = 'bit cut' + id % 5 + (gone ? ' gone' : sent?.kids.some(k => k[0] === id && k[1] === kid.text) ? '' : ' paper') + (ui.dock?.id === id ? ' held' : '');
  return button('kid', id, look, h('b', {}, L.front(kid.text)), h('small', {}, away && gone ? '→ ' + away.head : gone ? '안 타요' : bracket(kid.text)));
}
const slot = (run, before) => button('here', { run: run.id, before }, 'slot', '여기');
function hang(run, of = day) {
  const sent = of.sent[run.id], is = L.status(of, run), placing = ui.dock?.is === 'place', shown = run.kids.filter(id => of.kids[id].state !== 'lost' && !(run.off && of.kids[id].state === 'on'));
  sent?.kids.forEach(([id], i) => { if (!run.kids.includes(id) && of.kids[id]?.state === 'on') { const at = i ? shown.indexOf(sent.kids[i - 1][0]) + 1 : 0; shown.splice(at, 0, id); } });         // moved to another van, and the chat still says it here
  const rides = id => of.kids[id].state === 'on' && L.holder(of, id) === run, at = shown.findIndex(id => !rides(id) || !sent?.kids.some(k => k[0] === id)), left = at < shown.length / 2;
  const tilt = is !== 'changed' ? 0 : at >= 0 && left === rides(shown[at]) ? -2.6 : 2.6;             // whoever left makes that side lighter, whoever came makes it heavier
  return h('li', { class: 'run ' + colour(run) + ' ' + is + (run.off ? ' off' : '') + (ui.dock?.is === 'run' && ui.dock.run === run.id ? ' held' : ''), 'data-run': run.id, '--tilt': tilt + 'deg', 'data-tilt': tilt },
    button('run', run.id, 'van', h('b', {}, run.head), h('span', {}, SAYS[run.off ? 'none' : is])),
    h('div', { class: 'arm' }, placing ? [shown.filter(id => rides(id) && id !== ui.dock.id).map(id => [slot(run, id), piece(run, id, sent)]), slot(run, null)] : shown.map(id => piece(run, id, sent, of))));
}

// ---- the thumb: a line that says what is going on, and what can be pressed now
const kidName = id => (ui.dock?.some?.length ? ui.dock.some.join(' ') : L.front(day.kids[id].text));
const runs = () => L.sorted(day).filter(r => !r.off);
const late = ids => { const m = Math.min(...ids.map(id => day.runs.find(r => r.id === id)).filter(Boolean).map(r => L.minutesTo(r, new Date())).filter(m => m != null && m >= 0)); return m < 20 ? '출발까지 ' + m + '분이에요. 전화도 해 주세요' : null; };
const DOCK = {
  kid({ id, some }) {
    const kid = day.kids[id], run = L.holder(day, id), parts = L.words(kid.text), is = run.off && kid.state === 'on' ? 'lost' : kid.state;
    return [h('h2', {}, kid.text), h('p', {}, is === 'off' ? '오늘 안 타요' : is === 'lost' ? '지금 어느 차에도 없어요' : run.head),
      is === 'on' && parts.length > 1 && h('div', { class: 'who', role: 'group', 'aria-label': '누구예요?' }, button('some', null, some ? '' : 'on', '모두'), parts.map(w => button('some', w, some?.includes(w) ? 'on' : '', w))),
      h('div', {}, is === 'off' ? !run.off && main('on', id, '다시 타요') : main('off', id, parts.length > 1 ? (some ? kidName(id) : '모두') + ' 오늘 안 타요' : '오늘 안 타요'), is === 'lost' && !run.off && button('on', id, 'main', run.head + '에 타요')),
      h('div', {}, runs().length > (run.off ? 0 : 1) && button('to', id, '', '다른 차로'), is === 'on' && run.kids.length > 1 && button('order', id, '', '순서'), is === 'on' && button('edit', { id }, '', '고치기'), is === 'off' && L.leaves(day, id) && button('leaves', id, '', '앞으로도 안 타요'), button('close', null, '', '닫기'))];
  },
  to: ({ id }) => [h('h2', {}, kidName(id) + ', 어느 차에 타요?'), h('div', { class: 'grid' }, runs().filter(r => r !== L.holder(day, id)).map(r => button('place', r.id, 'go ' + colour(r), r.head))), h('div', {}, button('close', null, '', '닫기'))],
  place: ({ id, text, run }) => [h('h2', {}, (id ? kidName(id) : L.front(text)) + ', 어느 자리에 넣을까요?'), h('p', {}, '내리는 순서대로 ‘여기’를 눌러 주세요'), h('div', {}, button('here', { run, before: null }, 'main', '맨 뒤에'), button('close', null, '', '닫기'))],
  run({ run: id, at }) {
    const run = day.runs.find(r => r.id === id), was = L.minutes(run.head), now = at ?? was;
    if (run.off) return [h('h2', {}, run.head), h('p', {}, '오늘 안 가요'), h('div', {}, main('stop', { id, off: false }, '다시 가요'), button('close', null, '', '닫기'))];
    return [was == null ? h('h2', {}, run.head) : h('div', { class: 'clock' }, button('later', -5, '', '−5분'), h('h2', {}, L.retimed(run.head, now)), button('later', 5, '', '+5분')),
      now !== was ? h('div', {}, main('retime', { id, at: now }, '이 시각으로 바꾸기'), button('close', null, '', '닫기')) : [h('div', {}, main('add', id, '아이 넣기'), !day.copied && button('copy', [id], 'main', '이 차 글 복사')), h('div', {}, button('stop', { id, off: true }, '', '오늘 안 가요'), button('edit', { run: id }, '', '고치기'), button('close', null, '', '닫기'))]];
  },
  add: () => [h('h2', {}, day.runs.find(r => r.id === ui.dock.run).head + '에 누가 타요?'), input('line', ui.dock.line ?? '', '탈 아이', '이름(내리는 곳, 받는 분)'), h('div', { id: 'known' }), h('div', {}, main('add2', null, '넣기'), button('close', null, '', '닫기'))],
  edit: ({ id, run, line }) => [h('h2', {}, '글자 고치기'), input('line', line ?? (id ? day.kids[id].text : day.runs.find(r => r.id === run).head), '고칠 글', ''), h('div', {}, main('edit2', null, '이렇게 고치기'), button('close', null, '', '닫기'))],
  gone: ({ id, line }) => { const w = L.missing(day.kids[id].text, line).join(' '); return [h('h2', {}, '‘' + w + '’ 이름이 빠져요'), h('p', {}, '글자만 고친 건가요, 다른 아이인가요?'), h('div', {}, main('edit3', false, '글자만 고쳤어요'), button('edit3', true, 'main', '다른 아이예요'))]; },
};
function dock() {
  const { changed, ids } = L.toSend(day), back = L.undoable(day), c = day.copied;
  if (ui.dock) return DOCK[ui.dock.is](ui.dock);
  if (c) return [h('h2', {}, '채팅에 보내셨어요?'), h('pre', {}, c.text), h('div', {}, main('told', true, '보냈어요'), button('told', false, '', '아직이요'))];
  const said = !ids.length ? '채팅과 똑같아요' : changed ? (ids.length > 1 ? '차 ' + ids.length + '대가' : day.runs.find(r => r.id === ids[0]).head + ',') + ' 채팅과 달라요' : '아직 안 보낸 차가 ' + ids.length + '대예요';
  return [h('h2', { class: changed ? 'loud' : '' }, said), h('div', {}, ids.length > 0 && main('copy', ids, changed ? '바뀐 글 복사' : '안 보낸 글 복사'), day.before && button('untold', null, '', '‘보냈어요’ 취소'),
    back && h('button', { type: 'button', 'data-do': 'undo', class: 'undo', 'aria-label': back + ' 되돌리기' }, h('b', {}, '되돌리기'), h('small', {}, back)))];
}
// the times of the day in the ceiling: a press goes to the vans of that time, yellow is a time with a crooked van
const clock = m => (Math.floor(m / 60) % 12 || 12) + ':' + String(m % 60).padStart(2, '0');
const rail = () => h('nav', { 'aria-label': '시각' }, [...new Set(L.sorted(day).map(r => L.minutes(r.head)))].map(m => { const at = L.sorted(day).filter(r => L.minutes(r.head) === m); return button('jump', at[0].id, at.some(r => L.status(day, r) === 'changed') ? 'loud' : '', m == null ? '?' : clock(m)); }));
const wallOf = (...inside) => { const now = new Date(), e = h('div', { class: 'wall' }, inside); e.style.setProperty('--sun', Math.max(-8, Math.min(12, (now.getHours() - 14) * 3 + now.getMinutes() / 20)) + 'px'); return e; };
const jump = id => { const wall = page.querySelector('.wall'); wall.scrollTop = page.querySelector('[data-run="' + id + '"]').offsetTop; };
function drawDay() {
  const placing = ui.dock?.is === 'place', lost = L.lost(day), scrolled = page.querySelector('.wall')?.scrollTop, now = new Date();
  const wall = wallOf(h('ol', {}, L.sorted(day).filter(r => !placing || r.id === ui.dock.run).map(r => hang(r))), !placing && button('view', 'paste', 'wide', '+ 차 글 붙여 넣기'), !placing && day.from && h('p', { class: 'from' }, short(day.from) + ' 명단에서 시작했어요'));
  page.className = 'day' + (placing ? ' placing' : '');
  page.replaceChildren(h('header', {}, h('h1', {}, short(day.date).slice(0, -2)), !placing && rail()), wall,
    lost.length > 0 && !placing ? h('section', { class: 'floor' }, h('p', {}, '어느 차에도 없어요. 눌러서 정해 주세요'), h('div', {}, lost.map(id => button('kid', id, 'fell cut' + id % 5 + (ui.dock?.id === id ? ' held' : ''), L.front(day.kids[id].text))))) : '',
    h('footer', {}, ui.say && h('p', { role: 'status', class: ui.look }, ui.say), dock()));
  if (scrolled == null) { const next = L.sorted(day).find(r => (L.minutesTo(r, now) ?? 0) > -10); if (next) jump(next.id); } else wall.scrollTop = scrolled;
  page.querySelector('.bit.held, .run.held')?.scrollIntoView({ block: 'nearest' });
  swing(); known();
}
// a van that has just gone out of balance, or found it again, swings until it hangs still
function swing() {
  const calm = matchMedia('(prefers-reduced-motion: reduce)').matches, seen = new Map();
  for (const e of page.querySelectorAll('.run')) {
    const from = tilts.get(e.dataset.run) ?? +e.dataset.tilt, to = +e.dataset.tilt; seen.set(e.dataset.run, to); if (from === to || calm) continue;
    e.animate([from, to + (to - from) * .55, to - (to - from) * .3, to + (to - from) * .12, to].map(t => ({ '--tilt': t + 'deg' })), { duration: 900, easing: 'ease-in-out' });
  }
  tilts = seen;
}
const all = () => new Set(L.earlier(store, day.date + '~').flatMap(d => Object.values(L.load(store, d).day?.kids ?? {}).map(k => k.text)));
function known() {                                                            // lines she wrote on any day, so that no address is typed twice
  const box = page.querySelector('#known'), typed = page.querySelector('#line')?.value.trim(); if (!box) return;
  const on = new Set(runs().flatMap(r => r.kids).filter(id => day.kids[id].state === 'on').map(id => day.kids[id].text));
  box.replaceChildren(...(typed ? [...all()].filter(t => t.startsWith(typed) && t !== typed && !on.has(t)).slice(0, 3) : []).map(t => button('fill', t, '', t)));
}

// ---- before the day: from which lists it starts, and the box for her texts
const head = (word, ...more) => h('header', {}, h('h1', {}, word), more);
const foot = (...rows) => h('footer', {}, ui.say && h('p', { role: 'status', class: ui.look }, ui.say), rows.map(r => h('div', {}, r)));
const lines = () => broken && h('p', { class: 'bad' }, '오늘 기록이 있는데 읽을 수 없어요. 새로 시작해도 그 기록은 지우지 않아요.');
const pick = o => { const on = ui.picked.includes(o.key), b = button('pick', o.key, 'pick', h('b', {}, o.name ?? o.head), h('span', {}, (o.name ? o.head + ' · ' : '') + o.say), h('i', {}, on ? '✓ 오늘도' : '그날만')); b.setAttribute('aria-pressed', on); return b; };
function drawStart() {                                                        // the lists of the day she starts from hang there already, on paper
  const old = L.load(store, ui.old).day, only = L.onlyThen(old), as = L.start(L.empty(today()), old, ui.picked), scrolled = page.querySelector('.wall')?.scrollTop ?? 0;
  page.className = 'start';
  page.replaceChildren(head('오늘은 ' + short(today())), wallOf(lines(),
    only.length > 0 && h('section', {}, h('h2', {}, short(old.date) + '에만 바꾼 것이에요'), h('p', {}, '오늘도 그러면 눌러 주세요'), only.map(pick)), h('ol', { inert: true }, L.sorted(as).map(r => hang(r, as)))),
  foot(main('start', null, h('b', {}, short(old.date) + ' 명단으로 시작'), h('small', {}, ago(old.date) + ' · 차 ' + old.base.length + '대')), [button('view', 'other', '', '다른 날 명단'), button('view', 'paste', '', '글 붙여 넣기')]));
  page.querySelector('.wall').scrollTop = scrolled;
}
function drawOther() {
  page.className = 'start';
  page.replaceChildren(head('어느 날 명단으로 할까요?'), h('div', { class: 'form' }, L.earlier(store, today()).slice(0, 40).map(d => { const got = L.load(store, d).day; return got ? got.base.length > 0 && button('old', d, 'wide', short(d) + ' · ' + ago(d)) : h('p', { class: 'bad' }, short(d) + ' 기록은 읽을 수 없어요'); })), foot(button('view', 'day', '', '돌아가기')));
}
const typed = () => page.querySelector('#text')?.value ?? '', draft = t => { try { localStorage.setItem(L.DRAFT, t); } catch { /* only a help */ } }, drafted = () => { try { return localStorage.getItem(L.DRAFT) ?? ''; } catch { return ''; } };
function drawPaste() {
  page.className = 'start';
    const name = DAYS[L.weekday(today())], first = !day.runs.length && !ui.old, others = first && L.earlier(store, today()).some(d => L.load(store, d).day?.base.length);
  page.replaceChildren(head(first ? '오늘은 ' + short(today()) : '채팅 글 넣기'), h('div', { class: 'form' }, lines(), h('label', {}, h('b', {}, first ? name + ' 차마다 마지막에 보낸 글을 채팅에서 복사해 넣어 주세요' : '채팅에서 복사한 글을 넣어 주세요'), h('small', {}, '여러 차를 한꺼번에 넣어도 돼요.' + (first ? ' 다음 ' + name + '에는 이 명단에서 시작해요.' : '')),
    h('textarea', { id: 'text', rows: 7, value: drafted(), placeholder: '4시30분 1호차\n누리(101동엄마)\n다솔(태권도)', autocomplete: 'off', spellcheck: 'false' })), h('div', { id: 'read' }), h('ol')), foot([main('paste', null, '이대로 걸기'), others && button('view', 'other', '', '다른 날 명단'), !first && button('view', 'day', '', '돌아가기')]));
  drawRead();
}
function drawRead() {
  const { runs, stray } = L.parse(typed()), b = page.querySelector('[data-do="paste"]'); b.disabled = !runs.length; b.textContent = stray.length && runs.length ? '노란 줄은 빼고 걸기' : '이대로 걸기';
  page.querySelector('#read').replaceChildren(...[
    stray.length > 0 && h('p', { class: 'warn' }, h('b', {}, '어느 차인지 모르는 줄이에요. 위에 ‘4시30분 1호차’처럼 적어 주세요'), stray.map(s => h('span', {}, s))),
  ].filter(Boolean));
  const as = L.paste(L.empty(today()), runs); page.querySelector('.form ol').inert = true; page.querySelector('.form ol').replaceChildren(...(as ? L.sorted(as).map(r => hang(r, as)) : []));
}
const VIEW = { day: drawDay, start: drawStart, other: drawOther, paste: drawPaste };
function draw() { if (['day', 'start'].includes(ui.view)) ui.view = day.runs.length ? 'day' : ui.old ? 'start' : 'paste'; VIEW[ui.view](); }

// ---- what is kept rules, not what is shown
const say = (text, look = '') => Object.assign(ui, { say: text ?? null, look });
function read() {                                                             // -> true when the screen shows already what is kept
  const was = JSON.stringify(day), got = L.load(store, today()), shown = day.date === today(); broken = !!got.broken;
  if (shown && !got.day && day.runs.length) return true;                      // wiped or shut in the middle of the day: the screen is the last copy, and saving says whether it works
  day = got.day ?? L.empty(today()); const still = JSON.stringify(day) === was;
  if (!still) { ui.dock = null; tilts = new Map(); } if (!shown) Object.assign(ui, { view: 'day', old: null, picked: [] });
  if (!day.runs.length && !ui.old) ui.old = L.earlier(store, today()).find(d => L.weekday(d) === L.weekday(today()) && L.load(store, d).day?.base.length) ?? null;
  return still;
}
function press(make, then) {
  if (!read()) { say(MOVED, 'warn'); draw(); return false; }
  const next = make(day); if (!next) { say(NOT, 'warn'); draw(); return false; }
  if (broken) try { localStorage.setItem(L.BROKEN + Date.now(), localStorage.getItem(L.KEY + today())); } catch { /* a shut store: save() says so */ }
  if (!L.save(store, next)) { say(UNSAVED, 'bad'); navigator.vibrate?.([200, 100, 200]); draw(); return false; }
  day = next; broken = false; ui.dock = null; say(); then?.(); draw(); return true;
}
const hold = dock => { ui.dock = dock; say(); draw(); };

// ---- everything that can be pressed
const ACTS = {
  kid: id => hold(ui.dock?.id === id && ui.dock.is === 'kid' ? null : { is: 'kid', id }), run: run => hold(ui.dock?.run === run && ui.dock.is === 'run' ? null : { is: 'run', run }), close: () => hold(null),
  some: w => hold({ ...ui.dock, some: w == null ? undefined : [w] }),
  off: id => { const e = page.querySelector('.bit.held'), box = e?.getBoundingClientRect(), some = ui.dock.some; if (press(d => L.off(d, id, some)) && box) fall(e, box); },
  on: id => press(d => L.on(d, id)), leaves: id => press(d => L.leaves(d, id)),
  to: () => hold({ ...ui.dock, is: 'to' }), order: id => hold({ ...ui.dock, is: 'place', run: L.holder(day, id).id }), place: run => hold({ ...ui.dock, is: 'place', run }),
  here: ({ run, before }) => { const { id, text, some } = ui.dock; press(d => id ? L.move(d, id, run, before, some) : L.add(d, run, text, before)); },
  later: by => { const run = day.runs.find(r => r.id === ui.dock.run); hold({ ...ui.dock, at: (ui.dock.at ?? L.minutes(run.head)) + by }); },
  retime: ({ id, at }) => press(d => L.head(d, id, L.retimed(d.runs.find(r => r.id === id).head, at))),
  stop: ({ id, off }) => press(d => L.stop(d, id, off)),
  add: run => { hold({ is: 'add', run }); page.querySelector('#line').focus(); }, fill: t => { page.querySelector('#line').value = t; ACTS.add2(); },
  add2: () => { const text = page.querySelector('#line').value.trim(); if (text) hold({ is: 'place', run: ui.dock.run, text }); },
  edit: on => { hold({ is: 'edit', ...on }); page.querySelector('#line').focus(); },
  edit2: () => { const line = page.querySelector('#line').value.trim(), { id, run } = ui.dock; if (!line) return; if (run) return L.isHead(line) ? press(d => L.head(d, run, line)) : (ui.dock.line = line, say('‘4시30분 1호차’처럼 적어 주세요', 'warn'), draw()); if (line === day.kids[id].text) return hold(null); if (L.missing(day.kids[id].text, line).length) hold({ is: 'gone', id, line }); else press(d => L.edit(d, id, line)); },
  edit3: away => { const { id, line } = ui.dock; press(d => L.edit(d, id, line, away)); },
  undo: () => press(L.undo),
  copy: async ids => { if (!press(d => L.copied(d, ids, new Date()), () => say(late(ids), 'warn'))) return; const { text } = day.copied; try { await navigator.clipboard.writeText(text); } catch { byHand(text); } },
  told: yes => press(d => L.told(d, yes)), untold: () => press(L.untold),
  view: v => { ui.view = v; ui.dock = null; say(); draw(); }, old: d => { ui.old = d; ui.picked = []; ACTS.view('day'); }, jump,
  pick: key => { ui.picked = ui.picked.includes(key) ? ui.picked.filter(k => k !== key) : [...ui.picked, key]; say(); draw(); },
  start: () => press(d => { const old = L.load(store, ui.old).day; return old && L.start(d, old, ui.picked); }, () => { ui.view = 'day'; tidyUp(); }),
  paste: () => press(d => L.paste(d, L.parse(typed()).runs), () => { ui.view = 'day'; draft(''); tidyUp(); }),
};
function fall(e, box) {
  if (matchMedia('(prefers-reduced-motion: reduce)').matches) return;
  const ghost = h('div', { class: 'falls ' + e.closest('.run').className, 'aria-hidden': 'true' }, e.cloneNode(true)); Object.assign(ghost.style, { left: box.left + 'px', top: box.top + 'px', width: box.width + 'px' }); document.body.append(ghost);
  ghost.animate([{ transform: 'none' }, { transform: 'translateY(-8px) rotate(4deg)', offset: .2 }, { transform: 'translateY(' + (innerHeight - box.top) + 'px) rotate(50deg)' }], { duration: 620, easing: 'cubic-bezier(.5,0,.9,.6)' }).onfinish = () => ghost.remove();
}
function tidyUp() {                                                           // the steps back of earlier days are not needed any more; and the phone is asked not to clear the lists
  navigator.storage?.persist?.(); for (const d of L.earlier(store, today()).slice(0, 7)) { const old = L.load(store, d).day; if (old?.past.length) L.save(store, { ...old, past: [] }); }
}
function byHand(text) {
  const box = h('dialog', {}, h('b', {}, '글을 길게 눌러 복사하세요'), h('textarea', { readonly: true, rows: 10, value: text }), h('form', { method: 'dialog' }, h('button', {}, '닫기')));
  box.addEventListener('close', () => box.remove()); document.body.append(box); box.showModal(); box.querySelector('textarea').select();
}
// A thumb that taps twice never presses what the first tap has put under it. The steps of the clock may be pressed fast
let last = null;
page.addEventListener('click', e => {
  const b = e.target.closest('[data-do]'); if (!b || b.disabled) return; const tap = { at: e.timeStamp, x: e.clientX, y: e.clientY };
  if (last && b.dataset.do !== 'later' && tap.at - last.at < 450 && Math.hypot(tap.x - last.x, tap.y - last.y) < 30) return;
  last = tap; ACTS[b.dataset.do](b.dataset.a == null ? undefined : JSON.parse(b.dataset.a));
});
page.addEventListener('input', e => { if (e.target.id === 'text') { draft(typed()); drawRead(); } else if (e.target.id === 'line') { ui.dock.line = e.target.value; known(); } });
page.addEventListener('keydown', e => { if (e.key === 'Enter' && e.target.id === 'line' && !e.isComposing) { e.preventDefault(); page.querySelector('footer .main').click(); } });
const look = () => { if (!read()) { if (ui.view !== 'paste') ui.view = 'day'; say(); draw(); } };
addEventListener('storage', e => { if (e.key == null || e.key === L.KEY + today()) look(); });
document.addEventListener('visibilitychange', () => { if (document.visibilityState === 'visible') look(); });
read(); draw();
if ('serviceWorker' in navigator) navigator.serviceWorker.register('sw.js').catch(() => { /* without it the page needs signal to open */ });
