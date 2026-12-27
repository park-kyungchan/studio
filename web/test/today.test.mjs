// A van that leaves at another time, or not at all, TODAY: the text for the drivers never says that it stays so (order S8; it did, on 330a8f7).
import test, { after } from 'node:test'; import assert from 'node:assert/strict';
import { far } from './service.mjs'; import { readDay } from '../day/rules.js'; import { textFor } from '../day/text.js'; import { DAYS } from '../practice/academy.js';
const D = DAYS.usual; let S; after(() => S && S.stop());
test('changed for today is said to be for today', async () => {
  S = await far(); await S.practice(D, '12:40'); const { base } = await S.day(D), r = base.runs.find(r => r.run === 'h2'), was = { van: r.vanId, way: 'home', leaves: r.leavesAt, ends: r.endsAt, cancelled: false }, press = (kind, leaves) => ({ press: 'q1', action: 'run_set', date: D, at: 765, was, input: { run: 'h2', kind, date: D, van: r.vanId, way: 'home', leaves, ends: r.endsAt } });
  for (const p of [press('time_today', '15:55'), press('cancelled', r.leavesAt)]) { const day = readDay(base, [p], 770); assert.deepEqual(day.give(), ['h2']); assert.equal(day.lastingOnly('h2'), false, p.input.kind); const text = textFor(day, day.give()); assert.ok(text.includes('하루만') && !text.includes('매주'), text); }
});
