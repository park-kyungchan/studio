# web/: what she sees and handles

The first scene of the app: one afternoon of two vans and 45 invented children, hanging as one great mobile. Everything below `web/` is made, repaired and judged by Opus 5.6 only (`ci/front-end.json`, once it is there). Plain ES modules, no build step, nothing loaded from outside. It speaks contract 2 (`studio/contract/`) to the address it came from: the real service (`python3 -m studio serve-app`; `make/real.mjs` runs both on the check PC) or, for the practice, the invented one (`python3 -m studio.fake`; `make/serve.mjs`). The rules behind it are `DESIGN.md` 3.1 and 4 (task directory, not in this repository).

## The idea, in seven sentences
1. Every child hangs **once**, from the van that brings it home, so all 45 names stand on one phone screen; what has left falls away and the rest grows.
2. Van 1 hangs at the left, van 2 at the right: the arms balance each other, and the side says which van it is.
3. **Looking changes nothing.** A van that is pressed parks on the road above the thumb and shows its children in its windows; a child that is pressed is selected. What changes something is a button that says so.
4. For many corrections there is a second wall: "not today" (or "put on this van") hangs the same children in the order of 가나다 (alphabetical), and there a name is one press. A van pressed THERE says where the next names go.
5. When the wall hangs itself anew the **names stand still at their new place at once**, on slips of paper; only the metal flies, behind them, in the order of the names.
6. Form says the state, words say it again, colour never alone: a crooked arm with a hollow name on its hook = the driver has another list; hollow metal = only a draft; ✓ on a van = sent today; ? = does he know?; yellow = waits for her.
7. Whatever she changes is for **today**; the usual changes only by "every Monday too" or by confirming a draft weekday.

## Where things are
| Path | One task |
| --- | --- |
| `kit/kit.js`, `kit/kit.css`, `kit/parts.js` | names of colours, sizes, type, movement and cuts of metal; the look; the small parts |
| `words/ko.js` | every word that anybody reads or hears, and the order of 가나다. Three facts at its top bind the words |
| `day/wire.js` | the words of the contract <-> the names used here (`in` = `to`), and the answers of the server as one `base` |
| `day/rules.js` | what is true today: `base` + the presses the server does not hold yet + time -> lists, what the driver has, warnings, who gets ready. Pure. It agrees with the service: `test/agree.test.mjs` plays every case of `studio/contract/cases` against both |
| `day/text.js` | the text for the chat, which drivers and teachers read: on top who was taken out or added, then time and van first, below it who rides. Pure; `test/text.test.mjs` holds it to `cases/text.json` |
| `day/time.js` | minutes and dates, and the clock: the server's time, carried on by the device |
| `server/contract.js` | the only door to the server; when the contract moves, change this file and `day/wire.js` |
| `server/line.js` | presses are kept on the device, each a record of its own, sent in order, count once; what the service did not do is kept as `late` until she has read it |
| `server/door.js` | why the server says "denied": it gives the state of a device it knows; for one it does not know this file finds out whether the device or the login is new |
| `sw.js`, `kept.js`, `server/renew.js` | the page's own files on the device, each with its fingerprint, and the quiet moment at which a new version takes over |
| `day/names.js` | what she types: names and stops, and when two are the same |
| `day/off.js` | the days off: which weeks a page of the calendar shows, what a day is, which days a press turns. Pure |
| `scene/layout.js` | what hangs where, on both walls. Pure |
| `scene/mobile.js`, `scene/metal.js`, `scene/flat.js`, `scene/hand.js` | letters and movement; the painter in 3D; the painter without; pulling with the finger |
| `scene/aim.js` | what a press means: the button that was drawn under the finger when it came down, or nobody |
| `parts/` | header, dock, strips, sheets, boards, van, `off.js` (the calendar of the days off), `rest.js` (the sign on a day off), and `door.js` (the sign on the wall when there is no day to show): each a function `(app) -> element` |
| `app.js` | joins them; holds what is held; the only place that makes a press |
| `practice/` | clock, draft weekday, dead server, pretended chat, `academy.js` (45 invented children, given to the invented service by `/test/reset`) and `first.js` (the first real week: 73 children, everything a draft; `#day=first-mon` to `first-fri`). Stands OUTSIDE the app and is made only when the session says `practice` |
| `walk/` | `off.mjs` (order S9: her days off); `unsaid.mjs` (order S8: nothing refused unseen, nothing done before it is); `stamp.mjs` (kept.js, made on the check PC); `finger.mjs` (order S6: never the wrong child); `miss.mjs` (order S7: what she sees when a press does not count); the browser checks, each visitor with an invented service of its own: `walk.mjs` (the Lead's table as a script), `own.mjs`, `repair.mjs` (order S2), `round4.mjs` (the cases of order S3); `first.mjs` (order S5: the first real week, invented); `real.mjs` (orders S4, S5) against the real service with running clocks; `browser-help.mjs` (hands and eyes), `pictures.mjs` |
| `lib/`, `kit/fonts/` | three.js 0.182 (a cut, MIT) and two typefaces (OFL), each with its licence. `lib/three.entry.js` says what the cut holds |

## What the app remembers between two presses (`ui` in `app.js`)
| Name | Means |
| --- | --- |
| `held` | `null`, or `{ kind, id }`: `child` (selected), `absent` and `put` (the wall of names, and what a name press does: `put` carries a run or `self-home`), `came` |
| `van` | the run whose van is open. Looking only |
| `sheet` | the open sheet of paper: a name in `SHEETS` |
| `work` | `null`, or `{ kind: 'look' \| 'calls', later, last }`: she answers for one child after the other, and `next()` puts the next one there; `later` = the ones she put off |
| `every`, `only` | "on every day it comes": said once for all children nobody is known for (`every`), or for one child that has somebody (`only`) |
| `born`, `into` | the child she has just typed in, until its way home, who is called and its stop are said (`grow()` opens the next question); the van or wall it was typed for |
| `say` | what the header says about the last press, for 20 s; `on` = the presses it speaks of that the service has not answered yet |
| `odd` | a time she typed that is asked about (`oddTime` in `day/time.js`) |
| `off`, `offAt` | the open calendar (`page`, `ask` = days that include today and wait for her yes, `lost` = the server did not answer); what a date is, her unanswered press included |

`app.names` says whether the wall of names hangs. Everything else is computed anew from `app.day` in `refresh()`; nothing is patched.

## What the driver has (the part that is easy to break)
- He **has** the last text she marked as sent, or the last list he was known to know; else what he was told on an earlier day: the usual, or a lasting change once it was told. So an exception of last Monday asks nothing today, and a change "every Monday" asks until it was told once.
- The table is `DESIGN.md` 4.4; the service computes it, and `day.needs(run)` computes the same for what the service has not heard yet: `give`, `confirm_pasted` (did you send it?), `ask_driver` (does he know?). It is the only place that decides what a run asks.
- **Nothing pushes her** before a run is 20 minutes away: `day.give()` (every run that differs from what he has) then waits as one quiet line in the dock, for one text at the end. From that minute `day.urgent()` is true and the strip asks.
- `day.whole()` = every run that is not over: the whole day as one text, at hand also when nothing asks (`copy-day`: in the dock, or with "another day"). Marked as sent, it tells every run in it.
- `day.handed()` = the runs whose copied text still fits and is not marked as sent; `day.unconfirmed()` = the texts it asks about; `day.ask()` = where he has to know; for a child put on a van that had left until he knows.
- The person marked "not to be called" for a child stands in no text: the child stands out until she names another. Nothing says that anybody may not take a child, and nothing blocks (`test/kit.test.mjs`, "words that are gone").
- **The time is read before the day.** `seen` may lie before the line of 20 minutes, or before the departure, and the day behind it. So where the service itself asks (`asks`, `gone`), its word goes before the time (`beforeLine`, `beforeLeft` in `day/rules.js`); otherwise the question stays away for good, because the page remembers the wrong list.

## When the server says something else
- `stale` (a text copied from an older list): the sheet `clash` shows what is true and what she copied. `choose` (two devices, two answers): the strip `choice`; until she chose, the server's value holds. Everything else that is not done: the strip `late`, and the screen goes back to what is true.
- Away: the line under the header says since when and how many presses wait. A phone shows the last day it read; a PC keeps no lists and, opened without the server, shows only that. Another contract version: it says so and keeps the presses.

## The door, and the page without a server
- `denied` with a `state`: `cut_off` = **the device wipes itself**, and nothing else ever makes it do so; `waiting` = the sign with its number; `ended` = `server/contract.js` opens the session again (`POST /api/session`) and asks once more, she sees nothing of it. Without a state: the page is still handed out = a device the server does not know (new, or its cookie is gone): it registers once and shows its number; the page is refused too = an unknown login, or a host that does not say who comes, and everything on the device stays.
- Every beat (5 s) asks again, so whatever was shut opens by itself.
- "Every such weekday" (`from_date`) sends as `was` the usual value she saw (`pressedUsual`), never today's.
- A phone without an answer after 3 seconds opens with the day it keeps. A PC shows the sign.
- **After every change below `web/`: `node web/make/kept.mjs`.** `test/door.test.mjs` fails while `kept.js` is older than the files. The practice keeps no files.
- A new version waits until `app.calm`: nothing held, open, said or on its way, and 20 seconds without a touch.

## A child she has never had
On the wall of names, "새 아이" (new child): the name, then the grammar of every other child. A name that is there already asks whether it is the same child; if not, a word that tells them apart is asked for, because the contract takes that word (`tell`) only together with a new child. Two who are there already get it by `child_tell` (sheet `tell`): no way back, another press corrects it. Two entries of one name without such a word ask "the same child?" (`day.twins()`); "two children" is remembered on that device only, the contract has no place for it.

## The first weeks: much is not known, and nothing shouts
- **One thing first.** `parts/header.js` `message()` holds the order: holiday not decided (strip `holiday`), no van home on this weekday, children without a way home, two of one name, rides the draft was not sure of. The band of the draft counts what is left; its button becomes black when nothing of that is left.
- **Whom to call is not known**: up to three such children (`FEW` in `day/rules.js`) are yellow and stand on top. More are a stock (`day.loud` is false): `전화 ?` (call: ?) under the name in the colour of the van, one count in the band or on top, and the press on it goes through them. **The text for the driver never gets quieter**: every such child carries `전화받을 분 미확인` (person to call not confirmed), and with more than three the first line says how many and that they do not go alone. A stop that is missing is said there too.
- **For every day it comes**: the sheet `who` asks "today only" or the weekdays by name. `receiveAll()` sends one press for all weekdays that have the same earlier value. Presses that are one act of hers carry the same `act`, and one undo takes all of them back.
- **"Right"** for a ride with `please_look` is a `ride_set` of the same ride from today on; that takes the mark off. A weekday that is confirmed forgets whom to call for a marked ride unless the press says "usual": `app.keeps()`.
- **A weekday without a van home**: the sheet `begin` makes vans like those of another weekday, or one; `run_set` of kind `usual`, a draft until she confirms the weekday.
- **A question is answered with the "now" it showed** (`was` of `choice_set`). If that no longer holds the server asks again with a new number; the page says so in one line. Without that `was` it would ask for ever.
- `denied.html` is what the service itself sends to a login it does not know. It stands alone: no script, no other file; it is not in `kept.js`.

## A press goes to what is seen, or to nobody (`scene/aim.js`)
- The page keeps **pictures** of itself: after every change of places (`drawn` of the mobile, the end of `refresh()`), where each button stands and what is held (`stand` in `app.js`: child, sheet, van, wall). A press counts when every picture that may have stood before her, from the finger's coming down to its lifting, says the same button and the same `stand`. A picture may still have stood there until `MOVE.seenMs` after its successor was drawn. Otherwise nothing is done, and it **says so where the finger is** (`parts/missed.js`): a ring where she pressed, a slip of paper beside it that shakes its head: "it has just changed, press again", or, when she met the wall beside a name, "just missed". The slip never lies on the place itself.
- **Only what the press depends on can stop it.** A name on the wall is that child whoever is held (`stand.wall`); a van, the bar and a sheet act on the child in the header (`stand.all`). `studio.aimed` says why the last press did not count.
- **A device too slow for 3D goes on flat** (`paced` in `scene/metal.js`): the middle of twelve pictures over 100 ms, first with the coarsest picture, then flat, with all that is held and open; it remembers that for two weeks. `#solid` keeps 3D whatever it costs (every walk in 3D asks for it), `#auto` in a check leaves it to the page.
- **A button is known by its name** (`nameOf`): its `data-act`, whom or what it is for, and its words. A strip whose buttons read alike for two questions says which one it is in `data-about`.
- **While the finger is down nothing that happens by itself changes the page.** Whatever comes after an `await` calls `app.refresh()`, never `refresh()`, or waits for `aim.free()` first; a finger that was lifted counts as down until its click has come. (Before, the page was renewed between the lifting and the click: a child that had just moved there was taken.)
- What slides in (`fresh`) can be pressed once it stands. A press by keyboard has no place and always counts.
- `walk/finger.mjs` proves it: a processor six times slower, a second device, pictures of its own. `ARGS=without` takes the rule out, and then it must fail.

## Several questions, several answers
- What the service refuses, however it was pressed, stands in the strip `late` (next section).
- "From now on" asks once for each weekday. `choices` carry `weekday`; the strip names it ("매주 월요일", every Monday), `choice_set` sends it back, and an answer settles only its own (`question` in `day/rules.js`). The questions of one press stand one after another, in the order of the week.
- One touch that was several presses (`act`) is taken back as several. `undid()` waits for the last answer and then says by weekday what went back and what did not (`K.partOf`).
- **A detour, until the service is repaired:** `pressBack()` in `app.js`. The real service refuses (`changed_since`) to take back a lasting receiver of a ride marked `please_look`, because `current_usual_rides_for_target` in `002_van.sql` leaves that mark out. The weekdays that still hold what she pressed go back by the opposite press. Case `first` of `walk/real.mjs` fails without it.

## Nothing unsaid (order S8, `walk/unsaid.mjs`)
- **Not done is never unseen.** The line writes `late` in the same moment in which a press stops waiting. The strip hangs right under the header, over every wall and sheet, names every such press, what it was, why, and what holds now, and stays, also over a reload and on both pages of one device, until she presses "알겠어요" (I see). Only an answer that asks again by itself is taken out (`line.read` in `app.js`): a question asked anew, the sheet `clash`, an undo that went back another way.
- **Done is said when the service has said it.** Her wish stands on the wall at once. `app.say(words)` belongs to the presses of that very touch (`touch`): until all are answered the header shows the wish (the fourth word of an entry in `told`, where the first one claims that something is done) and under it "보내는 중이에요" (on its way) or "적어 두었어요" (written down), letters on a dotted line. A van gets its ✓ with the answer, a name on the wall the dotted line only after 0.7 s. `waits` in `day/rules.js` carries it.
- **One act of hers is one undo**: presses made by one touch carry one `act`. The button carries the number of the press that it names, and takes back that one or nothing. An arrival that "not today" had deleted cannot be undone at the service: it is written anew, with the time of now, and the words say so.
- **A second tap is no second answer**: within 600 ms at the same place it counts for nobody and says "두 번 눌렸어요" (pressed twice). Writing in between ends that.
- **First which copy, then the presses.** Before it sends, the line knows for 15 s at most which generation the server holds; the beat of 5 s keeps that fresh, so a press of the ordinary day waits for nothing. Two pages of one device send one at a time (`navigator.locks`).
- **Times**: `at()` for a van in short (the morning is always named), `fully()` in a sentence. A time she types that is past, before noon, after ten in the evening or two hours away is asked about, never refused.
- That a van has arrived the page does not know, only that its time is over; no word may say more.

## Her days off (order S9, `walk/off.mjs`)
- **Where**: "다른 날" (another day), then "쉬는 날" (days off). The ordinary day pays nothing: no strip, no request; the calendar is read only when it is opened.
- **How**: one press turns a day, the button at the end of a wire a week, a finger sideways a stretch. Three presses for a day as for a week, one back. Only closing today is asked about, because it takes down the lists of today. Opening a week leaves its public holidays closed; a holiday is opened by a press on it alone.
- **Three kinds, three forms**: hers is dark metal, a public holiday a red frame, a weekend only a number; nobody can open a weekend here, but one for which the service holds vans is an ordinary day (`rest` in `day/rules.js`).
- **What the service lacks**: one answer for a span. `readOff` asks `/api/day/<date>` for each weekday, five at a time; `closed` in `server/line.js` keeps what was read, so the calendar stands at once and without a line. A change made on the other device is seen when the calendar is opened or paged.
- **The page tells no driver and no parent of a day off.** It says so where she closes it.

## How to add a part
1. **Words first**, in `words/ko.js`. Would a woman who never saw the app have to ask what it means? Then find another word. Checks quote words: after a change look for the old one in `walk/` and `test/`.
2. **What it knows** comes from `app.day` (`day/rules.js`). If a fact is missing, compute it there and test it in `test/telling.test.mjs`. Never keep a second copy of a list.
3. **How it looks** is a function in `parts/`, built from `button`, `sheet`, `choices`, `note`. A new colour, size or speed gets a name in `kit/kit.js`; a number written into a part is a fault. An element that comes and goes in the column of sheets carries `data-sheet`, `data-look`, `data-next` or `data-ask`: by it `swap()` knows what is new and moves only that.
4. **What it does** is one method in `app.js` that calls `app.send(action, input, was)` and `app.done(words)`. The action has to be in the contract, and `fold` in `day/rules.js` lays it over the day until the server holds it; `test/agree.test.mjs` shows whether both mean the same. A press that would change nothing is not made: say so instead.
5. **Give every button a `data-act`**: tests find it by that name.
6. **Prove it** in `walk/own.mjs` by pressing what stands on the screen, on both sizes. A repair gets a check that fails before it.

Something new that hangs: add an arm or a mark in `scene/layout.js`; both painters draw it without a change as long as it is a piece, a plate or a wire.

## Rules that hold
- Names 16 px or more, targets 44 px, no name covered, no text under 12 px. The walk checks it at four times of the day.
- No wire runs through a letter: arms hang from each other through the gaps between pieces (`cord`, `join` in `layout.js`; `test/kit.test.mjs`).
- Yellow (`warn`) only for what waits for her. Every paint carries white letters at 4.5 : 1 (`test/kit.test.mjs`; the walk reads it out of the drawn picture).
- The warning never blocks. "Not known yet" never becomes anything by itself. "Alone" always comes from a press or an earlier list.
- Movement never delays a press: the state is there at once, the metal follows. With reduced motion nothing moves; without 3D nothing flies.
- An open sheet does not change the wall of vans (it scrolls under it); the wall of names makes room for the van that is being filled.

## Traps
- `app` is one object: a method added at the end of `start()` replaces one of the same name. (`stop` did, until S4: pressing a stop shut the page's clock down.)
- No `style` attribute and no `data:` address: the server's Content-Security-Policy refuses them. `h(..., { paint })` sets a colour by script.
- The clock of the practice stands still, and so does that of the invented service; a second device's clock runs on. A press "later" than the clock of the service does not count yet: move the clock past it (`walk/round4.mjs`, C8).
- A press made while an earlier one is still on its way was made **with** the line. Said to be without it, the service would not check a copied text against its list.
- `walk/walk.mjs` is ours, its table is the Lead's (`orders/S1-walk.md`). When a word or a way of the hand changes, change the script, never what a step asks for, and say which lines.
- The check PC draws without a graphics chip, a frame takes 50 to 200 ms: measure states, not milliseconds. `pictures.mjs` moves the clock of the page by hand to picture the flight.
- `V.rows()` is what has reached the server; after a press use `V.sent()`, which waits for it.

## Commands
```bash
node web/make/serve.mjs                              # the page and the invented service, on 127.0.0.1; it prints the address
bash web/make/on-pc.sh web/walk/real.mjs <pictures>      # the cases against the real service; ARGS="cut names" some of them, LANES=4 in under three minutes. In the last hours before midnight in Seoul the vans of a day no longer fit: then it says so in one line and ends with 3
bash web/make/on-pc.sh web/walk/first.mjs <pictures>     # the first real week, both sizes, a minute; ARGS="pc friday" a part
LANES=4 ARGS="flat" bash web/make/on-pc.sh web/walk/finger.mjs <dir>      # 300 presses for each size; ARGS="solid" with LANES=2 in 3D
bash web/make/on-pc.sh web/walk/miss.mjs <dir>            # the slip, a slow device, a late press
node web/make/kept.mjs                               # after every change below web/; where nothing may run: on-pc.sh web/walk/stamp.mjs <dir>, then copy <dir>/kept.js
bash web/make/on-pc.sh web/walk/off.mjs <dir>        # her days off; against the real service: ARGS=off with real.mjs, at any hour
bash web/make/on-pc.sh web/walk/unsaid.mjs <dir>     # what is refused, on its way, pressed twice, in two pages; a minute and a half
bash web/make/on-pc.sh test                          # everything without a browser, on the check PC; half a minute
bash web/make/on-pc.sh web/walk/walk.mjs <pictures>  # the walk whole, on the check PC, never on the server
LANES=2 ARGS="phone-flat pc-flat C7 C8" bash web/make/on-pc.sh web/walk/walk.mjs <pictures>      # a part: sizes phone, pc, phone-flat, pc-flat; then steps. Flat is five times as fast; more than two pages in 3D choke the PC
```
A frame of the browser may carry an earlier time than a tick made by hand (`show()` makes one): `tick` never lets time run backwards. Faults of movement show best when several parts run at once and the PC draws slowly.

A check against an older commit: `git archive <commit> web | tar x -C <dir>`, copy `web/walk/*.mjs` there, and run `<dir>/web/make/on-pc.sh`.
The hosted check does not run these yet: its workflow lies outside `web/`.
