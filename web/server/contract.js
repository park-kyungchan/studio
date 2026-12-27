// The one door to the server: contract 2 (studio/contract/api.schema.json, DESIGN.md 15.2), by the address the page came from.
// What an answer means for the page is in day/wire.js. When the contract moves, change these two files.
//
// An answer that is none ends in a Fault. code: 'away' (nobody answered, or a gate in between), 'version_mismatch' (the server knows only another
// contract), 'denied' (at the door, with a state if the device is known: server/door.js), or the server's own word: 'unauthenticated', 'device_not_approved', 'device_cut_off', 'invalid_input' ...
export const CONTRACT = 2;
export class Fault extends Error { constructor(code, state = null) { super(code); this.code = code; this.state = state; } }

export function connect(send) {
  let count = 0;
  const open = () => send('POST', '/api/session', {});                      // a session that ended: a device that was let in once opens it again by itself
  const ask = async (method, path, body) => { let a; try { a = await send(method, path, body); } catch (e) { if (e.state !== 'ended') throw e; await open(); a = await send(method, path, body); } if (a.contract != null && a.contract !== CONTRACT) throw new Fault('version_mismatch'); return a; };
  return {
    session: () => ask('GET', '/api/session'), keep: () => ask('GET', '/api/keep'), day: date => ask('GET', '/api/day/' + date), usual: (period, weekday) => ask('GET', `/api/usual/${period}/${weekday}`),
    changes: (date, gen, after) => ask('GET', `/api/changes?date=${date}&gen=${gen}&after=${after}`), held: presses => ask('POST', '/api/held', { presses }),
    press: p => ask('POST', '/api/press', { press: p.press, action: p.action, input: p.input, saw: p.saw, was: p.was ?? null, proposal: null, line: !!p.line, pressed_at: p.pressed_at, clock_off: p.clock_off }),
    register: kind => ask('POST', '/api/devices/register', { kind }),
    number: () => Date.now().toString(36) + '-' + (++count).toString(36) + '-' + Math.random().toString(36).slice(2, 8),
  };
}
// device: which one this is; the invented service has no sign-in and reads it from the header, the real one knows it by its session
export const overHttp = (origin = '', device = () => 'phone') => async (method, path, body) => {
  let r, a; try { r = await fetch(origin + path, { method, cache: 'no-store', signal: AbortSignal.timeout(path.startsWith('/api/changes') ? 45e3 : 12e3), headers: { 'X-Contract': String(CONTRACT), 'X-Device': device(), ...(body ? { 'content-type': 'application/json' } : {}) }, body: body ? JSON.stringify(body) : undefined }); a = await r.json(); } catch { throw new Fault('away'); }
  if (r.ok) return a; throw new Fault(a && r.status < 500 && a.code || 'away', a && a.state);
};
// is the page itself still handed out? '?door' goes past what the device keeps (sw.js)
export const overDoor = (origin = '') => async () => { try { const r = await fetch(origin + '/index.html?door', { cache: 'no-store', signal: AbortSignal.timeout(12e3) }); return r.ok ? 'open' : r.status === 403 && (await r.json()).code === 'denied' ? 'shut' : 'away'; } catch { return 'away'; } };
