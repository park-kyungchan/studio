// The page and the REAL service at one address: node web/make/real.mjs [port]. On the check PC only: it starts a PostgreSQL (make/real.py), the service
// (python3 -m studio serve-app) on a Unix socket, and before it a small gate that does what Tailscale does: it adds the header with the login.
// Loopback only. Clocks run. The gate can also do what a line does: break for one device (cut), swallow what it sends without a word (hang), or the whole server goes away and comes back (kill, serve).
import http from 'node:http'; import fs from 'node:fs'; import os from 'node:os'; import path from 'node:path'; import { execFile, spawn } from 'node:child_process'; import { fileURLToPath } from 'node:url'; import { stampKept } from './kept.mjs';
const WEB = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..'), ROOT = path.dirname(WEB), HER = 'sister@example.test', wait = ms => new Promise(r => setTimeout(r, ms));

process.setMaxListeners(50);
export const TOO_LATE = 'too late in the day in Seoul: the vans of an afternoon no longer fit before midnight; after midnight it runs again';
export async function real(port = 0, { academy = null, weekday = 'mon', morning = false } = {}) {      // academy: another one than that of the contract (practice/first.js), with this weekday put on today
  // morning: the vans of today are laid out as if it were nine o'clock, so that a check about OTHER days runs at any hour
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'studio-real-')), sock = path.join(dir, 's'), list = path.join(dir, 'must-not-undo'), files = path.join(dir, 'web'), quiet = { cwd: ROOT, env: { ...process.env, PYTHONDONTWRITEBYTECODE: '1' } };
  fs.cpSync(WEB, files, { recursive: true });                              // a copy, so that a check can put a newer version there
  if (academy) fs.writeFileSync(path.join(dir, 'academy.json'), JSON.stringify(academy)); const base = spawn('python3', ['web/make/real.py', ...(academy ? [path.join(dir, 'academy.json'), weekday] : [])], { ...quiet, env: { ...quiet.env, ...(morning ? { STUDIO_REAL_AT: new Date(Date.now() + 9 * 36e5).toISOString().slice(0, 10) + 'T09:00:00+09:00' } : {}) }, stdio: ['pipe', 'pipe', 'inherit'] }); process.once('exit', () => base.stdin.end());
  const db = await new Promise((ok, no) => { let s = ''; base.stdout.on('data', d => { s += d; if (s.includes('\n')) ok(JSON.parse(s)); }); base.once('exit', c => { fs.rmSync(dir, { recursive: true, force: true }); no(new Error(c === 3 ? TOO_LATE : 'the database does not start: ' + c)); }); });
  await new Promise((ok, no) => execFile('python3', ['-m', 'studio', 'app', 'list-begin', list], quiet, (e, out, err) => e ? no(new Error('list-begin: ' + out + err)) : ok()));      // the service does not start without the list of what a restored copy must not bring back
  const S = { url: '', login: HER, today: db.today, files, dir, contract: 2, cut: new Set(), hang: new Set(), log: [], child: null };
  const who = q => (q.headers['user-agent'] || '').match(/Check\/(\S+)/)?.[1] || '';                 // the checks name their devices in the browser's own name
  const gate = http.createServer((q, r) => {
    if (S.cut.has(who(q))) return q.socket.destroy(); if (S.hang.has(who(q))) return; const headers = Object.fromEntries(Object.entries(q.headers).filter(([k]) => !k.startsWith('tailscale-'))); if (S.login) headers['Tailscale-User-Login'] = S.login;
    const up = http.request({ socketPath: sock, path: q.url, method: q.method, headers }, a => {
      if (q.url.startsWith('/api/')) S.log.push([who(q), q.method, q.url.split('?')[0], a.statusCode]);
      if (S.contract === 2 || !q.url.startsWith('/api/')) { r.writeHead(a.statusCode, a.headers); return a.pipe(r); }
      let s = ''; a.on('data', d => { s += d; }); a.on('end', () => { const { 'content-length': _, ...h } = a.headers; r.writeHead(a.statusCode, h); r.end(s.replace(/"contract": ?2/g, '"contract": ' + S.contract)); });      // a server that has moved on
    });
    up.on('error', () => { if (!r.headersSent) r.writeHead(502); r.end(); }); r.on('close', () => up.destroy()); q.pipe(up);
  });
  await new Promise((ok, no) => { gate.once('error', no); gate.listen(port, '127.0.0.1', ok); }); S.url = 'http://127.0.0.1:' + gate.address().port;
  S.serve = async () => {
    S.child = spawn('python3', ['-m', 'studio', 'serve-app', '--socket', sock, '--static', files, '--origin', S.url, '--log', path.join(dir, 'log')], { ...quiet, env: { ...quiet.env, DATABASE_URL: db.service, STUDIO_MUST_NOT_UNDO: list }, stdio: ['ignore', 'ignore', 'inherit'] });
    for (let i = 0; ; i++) { const up = await new Promise(ok => { const t = http.get({ socketPath: sock, path: '/index.html', headers: { 'Tailscale-User-Login': HER } }, a => { a.resume(); ok(a.statusCode === 200); }); t.on('error', () => ok(false)); }); if (up) return; if (i > 150) throw new Error('the service does not start'); await wait(100); }
  };
  S.kill = async () => { const c = S.child; if (!c || c.exitCode != null || c.signalCode) return; const gone = new Promise(ok => c.once('exit', ok)); c.kill('SIGKILL'); await gone; };
  S.app = (...args) => new Promise((ok, no) => execFile('python3', ['-m', 'studio', 'app', ...args], { ...quiet, env: { ...quiet.env, DATABASE_URL: db.admin, STUDIO_MUST_NOT_UNDO: list } }, (e, out, err) => e ? no(new Error(args.join(' ') + ': ' + out + err)) : ok(JSON.parse(out))));      // what her brother types on the host
  S.sql = q => new Promise((ok, no) => execFile('python3', ['-c', 'import sys\nfrom studio import db\nwith db.connect(sys.argv[1]) as c, c.tx(): c.execute(sys.argv[2])', db.admin, q], quiet, (e, out, err) => e ? no(new Error(err)) : ok()));      // for what only time does: a session that ends
  S.publish = async change => { change(files); stampKept(files); await S.kill(); await S.serve(); };      // new files on the server, as an update brings them
  S.stop = async () => { gate.closeAllConnections(); gate.close(); await S.kill(); base.stdin.end(); await new Promise(ok => { if (base.exitCode != null) ok(); else base.once('exit', ok); }); fs.rmSync(dir, { recursive: true, force: true }); };
  await S.serve(); return S;
}
if (process.argv[1] === fileURLToPath(import.meta.url)) { const s = await real(+process.argv[2] || 8090).catch(e => { console.log(e.message); process.exit(e.message === TOO_LATE ? 3 : 1); }); console.log(s.url + '   approve a device: DATABASE_URL=<admin> python3 -m studio app device-approve <number>'); for (const sig of ['SIGINT', 'SIGTERM']) process.on(sig, async () => { await s.stop(); process.exit(0); }); }
