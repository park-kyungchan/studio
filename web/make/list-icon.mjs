// Draws web/list/icon-192.png and icon-512.png from list-icon.svg. By hand, after a change of the drawing, and before list-kept.mjs:
// PLAYWRIGHT=<folder of the package playwright> node web/make/list-icon.mjs
import fs from 'node:fs'; import path from 'node:path'; import { createRequire } from 'node:module'; import { LIST } from './list-kept.mjs';
const { chromium } = createRequire(import.meta.url)(process.env.PLAYWRIGHT ?? 'playwright'), browser = await chromium.launch();
const svg = fs.readFileSync(new URL('list-icon.svg', import.meta.url), 'utf8');
for (const size of [192, 512]) {
  const page = await browser.newPage({ viewport: { width: size, height: size } });
  await page.setContent('<style>*{margin:0}svg{display:block;width:100vw;height:100vh}</style>' + svg); await page.screenshot({ path: path.join(LIST, 'icon-' + size + '.png') });
}
await browser.close();
