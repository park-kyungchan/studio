// Every word that she, a driver or a child sees or hears stands here and nowhere else. One voice: short, polite, "~어요".
//
// Four facts bind the words: under a name stands who IS CALLED before arrival, by the driver (round 4, Q28), not who picks up; "sent" is hers to say: the
// app only knows that a text was copied; somebody marked "not to be called" is only the wrong person to call, and no word may say more about him (C18);
// teachers call the children from the text in the chat (Q29), so the app calls nobody.
const DAYS = ['일요일', '월요일', '화요일', '수요일', '목요일', '금요일', '토요일'];
const closed = w => { const c = w.trim().charCodeAt(w.trim().length - 1); return c >= 44032 && c <= 55203 ? (c - 44032) % 28 : 0; };
export const josa = (w, withEnd, without) => w + (closed(w) ? withEnd : without);
const hour = m => ((m / 60 | 0) + 11) % 12 + 1;

export const short = m => hour(m) + ':' + String(m % 60 | 0).padStart(2, '0');                   // 3:50
export const said = m => hour(m) + '시' + ((m % 60 | 0) ? ' ' + (m % 60 | 0) + '분' : '');         // 3시 50분
// a van's time carries the half of the day where the two could be mistaken: always when a whole sentence says it, and in short when it is the morning, which no usual van knows
const half = m => m < 720 ? '오전 ' : '오후 ';
export const fully = m => half(m) + said(m), at = m => (m < 720 ? half(m) : '') + short(m);      // 오후 3시 50분; 3:50, 오전 3:50
export const dayName = n => DAYS[n];
export const date = iso => +iso.slice(5, 7) + '월 ' + +iso.slice(8) + '일';
export const label = k => k.name + (k.tell ? ' ' + k.tell : '');                                // two of one name carry what tells them apart
const call = k => k.tell ? label(k) : closed(k.name) ? k.name + '이' : k.name;                    // a name that ends in a consonant is called with one syllable more
const vans = r => at(r.leaves) + ' ' + r.van + '호차';
const others = more => more ? ' 외 ' + more + '명' : '';

// the order in which a mother's word is looked up: 가나다, and the letter a name begins with (a doubled one stands with its single)
export const inOrder = (a, b) => a.localeCompare(b, 'ko');
export const initial = name => 'ㄱㄱㄴㄷㄷㄹㅁㅂㅂㅅㅅㅇㅈㅈㅊㅋㅌㅍㅎ'[(name.charCodeAt(0) - 44032) / 588 | 0] || name[0];

export const quietCall = '전화 ?';                                                              // under a name while many are not known: it says so and does not shout
export const receiver = r => r.unknown ? '전화 누가?' : r.alone ? '혼자' : r.word;
const RELATIONS = { mother: '엄마', father: '아빠', grandmother: '할머니', grandfather: '할아버지', aunt: '이모', uncle: '삼촌', sibling: '형제자매' };
export const RECEIVERS = ['mother', 'father', 'grandmother', 'grandfather', 'aunt'];           // always offered; whoever else a child has comes behind them
export const relationWord = (relation, name) => RELATIONS[relation] || name || '다른 분';
export const van = r => r.van + '호차';
export const vanShort = vans;
export const vanSaid = r => fully(r.leaves) + ' ' + r.van + '호차';

export const app = {
  title: '학원 차 명단',
  toBeam: ['등원', '차'], homeBeam: ['하원', '차'], homeCaption: '하원 차 · 이름 밑은 도착 전에 전화받을 분', homeCaptionShort: '하원 차',
  toCaption: '등원 차', cameCaption: '등원 차 · 들어온 아이를 누르세요', moveCaption: '옮길 차를 누르거나, 이름을 끌어다 놓으세요',
  selfPlate: { to: ['걸어', '와요'], home: ['차', '안 타요'] }, fetched: '마중',
  noWayPlate: ['차가', '없어요'], noWay: '차 없음', notToday: '안 오는 날', homeBy: r => at(r.leaves),
  marks: { out: '빠짐', added: '새로 탐', other: '바뀜', absent: '안 와요', ready: '준비', gone: '가는 중', over: '끝', cancelled: '안 가요', waits: '보내는 중', written: '적어 둠' },
  came: m => short(m) + ' 왔어요', notKnown: '확인 전', due: '오는 중',
  knows: '아세요', sentMark: '오늘 보냄', closed: '쉬는 날이에요', noDay: '서버에 닿으면 명단이 나와요',
};

export const head = {
  today: (d, iso) => date(iso) + ' ' + d, usual: '평소 명단 그대로예요', tip: '이름을 끌어 다른 차에 놓아 보세요', changed: n => '오늘만 바뀐 아이 ' + n + '명',
  draft: '아직 명단이 아니라 초안이에요',
  noWay: (k, more) => ['집에 갈 차가 없어요', call(k) + others(more)],
  receiver: (k, more) => ['전화받을 분을 몰라요', call(k) + others(more)],
  notKnown: (k, more) => ['왔는지 확인 전이에요', call(k) + others(more)],
  uncalled: (k, more) => [k.receive.word + '께는 전화 안 해요', call(k) + others(more) + ' · 누구께 할까요?'],
  here: (k, more) => ['안 온다더니 왔어요', call(k) + others(more) + ' · 갈 차를 보세요'],
  vanGone: (k, r, more) => ['떠난 차에 태웠어요', call(k) + others(more) + ' · ' + vans(r)],
  sameName: (k, n) => ['이름이 같은 아이가 있어요', k.name + ' ' + n + '명 · 구별할 말을 적어 주세요'],
  noVanHome: d => ['집에 가는 차가 없어요', d + ' · 눌러서 만드세요'], holiday: (iso, d) => [date(iso) + ' ' + d, '공휴일이에요'],
  unsure: (k, more) => ['맞는지 한번 봐 주세요', call(k) + others(more)], calls: (today, week) => '전화 모름 · 오늘 ' + today + (week > today ? ' · 한 주 ' + week : ''),
  handed: ['복사만 했어요', '보냈는지 몰라요'], unsent: r => ['글 보내셨어요?', vans(r) + ' 곧 떠나요'],
  child: (k, to, home) => [label(k) + (k.place ? ' · ' + k.place : ''), '올 때 ' + (to || '걸어서') + ' · 갈 때 ' + (home || '차 안 타요')],
  childAbsent: k => [label(k), '오늘 안 와요'],
  childNoWay: k => [call(k) + ' 탈 차를 누르세요', '아직 집에 갈 차가 없어요'],
  van: r => [vans(r) + '에 타는 아이', '이름을 누르면 바꿀 수 있어요'],
  put: r => [vans(r) + '에 태울 아이', '이름을 누르면 이 차로 옮겨요'], putSelf: ['차 안 타는 아이', '이름을 누르면 차에서 빠져요'],
  absent: ['오늘 안 오는 아이', '이름을 누르세요'],
  came: ['지금 온 아이', '이름을 누르면 시각이 남아요'],
  look: (iso, d) => ['다음 주 ' + d + ' · ' + date(iso), '보기만 해요'],
  pull: k => [label(k), '차나 아래 칸에 놓으세요'],
  // what is still open on a draft, in the order in which she meets it; the numbers fall with every press
  draftBand: (d, open) => ['초안 · 아직 명단이 아니에요', open.length ? open.join(' · ') : '지난 ' + d + ' 두 번을 보고 짐작했어요'], left: { noWay: n => '차 없음 ' + n, unsure: n => '볼 아이 ' + n, calls: n => '전화 모름 ' + n, noVan: '집에 가는 차 만들기' }, draftConfirm: d => d + '\n평소로 정하기',
};

export const act = {
  absent: '안 와요', absentLong: '오늘 안 와요', back: '오늘 와요', came: '왔어요', undo: '되돌리기', alone: '혼자 가요', who: '전화\n받을 분', people: n => n + '명', done: '다 했어요', close: '닫기',
  copy: (n, who, more) => ['기사님 글 복사', who ? who + others(more) + ' · 명단 ' + n + '개' : '처음 주는 명단 ' + n + '개'], gathered: (kids, runs) => ['모은 글 복사', kids ? '바뀐 아이 ' + kids + '명' : '명단 ' + runs + '개'], weeklyChange: n => ['모은 글 복사', '매주 바뀐 차 ' + n + '대'], whole: ['오늘 글 복사', '하루 전체'], wholeLong: '오늘 하루 전체 복사', newChild: '새 아이', time: r => vans(r) + ', 떠나는 시각 바꾸기', copyOne: ['이 차', '글 복사'], pasted: n => ['보냈어요', '단톡방에 · 명단 ' + n + '개'], sent: '보냈어요', notSent: ['안', '보냈어요'], unmark: ['표시', '지우기'],
  quiet: ['지금은', '보낼 글이 없어요'], dayOff: ['쉬는 날', '보낼 글이 없어요'], daysOff: ['달력', '쉬는 날'], asks: ['기사님이 아세요?', '아직 확인 전이에요'], asksSent: ['글 보내셨어요?', '위에서 답해 주세요'],
  put: ['이 차에', '태우기'], off: '차 안 타요로', toAlone: '혼자로\n바꾸기', toAloneSaid: k => label(k) + ' 오늘 혼자 가요', seat: '빈자리',
  weekly: d => ['매주', d + '도'], otherDay: '다른 날', nextWeek: '다음 주', isDraft: '초안', toToday: '오늘로', answered: ['답이 왔어요', '기사님이 아세요'], phoned: ['전화로 말했어요', '기사님이 아세요'], reopen: '새로 열기',
};

const CHANGED = '그 뒤에 또 바뀌었어요';
// what the screen says after a press: [what happened, for how long, a line of its own, how it is said until the service has answered]. The fourth stands where the first says
// that something IS done; the others name her wish and hold in both cases. What stands under it meanwhile is `sending`
export const sending = { now: '보내는 중이에요', later: '적어 두었어요 · 닿으면 보내요', short: { now: '보내는 중', later: '적어 두었어요' } };
export const told = {
  receiverAll: (k, r, days) => [call(k) + (r.alone ? ', 혼자 가요' : ', 전화는 ' + r.word), null, everyOf(days)], right: k => [call(k) + ', 맞아요', null], tell: k => [label(k) + ', 이렇게 부를게요', null, '기사님 글에도 이렇게 나와요'],
  begun: (d, n) => [d + ' 집에 가는 차 ' + n + '대를 만들었어요', null, '이제 아이를 태워 주세요', d + ' 집에 가는 차 ' + n + '대 만들기'], stillReads: ['아직 읽고 있어요', null, '잠시 뒤에 다시 누르세요'],
  off: (days, state, row) => { const w = off.span(days, row), shut = state === 'closed'; return [w + (shut ? ' 쉬어요' : ' 수업해요'), null, shut ? '기사님께는 따로 말해 주세요' : '명단은 평소대로예요', w + (shut ? ' 쉬기' : ' 수업하기')]; },
  asksAgain: k => ['그사이에 또 바뀌었어요', null, (k ? call(k) + ', ' : '') + '지금 것으로 다시 골라 주세요'],
  absent: (k, runs) => [call(k) + (runs.length === 2 ? ', 올 때도 갈 때도 뺐어요' : runs.length ? ', ' + short(runs[0].leaves) + ' 차에서 뺐어요' : ', 오늘 안 와요'), 'today', '', call(k) + ', 오늘 안 와요'],
  back: k => [call(k) + ', 오늘 와요', 'today'],
  ride: (k, r) => [label(k) + ' → ' + vans(r), 'today'],
  self: (k, way) => [call(k) + (way === 'home' ? ', 차 안 타고 가요' : ', 걸어서 와요'), 'today'],
  receiver: (k, r) => [call(k) + (r.alone ? ', 혼자 가요' : ', 전화는 ' + r.word), 'today'],
  fetched: (k, r) => [call(k) + ', ' + josa(r.word, '이', '가') + ' 학원으로 와요', 'today'],
  stop: (k, s) => [call(k) + ', ' + s + '에서 내려요', 'today'],
  came: (k, m) => [call(k) + ', ' + said(m) + '에 왔어요', null], uncame: k => [call(k) + ', 왔다는 표시를 지웠어요', null, '', call(k) + ', 왔다는 표시 지우기'],
  given: ['보낸 글이에요', null, '차에 ✓가 붙었어요', '보냈다고 적기'], notSent: again => ['안 보낸 글이에요', null, again ? '다시 복사하세요' : '보낼 글 없어요', '안 보냈다고 적기'], unmarked: ['표시를 지웠어요', null, '다시 답해 주세요', '표시 지우기'], known: r => [vans(r) + ', 기사님이 아세요', null, '', vans(r) + ', 아신다고 적기'],
  undone: (k, what) => [(k ? call(k) + ', ' : '') + '‘' + what + '’ 되돌렸어요', null, '', (k ? call(k) + ', ' : '') + '‘' + what + '’ 되돌리기'], cameAgain: k => [call(k) + ', 다시 왔다고 적었어요', null, '온 시각은 지금으로 적혀요', call(k) + ', 다시 왔다고 적기'],
  weekly: (k, d, iso) => [call(k) + ', 매주 ' + d + '도 이렇게 해요', 'weekly', date(iso) + '에도 같아요'], confirmed: d => ['이제 ' + d + ' 평소 명단이에요', null, '다음 주에도 이대로 나와요'],
  over: r => [vans(r) + ', 운행 시간이 끝났어요', null], same: (k, r) => [call(k) + ', 이미 ' + vans(r) + '예요', null], sameReceiver: k => [call(k) + ', 이미 그렇게 되어 있어요', null], blocked: ['복사가 안 됐어요', null, '아래 글을 길게 눌러 복사하세요'],
  undonePart: (k, back, not) => [(k ? call(k) + ', ' : '') + back + ' 되돌렸어요', null, josa(not, '은', '는') + ' 그대로예요'], needsLine: ['서버에 닿아야 돼요', null, '잠시 뒤에 다시 누르세요'], changedMeanwhile: ['그사이 명단이 바뀌었어요', null, '다시 보고 정하세요'],
  born: k => [call(k) + ', 새로 적었어요', null, '집에 갈 차를 눌러 주세요', call(k) + ', 새 아이'], joined: k => [call(k) + ', 한 아이로 합쳤어요', null, '차와 전화받을 분을 한번 보세요'], apart: ['두 아이로 둘게요', null, '내리는 곳으로 구별하세요'],
  leaves: (r, m) => [r.van + '호차, ' + fully(m) + '에 떠나요', 'today'], cancelled: r => [vans(r) + ', 오늘 안 가요', 'today'], goes: r => [vans(r) + ', 오늘 가요', 'today'], sameTime: r => [vans(r) + ', 이미 그 시각이에요', null],
};
export const onlyToday = '오늘만 · 다음 주는 그대로', onlyTodayShort = '오늘만 바꿨어요';
export const undoes = { child_absent: '안 와요', child_back: '와요', ride_set: '차 바꾸기', receiver_set: '전화받을 분', came: '왔어요', came_undo: '왔다는 표시', driver_knows: '기사님이 아세요', draft_confirm: '평소로 정하기', short_name_set: '구별할 말', child_tell: '구별할 말', stop_set: '내리는 곳', run_set: '차 시각', new_van: '새 차', receiver_all: '전화받을 분', weekly: '매주', right: '맞아요' };

export const why = { changed_since: CHANGED, undo_not_possible: '되돌릴 수 없는 일이에요', not_found: '서버에 없는 일이에요', not_open: '그만둔 아이예요. 다시 다니면 오빠에게 말해 주세요', noVan: '그 차가 이날에는 없어요. 다른 차를 누르세요', noVanThen: '그 요일에는 그 차가 없어요. 그 요일에 있는 차로 다시 고르세요', noRideThen: '그 요일에는 차가 정해지지 않은 아이예요. 차부터 정해 주세요', ridden: '그 차에 아이가 타고 있어요. 아이를 먼저 다른 차로 옮기세요', run_over: '그 차는 운행 시간이 끝났어요', gone: '이제 명단에 없는 아이예요', settled: '다른 기기에서 먼저 답했어요', choose: '다른 기기에서 다르게 눌러서 바꾸지 않았어요', stale: '그 글이 명단과 달라요. 다시 복사하세요', press_conflict: '오빠에게 알려 주세요', invalid_input: '오빠에게 알려 주세요', child_exists: '벌써 적힌 아이예요', version_mismatch: '앱이 새로 바뀌었어요. 화면을 새로 여세요', role_denied: '이 일은 오빠가 해요', other: '오빠에게 알려 주세요' };
export const ask = { title: (r, phase, more) => [vans(r) + (phase === 'over' ? ', 운행 시간이 끝났어요' : phase === 'gone' ? ', 이미 떠났어요' : ', 곧 떠나요'), '바뀐 명단을 기사님이 아세요?' + (more ? ' (차 ' + more + '대 더)' : '')],
  sent: (at, who, more) => [short(at) + '에 복사한 글, 보내셨어요?', who ? who + others(more) + ', 그 글과 지금 명단이 달라요' : '그 글과 지금 명단이 달라요'] };
export const readyList = { late: { out: '방금 빠짐', added: '방금 탐' } };
// what she writes to her brother, who opens a device by its number
const openIt = n => n ? '‘' + n + '번 열어 줘’라' : '‘이 기기 열어 줘’라';
// no day to show: the sign on the wall says what happened and the one thing to do
export const door = {
  number: '번', reopen: '새로 열기', pc: '이 컴퓨터에는 명단을 두지 않아요. 급하면 폰에서 보세요.', waits: n => '누르신 것 ' + n + '개는 여기 그대로 있어요.',
  signs: {
    device_not_approved: { look: 'on-van1', sign: '잠김', numbered: true, words: n => ['오빠에게 ' + openIt(n) + '고 하세요', '오빠가 열면 이 화면도 저절로 열려요.'] },
    unauthenticated: { look: 'on-van1', sign: '잠김', numbered: true, words: n => ['오래 안 열어서 잠겼어요', '오빠에게 ' + openIt(n) + '고 하세요. 열리면 하던 대로 이어져요.'] },
    device_cut_off: { look: 'on-soot', sign: '닫힘', words: () => ['이 기기에서는 이제 쓸 수 없어요', '여기 있던 명단과 누르신 것은 모두 지웠어요. 다시 쓰시려면 오빠에게 말하세요.'] },
    login_unknown: { look: 'on-soot', sign: '잠김', words: () => ['이 계정으로는 들어올 수 없어요', 'Tailscale에 내 계정으로 들어왔는지 보세요. 그래도 안 되면 오빠에게 말하세요.'] },
    too_many_devices: { look: 'on-soot', sign: '잠김', words: () => ['기다리는 기기가 너무 많아요', '오빠에게 ‘안 쓰는 기기를 정리해 줘’라고 하세요.'] },
    version_mismatch: { look: 'on-van2', sign: '새 앱', words: () => ['앱이 새로 바뀌었어요', '아래를 누르면 새 화면이 열려요.'] },
    away: { look: 'on-warn', sign: '끊김', words: (n, since) => [(since ? since + '부터 ' : '') + '서버에 닿지 않아요', '인터넷과 Tailscale이 켜져 있는지 보세요. 닿으면 저절로 열려요.'] },
    other: { look: 'on-soot', sign: '잠김', words: () => ['서버가 받지 않아요', '오빠에게 알려 주세요.'] },
  },
};
export const line = {
  needs: '서버에 닿아야 합칠 수 있어요.',
  away: (m, n) => short(m) + '부터 서버에 닿지 않아요. ' + (n ? '누르신 것 ' + n + '개는 여기 있고, 닿으면 보내요.' : '명단은 그대로 쓸 수 있어요.'),
  trouble: { version_mismatch: () => '앱이 새로 바뀌었어요. 화면을 새로 여세요.', device_not_approved: n => '오빠가 다시 열어야 해요. ' + openIt(n) + '고 하세요.', unauthenticated: n => '오래 안 열어서 잠겼어요. ' + openIt(n) + '고 하세요.', device_cut_off: () => '이 기기에서는 이제 쓸 수 없어요.', too_many_devices: () => '기다리는 기기가 너무 많아요. 오빠에게 알려 주세요.', login_unknown: () => '이 계정으로는 들어올 수 없어요. 오빠에게 알려 주세요.', other: () => '서버가 받지 않아요. 오빠에게 알려 주세요.' }, kept: n => n ? ' 누르신 것 ' + n + '개는 여기 그대로 있어요.' : '',
  stopped: n => '서버가 잠시 멈췄어요. ' + (n ? '누르신 것 ' + n + '개는 여기 있고, 다시 열리면 보내요.' : '누르셔도 돼요. 여기 두었다가 다시 열리면 보내요.'), aside: n => '서버가 못 읽은 것이 ' + n + '개 있어요. 오빠에게 알려 주세요.',
};
// two devices said two things, or a copied text is older than the list: what is true now, what she pressed, and she says which
export const clash = {
  title: (k, more, every) => [call(k) + ', 두 가지로 눌렸어요', (every ? every + '은 ' : '') + '어느 쪽이 맞아요?' + (more ? ' (' + more + '개 더)' : '')], now: w => ['지금', w], mine: w => ['누르신 것', w],
  presence: { absent: '안 와요', none: '와요', back: '와요', came: '왔어요' }, ride: r => r ? vans(r) : null, self: '차 안 타요', fetched: '학원으로 와요', none: '차 없음', noTell: '구별할 말 없음', noStop: '내리는 곳 없음',
  text: '글이 지금과 달라요', lead: '복사하시는 사이에 명단이 바뀌었어요.', row: r => vans(r), is: '지금', was: '복사하신 글', nobody: '없음', again: '지금 명단으로 다시 복사', sent: '그 글을 벌써 보냈어요',
};

// a child she has never had: the name, then the grammar of every other child
export const child = {
  title: '새 아이', name: '이름', write: '적기', why: { empty: '이름을 적어 주세요.', long: '이름이 너무 길어요. 12글자까지 적어 주세요.', signs: '이름에는 글자와 숫자만 적어 주세요.' },
  twin: name => josa(name, '이라', '라') + '는 아이가 있어요', known: k => label(k) + ', 이 아이예요', other: '다른 아이면 구별할 말을 적으세요.', tell: '예: 3학년', whyTell: { empty: '구별할 말을 적어 주세요.', long: '12글자까지 적어 주세요.', signs: '글자와 숫자만 적어 주세요.' },
};
// two children who are both there: the word that tells them apart. It has no way back; correcting it is another press
export const tell = { title: n => josa(n, '이라', '라') + '는 아이가 둘이에요', one: k => label(k) + ', 구별할 말', lead: '한 아이에게 말을 붙이면 기사님 글에도 그 말이 나와요.', hint: '예: 3학년', write: '적기', open: '구별할 말 고치기', give: '이 아이에게 적기', why: { empty: '구별할 말을 적어 주세요.', long: '12글자까지 적어 주세요.', signs: '글자와 숫자만 적어 주세요.', taken: '다른 아이와 같은 말이에요. 다르게 적어 주세요.' } };
// a ride that the draft was not sure of
export const look = { title: k => label(k) + ', 이렇게 집에 가요?', note: '초안을 만들 때 확실하지 않았어요. 다르면 맞는 차를 누르세요.', right: '맞아요', who: '전화받을 분 · 내리는 곳', self: '차 안 타요', noCall: '전화받을 분 모름' };
export const chain = { left: n => n + '명 남았어요', last: w => '방금 ' + w, skip: '나중에' };
// a weekday without any van home
export const begin = { title: d => d + ' 집에 가는 차', lead: '차부터 만들고, 그다음 아이를 태워요.', like: (d, n) => d + '처럼 ' + n + '대', one: '한 대만 만들기', time: '떠나는 시각', write: '만들기', why: '시각을 적어 주세요.', there: '그 시각에 이 차가 벌써 있어요.', add: '집에 가는 차 더하기' };
// a press that counted for nobody: what lay under the finger had just changed, or she met the wall beside a name
export const missed = { changed: ['방금 바뀌었어요', '아직 안 눌렸어요. 다시 누르세요'], beside: ['살짝 빗나갔어요', '가운데를 다시 누르세요'], twice: ['두 번 눌렸어요', '한 번만 셌어요'] };
// what the service did not do. Every one stands here by name, with what it was and why, until she has read it
export const late = {
  title: n => ['누르신 것 ' + (n > 1 ? n + '개가 ' : '하나가 ') + '안 들어갔어요', '지금 화면에 있는 것이 맞아요'], newer: '그 뒤에 다른 기기에서 바꿨어요', read: '알겠어요', now: r => r.cancelled ? '지금 오늘 안 가요' : '지금 ' + at(r.leaves) + ' 출발', day: s => s === 'closed' ? '지금 쉬는 날' : '지금 수업해요', on: iso => date(iso),
  // p: the press; k: its child, or null; vanNo(id), run(id): as the day knows them, run may answer nothing
  what(p, k, vanNo, run = () => null) {
    const i = p.input, m = i.leaves && +i.leaves.slice(0, 2) * 60 + +i.leaves.slice(3), who = k ? label(k) + ', ' : '', r = i.run && run(i.run), days = i.scope === 'from_date' && i.weekdays ? everyOf(i.weekdays) + ' ' : '';
    if (p.action === 'undo') { const b = p.back; return b && b.action ? (b.action === 'run_set' ? late.what(b, k, vanNo, run) : who + '‘' + (b.input.scope === 'from_date' && b.input.weekdays ? everyOf(b.input.weekdays) + ' ' : '') + (undoes[b.action] || '누르신 것') + '’') + ' 되돌리기' : who + '되돌리기'; }
    if (p.action === 'run_set') return vanNo(i.van) + '호차, ' + (i.kind === 'cancelled' ? '오늘 안 가요' : at(m) + ' 출발'); if (p.action === 'day_closed') return date(i.date) + ', ' + (i.state === 'closed' ? '쉬어요' : '수업해요');
    if (p.action === 'ride_set') return (k ? label(k) : '') + ' → ' + days + (r ? vans(r) : i.mode === 'fetched' ? '학원으로 데리러 와요' : i.way === 'in' ? '걸어서 와요' : '차 안 타요');
    if (['driver_knows', 'list_given', 'list_handed', 'list_withdrawn'].includes(p.action)) { const all = (i.run ? [i.run] : (i.runs || []).map(x => x.run)).map(run).filter(Boolean), first = all[0] ? vans(all[0]) + (all.length > 1 ? ' 외 ' + (all.length - 1) + '대' : '') + ', ' : ''; return first + { driver_knows: '기사님이 아세요', list_given: '글 보냈어요', list_handed: '기사님 글 복사', list_withdrawn: '글 안 보냈어요' }[p.action]; }
    const what = p.action.startsWith('person_') ? '전화받을 분 ' + relationWord(i.relation, i.label) : p.action === 'place_new' ? '내리는 곳 ' + i.label : p.action === 'child_new' ? '새 아이 ' + i.label : p.action === 'choice_set' ? '두 가지 중 고르신 것' : undoes[p.action];
    return who + days + (what || '누르신 것');
  },
};
const DAY1 = '일월화수목금토', wd = iso => new Date(iso + 'T00:00:00Z').getUTCDay(), full = iso => date(iso) + ' ' + DAYS[wd(iso)];
// the calendar of the days off
export const off = {
  title: '쉬는 날', lead: '누르면 쉬고, 다시 누르면 수업해요. 옆으로 밀면 여러 날이에요. 기사님께는 따로 말해 주세요.', heads: [...DAY1], month: m => m + '월', week: { closed: ['한 주', '쉬기'], open: ['한 주', '수업'] }, before: '이전 다섯 주', after: '다음 다섯 주', lost: '서버에 닿지 않아요. 마지막으로 본 대로 보여요.',
  mark: (s, today) => !s.known ? '…' : s.closed ? s.kind === 'own' ? '쉬어요' : '공휴일' : today ? '오늘' : s.kind === 'public_holiday' ? '수업' : '', said: (iso, s) => full(iso) + ', ' + (!s.known ? '아직 읽고 있어요' : s.closed ? '쉬는 날' + (s.kind === 'public_holiday' ? ', 공휴일' : '') : '수업하는 날'), weekSaid: (days, go) => off.span(days, true) + (go === 'closed' ? ' 쉬기' : ' 수업하기'),
  span: (days, row) => days.length === 1 ? full(days[0]) : row ? date(days[0]) + '부터 ' + (days[0].slice(0, 7) === days.at(-1).slice(0, 7) ? +days.at(-1).slice(8) + '일' : date(days.at(-1))) + '까지' : date(days[0]) + ' 외 ' + (days.length - 1) + '일',
  askToday: '오늘도 쉬어요?', todayFact: '오늘 차와 명단이 모두 내려가요. 기사님께는 따로 말해 주세요.', yesToday: '네, 오늘도 쉬어요', noToday: '아니요',
};
export const rest = { sign: '쉼', why: (iso, kind) => kind === 'weekend' ? DAYS[wd(iso)] + '은 늘 쉬어요' : kind === 'own' ? '학원이 쉬는 날이에요' : '공휴일이라 쉬어요', next: d => '다음 수업은 ' + full(d.date) + '이에요.' + (d.first == null ? '' : ' 첫 차는 ' + fully(d.first) + '에 떠나요.'), openToday: '오늘 수업해요', openThat: '이날 수업해요', see: '쉬는 날 보기' };
export const holiday = { ask: iso => [date(iso) + ', 수업해요?', '공휴일이에요'], off: '쉬어요', on: '수업해요' };
// two entries, perhaps one child: what each has, and that joining is for good
export const same = {
  title: k => [call(k) + ', 두 번 적혀 있어요', '같은 아이예요?'], row: (r, k) => [r ? vans(r) : k.home.none ? '차 없음' : '차 안 타요', k.place, k.receive.unknown ? null : receiver(k.receive)].filter(Boolean).join(' · '),
  note: '합치면 되돌릴 수 없어요. 나중에 누르신 것이 남아요.', join: ['같은 아이예요', '하나로 합치기'], apart: ['다른 아이예요', '둘로 두기'],
};
export const time = { title: r => vans(r) + ', 오늘 몇 시에 떠나요?', lead: '오늘만 바뀌어요. 다음 주는 그대로예요.', other: '다른 시각', write: '바꾸기', not: '이 차는 오늘 안 가요', go: '이 차는 오늘 가요', why: '시각을 적어 주세요.',
  // a time that is past or no time for a van: she says whether she means it
  ask: m => fully(m) + '에 떠나요?', odd: { early: () => '오전이에요. 오후를 누르려던 건 아니에요?', late: () => '밤늦은 시각이에요.', past: now => '벌써 지난 시각이에요. 지금은 ' + short(now) + '이에요.', far: r => '원래는 ' + at(r.leaves) + '이에요. 두 시간 넘게 달라져요.' }, pm: m => fully(m + 720) + '이에요', asIs: '네, 그 시각이에요', again: '다시 적기',
};

const SHORT = { mon: '월', tue: '화', wed: '수', thu: '목', fri: '금', sat: '토', sun: '일' };
export const everyOf = days => days.length === 1 ? '매주 ' + SHORT[days[0]] + '요일' : days.map(d => SHORT[d]).join('') + ' 모두';
// the parts of one touch of hers, as she knows them: the weekdays, today, or the vans it made
export const partOf = (presses, vanNo) => { const days = [...new Set(presses.flatMap(p => p.input.scope === 'from_date' ? p.input.weekdays : []))].sort((a, b) => Object.keys(SHORT).indexOf(a) - Object.keys(SHORT).indexOf(b)); return [days.length && days.map(d => SHORT[d]).join('·') + '요일', presses.some(p => p.input.scope === 'today') && presses.length > 1 && '오늘', ...presses.filter(p => p.action === 'run_set' && p.input.kind === 'usual').map(p => short(+p.input.leaves.slice(0, 2) * 60 + +p.input.leaves.slice(3)) + ' ' + vanNo(p.input.van) + '호차')].filter(Boolean).join(', '); };
export const who = { today: '오늘만', title: k => label(k) + ', 전화는 누가 받아요?', hint: '도착 전에 전화받을 분이에요.', alone: '혼자 가요', other: '다른 분을 적으세요', write: '적기', stop: '내리는 곳', where: k => label(k) + ', 어디서 내려요?', newStop: '없는 곳은 여기에 적으세요', whyStop: { empty: '내리는 곳을 적어 주세요.', long: '20글자까지 적어 주세요.', signs: '글자와 숫자로 적어 주세요.' }, fetched: '학원으로 데리러 와요', uncalled: '전화 안 해요' };
export const slip = { title: '복사했어요', next: '단톡방에 보낸 뒤에 ‘보냈어요’를 눌러 주세요. 보냈는지 앱은 아직 몰라요.', same: '기사님이 가진 명단과 같아요. 안 보내셔도 돼요.', whole: '하루 전체예요. 보내시면 모든 차에 ✓가 붙어요.', before: '기사님께 보낼 글' };
export const vanSide = { way: r => (r.way === 'home' ? '하원' : '등원' + (r.place ? ' · ' + r.place : '')), next: '다음 차', sent: m => short(m) + '에 보냈어요', known: m => short(m) + ' 기사님이 아세요', nobody: '아직 아무도 없어요', cancelled: '오늘 안 가요', none: '오늘 더 떠날 차는 없어요', noneYet: '오늘은 아직 차가 없어요', under: all => all.map(vans).join(', ') + '는 아직 가는 중이에요', sending: '보내는 중', written: '적어 둠' };
export const days = { off: ['쉬는 날', '달력에서 보고 정하기'], title: '어느 날을 볼까요?', today: d => ['오늘', d], next: (iso, d) => ['다음 주 ' + d, date(iso) + ' · 보기만'], paint: '차 색', paintOf: v => v + '호차' };
export const confirm = {
  title: d => d + ' 평소로 정하기', lead: d => '앞으로 ' + d + '마다 이 명단으로 시작해요.', only: '오늘만 달라요 · 평소에는 안 넣어요', every: d => '고치신 차 · ' + d + '마다 이렇게 해요', none: '오늘만 다른 것은 없어요.',
  change: { absent: '오늘 안 와요', home: (k, r) => r ? '갈 때 ' + vans(r) : '차 안 타요', receive: k => (k.receive.alone ? '혼자 가요' : '전화는 ' + josa(receiver(k.receive), '이', '가') + ' 받아요'), stop: k => k.place + '에서 내려요' },
  toWeekly: '매주로', toToday: '오늘만', open: n => '차가 없거나 전화받을 분을 모르는 아이 ' + n + '명은 다음 주에도 그대로 표시돼요.', go: d => d + ' 평소로 정하기', wait: '서버에 묻고 있어요.', away: '서버에 닿아야 정할 수 있어요.',
};

// ---- the text for the chat of drivers and teachers. The clock runs to 24 there, because nobody can ask back
export const message = {
  out: '빠짐', added: '새로 탐', other: '바뀜', moved: '차 옮김', still: '그대로 탐', not: '안 탐', noStop: '내리는 곳 미확인', manyUnknown: n => '전화받을 분 미확인: ' + n + '명 (이름 옆에 적었어요). 혼자 가는 아이가 아니에요', unknown: '전화받을 분 미확인',
  who: r => r.unknown ? '전화받을 분 미확인' : r.alone ? '혼자' : r.word, when: r => r.leavesAt + ' ' + r.van + '호차', turned: (now, was) => '차 바뀜: ' + now + ' (전에는 ' + was + ')',
  run: r => r.leavesAt + ' ' + r.van + '호차' + (r.way === 'home' ? ' 하원' : ' 등원'), empty: '타는 아이 없음', cancelled: '오늘 운행 안 함',
  end: (iso, d, kind) => date(iso) + ' ' + d + { plain: ' 명단이에요.', today: ' 하루만 바뀐 명단이에요.', weekly: '부터 매주 이 명단이에요.' }[kind],
};

// ---- the practice around the scene (practice/); it is not part of the app
export const practice = {
  title: '연습 도구', lead: '앱 바깥이에요. 아이와 장소는 모두 지어냈어요.', time: '시각', days: { usual: '평소 월요일', draft: '초안 화요일' }, server: { on: '서버 끊기', off: '서버 잇기' }, solid: { on: '입체 끄기', off: '입체 켜기' }, restart: '처음부터', chat: '가짜 단톡방', close: '접기',
  stops: [['12:40', '전화'], ['14:30', '왔어요'], ['15:40', '10분 전'], ['16:55', '늦은 변경']],
  room: { title: '가짜 단톡방', lead: '연습용이에요. 여기에 붙여 보세요.', paste: '붙여넣기', type: '여기를 길게 눌러 붙이세요', send: '보내기', home: '학원 앱으로 돌아가기', driver: '2호차 기사님', reply: '네 알겠습니다', blocked: '글 칸을 길게 눌러 붙이세요' },
};
