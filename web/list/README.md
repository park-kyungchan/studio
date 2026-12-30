# web/list: the van lists of one day, on one phone

She writes the list of each van run into the chat by copying the last text and changing it, about 2.4 times for each list; whoever reads has to find the difference alone. Here she pastes the last text of each run once, changes the lists by touch, and copies a text that names on top who was taken out and who was added. The chat stays the place where drivers and teachers read. No server, no login, no dependency; the names stay in the storage of that phone.

## The idea
The day is one great mobile. Every run is a van on a wire, every child a piece of metal that hangs from it, with the place and the person to call on a tag below. The wall has the light of a window, and the shadows move with the hour. One rule carries every state, and it is a rule of form, not of colour:
- **solid**: the chat says it. **Paper**: the chat does not say it yet. **A bare hook**: does not ride today.
- **A van that hangs crooked has a wrong text in the chat.** It swings level when she says that the new text was sent. The side that lost a child goes up.
- **An empty van** with a yellow word waits for its list: the chat has a later one than the page.
- Whoever fell out of every list lies on **the yellow floor** above the thumb until she decides.

Colour says only which van. The sister page `web/run` carries one run from the first child to the last; this one makes the lists before it.

## What the page knows of the chat
**For each van the page keeps one text (`sent`): the last one that is in the chat, because she said so. A text that she puts in counts only if she says that no later one of that van was sent; otherwise it stays out and the van waits for the later one (`old`).**

There is no second memory of the chat; do not add one. The page cannot see the chat, does not weigh texts against each other and does not bring a day back out of it. After a loss, or on a new phone, it is as on the first morning: nothing is kept, and she puts in the last text of each van.

| She puts in a text and says | What happens (`paste()`) |
| --- | --- |
| `마지막` (it is today's last one) | it goes in and is the van's `sent`: the van hangs straight |
| `오늘은 아직 안 보냈어요` (nothing was sent today), or it is a new list | it goes in and waits to be sent |
| `더 나중 글이 있어요` (there is a later one) | it stays out. If what hangs here is that later one, nothing changes. Else the van is `old`: it shows no child, takes none, no list of it can be copied, and the page asks for its last text until one is put in |

One question for all vans of the box; `차마다 달라요` (it differs) asks van by van. Of two lists of one van in the box she taps the later one first (`vansIn()`). `status()`, `toSend()` and `top()` follow from `sent` and the list of now.

## Where things are
| File | One task |
| --- | --- |
| `list.js` | reading her text, every change of the day, the undo, what the chat knows, the text, the next week, load and save. Pure |
| `page.js` | the screen; every press is one entry in `ACTS`, every change of the day goes through `press()`; what the thumb holds is one entry in `DOCK` |
| `list.css` | the look; colours and sizes have their names at the top |
| `door.js` | in which window the page stands open, and the way to one that keeps her lists. Pure; its screens are `inChat()` and `inTab()` in `page.js` |
| `list.webmanifest`, `icon-*.png` | the page on the home screen. The drawing is `../make/list-icon.svg`; after a change `node web/make/list-icon.mjs`, by hand, needs Playwright |
| `sw.js`, `kept.js` | the page opens without signal. After every change here: `node web/make/list-kept.mjs`; a new file gets its name in `FILES` there |
| `../test/list.test.mjs` | `node --test web/test/list.test.mjs`; the hosted check runs it through `tests/test_list_page.py` |
| `../test/list.days.mjs` | the world beside the page: the true chat, and a person who forgets, answers late or answers wrongly. After every step it looks whether what hangs straight is true, whether an old list is offered over a right chat, and whether what is wrong there is offered. `weeks()`: changes before and after the first text, a second copy, a list by hand, a loss, then the last texts on that day or another weekday; wherever a list of that day or of a week later is other than before the changes, the sentence has to name its van. `list.test.mjs` plays both, also with faults put in that they have to see |
| `../test/list.walk.mjs` | two Tuesdays in a real browser with pictures; by hand, needs Playwright. Fails if the browser asks for anything but the page's own files; `AT=https://...` walks at the real address |
| `../test/list.address.mjs` | the link in the chat, both kinds of phone, a loss in the middle of the day, a new version in the middle of the week, the way back, a slow line; by hand |

A new change of a list: one function in `list.js` through `change()`, a line in `top()` if the chat has to hear of it, one entry in `ACTS` and a button in `DOCK`.

## Her address, and where her lists lie
The page is a handful of files at an address of its own: `sw.js`, `kept.js` and the files that `kept.js` names, nothing else. A browser keeps the lists by address and by window, so:
- **The address never changes after her first use**, and no other page ever stands there: it could read her lists. If the page is taken away for good, the line in the DNS goes first, then the hosting; a line that points at a host where nobody claims the name can be claimed by a stranger, who would then own her lists.
- **In the window of a chat program she cannot begin.** Its store is not that of the phone's browser. One press leads out (`kakaotalk://web/openExternal`; KakaoTalk does not promise it, so its own menu and the copied address stand beside it).
- **An iPhone** clears what a page keeps in a tab after seven days of use of the browser without a visit, and gives a page on the home screen a store of its own that is spared (webkit.org/tracking-prevention). So in a tab she is asked to put the page on the home screen before the first list; whoever goes on in the tab is not asked again once a text or a list is there, because the icon would open empty.
- **An Android phone** has one store for the tab and the icon, and clears it only when the phone is full, the longest unused first. The icon is offered when everything is sent.
- **The chat is the copy.** After a loss or on a new phone she puts in the last text of each van, as on the first day. The usual lists come out of these texts, so **what was changed for that one day is in them.** The page cannot know which: the first text of a day, a second copy and a list by hand say nothing of it. So every usual list that was read from a text carries a mark (`read` in `base`, `inside()`), and one sentence for all such vans asks her to look once whether every child is there and on the right van: on the day screen at once, and on the start screen of the day that starts from these lists. With that start the mark ends. What the text says above its list stands under the sentence. Whom it names as taken out is a hook, or lies on the floor if the child went over to a van whose list here does not have the child; both are in the usual list, at the end.
- **A new version** is fetched while she works and takes over when every window of the page was closed; a half published one is refused by its fingerprints. An earlier version is published the same way. Both leave her lists alone, as long as each reads what the other wrote: the form of a record (`v: 1`) changes only after a version that reads both has been out for a week. (`old` is new in a run and `read` in a usual list; the version before this one reads such a record, but would show the list that waits.)

## Her text, measured on 1,127 messages with 2,377 runs (counts only)
- A heading `4시30분 1호차`, then one line for each stop: `name(place and person)`; 98% of the lines have that form. No numbers, no morning or afternoon. A blank line between runs; 75% of the messages hold two or more.
- About 5% of the lines name two or three children. Whoever stays away alone gets a line of their own (`apart()`); she picks the word, the page never says which word is a name.
- 97% of the messages come back letter for letter; in 3% a line stands above the first heading and she is asked.
- Two thirds of the changed lists differ by one line, the order of the rest stays, and three of four new children stand not at the end but at the top or in the middle: the order is the way of the van. So a child that is put in gets a place (`여기`).

## What must stay true
- No list begins in a window that would lose it without a word (`doored()`). The page asks nobody for anything: `default-src 'none'`, and only its own scripts, styles, pictures and manifest.
- Two children on one line that were separated become one line again only when neither half has changed since and the chat does not have them on two lines (`on()`); otherwise whoever comes back gets a line of its own. The top (`top()`) compares each part with what the chat says of it, names it with its own van, and is never empty for a van that changed.
- A line is kept as she wrote it. The word before the bracket is only shown larger. A line above the first heading is named in yellow, and left out only by a button that says so. What she pasted and did not put in yet is a draft of that day and is not shown on another.
- Every child stands in exactly one run, whatever its state (`load()` refuses a day in which that is not so). Nobody leaves a list: a child is marked as not riding, moved, or lies on the floor (`lost()`).
- No text changes a van without her word on it, and a list that she called old is never offered as a text to send. No step back leads behind such a word (`paste()` ends the steps).
- Copied is not sent. `sent` changes only by her word, and takes the text that was on the clipboard, not the lists of that moment. While the question is open no other text can be copied or put in, so no correction goes out without its top, and no van hangs straight against the open text; if she changed something meanwhile, the question says that it is about the earlier text. She can take "보냈어요" (I sent it) back; her word on a text that she put in she corrects by putting it in again. "보냈어요" never stands where the copy button stood.
- The same words before the bracket on two vans are never settled by the page: it says where they stand too, and asks (`others()`); of a text that is put in, the yellow box names them before it goes in.
- A change less than 20 minutes before the departure is marked as late in the text (`[늦게 바뀜]`), and she is reminded to call.
- A van that does not go is offered as a text (`⛔`) unless the chat says so already, also when the page knows of no list in the chat: people may wait for it. The text of every van that has its list can be copied at any time, so a wrong answer is set right by the next text that she truly sends.
- An undo changes the lists and never what the chat says; a run that the chat knows cannot be undone away.
- A change holds for today. The next same weekday starts from the lists before the changes (`base`); what was changed only then (also another order of a van) is named, and she picks what holds again; who was added only then and is not picked hangs there as a hook. A child that only stays away remains in `base`. "앞으로도" (from now on, `keep()`) changes `base` on the day itself.
  After a loss the lists before the changes are gone: see "The chat is the copy".
- A day never goes on into the next: every press asks for the date first, and the day to start from always stands there with its date.
- A press counts only when the store gives it back. A window that shows something older than the store writes nothing. A record that cannot be read is said to be there and put aside, never overwritten; when the phone has no room for the copy, no new list is written.

## What the page cannot promise
- A text that she writes into the chat and never puts in here, one that somebody else writes, one that she deletes there, and a copied text that goes out after she said "아직이요" (not yet): of these the page does not know, and a van can hang straight against them.
- After a loss or on a new phone: that the usual lists are right. The page says that a list was read from a text and asks her to look; who is missing in the text, and was not named above its list, it does not know. If she does not look, the wrong list is the usual one from the next start on, without a word.
- A wrong word. If she calls an old text the last one, it hangs straight.
- A list by hand at another time is another van here. The one of the old time stays until she says that it does not go; one that waits without a child can be taken off the page (`여기서 빼기`).
- After a van was called off (`⛔`) while its list was missing here, only a list that is sent after that brings it back; the page says so.
- That a driver has read it.

## Left out for the first week
Lists for tomorrow (she starts a day on that day), a search by name, a share button, two phones with the same lists, a copy of the record outside the phone, blank lines inside a run (1% of the runs), "from now on" for one half of a line with two children.
