// Why the server says "denied". To a device it knows it says the state along with it: waiting, ended (server/contract.js opens such a session again by itself)
// or cut_off. Only that last word makes a device wipe itself; nothing is ever concluded from silence or from the time that went by. Without a state:
//   the page itself is still handed out  ->  the login is known, this device is not: it asks once to be let in and gets the number her brother needs
//   the page is refused as well          ->  a login nobody knows, or a host that does not say who comes; what is on the device stays there
const STATES = { cut_off: 'device_cut_off', waiting: 'device_not_approved', ended: 'unauthenticated' };

export function makeDoor({ look, register, store, kind }) {
  let asked = false, running = null; const number = () => +store.getItem('studio-number') || null;
  async function find() {
    const page = await look(); if (page !== 'open') return page === 'shut' ? 'login_unknown' : 'away'; if (asked) return 'device_not_approved';
    try { const a = await register(kind()); asked = true; store.setItem('studio-number', String(a.device_num)); } catch (e) { if (e.code === 'too_many_waiting_devices') return 'too_many_devices'; if (e.code !== 'denied') return 'away'; if (e.state) return STATES[e.state] || 'other'; asked = true; }
    return 'device_not_approved';
  }
  return { get number() { return number(); }, opened() { asked = false; }, async why(state) { if (state) { asked = false; return STATES[state] || 'other'; } return running ||= find().finally(() => { running = null; }); } };
}
