// Writes web/run/kept.js: the files of the page of one run that the phone keeps, each with its fingerprint. Run it after every change in web/run:
// node web/make/run-kept.mjs    (web/test/run.test.mjs fails while the list is older than the files; the browser takes a new list for a new version)
import fs from 'node:fs'; import path from 'node:path'; import crypto from 'node:crypto'; import { fileURLToPath } from 'node:url';
export const RUN = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../run');
const FILES = ['index.html', 'page.js', 'run.css', 'run.js'], print = s => crypto.createHash('sha256').update(s).digest('hex');
export function kept() {
  const files = Object.fromEntries(FILES.map(f => [f, print(fs.readFileSync(path.join(RUN, f)))]));
  return '// Written by web/make/run-kept.mjs. Do not edit: run it again.\nself.KEPT = ' + JSON.stringify({ version: print(JSON.stringify(files)).slice(0, 12), files }, null, 1) + ';\n';
}
if (process.argv[1] === fileURLToPath(import.meta.url)) fs.writeFileSync(path.join(RUN, 'kept.js'), kept());
