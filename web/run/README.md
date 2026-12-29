# web/run: one van run on one phone

A child that nobody notices as left behind or not handed over is the harm that counts. This page carries one run against it, beside the list in the chat: who waits, who is in the van, who was handed over. No server, no login, no dependency; the names stay in the storage of that phone.

## The idea
A van seen from above stands across the screen, with a pavement on either side. Every child has one lane, in the order of the chat, and **where the name stands is where the child is**: left it waits, in the van it rides, right it was handed over. The press is always the place where the child goes next, so a second tap lands on the child itself and never on its next step. Solid is a child, white with an edge is something to press; the colour only repeats what the place and the words say. No lane moves with a press, and no clock changes or ends anything.

## Where things are
| File | One task |
| --- | --- |
| `run.js` | the list, the presses and what each allows (`MOVES`), the undo, the text for the chat, load and save. Pure |
| `page.js` | the screen; every press is one entry in `ACTS`, every change of the run goes through `press()` |
| `run.css` | the look; colours and sizes have their names at the top |
| `sw.js`, `kept.js` | the page opens without signal. After every change here: `node web/make/run-kept.mjs` |
| `../test/run.test.mjs` | `node --test web/test/run.test.mjs`; the hosted check runs it through `tests/test_run_page.py` |
| `../test/run.walk.mjs` | the same run in a real browser with pictures; by hand, needs Playwright |
| `../test/run.traps.mjs` | the ways a run once misled her, each in a real browser; by hand. A new one gets a `trap()` there before it is mended |

A new state of a child: one line in `MOVES`, its name in `STATES`, its words in `DONE`, `BACK` and `STATE`, its place in `lane()`, a line in `textOf()`.

## What must stay true
- Every line that is not blank is a child or is refused with a reason; the number she counted in the chat must agree.
- Events are only appended. A press counts only when the store gives it back; if not, the child stays where it was and a red line says so.
- The end is refused while a child waits or rides. A run of another day that is still open can only be put away (`away`): she is asked with the open children named, the record keeps that press and its time and none for the children, and the start screen names them in red until a later run is among the past ones. A run of today cannot be put away. Whoever is marked as not riding is named above the button of the end.
- A list belongs to the day it was written (`ui.day`, `day` in the draft): on another day it is emptied and the page says so. A start of another day cannot be taken back, only put away.
- In the text for the chat whoever is not handed over keeps the note in brackets, as it may say whom to call. The handed over do not: the text would seem to say to whom.
- A run without a typed heading keeps none; `headOf()` calls it by its own departure.
- When nobody waits and nobody rides (`due()`), the look at the back seats and the end are the main button under the thumb. Taps that go on where another button was never press it (`sameTap()`).
- A run that did not begin today says so on top, the van loses its colour, and every time carries its date. Every time shown goes through `when()`.
- A line whose name has a gap, a digit or a sign may be two children or a heading: she is asked (`asked`), at the start and at "+ 아이" (add a child). No message tells her the number of lines.
- The strip for a full van names everybody outside the screen who was not handed over, or counts them; it never cuts a name off without a word.
- An added child cannot be undone away, only marked as not riding: nobody leaves the list.
- A record that cannot be read is said to be there; it is never taken for "no run".
- Nothing removes a record. A run that is over goes under a key of its own (`PAST` and its departure) before the next one takes its place, and stands on the start screen under '지난 운행' (past runs). They stay on the phone until someone clears the browser's storage. A start that was taken back leaves a mark in its place (`CANCELLED`), so no record means lost: a window with an open run on its screen saves that again, but never over the mark or over another run.

## What it cannot know
A child that is missing from the pasted list is missing here too. So the list in the chat stays the first list. Nor does a change in the chat after the departure arrive here; the page says that at the departure and below the van.
