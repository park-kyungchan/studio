// The screen of one run: a van from above, a pavement on either side, one lane for every child. Where the name stands is where the child is.
// Every press goes through ACTS (below) and, if it changes the run, through press(): read what is kept, add, save, read back, and only then draw.
import { KEY, add, begin, fold, hm, load, parseList, readLine, save, textOf, tidy, undoable, when } from './run.js';

const DRAFT = KEY + '-draft', BROKEN = KEY + '-broken', AGAIN = 600;        // AGAIN: ms in which a second tap is the same tap
const page = document.getElementById('page');
const store = { getItem: k => localStorage.getItem(k), setItem: (k, v) => localStorage.setItem(k, v), removeItem: k => localStorage.removeItem(k) };       // asked anew each time: in a browser that shuts it, even naming localStorage throws
const ui = { view: 'run', card: null, say: null, bad: false, warn: false, ready: false };  // card: the id of a child, or 'add'
let run = null, broken = false;

// ---- the words
const WHY = {
  empty: '이름이 없어요', several: '한 줄에 한 명씩 적어 주세요', long: '이름이 너무 길어요', same: '같은 이름이 또 있어요. ‘하람 2학년’처럼 구별해 주세요',
  none: '아이들 이름을 붙여 넣어 주세요', wrong: '빨간 줄을 고쳐 주세요',
};
const DONE = { in: '탔어요', out: '인계했어요', absent: '안 타요', end: '운행을 끝냈어요' }, BACK = { in: '태우기', out: '인계', absent: '‘안 타요’', end: '운행 끝' };
const nameOf = e => e.kind === 'end' ? '' : fold(run).kids.find(k => k.id === e.id).name + ' ';
const names = kids => kids.map(k => k.name).join(', ');

// ---- making elements
function h(tag, props = {}, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) if (v != null && v !== false) { if (k === 'do') Object.assign(e.dataset, { do: v }); else if (k === 'value') e.value = v; else e.setAttribute(k, v === true ? '' : v); }
  e.append(...kids.flat().filter(x => x != null && x !== false)); return e;
}
const button = (act, id, look, ...kids) => h('button', { type: 'button', do: act, class: look, 'data-id': id }, ...kids);

// ---- the run
// The second line of a child's tile: what she has to know there. Until the handover that is her own note, afterwards the time. The whole of it stands below when the child is pressed.
// There is always a second line, so that no lane grows with a press and no other child moves.
const small = k => k.state === 'absent' ? '안 타요' : k.state === 'out' ? '✓ ' + when(k.since, run) : k.note || (k.since ? when(k.since, run) : STATE.waiting);
const tile = k => button('look', k.id, 'child ' + k.state + ([...k.name].length > 5 ? ' long' : '') + (ui.card === k.id ? ' held' : ''), h('span', {}, k.name), h('small', {}, small(k)));
const goes = (act, k, word) => { const b = button(act, k.id, 'goes', word); b.setAttribute('aria-label', k.name + ' ' + word); return b; };
const lane = k => h('li', { class: 'at-' + k.state },
  h('div', {}, (k.state === 'waiting' || k.state === 'absent') && tile(k)),
  h('div', {}, k.state === 'waiting' ? goes('in', k, '태우기') : k.state === 'in' ? tile(k) : h('span', { class: 'seat' })),
  h('div', {}, k.state === 'in' ? goes('out', k, '인계하기') : k.state === 'out' && tile(k)));

function tail(all) {
  if (all.ended) return h('section', { class: 'tail' }, h('p', {}, '차가 비었어요. 끝난 시각 ' + when(all.ended, run)), button('fresh', null, 'wide', '새 운행 적기'));
  const open = all.waiting.length + all.in.length;
  return h('section', { class: 'tail' },
    open > 0 && h('p', {}, h('b', {}, '아직 끝낼 수 없어요'), all.in.length > 0 && h('span', {}, '차 안: ' + names(all.in)), all.waiting.length > 0 && h('span', {}, '기다려요: ' + names(all.waiting))),
    !open && all.absent.length > 0 && h('p', { class: 'check' }, h('b', {}, '정말 안 탄 아이들인가요?'), h('span', {}, names(all.absent))),
    h('button', { type: 'button', do: 'end', class: 'wide', disabled: open > 0 }, '뒷자리까지 봤어요 · 운행 끝'));
}
function dock(all) {
  const kid = all.kids.find(k => k.id === ui.card), last = undoable(run), back = e => button('undo', e.n, 'main', '↶ ' + nameOf(e) + BACK[e.kind] + ' 되돌리기');
  if (ui.card === 'add') return [h('input', { id: 'more', 'aria-label': '더 탈 아이 이름', placeholder: '이름 (메모)', maxlength: 90, autocomplete: 'off', enterkeyhint: 'done' }), button('more', null, 'main', '넣기'), button('close', null, '', '닫기')];
  if (kid) { const e = undoable(run, kid.id); return [kid.state === 'waiting' && !all.ended && button('absent', kid.id, 'main', '오늘 안 타요'), e && back(e), button('close', null, '', '닫기')]; }
  return [last ? back(last) : run.events.length ? h('button', { type: 'button', class: 'main', disabled: true }, '되돌릴 것이 없어요') : button('cancel', null, 'main', '↶ 출발 되돌리기'), button('copy', null, '', '글 복사')];
}
const STATE = { waiting: '기다려요', in: '차 안', out: '인계했어요', absent: '안 타요' };
function told(all) {                                                          // the line above the buttons: a fault, an answer, the child that is held, or the last press
  if (ui.say) return ui.say;
  const kid = all.kids.find(k => k.id === ui.card), last = undoable(run);
  if (ui.card === 'add') return '더 탈 아이를 적어 주세요';
  if (kid) return [kid.name, kid.note, STATE[kid.state] + (kid.since ? ' ' + when(kid.since, run) : '')].filter(Boolean).join(' · ');
  return last ? when(last.at, run) + ' ' + nameOf(last) + DONE[last.kind] : '아이가 타면 차 안의 ‘태우기’를 누르세요';
}
const count = (word, n, look) => h('span', { class: look }, word + ' ', h('b', {}, n));
function drawRun() {
  const all = fold(run), scrolled = page.querySelector('.road')?.scrollTop ?? 0, road = h('div', { class: 'road' },
    h('ol', {}, all.kids.map(lane), !all.ended && h('li', { class: 'last' }, h('div', {}, button('adding', null, 'goes', '+ 아이')), h('div', {}, h('span', { class: 'bench' }, '뒷자리')), h('div'))),
    h('div', { class: 'rear' }), tail(all));
  road.style.setProperty('--lanes', all.kids.length + 1);
  page.className = all.ended ? 'run over' : 'run';
  page.replaceChildren(
    h('header', {}, h('h1', {}, h('span', {}, run.head), h('b', {}, all.ended ? '운행 끝' : '모두 ' + all.kids.length + '명')),
      h('div', { class: 'sums' }, h('div', {}, count('기다려요', all.waiting.length, all.waiting.length ? 'some' : ''), count('안 타요', all.absent.length, 'less')), h('div', { class: 'nose' }, count('차 안', all.in.length)), h('div', {}, count('인계', all.out.length)))),
    road, h('nav', { 'aria-label': '화면 밖의 아이들', hidden: true }), h('footer', {}, h('p', { role: 'status', class: ui.bad ? 'bad' : ui.warn ? 'warn' : '' }, told(all)), h('div', {}, dock(all))));
  road.scrollTop = scrolled; road.addEventListener('scroll', drawAway, { passive: true }); drawAway();
}
// A van too full for the screen: whoever stands outside it is named in a strip above the thumb, in the colour of the state, those still open first.
function drawAway() {
  const strip = page.querySelector('nav'), road = page.querySelector('.road'), low = page.querySelector('footer').getBoundingClientRect().top, lanes = [...page.querySelectorAll('.child')], top = road.getBoundingClientRect().top;
  strip.hidden = lanes.at(-1).getBoundingClientRect().bottom + road.scrollTop <= low; if (strip.hidden) return;
  const end = road.getBoundingClientRect().bottom, ids = lanes.filter(e => { const b = e.getBoundingClientRect(); return b.top < top - 12 || b.bottom > end + 12; }).map(e => +e.dataset.id), all = fold(run);
  if (strip.dataset.ids === ids.join()) return; strip.dataset.ids = ids.join();
  strip.replaceChildren(...[...all.in, ...all.waiting, ...all.absent, ...all.out].filter(k => ids.includes(k.id)).map(k => button('show', k.id, k.state, k.name)));
}
addEventListener('resize', () => { if (page.querySelector('nav')) drawAway(); });

// ---- before the run
const draft = () => { try { return JSON.parse(store.getItem(DRAFT)) ?? {}; } catch { return {}; } };
const keepDraft = d => { try { if (d) store.setItem(DRAFT, JSON.stringify(d)); else store.removeItem(DRAFT); } catch { /* only a comfort: the fields still stand on the screen */ } };
const typed = () => ({ head: page.querySelector('#head').value, text: page.querySelector('#text').value, count: page.querySelector('#count').value });
const field = (id, word, hint, e) => h('label', { for: id }, h('b', {}, word), hint && h('small', {}, hint), e);
function drawRead() {                                                         // the pasted lines as they were read, while she types; how many there are is for her to count
  const { kids, wrong } = parseList(typed().text);
  page.querySelector('#read').replaceChildren(...wrong.map(w => h('li', { class: 'wrong' }, h('b', {}, w.line), ' ' + WHY[w.why])), ...kids.map(k => h('li', {}, k.name, k.note && h('small', {}, k.note))));
}
function drawStart() {
  const d = draft(); page.className = 'start';
  page.replaceChildren(
    h('header', {}, h('h1', {}, h('span', {}, '오늘 누가 타요?'), run && button('kept', null, '', '끝난 운행 보기'))),
    h('div', { class: 'form' },
      broken && h('p', { class: 'bad' }, '이 전화기에 있던 운행 기록을 읽을 수 없어요. 운행 중이라면 채팅 명단으로 확인하세요.'),
      field('head', '어느 차예요?', null, h('input', { id: 'head', value: d.head, placeholder: '15:50 2호차 하원', maxlength: 60, autocomplete: 'off' })),
      field('text', '아이들', '채팅에서 복사해 붙여 넣으세요. 한 줄에 한 명', h('textarea', { id: 'text', value: d.text, rows: 5, placeholder: '누리\n다솔 (피아노)\n가온', autocomplete: 'off', spellcheck: 'false' })),
      h('ul', { id: 'read', 'aria-label': '이렇게 읽었어요' }),
      field('count', '모두 몇 명이에요?', '이 화면 말고, 채팅에서 세어 주세요', h('input', { id: 'count', value: d.count, inputmode: 'numeric', maxlength: 5, autocomplete: 'off' }))),
    h('footer', {}, h('p', { role: 'status', class: ui.bad ? 'bad' : '' }, ui.say ?? (ui.ready ? '이제 신호가 없어도 열려요' : '')), h('div', {}, button('go', null, 'main leave', '출발'))));
  drawRead();
}

// ---- drawing: a child that was pressed slides to its new place; nothing else moves, and nothing moves without a press
function draw(id) {
  const spot = () => page.querySelector('.child[data-id="' + id + '"]'), from = spot()?.getBoundingClientRect().left;
  if (ui.view === 'start' || !run) drawStart(); else drawRun();
  const to = spot(); if (from == null || !to || matchMedia('(prefers-reduced-motion: reduce)').matches) return;
  const by = from - to.getBoundingClientRect().left; if (by) to.animate([{ transform: 'translateX(' + by + 'px)' }, { transform: 'none' }], { duration: 200, easing: 'ease-out' });
}
const say = (text, look) => Object.assign(ui, { say: text ?? null, bad: look === 'bad', warn: look === 'warn' });
const buzz = how => { try { navigator.vibrate?.(how); } catch { /* a phone that cannot */ } };

// ---- what is kept rules, not what is shown. -> true when the screen shows it already
function read() {
  const was = run && JSON.stringify(run), got = load(store); broken = !!got.broken;
  if (!got.run && run?.events.length && !fold(run).ended) { if (!broken) save(store, run); return true; }        // wiped or shut in the middle of a run: the screen is the last copy, and the next press says whether saving works
  run = got.run ?? null; if (run && !fold(run).ended) ui.view = 'run';
  return (run && JSON.stringify(run)) === was;
}
const MOVED = '다른 창에서 바뀌었어요. 화면을 보고 다시 눌러 주세요';
function press(event) {
  if (!read()) { ui.card = null; say(MOVED, 'warn'); return draw(); }
  const next = add(run, event, new Date()), what = event.kind === 'undo' ? '되돌리기' : event.kind === 'add' ? event.name + ' 추가' : nameOf(event) + BACK[event.kind];
  if (!next) { say('지금은 누를 수 없어요. 화면을 다시 봐 주세요', 'warn'); return draw(); }
  if (!save(store, next)) { say(what + ', 저장이 안 됐어요. 채팅에 적으세요', 'bad'); buzz([200, 100, 200]); return draw(); }
  const of = run.events.find(e => e.n === event.of); run = next; ui.card = null; say(); buzz(30); draw(event.id ?? of?.id);
}

// ---- everything that can be pressed: data-do names the act, data-id the child (for undo: the press)
const ACTS = {
  in: id => press({ kind: 'in', id }), out: id => press({ kind: 'out', id }), absent: id => press({ kind: 'absent', id }), undo: of => press({ kind: 'undo', of }), end: () => press({ kind: 'end' }),
  look: id => { ui.card = ui.card === id ? null : id; say(); draw(); },
  show: id => page.querySelector('.child[data-id="' + id + '"]').scrollIntoView({ block: 'center' }),
  close: () => { ui.card = null; say(); draw(); },
  adding: () => { ui.card = 'add'; say(); draw(); page.querySelector('#more').focus(); },
  more: () => {
    const line = page.querySelector('#more').value, { name, note, why } = readLine(line, fold(run).kids.map(k => k.name));
    if (!why) press({ kind: 'add', name, note }); else { say(WHY[why], 'warn'); draw(); }
    const again = page.querySelector('#more'); if (again) { again.value = line; again.focus(); }
  },
  copy: async () => { const text = textOf(run, new Date()); if (await toClipboard(text)) { say('복사했어요. 채팅에 붙여 넣으세요'); draw(); } else { say(); draw(); byHand(text); } },
  go: () => {
    const d = typed(), n = /^\d+ *명?$/.test(tidy(d.count)) ? parseInt(tidy(d.count), 10) : NaN; keepDraft(d);
    if (!read() && run && !fold(run).ended) { say(MOVED, 'warn'); return draw(); }          // a run was started in another window: it is never written over
    const { run: next, why, lines } = begin(d.head, d.text, n, new Date());
    if (why) say(why !== 'count' ? WHY[why] : Number.isNaN(n) ? '모두 몇 명인지 적어 주세요' : '명단은 ' + lines + '줄인데 ' + n + '명이라고 적으셨어요. 채팅에서 다시 세어 주세요', 'bad');
    else {
      if (broken) try { store.setItem(BROKEN, store.getItem(KEY)); } catch { /* a shut store: save() says so */ }
      if (save(store, next)) { run = next; ui.view = 'run'; say(); keepDraft(null); navigator.storage?.persist?.(); } else say('저장이 안 돼요. 이 전화기에서는 채팅 명단만 쓰세요', 'bad');
    }
    draw(); if (why) (why === 'count' ? page.querySelector('#count') : page.querySelector('.wrong') ?? page.querySelector('#text')).scrollIntoView({ block: 'center' });
  },
  cancel: () => {
    if (!read() || run.events.length) { say(MOVED, 'warn'); return draw(); }
    keepDraft({ head: run.head, text: run.kids.map(k => k.name + (k.note && ' (' + k.note + ')')).join('\n'), count: String(run.kids.length) });
    try { store.removeItem(KEY); } catch { /* read() below says what is kept */ } read(); ui.view = 'start'; say(); draw();
  },
  fresh: () => { read(); ui.view = 'start'; say(); draw(); }, kept: () => { keepDraft(typed()); ui.view = 'run'; say(); draw(); },
};
let last = { at: -AGAIN };
page.addEventListener('click', e => {
  const b = e.target.closest('[data-do]'); if (!b || b.disabled) return;
  const id = b.dataset.id == null || b.dataset.do === 'undo' ? null : b.dataset.id, same = e.timeStamp - last.at < AGAIN && (id == null || last.id == null || id === last.id);
  if (same) return;                                                           // a double tap is one tap; two children one after the other are two
  last = { at: e.timeStamp, id }; ACTS[b.dataset.do](b.dataset.id == null ? undefined : +b.dataset.id);
});
page.addEventListener('input', e => { if (ui.view === 'start' || !run) { keepDraft(typed()); if (e.target.id === 'text') drawRead(); } });
page.addEventListener('keydown', e => { if (e.key === 'Enter' && e.target.id === 'more' && !e.isComposing) { e.preventDefault(); page.querySelector('[data-do="more"]').click(); } });

async function toClipboard(text) {
  try { await navigator.clipboard.writeText(text); return true; } catch { return false; }
}
function byHand(text) {
  const box = h('dialog', {}, h('b', {}, '글을 길게 눌러 복사하세요'), h('textarea', { readonly: true, rows: 8, value: text }), h('form', { method: 'dialog' }, h('button', {}, '닫기')));
  box.addEventListener('close', () => box.remove()); document.body.append(box); box.showModal(); box.querySelector('textarea').select();
}

// ---- another window, or back from the chat: show what is kept
const look = () => { const start = ui.view === 'start' || !run; if (!read() || (start && ui.view === 'run' && run)) { ui.card = null; say(); draw(); } };
addEventListener('storage', e => { if (e.key === KEY || e.key == null) look(); });
document.addEventListener('visibilitychange', () => { if (document.visibilityState === 'visible') look(); });

read(); draw();
if ('serviceWorker' in navigator) { navigator.serviceWorker.register('sw.js').catch(() => { /* without it the page needs signal to open */ }); navigator.serviceWorker.ready.then(() => { ui.ready = true; const p = page.querySelector('.start footer p'); if (p && !p.textContent) p.textContent = '이제 신호가 없어도 열려요'; }); }
