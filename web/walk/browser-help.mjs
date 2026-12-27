// Hands and eyes for the walk: real touches on the phone, a real mouse on the PC, every press counted, every scroll named.
import { launch } from '../../browser.mjs'; import { serve } from '../make/serve.mjs';
export { launch };

let clip = Promise.resolve();                                             // one browser has one clipboard: who copies has it alone until it was read
const alone = f => { const turn = clip.then(f, f); clip = turn.catch(() => {}); return turn; };

// Every visitor has a page and an invented service of its own, at one address. mate: a second device on the same service
let begun = 0, made = 0, missed = 0; process.on('exit', () => made && console.log(`presses ${made}, of these missed and pressed again ${missed}`));
export async function visit(b, size, hash = '', { motion = 'reduce', ratio, mate = null, given = null, name = '', until = '.piece', init = null, without = false } = {}) {      // given: a service that runs already (make/real.mjs); name: what its gate calls this device
  if (!/flat|auto/.test(hash)) hash += (hash ? '&' : '#') + 'solid';        // in 3D however slowly this PC draws it; '#auto' leaves it to the page, which goes on flat on a slow device (scene/metal.js)
  const home = given || (mate ? mate.home : await serve());
  const touch = size.w < 761, c = await b.newContext({ viewport: { width: size.w, height: size.h }, hasTouch: touch, isMobile: touch, deviceScaleFactor: ratio || 1, reducedMotion: motion, permissions: ['clipboard-read', 'clipboard-write'], locale: 'ko-KR', ...(name ? { userAgent: 'Mozilla/5.0 (Linux; Android 14) Chrome/140.0 Check/' + name } : {}) });
  if (given) await c.addInitScript(() => addEventListener('securitypolicyviolation', e => console.error('CSP ' + e.violatedDirective + ' ' + e.blockedURI + ' ' + e.sourceFile + ':' + e.lineNumber)));
  if (init) await c.addInitScript(init); if (without) await c.route('**/scene/aim.js', r => r.fulfill({ contentType: 'text/javascript', body: 'export const nameOf = () => ""; export const createAim = () => ({ holding: false, free: async () => {}, controls() {}, picture() {}, sure: () => true });' }));      // the rule of the press taken out, to see a check fail
  const p = await c.newPage(), errors = [], outside = []; p.setDefaultTimeout(60000);
  p.on('console', m => { if (['error', 'warning'].includes(m.type()) && !m.text().includes('GL Driver Message') && !(/Failed to load resource/.test(m.text()))) errors.push(m.text().slice(0, 300)); }); p.on('pageerror', e => errors.push(String(e.stack || e).slice(0, 500))); p.on('request', r => { if (!/^(data|blob):/.test(r.url()) && !r.url().startsWith(home.url + '/')) outside.push(r.url()); });
  await p.goto(home.url + '/' + hash); await p.waitForSelector(until, { timeout: 45000 }).catch(e => { throw new Error('the page did not open: ' + errors.join(' | ') || e); }); await p.waitForTimeout(500);
  const touchscreen = touch ? await c.newCDPSession(p) : null, V = { p, home, log: [], errors, outside, presses: 0, scrolls: 0, touch, size };
  p.on('response', async r => { if (r.request().method() === 'POST' && r.url().includes('/api/press')) try { const q = r.request().postDataJSON(); V.log.push([q.pressed_at.slice(11, 16), q.action, q.line, JSON.stringify(q.input).slice(0, 160), JSON.stringify(q.was).slice(0, 200), JSON.stringify(await r.json()).slice(0, 200)]); } catch { /* the page went */ } });      // the presses and their answers, for a step that breaks
  const settle = () => p.evaluate(() => new Promise(r => { let n = 4; const f = () => --n ? requestAnimationFrame(f) : setTimeout(r, 30); f(); })).then(() => p.waitForFunction(() => !document.querySelector('[data-busy]')));                    // four frames really drawn, however slow this machine draws

  // where a target stands, brought into sight by scrolling if need be, and proved to be the thing one really hits there
  V.find = async (sel, { edge = false } = {}) => {
    for (let i = 0; i < 12; i++) {
      const r = await p.evaluate(([sel]) => { const e = [...document.querySelectorAll(sel)].find(e => e.getClientRects().length); if (!e) return null; const r = e.getBoundingClientRect(), s = (() => { for (let q = e.parentElement; q; q = q.parentElement) if (/auto|scroll/.test(getComputedStyle(q).overflowY) && q.scrollHeight > q.clientHeight + 2) return q; return e.closest('.stage'); })(), v = s ? s.getBoundingClientRect() : { top: 0, bottom: innerHeight }, x = r.left + r.width / 2, y = r.top + r.height / 2, hit = document.elementFromPoint(x, y); return { x, y, up: r.top < v.top - 2, down: r.bottom > v.bottom + 2, scrolls: !!s && s.scrollHeight > s.clientHeight + 2, mine: !!hit && e.contains(hit), what: hit && (hit.className || hit.tagName), sx: v.left + 20, sy: (v.top + v.bottom) / 2 }; }, [sel]);
      if (!r) throw new Error('nothing on the screen: ' + sel); if (!r.up && !r.down && r.mine) return r;
      if (!r.what && !r.up && !r.down && i < 11) { await p.waitForTimeout(150); continue; }       // still on its way in
      if (!r.scrolls || (!r.up && !r.down)) throw new Error('covered: ' + sel + ' by ' + r.what);
      V.scrolls++; await p.evaluate(([sel, by]) => { const e = [...document.querySelectorAll(sel)].find(e => e.getClientRects().length); let q = e.parentElement; while (q && !(/auto|scroll/.test(getComputedStyle(q).overflowY) && q.scrollHeight > q.clientHeight + 2)) q = q.parentElement; q.scrollBy(0, by); }, [sel, r.up ? -160 : 160]); await settle();
    }
    throw new Error('never came into sight: ' + sel);
  };
  V.press = sel => /act=copy/.test(sel) ? alone(async () => { await press(sel); V.copied = await p.evaluate(() => navigator.clipboard.readText()); }) : press(sel);
  let tapped = null;
  const press = async (sel, again = 0) => { const s = await V.find(sel); await p.waitForTimeout(Math.max(160, tapped && Math.hypot(s.x - tapped.x, s.y - tapped.y) < 60 ? tapped.at + 700 - Date.now() : 0)); const t = await V.find(sel);      /* a person sees it before she presses it; sooner it is a press on what stood there before, and counts for nobody (scene/aim.js) */
    if (touch) await p.touchscreen.tap(t.x, t.y); else await p.mouse.click(t.x, t.y); tapped = { x: t.x, y: t.y, at: Date.now() }; V.presses++; made++; await settle();
    await p.waitForFunction(() => !document.querySelector('.top.sending') || !window.studio || studio.far, null, { timeout: 3000 }).catch(() => {});      /* "on its way" becomes "done" with the answer of the service: that is what a person reads */
    // the page says that this press did not count (parts/missed.js): she presses once more, as anybody would. A second time is a fault
    if (!again && await V.has('.missed')) { missed++; console.log('     missed once: ' + sel + ' ' + JSON.stringify(await p.evaluate(() => studio.aimed))); V.presses--; return press(sel, 1); } if (again && await V.has('.missed')) throw new Error('pressed twice for nothing: ' + sel); };
  V.name = (name, more = '') => V.press(`button.piece[data-name="${name}"]${more}`);
  V.van = run => V.press(`button.plate[data-run="${run}"]`);
  // one touch: take the child off its hook, carry it, let go
  V.pull = async (name, target) => {
    await p.waitForTimeout(160);
    const a = await V.find(`button.piece[data-name="${name}"][data-way="home"]`), at = async s => p.evaluate(s => { const r = document.querySelector(s).getBoundingClientRect(); return { x: r.left + r.width / 2, y: r.top + r.height / 2 }; }, s);
    const down = (type, x, y) => touchscreen.send('Input.dispatchTouchEvent', { type, touchPoints: type === 'touchEnd' ? [] : [{ x, y }] });
    if (touch) { await down('touchStart', a.x, a.y); await down('touchMove', a.x + 14, a.y + 2); await down('touchMove', a.x + 26, a.y + 4); } else { await p.mouse.move(a.x, a.y); await p.mouse.down(); await p.mouse.move(a.x + 26, a.y + 4, { steps: 3 }); }
    await settle(); const z = await at(target); if (touch) { await down('touchMove', (a.x + z.x) / 2, (a.y + z.y) / 2); await down('touchMove', z.x, z.y); await p.waitForTimeout(80); await down('touchEnd'); } else { await p.mouse.move(z.x, z.y, { steps: 5 }); await p.mouse.up(); } V.presses++; await settle();
  };
  V.clock = async t => { await p.evaluate(t => { delete document.documentElement.dataset.at; dispatchEvent(new CustomEvent('practice-clock', { detail: t })); }, t); await p.waitForFunction(() => document.documentElement.dataset.at); await settle(); };
  V.text = sel => p.evaluate(s => [...document.querySelectorAll(s)].filter(e => e.getClientRects().length).map(e => e.innerText).join('\n'), sel);
  V.has = sel => p.evaluate(s => [...document.querySelectorAll(s)].some(e => e.getClientRects().length > 0), sel);
  V.on = run => p.evaluate(run => [...document.querySelectorAll('button.piece[data-way="home"]')].filter(e => e.dataset.run === run).map(e => e.dataset.name), run);       // the names a person reads on that arm
  V.inVan = () => p.evaluate(() => [...document.querySelectorAll('[data-look] .rider')].map(e => e.dataset.name)); V.fetchNames = async run => { await V.van(run); const t = await V.inVan(); await V.press('[data-act=release]'); return t; };      // the names of a van that brings children: press it and read its windows
  V.all = () => p.evaluate(() => Object.fromEntries([...document.querySelectorAll('button.piece[data-way="home"]')].map(e => [e.getAttribute('aria-label'), e.dataset.run]).sort()));
  V.clip = async () => V.copied;
  V.zero = () => { V.presses = 0; V.scrolls = 0; }; V.fresh = async (day = 'usual', at = '12:40', plain = false) => { const n = String(++begun); await p.evaluate(d => dispatchEvent(new CustomEvent('practice-start', { detail: d })), { day, at, plain, n }); await p.waitForFunction(n => document.documentElement.dataset.begun === n, n); await settle(); V.zero(); };
  V.practice = async act => { const before = V.presses; if (touch) await V.press('[data-act=clock]'); await V.press(`.practice [data-act=${act}]`); if (touch && await V.has('.practice [data-act=close]')) await V.press('.practice [data-act=close]'); V.presses = before; };
  V.shot = name => p.screenshot({ path: 'out/' + name + '.png' }); // what has reached the server: its own list of the presses of the day (an undo stands there as "undone")
  V.api = async (path, device = 'phone') => (await fetch(home.url + path, { headers: { 'X-Device': device, 'X-Contract': '2' } })).json(); V.rows = async (date = '2027-03-15') => (await V.api('/api/day/' + date)).presses.map(r => ({ ...r, at: r.pressed_at.slice(11, 16) })).sort((a, b) => a.pressed_at < b.pressed_at ? -1 : 1);
  V.state = async () => JSON.stringify({ page: await p.evaluate(() => ({ word: document.querySelector('.word')?.innerText, sheet: studio.ui?.sheet, away: studio.line.away, trouble: studio.line.trouble, waiting: studio.line.waiting, idle: studio.line.idle, version: studio.data?.base.version, choices: studio.data?.base.choices, at: studio.now() })).catch(String), sent: V.log.slice(-6), rows: (await V.rows().catch(() => [])).map(r => [r.at, r.action, r.device, r.undone].join(' ')) });
  V.idle = async () => { await p.waitForFunction(() => window.studio && studio.line.idle, null, { timeout: 20000 }); await p.waitForTimeout(150); }; V.sent = async () => { await V.idle(); return V.rows(); };
  // the server out of reach, for the page and for a page that is opened anew
  V.confirm = async () => { await p.waitForSelector('[data-act=confirm]:not([disabled])'); await V.press('[data-act=confirm]'); await p.waitForFunction(() => !document.querySelector('[data-busy]')); await V.idle(); };
  V.cut = async on => { if (on) await p.route('**/api/**', r => r.abort()); else await p.unroute('**/api/**'); }; V.close = async () => { await c.close(); if (!mate && !given) home.stop(); };
  return V;
}
