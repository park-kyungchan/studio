// The screen of one run: a van from above, a pavement on either side, one lane for every child. Where the name stands is where the child is.
// Every press goes through ACTS (below) and, if it changes the run, through press(): read what is kept, add, save, read back, and only then draw.
import { CANCELLED, KEY, PAST, add, begin, fold, full, headOf, load, otherDay, parseList, past, readLine, sameButton, sameTap, save, shortNames, textOf, tidy, undoable, when } from './run.js';

const DRAFT = KEY + '-draft', BROKEN = KEY + '-broken';
const page = document.getElementById('page');
const store = { getItem: k => localStorage.getItem(k), setItem: (k, v) => localStorage.setItem(k, v), removeItem: k => localStorage.removeItem(k), keys: () => Object.keys(localStorage) };       // asked anew each time: in a browser that shuts it, even naming localStorage throws
const ui = { view: 'run', card: null, say: null, bad: false, warn: false, ready: false, sure: [], ask: null, day: '' };  // card: the id of a child, 'add', or 'away'; sure: lines she said are one child; ask: the added line she is asked about; day: the day the screen was drawn, or the list on it was last written
let run = null, broken = false;

// ---- the words
const WHY = {
  empty: '이름이 없어요', several: '한 줄에 한 명씩 적어 주세요', long: '이름이 너무 길어요', same: '같은 이름이 또 있어요. ‘하람 2학년’처럼 구별해 주세요',
  none: '아이들 이름을 붙여 넣어 주세요', wrong: '빨간 줄을 고쳐 주세요', ask: '노란 줄이 한 명이면 ‘맞아요’를 누르세요', count: '숫자가 달라요. 한 줄에 두 명이 있거나, 제목 줄이 들어갔는지 봐 주세요', paste: '한 번에 한 명만 넣어 주세요',
};
const DONE = { in: '탔어요', out: '인계했어요', absent: '안 타요', end: '운행을 끝냈어요' }, BACK = { in: '태우기', out: '인계', absent: '‘안 타요’', end: '운행 끝' };
const nameOf = e => e.kind === 'end' ? '' : fold(run).kids.find(k => k.id === e.id).name + ' ';
const time = at => when(at, run, new Date()), old = () => otherDay(run, new Date()), open = () => !!run && !fold(run).ended;
const due = all => !all.ended && !all.waiting.length && !all.in.length;           // nobody waits, nobody rides: now the back seats and the end
const names = kids => kids.map(k => k.name).join(', '), today = () => new Date().toDateString();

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
const small = k => k.state === 'absent' ? '안 타요' : k.state === 'out' ? (old() ? '' : '✓ ') + time(k.since) : k.note || (k.since ? time(k.since) : STATE.waiting);
const tile = k => button('look', k.id, 'child ' + k.state + ([...k.name].length > 5 ? ' long' : '') + (ui.card === k.id ? ' held' : ''), h('span', {}, k.name), h('small', {}, small(k)));
const goes = (act, k, word) => { const b = button(act, k.id, 'goes', word); b.setAttribute('aria-label', k.name + ' ' + word); return b; };
const lane = k => h('li', { class: 'at-' + k.state },
  h('div', {}, (k.state === 'waiting' || k.state === 'absent') && tile(k)),
  h('div', {}, k.state === 'waiting' ? goes('in', k, '태우기') : k.state === 'in' ? tile(k) : h('span', { class: 'seat' })),
  h('div', {}, k.state === 'in' ? goes('out', k, '인계하기') : k.state === 'out' && tile(k)));

const takeBack = (e, look, ...kids) => { const word = nameOf(e) + BACK[e.kind] + ' 되돌리기', b = button('undo', e.n, look, ...(kids.length ? kids : ['↶ ' + word])); b.setAttribute('aria-label', word); return b; };
const notPressed = all => [all.in.length > 0 && [h('b', {}, '탔는데 인계를 안 눌렀어요'), h('span', {}, all.in.map(full).join(', '))], all.waiting.length > 0 && [h('b', {}, '태우기를 안 눌렀어요'), h('span', {}, all.waiting.map(full).join(', '))]].flat();
function tail(all) {                                                          // below the van: what the thumb does not need now
  if (all.ended) return h('section', { class: 'tail' }, h('p', {}, '차가 비었어요. 끝난 시각 ' + time(all.ended)), old() ? takeBack(undoable(run), 'wide') : button('fresh', null, 'wide', '새 운행 적기'));
  const chat = !old() && h('p', {}, '채팅 명단이 바뀌어도 여기는 그대로예요. 더 타면 ‘+ 아이’, 안 타면 이름을 누르세요');
  if (due(all)) return h('section', { class: 'tail' }, chat, button('copy', null, 'wide', '글 복사'));
  return h('section', { class: 'tail' }, chat,
    h('p', {}, h('b', {}, '아직 끝낼 수 없어요'), all.in.length > 0 && h('span', {}, '차 안: ' + names(all.in)), all.waiting.length > 0 && h('span', {}, '기다려요: ' + names(all.waiting))),
    h('button', { type: 'button', class: 'wide', disabled: true }, '뒷자리까지 봤어요 · 운행 끝'));
}
function dock(all) {
  const kid = all.kids.find(k => k.id === ui.card), last = undoable(run);
  if (ui.card === 'add') return [h('input', { id: 'more', 'aria-label': '더 탈 아이 이름', placeholder: '이름 (메모)', maxlength: 90, autocomplete: 'off', enterkeyhint: 'done' }), button('more', null, 'main', ui.ask ? '한 명 맞아요' : '넣기'), button('close', null, '', '닫기')];
  if (ui.card === 'away') return [button('away', null, 'main', '확인했어요 · 닫기'), button('close', null, '', '돌아가기')];
  if (kid) { const e = undoable(run, kid.id); return [kid.state === 'waiting' && !all.ended && button('absent', kid.id, 'main', '오늘 안 타요'), e && takeBack(e, 'main'), button('close', null, '', '닫기')]; }
  if (due(all)) return [button('end', null, 'main finish', h('span', {}, '뒷자리까지 봤어요'), h('b', {}, '운행 끝')), takeBack(last, 'aside', h('b', {}, '↶ ' + shortNames(all.kids).get(last.id)), h('span', {}, BACK[last.kind] + ' 되돌리기'))];
  if (old()) return [button('fresh', null, all.ended ? 'main leave' : 'main', '새 운행 적기'), button('copy', null, '', '글 복사')];
  return [last ? takeBack(last, 'main') : run.events.length ? h('button', { type: 'button', class: 'main', disabled: true }, '되돌릴 것이 없어요') : button('cancel', null, 'main', '↶ 출발 되돌리기'), button('copy', null, '', '글 복사')];
}
const STATE = { waiting: '기다려요', in: '차 안', out: '인계했어요', absent: '안 타요' };
// the line above the buttons: a fault, an answer, the child that is held, what is due now, or the last press -> [text, look]
function told(all) {
  if (ui.say) return [ui.say, ui.bad ? 'bad' : ui.warn ? 'warn' : ''];
  const kid = all.kids.find(k => k.id === ui.card), last = undoable(run);
  if (ui.card === 'add') return ['더 탈 아이를 적어 주세요', ''];
  if (ui.card === 'away') return ['모두 잘 갔는지 확인하셨어요?', 'warn'];
  if (kid) return [[kid.name, kid.note, STATE[kid.state] + (kid.since ? ' ' + time(kid.since) : '')].filter(Boolean).join(' · '), ''];
  if (due(all)) return [(all.out.length ? '모두 내렸어요' : '아무도 안 탔어요') + '. 뒷자리를 봐 주세요', 'now'];
  if (old() && new Date((last ?? run).at).toDateString() !== today()) return [oldWords(all), all.ended ? 'now' : 'warn'];        // nothing was pressed today
  return [last ? time(last.at) + ' ' + nameOf(last) + DONE[last.kind] : '아이가 타면 ‘태우기’를 누르세요. 채팅 명단이 바뀌면 여기서도 고쳐 주세요', ''];
}
const oldWords = all => old() + ' 운행이에요. ' + (all.ended ? '끝났어요' : '아직 안 끝났어요');
const count = (word, n, look) => h('span', { class: look }, word + ' ', h('b', {}, n));
function drawRun() {
  const all = fold(run), [words, look] = told(all), below = tail(all), scrolled = page.querySelector('.road')?.scrollTop ?? 0, road = h('div', { class: 'road' },
    h('ol', {}, all.kids.map(lane), !all.ended && h('li', { class: 'last' }, h('div', {}, button('adding', null, 'goes', '+ 아이')), h('div', {}, h('span', { class: 'bench' }, '뒷자리')), h('div'))),
    h('div', { class: 'rear' }), below);
  road.style.setProperty('--lanes', all.kids.length + 1);
  ui.day = today(); page.className = 'run' + (all.ended ? ' over' : '') + (old() ? ' old' : '');
  page.replaceChildren(
    h('header', {}, old() && h('p', { class: 'other' }, oldWords(all)), h('h1', {}, h('span', {}, headOf(run)), h('b', {}, all.ended ? '운행 끝' : '모두 ' + all.kids.length + '명')),
      h('div', { class: 'sums' }, h('div', {}, count('기다려요', all.waiting.length, all.waiting.length ? 'some' : ''), count('안 타요', all.absent.length, 'less')), h('div', { class: 'nose' }, count('차 안', all.in.length)), h('div', {}, count('인계', all.out.length)))),
    road, h('nav', { 'aria-label': '화면 밖의 아이들', hidden: true }), h('footer', {}, due(all) && all.absent.length > 0 && h('section', { class: 'check' }, h('b', {}, '정말 안 탄 아이들인가요?'), h('span', {}, names(all.absent))), ui.card === 'away' && h('section', { class: 'check' }, notPressed(all)),
      h('p', { role: 'status', class: look }, words), h('div', {}, dock(all))));
  road.scrollTop = scrolled; road.addEventListener('scroll', drawAway, { passive: true }); drawAway();
  const short = scrolled - road.scrollTop; if (short > 1) { below.style.paddingBottom = short + 12 + 'px'; road.scrollTop = scrolled; drawAway(); }     // less stands below than before: no lane slides for that
}
// A van too full for the screen: whoever stands outside it and was not handed over is named in a strip above the thumb, in the colour of the state, those in the van first.
// The strip never cuts a name off without a word: who does not fit is counted in the last item ('외 5명'; a press goes to the first of them). The handed over are only counted.
// When the end is due it is not needed: nobody is open, and who did not ride is named above the button.
function drawAway() {
  const all = fold(run), strip = page.querySelector('nav'), road = page.querySelector('.road'), low = page.querySelector('footer').getBoundingClientRect().top, lanes = [...page.querySelectorAll('.child')], top = road.getBoundingClientRect().top;
  strip.hidden = due(all) || lanes.at(-1).getBoundingClientRect().bottom + road.scrollTop <= low; if (strip.hidden) return;
  const end = road.getBoundingClientRect().bottom, ids = lanes.filter(e => { const b = e.getBoundingClientRect(); return b.top < top - 12 || b.bottom > end + 12; }).map(e => +e.dataset.id), short = shortNames(all.kids);
  if (strip.dataset.ids === ids.join()) return; strip.dataset.ids = ids.join();
  const away = [...all.in, ...all.waiting, ...all.absent].filter(k => ids.includes(k.id)), done = all.out.filter(k => ids.includes(k.id)).length, floor = strip.getBoundingClientRect().bottom;
  for (let n = away.length; n >= 0; n--) {
    const items = away.slice(0, n).map(k => button('show', k.id, k.state, short.get(k.id)));
    if (n < away.length) items.push(button('show', away[n].id, 'rest', '외 ' + (away.length - n) + '명'));
    if (done) items.push(h('span', { class: 'out' }, '인계 ' + done + '명'));
    strip.replaceChildren(...items); if (!items.length || items.at(-1).getBoundingClientRect().bottom <= floor) return;
  }
}
addEventListener('resize', () => { if (page.querySelector('nav')) drawAway(); });

// ---- before the run
const draft = () => { try { return JSON.parse(store.getItem(DRAFT)) ?? {}; } catch { return {}; } };
const keepDraft = d => { try { if (d) store.setItem(DRAFT, JSON.stringify(d)); else store.removeItem(DRAFT); } catch { /* only a comfort: the fields still stand on the screen */ } };
const typed = () => ({ head: page.querySelector('#head').value, text: page.querySelector('#text').value, count: page.querySelector('#count').value, sure: ui.sure, day: ui.day });
const field = (id, word, hint, e) => h('label', { for: id }, h('b', {}, word), hint && h('small', {}, hint), e);
function drawRead() {                                                         // the pasted lines as they were read, while she types; how many there are is for her to count
  const { kids, wrong, asked } = parseList(typed().text, ui.sure), plain = kids.filter(k => !asked.some(a => a.name === k.name));
  page.querySelector('#read').replaceChildren(...wrong.map(w => h('li', { class: 'wrong' }, h('b', {}, w.line), ' ' + WHY[w.why])),
    // a line that may be two children: every word in its own box, so that two names look like two. It stays where it is when she has answered
    ...asked.map((a, i) => { const b = button('sure', i, '', a.sure ? '✓ 한 명' : '맞아요'); b.setAttribute('aria-label', a.name + ', 한 명 맞아요'); b.setAttribute('aria-pressed', a.sure);
      return h('li', { class: a.sure ? 'ask sure' : 'ask' }, h('p', {}, a.name.split(' ').map(w => h('b', {}, w)), a.note && h('small', {}, a.note), !a.sure && h('span', {}, '한 명 맞아요?')), b); }),
    ...plain.map(k => h('li', {}, k.name, k.note && h('small', {}, k.note))));
}
function drawStart() {
  let d = draft(); if (d.day !== today()) { keepDraft(null); if (tidy(d.text)) say('오늘 적은 명단이 아니라서 비웠어요. 오늘 명단을 붙여 넣으세요', 'warn'); d = {}; }       // a list of another day is never one press away from a start
  const runs = past(store), left = runs[0] && fold(runs[0]).away ? runs.shift() : null, copy = r => button('copy', +new Date(r.at), 'wide', '글 복사');
  ui.sure = d.sure ?? []; ui.day = today(); page.className = 'start';
  page.replaceChildren(
    h('header', {}, h('h1', {}, h('span', {}, '오늘 누가 타요?'), run && button('kept', null, '', '끝난 운행 보기'))),
    h('div', { class: 'form' },
      broken && h('p', { class: 'bad' }, '이 전화기에 있던 운행 기록을 읽을 수 없어요. 운행 중이라면 채팅 명단으로 확인하세요.'),
      left && h('section', { class: 'bad left' }, h('p', {}, (otherDay(left, new Date()) || '오늘') + ' ' + headOf(left) + ' 운행을 다 누르지 않고 닫았어요'), notPressed(fold(left)), copy(left)),
      field('head', '어느 차예요?', null, h('input', { id: 'head', value: d.head, placeholder: '15:50 2호차 하원', maxlength: 60, autocomplete: 'off' })),
      field('text', '아이들', '채팅에서 복사해 붙여 넣으세요. 한 줄에 한 명', h('textarea', { id: 'text', value: d.text, rows: 5, placeholder: '누리\n다솔 (피아노)\n가온', autocomplete: 'off', spellcheck: 'false' })),
      h('ul', { id: 'read', 'aria-label': '이렇게 읽었어요' }),
      field('count', '모두 몇 명이에요?', '이 화면 말고, 채팅에서 세어 주세요', h('input', { id: 'count', value: d.count, inputmode: 'numeric', maxlength: 5, autocomplete: 'off' })),
      runs.length > 0 && h('details', { class: 'past' }, h('summary', {}, '지난 운행 ' + runs.length + '번'), runs.map(r => h('section', {}, h('p', {}, textOf(r, new Date())), copy(r))))),
    h('footer', {}, h('p', { role: 'status', class: ui.bad ? 'bad' : ui.warn ? 'warn' : '' }, ui.say ?? (ui.ready ? '이제 신호가 없어도 열려요' : '')), h('div', {}, button('go', null, 'main leave', '출발'))));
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
  if (!got.run && !got.cancelled && open()) { if (!broken) save(store, run); return true; }        // wiped or shut in the middle of a run: the screen is the last copy, and the next press says whether saving works
  run = got.run ?? null; if (run && !fold(run).ended) ui.view = 'run';
  return (run && JSON.stringify(run)) === was;
}
const MOVED = '다른 창에서 바뀌었어요. 화면을 보고 다시 눌러 주세요';
const unsaved = what => { say(what + ', 저장이 안 됐어요. 채팅에 적으세요', 'bad'); buzz([200, 100, 200]); draw(); };
function press(event) {
  if (!read()) { ui.card = null; say(MOVED, 'warn'); return draw(); }
  const next = add(run, event, new Date()), what = event.kind === 'undo' ? '되돌리기' : event.kind === 'add' ? event.name + ' 추가' : nameOf(event) + BACK[event.kind];
  if (!next) { say('지금은 누를 수 없어요. 화면을 다시 봐 주세요', 'warn'); return draw(); }
  if (!save(store, next)) return unsaved(what);
  const of = run.events.find(e => e.n === event.of); run = next; ui.card = null; say(); buzz(30); draw(event.id ?? of?.id);
}

// ---- everything that can be pressed: data-do names the act, data-id the child (for undo: the press)
const ACTS = {
  in: id => press({ kind: 'in', id }), out: id => press({ kind: 'out', id }), absent: id => press({ kind: 'absent', id }), undo: of => press({ kind: 'undo', of }), end: () => press({ kind: 'end' }),
  look: id => { ui.card = ui.card === id ? null : id; say(); draw(); },
  show: id => page.querySelector('.child[data-id="' + id + '"]').scrollIntoView({ block: 'center' }),
  close: () => { ui.card = null; say(); draw(); },
  sure: i => { const { line } = parseList(typed().text).asked[i]; ui.sure = ui.sure.includes(line) ? ui.sure.filter(l => l !== line) : [...ui.sure, line]; keepDraft(typed()); say(); drawRead(); Object.assign(page.querySelector('[role=status]'), { textContent: '', className: '' }); },
  adding: () => { ui.card = 'add'; ui.ask = null; say(); draw(); page.querySelector('#more').focus(); },
  more: () => {
    const line = page.querySelector('#more').value, { name, note, why, ask } = readLine(line, fold(run).kids.map(k => k.name)), sure = ui.ask === tidy(line);
    ui.ask = null;
    if (why) { say(WHY[why], 'warn'); draw(); } else if (ask && !sure) { ui.ask = tidy(line); say('‘' + ui.ask + '’, 한 명 맞아요?', 'warn'); draw(); } else press({ kind: 'add', name, note });
    refill(line);
  },
  copy: async id => { if (page.querySelector('#head')) keepDraft(typed()); const text = textOf(id == null ? run : past(store).find(r => +new Date(r.at) === id), new Date()); if (await toClipboard(text)) { say('복사했어요. 채팅에 붙여 넣으세요'); draw(); } else { say(); draw(); byHand(text); } },
  go: () => {
    if (ui.day !== today()) return draw();
    const d = typed(), n = /^\d+ *명?$/.test(tidy(d.count)) ? parseInt(tidy(d.count), 10) : NaN; keepDraft(d);
    read(); if (open()) { say(MOVED, 'warn'); return draw(); }          // a run was started in another window: it is never written over
    const { run: next, why } = begin(d.head, d.text, n, new Date(), ui.sure);
    if (why) say(why === 'count' && Number.isNaN(n) ? '모두 몇 명인지 적어 주세요' : WHY[why], 'bad');
    else {
      if (broken) try { store.setItem(BROKEN, store.getItem(KEY)); } catch { /* a shut store: save() says so */ }
      if ((!run || save(store, run, PAST + run.at)) && save(store, next)) { run = next; ui.view = 'run'; ui.sure = []; say(); keepDraft(null); navigator.storage?.persist?.(); } else say('저장이 안 돼요. 이 전화기에서는 채팅 명단만 쓰세요', 'bad');
    }
    draw(); if (why) (why === 'count' ? page.querySelector('#count') : page.querySelector('.wrong, .ask:not(.sure)') ?? page.querySelector('#text')).scrollIntoView({ block: 'center' });
  },
  cancel: () => {
    if (!read() || run.events.length) { say(MOVED, 'warn'); return draw(); }
    if (old()) { say(); return draw(); }                                       // its children are named first, see away
    if (!save(store, CANCELLED)) return unsaved('출발 되돌리기');
    const lines = run.kids.map(full); keepDraft({ head: run.head, text: lines.join('\n'), count: String(run.kids.length), sure: lines, day: today() });
    read(); ui.view = 'start'; say(); draw();
  },
  away: () => {                                                                // an old run with open children goes among the past ones, with this press and no other
    const next = read() && open() && add(run, { kind: 'away' }, new Date()); if (!next) { ui.card = null; say(MOVED, 'warn'); return draw(); }
    if (!save(store, next, PAST + run.at) || !save(store, CANCELLED)) return unsaved('운행 닫기');
    read(); ui.card = null; ui.view = 'start'; say(); draw();
  },
  fresh: () => { read(); if (open()) { ui.card = old() ? 'away' : null; say(old() ? null : MOVED, 'warn'); } else { ui.view = 'start'; say(); } draw(); }, kept: () => { keepDraft(typed()); ui.view = 'run'; say(); draw(); },
};
const refill = line => { const e = page.querySelector('#more'); if (e) { e.value = line; e.focus(); } };
let last = null;
page.addEventListener('click', e => {
  const b = e.target.closest('[data-do]'); if (!b || b.disabled) return;
  const tap = { at: e.timeStamp, x: e.clientX, y: e.clientY, act: b.dataset.do, id: b.dataset.id };
  if (sameTap(last, tap)) { if (!sameButton(last, tap)) last.at = tap.at; return; }        // a thumb that goes on tapping never presses what has come under it
  last = tap; ACTS[tap.act](tap.id == null ? undefined : +tap.id);
});
page.addEventListener('input', e => { if (ui.view === 'start' || !run) { if (e.target.id === 'text') ui.day = today(); keepDraft(typed()); if (e.target.id === 'text') drawRead(); } else if (ui.ask && e.target.id === 'more') { ui.ask = null; page.querySelector('[data-do="more"]').textContent = '넣기'; } });
page.addEventListener('paste', e => {                                         // one line takes several lines as one, without a word
  if (e.target.id !== 'more' || (e.clipboardData?.getData('text') ?? '').split(/[\r\n]+/).filter(tidy).length < 2) return;
  e.preventDefault(); const line = e.target.value; ui.ask = null; say(WHY.paste, 'warn'); draw(); refill(line);
});
page.addEventListener('keydown', e => { if (e.key === 'Enter' && e.target.id === 'more' && !e.isComposing) { e.preventDefault(); if (!ui.ask) page.querySelector('[data-do="more"]').click(); } });

async function toClipboard(text) {
  try { await navigator.clipboard.writeText(text); return true; } catch { return false; }
}
function byHand(text) {
  const box = h('dialog', {}, h('b', {}, '글을 길게 눌러 복사하세요'), h('textarea', { readonly: true, rows: 8, value: text }), h('form', { method: 'dialog' }, h('button', {}, '닫기')));
  box.addEventListener('close', () => box.remove()); document.body.append(box); box.showModal(); box.querySelector('textarea').select();
}

// ---- another window, or back from the chat: show what is kept
const look = () => { const start = ui.view === 'start' || !run; if (!read() || ui.day !== today() || (start && ui.view === 'run' && run)) { ui.card = null; say(); draw(); } };
addEventListener('storage', e => { if (e.key === KEY || e.key == null) look(); });
document.addEventListener('visibilitychange', () => { if (document.visibilityState === 'visible') look(); });

read(); draw();
if ('serviceWorker' in navigator) { navigator.serviceWorker.register('sw.js').catch(() => { /* without it the page needs signal to open */ }); navigator.serviceWorker.ready.then(() => { ui.ready = true; const p = page.querySelector('.start footer p'); if (p && !p.textContent) p.textContent = '이제 신호가 없어도 열려요'; }); }
