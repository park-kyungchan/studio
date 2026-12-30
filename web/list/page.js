// The screen of the lists of one day: one great mobile. Every run is a van on a wire, every child a piece of metal that hangs from it.
// Solid = the chat says it. Paper = the chat does not say it yet. A bare hook = does not ride. An empty van = its list is not here, she is asked for the text. A van that hangs crooked = its text in the chat is wrong.
// Every press goes through ACTS (below) and, if it changes the day, through press(): read what is kept, act, save, read back, and only then draw.
import * as L from './list.js'; import * as D from './door.js';

const page = document.getElementById('page');
const store = { getItem: k => localStorage.getItem(k), setItem: (k, v) => localStorage.setItem(k, v), keys: () => Object.keys(localStorage) };
const today = () => L.dateOf(new Date());
const here = D.place(navigator.userAgent, navigator.standalone === true || matchMedia('(display-mode: standalone)').matches);
// dock: what the thumb holds, { is: one of DOCK, ... }; goal: the van to show after a move; view: 'day' | 'start' | 'other' | 'paste'; old: the day to start from; picked: what of that day holds again; answers: which of two lists of one van is the later one; ask: the question about the lists in the box, { at, said, here }, see ASK
const ui = { view: 'day', dock: null, say: null, look: '', old: null, picked: [], goal: null, answers: {}, ask: null };
let day = L.empty(today()), broken = false, tilts = new Map(), install = null;               // install: the phone offers to put the page on the home screen

// ---- the words
const DAYS = '일월화수목금토'.split('').map(d => d + '요일');
const short = date => +date.slice(5, 7) + '/' + +date.slice(8) + ' ' + DAYS[L.weekday(date)];
const ago = date => { const n = Math.round((new Date(today() + 'T12:00') - new Date(date + 'T12:00')) / 864e5); return n === 1 ? '어제' : n % 7 ? n + '일 전' : n / 7 + '주 전'; };
const SAYS = { new: '아직 안 보냄', same: '보냄', changed: '채팅과 달라요', old: '글이 필요해요' };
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
  return button('kid', id, look, h('b', {}, L.front(kid.text)), h('small', {}, away && gone ? '→ ' + away.head : gone ? kid.then ? '지난번만 탔어요' : '안 타요' : bracket(kid.text)));
}
const slot = (run, before) => button('here', { run: run.id, before }, 'slot', h('b', {}, '여기'));
function hang(run, of = day) {
  const sent = of.sent[run.id], is = L.status(of, run), placing = ui.dock?.is === 'place', shown = is === 'old' ? [] : run.kids.filter(id => of.kids[id].state !== 'lost' && !(run.off && of.kids[id].state === 'on'));
  if (is !== 'old') sent?.kids.forEach(([id], i) => { if (!run.kids.includes(id) && !shown.includes(id) && of.kids[id]?.state === 'on') { const at = i ? shown.indexOf(sent.kids[i - 1][0]) + 1 : 0; shown.splice(at, 0, id); } });         // moved to another van, and the chat still says it here
  const rides = id => of.kids[id].state === 'on' && L.holder(of, id) === run, at = shown.findIndex(id => !rides(id) || !sent?.kids.some(k => k[0] === id)), left = at < shown.length / 2;
  const tilt = is !== 'changed' ? 0 : at >= 0 && left === rides(shown[at]) ? -2.6 : 2.6;             // whoever left makes that side lighter, whoever came makes it heavier
  return h('li', { class: 'run ' + colour(run) + ' ' + is + (run.off ? ' off' : '') + (L.minutesTo(run, new Date()) < -10 && of === day ? ' past' : '') + (ui.dock?.is === 'run' && ui.dock.run === run.id ? ' held' : ''), 'data-run': run.id, '--tilt': tilt + 'deg', 'data-tilt': tilt },
    button('run', run.id, 'van', h('b', {}, run.head), h('span', {}, run.off ? '오늘 안 가요' : SAYS[is])),
    h('div', { class: 'arm' }, is === 'old' ? button('view', 'paste', 'wide', '+ 채팅의 마지막 글 넣기') : placing ? [shown.filter(id => rides(id) && id !== ui.dock.id).map(id => [slot(run, id), piece(run, id, sent)]), slot(run, null)] : shown.map(id => piece(run, id, sent, of))));
}

// ---- the thumb: a line that says what is going on, and what can be pressed now
const kidName = id => (ui.dock?.some?.length ? ui.dock.some.join(' ') : L.front(day.kids[id].text));
const runs = () => L.sorted(day).filter(r => !r.off && !r.old);
const headOf = id => day.runs.find(r => r.id === id).head, asked = (title, small, ...rows) => [h('h2', {}, title), small && h('p', {}, small), ...rows.map(r => h('div', {}, r))], close = () => button('close', null, '', '닫기');
const late = ids => { const m = Math.min(...ids.map(id => L.minutesTo(day.runs.find(r => r.id === id), new Date())).filter(m => m != null && m >= 0)); return m < L.LATE && h('p', { class: 'warn' }, '출발까지 ' + m + '분이에요. 전화도 해 주세요'); };
const vans = (act, but, more) => h('div', { class: 'grid' }, runs().filter(r => r !== but).map(r => button(act, r.id, 'go ' + colour(r), r.head)), more);
const DOCK = {
  kid({ id, some }) {
    const kid = day.kids[id], run = L.holder(day, id), parts = L.words(kid.text), is = run.off && kid.state === 'on' ? 'lost' : kid.state;
    return [h('h2', {}, kid.text), h('p', {}, is === 'off' ? '오늘 안 타요' : is === 'lost' ? '지금 어느 차에도 없어요' : run.head),
      is === 'on' && parts.length > 1 && h('div', { class: 'who', role: 'group', 'aria-label': '누구예요?' }, button('some', null, some ? '' : 'on', '모두'), parts.map(w => button('some', w, some?.includes(w) ? 'on' : '', w))),
      is === 'on' ? h('div', {}, main('off', id, (parts.length > 1 ? (some ? kidName(id) : '모두') + ' ' : '') + '오늘 안 타요')) : is === 'off' ? !run.off && h('div', {}, main('on', id, kid.then ? '오늘도 타요' : '다시 타요'))
        : h('div', {}, !run.off && !run.old && main('on', id, run.head + '에 타요'), main('to', id, '다른 차로'), button('off', id, '', '오늘 안 타요')),
      L.keep(day, id) && h('div', {}, button('keep', id, '', is === 'off' ? '앞으로도 안 타요' : '앞으로도 이렇게 타요')),
      h('div', {}, is !== 'lost' && runs().length > (run.off ? 0 : 1) && button('to', id, '', '다른 차로'), is === 'on' && run.kids.length > 1 && button('order', id, '', '순서'), is === 'on' && button('edit', { id }, '', '고치기'), close())];
  },
  to: ({ id }) => [h('h2', {}, kidName(id) + ', 어느 차에 타요?'), vans('place', L.holder(day, id), close())],
  place({ id, text, run }) { const twice = id ? [] : L.others(day, text); return [h('h2', {}, (id ? kidName(id) : L.front(text)) + ', 어느 자리에 넣을까요?'), twice.length > 0 && h('p', { class: 'warn' }, day.kids[twice[0]].text + ', ' + L.holder(day, twice[0]).head + '에도 있어요'), h('div', {}, main('here', { run, before: null }, '맨 뒤에'), close())]; },
  also: ({ id }) => asked(L.holder(day, id).head + '에도 있어요', day.kids[id].text, [main('off', id, '거기도 안 타요'), button('close', null, '', '거기는 타요')]),
  all: ({ ids }) => asked('모두 어떻게 할까요?', ids.map(id => L.front(day.kids[id].text)).join(', '), [main('allTo', null, '모두 한 차로'), button('allOff', ids, '', '모두 안 타요'), close()]),
  allTo: () => [h('h2', {}, '모두 어느 차에 타요?'), vans('together', null, close())],
  run({ run: id, at }) {
    const run = day.runs.find(r => r.id === id), was = L.minutes(run.head), now = at ?? was;
    if (run.off) return [h('h2', {}, run.head), h('p', {}, '오늘 안 가요'), h('div', {}, main('stop', { id, off: false }, '다시 가요'), !day.copied && button('copy', [id], '', '이 차 글 복사'), close())];
    if (run.old) return [h('h2', {}, run.head), h('p', {}, day.sent[id]?.off ? '채팅의 마지막 글은 ‘오늘 안 가요’예요. 채팅에 명단을 보내고 그 글을 넣어 주세요' : '이 차 명단이 여기 없어요. 채팅에 있는 마지막 글을 넣어 주세요'), h('div', {}, main('view', 'paste', '글 넣기')), h('div', {}, button('stop', { id, off: true }, '', '오늘 안 가요'), L.drop(day, id) && button('drop', id, '', '여기서 빼기'), close())];
    return [was == null ? h('h2', {}, run.head) : h('div', { class: 'clock' }, button('later', -5, '', '−5분'), h('h2', {}, L.retimed(run.head, now)), button('later', 5, '', '+5분')),
      now !== was ? h('div', {}, main('retime', { id, at: now }, '이 시각으로 바꾸기'), close()) : [h('div', {}, main('add', id, '아이 넣기'), !day.copied && main('copy', [id], '이 차 글 복사')), h('div', {}, button('stop', { id, off: true }, '', '오늘 안 가요'), button('edit', { run: id }, '', '고치기'), close())]];
  },
  add: () => [h('h2', {}, day.runs.find(r => r.id === ui.dock.run).head + '에 누가 타요?'), input('line', ui.dock.line ?? '', '탈 아이', '이름(내리는 곳, 받는 분)'), h('div', { id: 'known' }), h('div', {}, main('add2', null, '넣기'), close())],
  edit: ({ id, run, line }) => [h('h2', {}, '글자 고치기'), input('line', line ?? (id ? day.kids[id].text : day.runs.find(r => r.id === run).head), '고칠 글', ''), h('div', {}, main('edit2', null, '이렇게 고치기'), close())],
  gone: ({ id, line }) => { const w = L.missing(day.kids[id].text, line).join(' '); return [h('h2', {}, '‘' + w + '’ 이름이 빠져요'), h('p', {}, '글자만 고친 건가요, 다른 아이인가요?'), h('div', {}, main('edit3', false, '글자만 고쳤어요'), main('edit3', true, '다른 아이예요'))]; },
};
function dock() {
  const { changed, ids } = L.toSend(day), back = L.undoable(day), c = day.copied, old = L.having(day, 'old');
  if (ui.dock) return DOCK[ui.dock.is](ui.dock);
  if (c) { const more = L.toSend(L.told(day, true)).changed; return [h('h2', {}, more ? '아까 복사한 글, 보내셨어요?' : '채팅에 보내셨어요?'), more ? h('p', { class: 'warn' }, '방금 바꾼 것은 이 글에 없어요') : late(Object.keys(c.runs).map(Number)), h('pre', {}, c.text), h('div', {}, button('told', false, '', '아직이요'), button('told', true, 'main yes', '보냈어요'))]; }
  const want = !changed && old.length > 0, said = want ? (old.length > 1 ? '차 ' + old.length + '대는' : headOf(old[0]) + ',') + ' 채팅의 마지막 글이 필요해요' : !ids.length ? L.lost(day).length ? '아직 차가 없는 아이가 있어요' : '채팅과 똑같아요' : changed ? (ids.length > 1 ? '차 ' + ids.length + '대가' : day.runs.find(r => r.id === ids[0]).head + ',') + ' 채팅과 달라요' : '아직 안 보낸 차가 ' + ids.length + '대예요';
  return [h('h2', { class: changed || want ? 'loud' : '' }, said), changed && late(ids), h('div', {}, want && main('view', 'paste', '글 넣기'), ids.length > 0 && button('copy', ids, changed ? 'main now' : want ? '' : 'main', changed ? '바뀐 글 복사' : '안 보낸 글 복사'), day.before && button('untold', null, '', '‘보냈어요’ 취소'), !ids.length && !want && install && button('home', null, '', '홈 화면에 두기'),
    back && h('button', { type: 'button', 'data-do': 'undo', class: 'undo', 'aria-label': back + ' 되돌리기' }, h('b', {}, '되돌리기'), h('small', {}, back)))];
}
// the times of the day in the ceiling: a press goes to the vans of that time, yellow is a time with a crooked van
const clock = m => (Math.floor(m / 60) % 12 || 12) + ':' + String(m % 60).padStart(2, '0');
const rail = () => h('nav', { 'aria-label': '시각' }, [...new Set(L.sorted(day).map(r => L.minutes(r.head)))].map(m => { const at = L.sorted(day).filter(r => L.minutes(r.head) === m); return button('jump', at[0].id, at.some(r => ['changed', 'old'].includes(L.status(day, r))) ? 'loud' : '', m == null ? '?' : clock(m)); }));
const wallOf = (...inside) => { const now = new Date(), e = h('div', { class: 'wall' }, inside); e.style.setProperty('--sun', Math.max(-8, Math.min(12, (now.getHours() - 14) * 3 + now.getMinutes() / 20)) + 'px'); return e; };
// one sentence for all vans whose usual list came out of a text, on the day itself and where the next one starts
const fromText = d => { const vans = L.inside(d); return vans.length > 0 && h('section', { class: 'inside' }, h('p', {}, h('b', {}, vans.map((r, i) => [i > 0 && ', ', h('span', {}, r.head)])), '넣은 글로 만든 명단이라 하루만 바뀐 것도 들어 있을 수 있어요. 아이가 다 있는지, 차가 맞는지 한 번 봐 주세요'), vans.filter(r => r.read.length).map(r => h('p', {}, vans.length > 1 && h('b', {}, r.head), r.read.map(l => h('span', {}, l))))); };
const jump = id => { const wall = page.querySelector('.wall'), run = page.querySelector('[data-run="' + id + '"]'); wall.scrollTop = run.offsetTop + run.parentNode.offsetTop - 14; };             // what stands above the vans counts too; 14: the edge of the wall
function drawDay() {
  const placing = ui.dock?.is === 'place', was = page.className, lost = L.lost(day), scrolled = page.querySelector('.wall')?.scrollTop, now = new Date();
  if (placing && was === 'day') ui.at = scrolled; else if (was === 'day') ui.at = null;
  const wall = wallOf(!placing && fromText(day), h('ol', {}, L.sorted(day).filter(r => !placing || r.id === ui.dock.run).map(r => hang(r))), !placing && !day.copied && button('view', 'paste', 'wide', '+ 차 글 붙여 넣기'), !placing && day.from && h('p', { class: 'from' }, short(day.from) + ' 명단에서 시작했어요'));
  page.className = 'day' + (placing ? ' placing' : '');
  page.replaceChildren(h('header', {}, h('h1', {}, short(day.date).slice(0, -2)), !placing && rail()), wall,
    lost.length > 0 && !placing ? h('section', { class: 'floor' }, h('p', {}, '어느 차에도 없어요. 눌러서 정해 주세요'), h('div', {}, lost.map(id => button('kid', id, 'fell cut' + id % 5 + (ui.dock?.id === id ? ' held' : ''), L.front(day.kids[id].text))), lost.length > 1 && button('all', lost, 'every', '모두 함께'))) : '',
    h('footer', {}, ui.say && h('p', { role: 'status', class: ui.look }, ui.say), dock()));
  if (scrolled == null) { const next = was !== 'start' && L.sorted(day).find(r => (L.minutesTo(r, now) ?? 0) > -10); if (next) jump(next.id); } else if (!placing) wall.scrollTop = ui.at ?? scrolled;
  if (ui.goal) { jump(ui.goal); ui.goal = null; }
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
  box.replaceChildren(...(typed ? [...all()].filter(t => t.startsWith(typed) && t !== typed).slice(0, 3) : []).map(t => button('fill', t, '', t)));
}

// ---- before the first list: a window that would lose it leads her on. What was hung inside the chat falls; the home screen of an iPhone is a hook of its own
const doored = () => here === 'chat' || here === 'tab' && !ui.stay && !day.runs.length && !L.earlier(store, '9').length && !drafted();
function drawDoor() {
  page.className = 'door ' + here; page.replaceChildren(head('오늘 명단'), ...(here === 'chat' ? inChat() : inTab()));
}
function inChat() {
  const ua = navigator.userAgent, phone = D.iphone(ua), app = phone ? '사파리' : '인터넷 앱', chat = /KAKAOTALK/.test(ua) ? '카톡' : '채팅 앱', out = D.out(ua, location.origin + location.pathname), fallen = EXAMPLE_DAY();
  return [wallOf(h('section', {}, h('h2', {}, '여기 말고 ' + app + '에서 열어 주세요'), phone && h('p', {}, h('b', {}, '홈 화면에 ‘오늘 명단’이 있으면 그걸 누르세요.')), h('p', {}, chat + ' 안에서 만든 명단은 나중에 못 찾아요.')),
    h('ol', { inert: true, 'aria-hidden': 'true' }, fallen.runs.map(r => hang(r, fallen)))),
  foot(out && h('a', { class: 'main', href: out }, app + '에서 열기'), h('p', {}, (out ? '안 열리면 ' : '') + '화면 구석의 ⋮ 나 ⋯ 에서 ' + (phone ? '‘Safari로 열기’나 ' : '') + '‘다른 브라우저로 열기’를 눌러 주세요'), button('address', null, '', '주소 복사'))];
}
function inTab() {
  const step = (look, title, small) => h('li', {}, h('i', { class: look, 'aria-hidden': 'true' }, look === 'icon' && h('img', { src: 'icon-192.png', alt: '' })), h('span', {}, h('b', {}, title), h('small', {}, small)));
  return [wallOf(h('section', {}, h('h2', {}, '홈 화면에 추가해서 쓰세요'), h('p', {}, h('b', {}, '이미 있으면 홈 화면에서 여세요.'), ' 그 명단은 여기서 안 보여요.'), h('p', {}, '인터넷 창에 둔 명단은 7일 동안 안 열면 아이폰이 지울 수 있어요.')),
    h('ol', { class: 'steps' }, step('share', '화면 막대에서 공유를 눌러요', '안 보이면 ⋯ 안에 있어요'), step('plus', '‘홈 화면에 추가’, 그다음 ‘추가’', '안 보이면 아래로 내려 보세요'), step('icon', '홈 화면에서 ‘오늘 명단’을 열어요', '거기서 시작하면 돼요'))),
  foot(button('stay', null, 'plain', '여기서 새로 시작하기'))];
}

// ---- before the day: from which lists it starts, and the box for her texts
const head = (word, ...more) => h('header', {}, h('h1', {}, word), more);
const foot = (...rows) => h('footer', {}, ui.say && h('p', { role: 'status', class: ui.look }, ui.say), rows.filter(Boolean).map(r => h('div', {}, r)));
const lines = () => broken && h('p', { class: 'bad' }, '오늘 기록이 있는데 읽을 수 없어요. 새로 시작해도 그 기록은 지우지 않아요.');
const pick = (o, i) => { const on = ui.picked.includes(o.key), b = button('pick', o.key, 'bit cut' + i % 5 + (on ? '' : ' paper'), h('b', {}, o.name ? L.front(o.name) : o.head), h('small', {}, (on ? '✓ 오늘도 ' : '') + o.say), o.name && h('i', {}, o.head)); b.setAttribute('aria-pressed', on); return b; };
function drawStart() {                                                        // the lists of the day she starts from hang there already, on paper
  const old = L.load(store, ui.old).day, only = L.onlyThen(old), as = L.start(L.empty(today()), old, ui.picked), scrolled = page.querySelector('.wall')?.scrollTop ?? 0;
  page.className = 'start';
  page.replaceChildren(head('오늘은 ' + short(today())), wallOf(lines(), fromText(old),
    only.length > 0 && h('section', {}, h('h2', {}, short(old.date) + '에만 이랬어요'), h('p', {}, '오늘도 그러면 눌러 주세요'), h('div', { class: 'arm' }, only.map(pick))), h('ol', { inert: true }, L.sorted(as).map(r => hang(r, as)))),
  foot(main('start', null, h('b', {}, short(old.date) + ' 명단으로 시작'), h('small', {}, ago(old.date) + ' · 차 ' + old.base.length + '대')), [button('view', 'other', '', '다른 날 명단'), button('view', 'paste', '', '글 붙여 넣기')]));
  page.querySelector('.wall').scrollTop = scrolled;
}
function drawOther() {
  page.className = 'start';
  page.replaceChildren(head('어느 날 명단으로 할까요?'), h('div', { class: 'form' }, L.earlier(store, today()).slice(0, 40).map(d => { const got = L.load(store, d).day; return got ? got.base.length > 0 && button('old', d, 'wide', short(d) + ' · ' + ago(d)) : h('p', { class: 'bad' }, short(d) + ' 기록은 읽을 수 없어요'); })), foot(button('view', 'day', '', '돌아가기')));
}
const typed = () => page.querySelector('#text')?.value ?? '', draft = t => { try { localStorage.setItem(L.DRAFT, t && today() + '\n' + t); } catch { /* only a help */ } };
// only of today: the texts of a Saturday must not stand under the question for those of a Monday
const drafted = () => { try { const [date, ...lines] = (localStorage.getItem(L.DRAFT) ?? '').split('\n'); return date === today() ? lines.join('\n') : ''; } catch { return ''; } };
const fresh = () => !day.runs.length && !ui.old, lastDay = () => fresh() && L.earlier(store, today()).find(d => L.load(store, d).day?.base.length);
function drawPaste() {
  page.className = 'start'; ui.ask = null;
  const name = DAYS[L.weekday(today())], first = fresh(), last = lastDay(), old = L.having(day, 'old').map(headOf);
  const lead = last ? [h('b', {}, name + '은 처음이에요'), DAYS[L.weekday(last)] + ' 명단은 그대로 있어요'] : [h('b', {}, '여기서 명단을 고치고, 글을 복사해 채팅에 보내요'), h('span', {}, '명단은 이 폰에만 있고, 지금은 남은 게 없어요'), [0, 6].includes(L.weekday(today())) && h('span', {}, '오늘 차가 없으면 차가 다니는 날 열어 주세요')];
  page.replaceChildren(head(first ? '오늘은 ' + short(today()) : '채팅 글 넣기'), h('div', { class: 'form' }, lines(), first && !broken && h('p', { class: 'lead' }, lead),
    h('label', {}, h('b', {}, first ? name + ' 차마다 채팅에 있는 마지막 글을 복사해 넣어 주세요' : old.length ? old.join(', ') + ', 채팅에 있는 마지막 글을 복사해 넣어 주세요' : '채팅에서 복사한 글을 넣어 주세요'), h('small', {}, '여러 차를 한꺼번에 넣어도 돼요.' + (first ? ' 다음 ' + name + '에는 이 명단에서 시작해요.' : '')),
      h('textarea', { id: 'text', rows: 7, value: drafted(), placeholder: EXAMPLE, autocomplete: 'off', spellcheck: 'false' })), h('div', { id: 'read' }), h('ol'), h('div', { id: 'fallen' })), h('footer'));
  drawRead();
}
// two lists of one van in the box: slips to choose from. The names that do not stand in all of them are marked, because they are what she has to look for
const riding = t => t.off ? ['오늘 안 가요'] : t.lines.length ? t.lines.map(L.front) : ['타는 아이 없어요'];
function question({ key, texts, is }) {
  const alike = new Set(texts.map(t => riding(t).join())).size < texts.length, all = n => alike || texts.every(t => riding(t).includes(n)), head = texts[0].head;
  return h('section', { class: 'ask' }, h('h2', {}, head + ', 어느 글이 나중이에요?'), texts.map(t => {
    const b = button('answer', { key, value: L.says(t) }, '', h('b', {}, (alike && !t.off ? t.lines : riding(t)).map((n, i) => [i > 0 && ', ', all(n) ? n : h('mark', {}, n)])), t.head !== head && h('small', {}, t.head)); b.setAttribute('aria-pressed', t === is); return b;
  }));
}
// names on two vans: often right, so she is told and not asked
const doubled = d => new Map(L.sorted(d).filter(r => !r.off && !r.old).flatMap(r => r.kids.filter(id => d.kids[id].state === 'on').map(id => [L.front(d.kids[id].text), [id, ...L.others(d, d.kids[id].text, id)].map(k => L.holder(d, k).head).sort().join(', ')])).filter(([, heads]) => heads.includes(', ')));
const inBox = () => L.vansIn(L.parse(typed()).runs, ui.answers);
function drawRead() {
  const { stray, cut } = L.parse(typed()), vans = inBox(), open = vans.some(v => !v.is), texts = vans.map(v => v.is ?? v.texts.at(-1)), some = texts.length > 0;
  const as = L.paste(some ? day : L.empty(today()), typed().trim() || !fresh() ? texts : L.parse(EXAMPLE).runs), shown = as ? L.sorted(as).filter(r => !some || texts.some(t => t.head === r.head)) : [], fell = as && some ? L.lost(as) : [], was = doubled(day), two = as ? [...doubled(as)].filter(([name, heads]) => was.get(name) !== heads) : [];
  const warn = (title, rows) => rows.length > 0 && h('p', { class: 'warn' }, h('b', {}, title), rows.map(s => h('span', {}, s)));
  page.querySelector('#read').replaceChildren(...[
    warn('어느 차인지 모르는 줄이에요. 위에 ‘4시30분 1호차’처럼 적어 주세요', stray), warn('글이 잘렸어요. 전체를 복사해 주세요', cut), vans.filter(v => v.texts.length > 1).map(question), warn('두 차에 있어요. 맞는지 봐 주세요', two.map(t => t.join(' · '))),
  ].flat().filter(Boolean));
  const list = page.querySelector('.form ol'); list.inert = true; list.className = some ? '' : 'ghost'; list.replaceChildren(...shown.map(r => hang(r, as)));
  page.querySelector('#fallen').replaceChildren(...(fell.length ? [h('section', { class: 'floor' }, h('p', {}, '어느 차에도 없어요. 넣은 다음 정해 주세요'), h('div', {}, fell.map(id => h('b', { class: 'fell cut' + id % 5 }, L.front(as.kids[id].text)))))] : []));
  const next = main('ask', null, open ? '노란 칸에서 골라 주세요' : some && stray.length + cut.length ? '노란 줄은 빼고 넣기' : '이대로 넣기'); next.disabled = open || !some;
  page.querySelector('footer').replaceWith(ui.ask ? h('footer', {}, asks(texts)) : foot([next, lastDay() && button('view', 'other', '', '다른 날 명단'), !fresh() && button('view', 'day', '', '돌아가기')]));
}
// Before the lists go in: is each the last one of its van in the chat? One question for all, or van by van. ui.ask = { at: 'all' or the place of the van, said: her words so far, here: the question whether what hangs here is later }
function asks(texts) {
  const { at, here } = ui.ask, word = (w, name) => button('word', w, '', name); if (at === 'all') return asked('모두 오늘 보낸 마지막 글이에요?', null, [word('last', '네, 모두 마지막'), word('each', '차마다 달라요')], [main('word', 'new', '오늘은 아직 안 보냈어요')]);
  const t = texts[at], run = L.hung(day, t, texts); if (here) return asked('지금 걸려 있는 ' + run.head + '가 더 나중이에요?', riding({ off: run.off, lines: run.kids.filter(id => day.kids[id].state === 'on').map(id => day.kids[id].text) }).join(', '), [word('later', '아니요, 또 있어요'), word('here', '네, 그대로 두기')]);
  return asked(t.head + ', 오늘 보낸 마지막 글이에요?', texts.length > 1 && riding(t).join(', '), [word('last', '네, 마지막이에요'), word('later', '더 나중 글이 있어요')], [main('word', 'new', day.sent[run?.id] ? '아직 안 보낸 새 글이에요' : '오늘은 아직 안 보냈어요')]);
}
const EXAMPLE = '4시30분 1호차\n누리(101동엄마)\n다솔(태권도)\n가온(정문)', EXAMPLE_DAY = () => L.paste(L.empty(today()), L.parse(EXAMPLE).runs);
const VIEW = { day: drawDay, start: drawStart, other: drawOther, paste: drawPaste };
function draw() { if (doored()) return drawDoor(); if (['day', 'start'].includes(ui.view)) ui.view = day.runs.length ? 'day' : ui.old ? 'start' : 'paste'; VIEW[ui.view](); }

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
  if (broken && !L.aside(store, today(), Date.now()) || !L.save(store, next)) { say(UNSAVED, 'bad'); navigator.vibrate?.([200, 100, 200]); draw(); return false; }
  day = next; broken = false; ui.dock = null; say(); then?.(); draw(); return true;
}
const hold = dock => { ui.dock = dock; say(); draw(); };

// ---- everything that can be pressed
const ACTS = {
  kid: id => hold(ui.dock?.id === id && ui.dock.is === 'kid' ? null : { is: 'kid', id }), run: run => ui.dock?.is === 'to' ? ACTS.place(run) : hold(ui.dock?.run === run && ui.dock.is === 'run' ? null : { is: 'run', run }), close: () => hold(null),
  some: w => hold({ ...ui.dock, some: w == null ? undefined : [w] }),
  off: id => {
    const e = page.querySelector('.bit.held'), box = e?.getBoundingClientRect(), some = ui.dock.some, name = some?.join(' ') ?? L.front(day.kids[id].text);
    if (press(d => L.off(d, id, some), () => { const also = L.others(day, name, id); if (also.length) ui.dock = { is: 'also', id: also[0] }; }) && box) fall(e, box);
  },
  on: id => press(d => L.on(d, id)), keep: id => press(d => L.keep(d, id)),
  all: ids => hold({ is: 'all', ids }), allTo: () => hold({ ...ui.dock, is: 'allTo' }), allOff: ids => press(d => L.together(d, ids, null)), together: run => { const { ids } = ui.dock; press(d => L.together(d, ids, run), () => { ui.goal = run; }); },
  to: () => hold({ ...ui.dock, is: 'to' }), order: id => hold({ ...ui.dock, is: 'place', run: L.holder(day, id).id }), place: run => hold({ ...ui.dock, is: 'place', run }),
  here: ({ run, before }) => { const { id, text, some } = ui.dock; press(d => id ? L.move(d, id, run, before, some) : L.add(d, run, text, before), () => { ui.goal = run; }); },
  later: by => { const run = day.runs.find(r => r.id === ui.dock.run); hold({ ...ui.dock, at: (ui.dock.at ?? L.minutes(run.head)) + by }); },
  retime: ({ id, at }) => press(d => L.head(d, id, L.retimed(d.runs.find(r => r.id === id).head, at))),
  stop: ({ id, off }) => press(d => L.stop(d, id, off)), drop: id => press(d => L.drop(d, id)),
  add: run => { hold({ is: 'add', run }); page.querySelector('#line').focus(); }, fill: t => { page.querySelector('#line').value = t; ACTS.add2(); },
  add2: () => { const text = page.querySelector('#line').value.trim(); if (text) hold({ is: 'place', run: ui.dock.run, text }); },
  edit: on => { hold({ is: 'edit', ...on }); page.querySelector('#line').focus(); },
  edit2: () => { const line = page.querySelector('#line').value.trim(), { id, run } = ui.dock; if (!line) { say('빈 줄이에요. 안 오면 ‘오늘 안 타요’를 눌러 주세요', 'warn'); return draw(); } if (run) return L.isHead(line) ? press(d => L.head(d, run, line)) : (ui.dock.line = line, say('‘4시30분 1호차’처럼 적어 주세요', 'warn'), draw()); if (line === day.kids[id].text) return hold(null); if (L.missing(day.kids[id].text, line).length) hold({ is: 'gone', id, line }); else press(d => L.edit(d, id, line)); },
  edit3: away => { const { id, line } = ui.dock; press(d => L.edit(d, id, line, away)); },
  undo: () => press(L.undo),
  copy: async ids => { if (!press(d => L.copied(d, ids, new Date()))) return; const { text } = day.copied; try { await navigator.clipboard.writeText(text); } catch { byHand(text); } },
  address: async () => { const at = location.origin + location.pathname; try { await navigator.clipboard.writeText(at); say('주소를 복사했어요. ' + (D.iphone(navigator.userAgent) ? '사파리' : '인터넷 앱') + ' 주소 칸에 붙여 넣으세요'); draw(); } catch { byHand(at); } }, stay: () => { ui.stay = true; say(); draw(); },
  home: () => { install?.prompt(); install = null; draw(); },
  told: yes => press(d => L.told(d, yes)), untold: () => press(L.untold),
  answer: ({ key, value }) => { ui.answers = { ...ui.answers, [key]: value }; ui.ask = null; drawRead(); },
  view: v => { ui.view = v; ui.dock = null; ui.answers = {}; say(); draw(); }, old: d => { ui.old = d; ui.picked = []; ACTS.view('day'); }, jump,
  pick: key => { ui.picked = ui.picked.includes(key) ? ui.picked.filter(k => k !== key) : [...ui.picked, key]; say(); draw(); },
  start: () => press(d => { const old = L.load(store, ui.old).day; return old && L.start(d, old, ui.picked); }, () => { ui.view = 'day'; tidyUp(); }),
  ask: () => { ui.ask = { at: inBox().length > 1 ? 'all' : 0, said: [] }; drawRead(); },
  word: w => {
    const texts = inBox().map(v => v.is), { at, said, here } = ui.ask, run = L.hung(day, texts[at] ?? texts[0], texts), all = at === 'all' ? texts.map(() => w) : [...said, w];
    if (w === 'each') ui.ask = { at: 0, said: [] }; else if (w === 'later' && !here && run && !run.old && L.differs(day, run, texts[at])) ui.ask = { at, said, here: true }; else if (all.length < texts.length) ui.ask = { at: at + 1, said: all }; else return ACTS.paste(texts, all);
    drawRead();
  },
  paste: (texts, said) => {
    const lists = () => JSON.stringify(L.sorted(day).map(r => L.textOf(day, [r.id]))), before = lists(), known = day.runs.length, later = said.includes('later'); ui.ask = null;
    press(d => L.paste(d, texts, said), () => { Object.assign(ui, { view: later ? 'paste' : 'day', answers: {} }); draft(''); tidyUp(); if (known && !later && before === lists()) say('명단은 그대로예요'); });
  },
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
  const b = e.target.closest('[data-do]'); if (!b || b.disabled) return; const tap = { at: e.timeStamp, x: e.clientX, y: e.clientY, act: b.dataset.do };
  if (last && b.dataset.do !== 'later' && tap.at - last.at < (last.act === 'copy' ? 900 : 450) && Math.hypot(tap.x - last.x, tap.y - last.y) < 30) return;
  last = tap; ACTS[b.dataset.do](b.dataset.a == null ? undefined : JSON.parse(b.dataset.a));
});
page.addEventListener('paste', e => {                                          // one text behind the other: each begins on a line of its own. A piece of a line goes where she put the finger
  const box = e.target, text = e.clipboardData?.getData('text'); if (box.id !== 'text' || !text || !(/\n/.test(text.trim()) || L.isHead(text.trim()))) return; e.preventDefault();
  const { value, selectionStart: from, selectionEnd: to } = box, before = from && value[from - 1] !== '\n' ? '\n' : '', after = to < value.length && value[to] !== '\n' ? '\n' : '';
  box.setRangeText(before + text + after, from, to, 'end'); box.dispatchEvent(new Event('input', { bubbles: true })); page.querySelector('.ask')?.scrollIntoView({ block: 'nearest' });
});
page.addEventListener('input', e => { if (e.target.id === 'text') { ui.ask = null; draft(typed()); drawRead(); } else if (e.target.id === 'line') { ui.dock.line = e.target.value; known(); } });
page.addEventListener('keydown', e => { if (e.key === 'Enter' && e.target.id === 'line' && !e.isComposing) { e.preventDefault(); page.querySelector('footer .main').click(); } });
const look = () => { if (!read()) { if (ui.view !== 'paste') ui.view = 'day'; say(); draw(); } };
addEventListener('storage', e => { if (e.key == null || e.key === L.KEY + today()) look(); });
document.addEventListener('visibilitychange', () => { if (document.visibilityState === 'visible') look(); });
addEventListener('beforeinstallprompt', e => { e.preventDefault(); install = e; if (page.className === 'day' && !ui.dock) draw(); });
read(); draw();
if ('serviceWorker' in navigator) navigator.serviceWorker.register('sw.js').catch(() => { /* without it the page needs signal to open */ });
