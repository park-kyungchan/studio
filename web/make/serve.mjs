// The page and the invented service at ONE address: node web/make/serve.mjs [port] [--now 2027-01-11T12:40:00+09:00]
// It starts python3 -m studio.fake beside itself, hands web/ out as it is and passes /api and /test on. Loopback only. The checks use it too.
// http://127.0.0.1:8080/            the service's own academy at its own time
// http://127.0.0.1:8080/#day=usual&at=16:55   begins the practice academy (practice/academy.js) at that minute; also day=draft, flat
import http from 'node:http'; import fs from 'node:fs'; import path from 'node:path'; import net from 'node:net'; import { spawn } from 'node:child_process'; import { fileURLToPath } from 'node:url';
const WEB = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..'), KIND = { html: 'text/html; charset=utf-8', js: 'text/javascript; charset=utf-8', css: 'text/css; charset=utf-8', woff2: 'font/woff2' };
const freePort = () => new Promise((ok, no) => { const s = net.createServer(); s.once('error', no); s.listen(0, '127.0.0.1', () => { const { port } = s.address(); s.close(() => ok(port)); }); });

export async function service(now = '2027-01-11T12:40:00+09:00') {             // the invented service alone
  const port = await freePort(), child = spawn('python3', ['-m', 'studio.fake', '--port', String(port), '--now', now], { cwd: path.dirname(WEB), env: { ...process.env, PYTHONPATH: path.dirname(WEB), PYTHONDONTWRITEBYTECODE: '1' }, stdio: ['ignore', 'ignore', 'inherit'] }), url = 'http://127.0.0.1:' + port; process.once('exit', () => child.kill());
  for (let i = 0; ; i++) { try { await fetch(url + '/api/session', { headers: { 'X-Device': 'phone', 'X-Contract': '2' } }); break; } catch (e) { if (i > 100 || child.exitCode != null) throw new Error('the invented service does not start: ' + e); await new Promise(r => setTimeout(r, 100)); } }
  return { url, port, stop: () => child.kill() };
}
export async function serve(port = 0, now) {
  const far = await service(now), server = http.createServer((q, r) => {
    const { pathname } = new URL(q.url, 'http://x');
    if (/^\/(api|test)\//.test(pathname)) { const up = http.request({ host: '127.0.0.1', port: far.port, path: q.url, method: q.method, headers: q.headers }, a => { r.writeHead(a.statusCode, a.headers); a.pipe(r); }); up.on('error', () => { r.writeHead(502); r.end(); }); r.on('close', () => up.destroy()); return q.pipe(up); }
    const file = path.join(WEB, pathname === '/' ? 'index.html' : path.normalize(decodeURIComponent(pathname))); if (!file.startsWith(WEB + path.sep) || !fs.existsSync(file) || !fs.statSync(file).isFile()) { r.writeHead(404); return r.end(); }
    r.writeHead(200, { 'content-type': KIND[path.extname(file).slice(1)] || 'application/octet-stream', 'cache-control': 'no-store' }); fs.createReadStream(file).pipe(r);
  });
  await new Promise((ok, no) => { server.once('error', no); server.listen(port, '127.0.0.1', ok); }); return { url: 'http://127.0.0.1:' + server.address().port, far, stop() { server.closeAllConnections(); server.close(); far.stop(); } };
}
if (process.argv[1] === fileURLToPath(import.meta.url)) { const at = process.argv.indexOf('--now'), s = await serve(+process.argv[2] || 8080, at > 0 ? process.argv[at + 1] : undefined); console.log(s.url); for (const sig of ['SIGINT', 'SIGTERM']) process.on(sig, () => { s.stop(); process.exit(0); }); }
