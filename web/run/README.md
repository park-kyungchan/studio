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

A new state of a child: one line in `MOVES`, its name in `STATES`, its words in `DONE`, `BACK` and `STATE`, its place in `lane()`, a line in `textOf()`.

## What must stay true
- Every line that is not blank is a child or is refused with a reason; the number she counted in the chat must agree.
- Events are only appended. A press counts only when the store gives it back; if not, the child stays where it was and a red line says so.
- The end is refused while a child waits or rides. Whoever is marked as not riding is named above the button.
- An added child cannot be undone away, only marked as not riding: nobody leaves the list.
- A record that cannot be read is said to be there; it is never taken for "no run".

## What it cannot know
A child that is missing from the pasted list is missing here too. So the list in the chat stays the first list.
