// Opens the scene on the server it came from. With an invented service behind it (session.practice) the practice tools stand around it, and
// beside the address #day=usual&at=16:55 begins their afternoon at that minute; #day=draft, #flat, #device=pc. #solid: in 3D however slowly it is drawn. A device that was too slow for 3D (scene/metal.js) opens flat, and tries again after two weeks.
import { start } from './app.js';
import { makeClock } from './day/time.js';
import { Fault, connect, overDoor, overHttp } from './server/contract.js';
import { makeDoor } from './server/door.js';
import { PRESS, openLine } from './server/line.js';
import { makeRenew } from './server/renew.js';

const memory = new Map(), store = (() => { try { localStorage.setItem('studio-try', '1'); return localStorage; } catch { return { getItem: k => memory.get(k) ?? null, setItem: (k, v) => memory.set(k, v), removeItem: k => memory.delete(k), keys: () => [...memory.keys()] }; } })();
const said = new URLSearchParams(location.hash.slice(1)), device = said.get('device') || (matchMedia('(pointer: coarse)').matches ? 'phone' : 'pc');
const cable = { away: false, lose: false }, far = overHttp('', () => device), clock = makeClock(store);                 // cable: the practice pulls it out
const contract = connect(async (method, path, body) => { if (cable.away) throw new Fault('away'); const a = await far(method, path, body); if (cable.lose && method === 'POST') { cable.lose = false; throw new Fault('away'); } return a; });
const door = makeDoor({ look: overDoor(), register: contract.register, store, kind: () => device });
let app = null; const line = openLine({ contract, store, clock, door, locks: navigator.locks || null, changed: () => app && app.refresh(), told: (p, r) => app && app.heard(p, r) });
addEventListener('storage', e => { if (e.key == null || e.key.startsWith(PRESS)) line.heed(); });      // another page of this device pressed, or has sent
// who answers? A server that is only far away must not keep a phone from its day: after three seconds it opens with what it has
const LATE = {}, who = await Promise.race([line.session().catch(() => null), new Promise(r => setTimeout(r, 3000, LATE))]), invented = who && who.practice || store.getItem('studio-practice');
const practice = invented ? (await import('./practice/practice.js')).makePractice({ cable, line, clock, store, place: document.getElementById('practice') }) : null;
if (practice && (said.has('day') || said.has('at'))) await practice.begin(/^(draft|first-(mon|tue|wed|thu|fri))$/.test(said.get('day')) ? said.get('day') : 'usual', said.get('at') || '12:40');
const renew = practice ? null : makeRenew({ quiet: () => !!app && app.calm });     // the practice always reads its files anew
app = await start(document.getElementById('app'), { contract, line, clock, store, practice, solid: said.has('solid') ? 'always' : !said.has('flat') && !(Date.now() - store.getItem('studio-flat') < 14 * 864e5), late: who === LATE || line.away != null });
if (renew) { app.renew = renew; app.reopen = renew.now; } line.push(); globalThis.studio = app;                                     // checks ask it whether the line is idle
