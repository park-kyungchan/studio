// The first real morning, invented: an academy of exactly the shape that the first file has (order S5, numbers only), in the form of the contract. Every
// weekday is still a draft both ways, whom to call is mostly not known, a Friday has no way home yet, and 1 January is a holiday nobody has decided.
// test/first.test.mjs counts it. The practice begins it by V.fresh('first-mon' ... 'first-fri'); make/real.mjs puts one of its days on today.
export const FIRST = { mon: '2026-12-28', tue: '2026-12-29', wed: '2026-12-30', thu: '2026-12-31', fri: '2027-01-01' };
export const TWIN = '연두';                                                 // two children of this name, on one van, and nothing that tells them apart
const NAMES = `${TWIN} 온유 찬솔 해인 자람 윤슬 단비 이한 나래 슬찬 예슬 한결 조이 다온 도담 한별 지안 아라 소예 새봄 시아 루다 민들 별하 차온 로운 보늬 누림 솔아 태오 수안 서리 도윤 새론 지율 이든 연우 미르 가람 푸름 은별 마루 사랑 봄이 빛나 초롱 두리 바다 초은 아린 예솔 서윤 하늘 파랑 나루 마음 햇살 라율 여울 산들 꽃가람 해오름 한누리 새하늘 하늘빛 푸른솔 다은별 달보드 큰바다 나은솔 아라찬 도란이 ${TWIN}`.split(' ');
const SCHOOLS = ['새싹유치원', '햇살초', '냇가초', '언덕초', '달빛유치원', '은하수초'];
const PLACES = [...SCHOOLS, '정문', '후문', '은행나무 앞', '달빛마을 정문', '무지개길 끝', '파란 대문', '냇가공원', '별빛도서관', '할머니 댁', '솔숲아파트 3동 뒤편', '분수대 옆', '빵집 앞', '큰길 건너', '느티나무 쉼터', '언덕 아래', '우체국 앞', '꽃집 앞', '해님아파트 정문', '별님빌라', '돌담길 끝', '시장 입구', '물레방아 앞', '소나무길', '하늘채 1동', '하늘채 9동', '강변 산책로', '약국 옆', '노란 지붕집', '새마을회관', '육교 밑', '버드나무길', '첫째 골목', '햇살마을 후문', '도서관 뒤'];
// time van children, one day in a line
const IN = { mon: '13:30 1 11|13:40 2 3|14:10 1 5|14:20 2 4|15:00 1 2|15:10 2 1|15:50 1 6|16:40 2 4', tue: '13:35 1 6|14:05 2 4|14:40 1 8|15:20 2 3|16:00 1 5|16:45 2 2', wed: '13:30 2 7|13:45 1 5|14:30 2 1|14:50 1 4|15:30 2 6|16:10 1 3|16:50 2 5', thu: '13:40 1 9|14:15 2 6|15:00 1 4|15:40 2 5|16:20 1 8', fri: '13:30 1 4|14:00 2 7|14:35 1 10|15:10 2 3|15:50 1 5|16:30 2 2' };
const HOME = { mon: '15:10 1 8|15:30 2 5|16:00 1 4|16:20 2 3|16:50 1 2|17:10 2 4|17:40 1 2', tue: '15:20 2 6|16:10 1 5|16:55 2 7|17:35 1 4', wed: '15:10 1 4|15:35 2 3|16:15 1 6|16:40 2 5|17:15 1 2|17:40 2 5', thu: '15:05 1 8|15:30 2 5|16:05 1 4|16:35 2 3|17:05 1 6|17:40 2 2', fri: '' };
const LOOK = { mon: 6, tue: 4, wed: 9, thu: 23, fri: 0 };                    // rides home that the draft is not sure of ("please look")
const PERIOD = 'first', FROM = '2026-12-28', two = n => String(n).padStart(2, '0'), id = i => 'c' + two(i + 1), place = i => 'p' + (i + 1), after = (t, n) => { const m = +t.slice(0, 2) * 60 + +t.slice(3) + n; return two(m / 60 | 0) + ':' + two(m % 60); };
const TWINS = [0, 72], ALWAYS = [...TWINS, 1, 2], RIDERS = Array.from({ length: 39 }, (_, i) => i + 3), WALKERS = Array.from({ length: 30 }, (_, i) => i + 42);      // home on all four days; on two or three; without any way home
export const EVERY = NAMES[ALWAYS[2]];                                      // a child that comes home on four days, whom to call not known

export function firstAcademy() {
  const runs = [], rides = [], days = new Map(NAMES.map((_, i) => [i, new Set()])); let turn = 0, stay = 0, n = 0;
  for (const day of Object.keys(FIRST)) {
    const lay = (list, way) => list.split('|').filter(Boolean).map((s, i) => { const [leaves, van, load] = s.split(' '), run = `${day}-${way === 'in' ? 'i' : 'h'}${i + 1}`; runs.push({ period: PERIOD, weekday: day, run, van: 'v' + van, way, leaves, ends: after(leaves, 20), from: FROM, to: null }); return Array(+load).fill(run); }).flat();
    const homes = lay(HOME[day], 'home'), going = homes.length ? [...ALWAYS, ...homes.slice(4).map(() => RIDERS[turn++ % RIDERS.length])] : [], ins = lay(IN[day], 'in');
    const byVan = homes.length ? going.slice(0, ins.length - 10) : [...ALWAYS, ...RIDERS.slice(0, 17)], rest = Array.from({ length: ins.length - byVan.length }, () => WALKERS[stay++ % WALKERS.length]);
    const ride = (i, way, run, more) => { days.get(i).add(day); rides.push({ period: PERIOD, child: id(i), weekday: day, way, mode: 'run', run, stop: null, receive: { kind: 'not_known', source: 'none' }, from: FROM, to: null, source: 'last_two_weekdays', ...more }); };
    [...byVan, ...rest].forEach((i, k) => ride(i, 'in', ins[k], { stop: place(+ins[k].slice(-1) % SCHOOLS.length) }));
    const step = homes.length / Math.max(1, LOOK[day]), look = new Set(Array.from({ length: LOOK[day] }, (_, k) => Math.floor(k * step)));
    going.forEach((i, k) => { ride(i, 'home', homes[k], { stop: n % 9 === 4 && n < 99 ? null : place(SCHOOLS.length + (i * 7 + 11) % 34), ...(look.has(k) ? { please_look: true } : {}) }); n++; });
  }
  // whom to call at home: 27 a person, 3 alone, 73 not known
  const people = new Map(), home = rides.filter(r => r.way === 'home' && !ALWAYS.includes(+r.child.slice(1) - 1)).reverse(), by = new Map(); home.forEach(r => by.set(r.child, [...(by.get(r.child) || []), r])); let known = 27, alone = 3;
  for (const [child, mine] of by) for (const r of mine) { if (known) { known--; const relation = +child.slice(1) % 4 ? 'mother' : 'grandmother', person = child + '-' + relation; people.set(person, { child, person, relation, is_contact: true, may_call: true }); r.receive = { kind: 'call', who: { id: person, label: null, relation }, source: 'chat_export' }; } else if (alone) { alone--; r.receive = { kind: 'alone', source: 'chat_export' }; } }
  return {
    contract: 2, periods: [{ period: PERIOD, title: 'invented first week', spans: [{ from: FROM, to: null }], active: true, copied_from: null }], closed_days: [{ date: FIRST.fri, kind: 'public_holiday', state: 'undecided' }], vehicles: [1, 2].map(v => ({ van: 'v' + v, number: '12가 340' + v, seats: 12 })),
    places: PLACES.map((label, i) => ({ place: place(i), label })), guardians: [...people.keys()].map(person => ({ person, label: null, phone: null })), child_guardians: [...people.values()], short_names: [],
    children: NAMES.map((label, i) => ({ child: id(i), label, tell: null, birth_year: null, preschool: false, provisional: false })), runs, usual_rides: rides, weekday_states: Object.keys(FIRST).map(weekday => ({ weekday, in: 'draft', home: 'draft' })),
    persons: [{ person: 'u01', label: '원장', role: 'head' }, { person: 'u02', label: '관리자', role: 'keeper' }], devices: ['phone', 'pc'].map(d => ({ device: d, kind: d, state: 'approved', last_seen: null })),
    enrolments: NAMES.map((_, i) => ({ enrolment: 'e-' + id(i), child: id(i), subject: 'music', joined: FROM, left: null, leave_reason: null, terms: [{ from: FROM, to: null, times_per_week: Math.max(1, days.get(i).size), weekdays: days.get(i).size ? [...days.get(i)] : null }] })),
  };
}
