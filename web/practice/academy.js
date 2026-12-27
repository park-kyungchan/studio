// The invented academy of the practice and of our own checks, in the form of the contract (studio/contract/api.schema.json, "academy"): 45 invented
// children, two vans, a Monday whose lists are usual and a Tuesday whose way home is only a draft. The invented service takes it by /test/reset.
// The academy that the contract's own cases use is another one: studio/contract/invented/academy.json.
import { addDays, weekday } from '../day/time.js';
import { WEEKDAYS } from '../day/wire.js';

export const DAYS = { usual: '2027-03-15', draft: '2027-03-02' };        // a Monday in term; the first Tuesday of March
const STOPS = ['은행나무 앞', '달빛마을 정문', '무지개길 끝', '파란 대문', '냇가공원', '별빛도서관', '할머니 댁'], SCHOOLS = ['새싹유치원', '햇살초', '냇가초', '언덕초'], PLACES = [...STOPS, ...SCHOOLS], placeId = label => 'p' + (PLACES.indexOf(label) + 1);
const UNCALLED = { 나루: 'father', 윤슬: 'father' };                          // persons marked "not to be called" for this child
const RUNS = `t1 1 to 13:30 13:45 새싹유치원|t2 2 to 14:10 14:25 햇살초|t3 1 to 15:00 15:12 햇살초|t4 2 to 15:30 15:45 냇가초|t5 1 to 15:50 16:05 언덕초|t6 1 to 16:30 16:45 언덕초|t7 2 to 16:50 17:05 냇가초
h1 1 home 15:15 15:30|h2 2 home 15:50 16:10|h3 1 home 16:10 16:25|h4 2 home 16:15 16:40|h5 1 home 17:00 17:20|h6 2 home 17:10 17:30|h7 1 home 17:25 17:45|h8 2 home 17:40 18:00|h9 1 home 17:50 18:10|h10 2 home 18:10 18:30|h11 1 home 18:20 18:40`.split(/[|\n]/).map(s => { const [run, van, way, leaves, ends, school = null] = s.split(' '); return { run, van: 'v' + van, way: way === 'to' ? 'in' : 'home', leaves, ends, school }; });
// name | what tells two of one name apart | in: run, or the time at which the child walks in | home: run, self, or fetched | stop | who is called ('-' alone, '?' not known)
const KIDS = `가람||13:20|self|2|-,가온||t2|h2|0|할머니,나래||14:00|self|1|-,나루||t2|h6|3|엄마,누리||t2|h2|0|엄마,다솔||t1|h2|3|?,다예||15:00|self|1|-,다온||t3|h4|1|엄마,단비||t5|h6|4|-,두리||t5|self|1|-,라온||t3|h7|0|-,마루||t4|h7|5|할아버지,미르||14:30|h4|2|-,바다||t4|h5|3|엄마,별이||t1|h1|4|엄마
보늬||t3|h4|5|할머니,보람||t5|h7|1|할머니,봄이||t1|h1|0|할머니,빛가람||t7|h11|2|아빠,빛나||t4|h5|5|아빠,사랑||t6|h9|2|엄마,새별||t5|h7|3|-,서리||14:00|h3|4|-,소담||t2|h2|2|-,소예||t7|self|0|-,솔비||t5|h8|5|엄마,슬아||t6|h10|0|아빠,시아||t3|h3|4|엄마,아라||t5|h8|1|할머니,아라찬||t7|h11|3|엄마
아름||t4|h5|0|엄마,여울||t5|h9|3|-,예솔||15:30|h6|2|-,윤슬||t5|fetched|4|엄마,은별||t2|h2|5|엄마,이든||t3|h3|2|할아버지,자람||t6|self|3|-,차온||t5|h9|0|이모,찬솔||t7|self|1|-,초롱||14:30|h5|4|할머니,하늘||t6|h10|5|엄마,하늘빛||t6|fetched|4|아빠,하람|2학년|15:00|self|1|-,하람|5학년|15:40|self|3|-,한별||t4|h5|2|-`.split(/[,\n]/).map((s, i) => { const [name, tell, come, home, stop, who] = s.split('|'); return { id: 'c' + String(i + 1).padStart(2, '0'), name, tell: tell || null, come, home, stop: placeId(STOPS[+stop]), who }; });
const RELATION = { 엄마: 'mother', 아빠: 'father', 할머니: 'grandmother', 할아버지: 'grandfather', 이모: 'aunt' };
// what the last two Tuesdays make one guess: two children have no way home, the others sit where they sat
const GUESS = { 미르: 'none', 보람: 'none', 가람: 'h2', 누리: 'h4', 나루: 'h5', 다온: 'h3', 두리: 'h6', 라온: 'h9', 바다: 'h6', 서리: 'h1', 소담: 'h1', 이든: 'h4', 예솔: 'h7', 초롱: 'self', 하늘: 'h11', 한별: 'h8', 다솔: 'h1' };

const FROM = '2027-01-04', PERIOD = 'spring', ride = s => /^[ht]\d/.test(s) ? { mode: 'run', run: s } : { mode: s === 'fetched' ? 'fetched' : 'self', run: null };
const receive = c => c.who === '?' ? { kind: 'not_known' } : c.who === '-' ? { kind: 'alone' } : { kind: 'call', who: c.id + '-' + RELATION[c.who] };
export function academy({ plain = false } = {}) {                            // plain: two of one name lose what tells them apart
  const people = KIDS.flatMap(c => [...new Set([RELATION[c.who], UNCALLED[c.name], 'mother'])].filter(Boolean).map(relation => ({ child: c.id, person: c.id + '-' + relation, relation, is_contact: relation === 'mother', may_call: UNCALLED[c.name] !== relation })));
  const label = r => r.kind === 'call' ? { kind: 'call', who: { id: r.who, label: null, relation: people.find(p => p.person === r.who).relation }, source: 'table' } : { ...r, source: r.kind === 'alone' ? 'table' : 'none' }, rides = [];
  for (const day of ['mon', 'tue']) for (const c of KIDS) {
    const way = (w, r, more) => rides.push({ period: PERIOD, child: c.id, weekday: day, way: w, ...r, ...more, from: FROM, to: null, source: day === 'tue' && w === 'home' ? 'last_two_weekdays' : 'table' }), school = RUNS.find(r => r.run === c.come), home = day === 'tue' && GUESS[c.name] || c.home;
    way('in', ride(c.come), { stop: school ? placeId(school.school) : null, receive: label({ kind: 'not_known' }) }); if (home !== 'none') way('home', ride(home), { stop: c.stop, receive: label(receive(c)) });
  }
  return {
    contract: 2, periods: [{ period: PERIOD, title: 'invented spring', spans: [{ from: FROM, to: null }], active: true, copied_from: null }], closed_days: [], vehicles: [1, 2].map(n => ({ van: 'v' + n, number: '12가 340' + n, seats: 12 })),
    places: PLACES.map(label => ({ place: placeId(label), label })), guardians: people.map(p => ({ person: p.person, label: null, phone: null })), children: KIDS.map(c => ({ child: c.id, label: c.name, tell: plain ? null : c.tell, birth_year: null, preschool: false, provisional: false })), child_guardians: people, short_names: [],
    runs: ['mon', 'tue'].flatMap(day => RUNS.map(({ school, ...r }) => ({ ...r, period: PERIOD, weekday: day, from: FROM, to: null }))), weekday_states: ['mon', 'tue', 'wed', 'thu', 'fri'].map(day => ({ weekday: day, in: 'usual', home: day === 'tue' ? 'draft' : 'usual' })), usual_rides: rides,
    persons: [{ person: 'u01', label: '원장', role: 'head' }, { person: 'u02', label: '관리자', role: 'keeper' }], devices: ['phone', 'pc'].map(d => ({ device: d, kind: d, state: 'approved', last_seen: null })),
    enrolments: KIDS.map(c => ({ enrolment: 'e-' + c.id, child: c.id, subject: 'music', joined: FROM, left: null, leave_reason: null, terms: [{ from: FROM, to: null, times_per_week: 2, weekdays: ['mon', 'tue'] }] })),
  };
}
// the drivers were told the usual lists a week before; of a draft they never heard
export function toldBefore(date) {
  const day = WEEKDAYS[weekday(date)], A = academy(), last = addDays(date, -7), runs = A.runs.filter(r => r.weekday === day && (day === 'mon' || r.way === 'in')), out = r => r.kind === 'call' ? { kind: 'call', who: r.who.id } : { kind: r.kind };
  return { press: 'told-' + last, action: 'list_given', was: null, proposal: null, line: true, saw: { gen: 1, day: 0 }, pressed_at: last + 'T12:00:00+09:00', clock_off: 0, input: { date: last, runs: runs.map(r => ({ run: r.run, leaves: r.leaves, van: r.van })), entries: A.usual_rides.filter(r => r.weekday === day && runs.some(x => x.run === r.run)).map(r => ({ child: r.child, run: r.run, stop: r.stop, receive: out(r.receive) })), without_text: true } };
}
