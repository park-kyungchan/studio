// Writes web/kept.js: which files the device keeps, with the fingerprint of each. Run it after every change below web/: node web/make/kept.mjs
// test/kept.test.mjs fails while the list is older than the files; denied.html is for a login that gets nothing else, so no device keeps it; the browser takes the list for the sign of a new version.
import fs from 'node:fs'; import path from 'node:path'; import crypto from 'node:crypto'; import { fileURLToPath } from 'node:url';
const HERE = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..'), PARTS = ['kit', 'words', 'day', 'server', 'scene', 'parts', 'lib', 'kit/fonts'], KINDS = /\.(js|css|html|woff2|svg)$/;
export function keptFor(web = HERE) {
  const files = ['', ...PARTS].flatMap(d => fs.readdirSync(path.join(web, d), { withFileTypes: true }).filter(e => e.isFile() && KINDS.test(e.name) && !['sw.js', 'kept.js', 'three.entry.js', 'denied.html'].includes(e.name)).map(e => path.posix.join(d, e.name))).sort();
  const prints = Object.fromEntries(files.map(f => [f, crypto.createHash('sha256').update(fs.readFileSync(path.join(web, f))).digest('hex')])), version = crypto.createHash('sha256').update(JSON.stringify(prints)).digest('hex').slice(0, 12);
  return '// Written by make/kept.mjs. Do not edit: run it again.\nself.KEPT = ' + JSON.stringify({ version, files: prints }, null, 1) + ';\n';
}
export const stampKept = (web = HERE) => fs.writeFileSync(path.join(web, 'kept.js'), keptFor(web));
if (process.argv[1] === fileURLToPath(import.meta.url)) stampKept();
