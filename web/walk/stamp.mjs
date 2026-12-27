// make/kept.mjs on the check PC, for a server on which nothing of the page runs: bash web/make/on-pc.sh web/walk/stamp.mjs <dir>, then copy <dir>/kept.js to web/
import fs from 'node:fs'; import { keptFor } from '../make/kept.mjs';
fs.mkdirSync('out', { recursive: true }); fs.writeFileSync('out/kept.js', keptFor()); console.log('written: out/kept.js');
