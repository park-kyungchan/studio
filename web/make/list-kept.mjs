// Writes web/list/kept.js: the files of the page of the lists of a day that the phone keeps, each with its fingerprint. Run it after every change in web/list:
// node web/make/list-kept.mjs    (web/test/list.test.mjs fails while the list is older than the files; the browser takes a new list for a new version)
import fs from 'node:fs'; import path from 'node:path'; import crypto from 'node:crypto'; import { fileURLToPath } from 'node:url';
export const LIST = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../list');
const FILES = ['index.html', 'page.js', 'list.css', 'list.js', 'door.js', 'list.webmanifest', 'icon-192.png', 'icon-512.png'], print = s => crypto.createHash('sha256').update(s).digest('hex');
export function kept() {
  const files = Object.fromEntries(FILES.map(f => [f, print(fs.readFileSync(path.join(LIST, f)))]));
  return '// Written by web/make/list-kept.mjs. Do not edit: run it again.\nself.KEPT = ' + JSON.stringify({ version: print(JSON.stringify(files)).slice(0, 12), files }, null, 1) + ';\n';
}
if (process.argv[1] === fileURLToPath(import.meta.url)) fs.writeFileSync(path.join(LIST, 'kept.js'), kept());
