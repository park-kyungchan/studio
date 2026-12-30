# web/list: the van lists of one day, on one phone

She writes the list of each van run into the chat by copying the last text and changing it, about 2.4 times for each list; whoever reads has to find the difference alone. Here she pastes the last text of each run once, changes the lists by touch, and copies a text that names on top who was taken out and who was added. The chat stays the place where drivers and teachers read. No server, no login, no dependency; the names stay in the storage of that phone.

## The idea
The day is one great mobile. Every run is a van on a wire, every child a piece of metal that hangs from it, with the place and the person to call on a tag below. The wall has the light of a window, and the shadows move with the hour. One rule carries every state, and it is a rule of form, not of colour:
- **solid**: the chat says it. **Paper**: the chat does not say it yet. **A bare hook**: does not ride today.
- **A van that hangs crooked has a wrong text in the chat.** It swings level when she says that the new text was sent. The side that lost a child goes up.
- Whoever fell out of every list lies on **the yellow floor** above the thumb until she decides.

Colour says only which van. The sister page `web/run` carries one run from the first child to the last; this one makes the lists before it.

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
| `../test/list.walk.mjs` | two Tuesdays in a real browser with pictures; by hand, needs Playwright. Fails if the browser asks for anything but the page's own files; `AT=https://...` walks at the real address |
| `../test/list.address.mjs` | the link in the chat, both kinds of phone, a new version in the middle of the week, the way back, a slow line; by hand |

A new change of a list: one function in `list.js` through `change()`, a line in `top()` if the chat has to hear of it, one entry in `ACTS` and a button in `DOCK`.

## Her address, and where her lists lie
The page is a handful of files at an address of its own: `sw.js`, `kept.js` and the files that `kept.js` names, nothing else. A browser keeps the lists by address and by window, so:
- **The address never changes after her first use**, and no other page ever stands there: it could read her lists. If the page is taken away for good, the line in the DNS goes first, then the hosting; a line that points at a host where nobody claims the name can be claimed by a stranger, who would then own her lists.
- **In the window of a chat program she cannot begin.** Its store is not that of the phone's browser. One press leads out (`kakaotalk://web/openExternal`; KakaoTalk does not promise it, so its own menu and the copied address stand beside it).
- **An iPhone** clears what a page keeps in a tab after seven days of use of the browser without a visit, and gives a page on the home screen a store of its own that is spared (webkit.org/tracking-prevention). So in a tab she is asked to put the page on the home screen before the first list; whoever goes on in the tab is not asked again once a text or a list is there, because the icon would open empty.
- **An Android phone** has one store for the tab and the icon, and clears it only when the phone is full, the longest unused first. The icon is offered when everything is sent.
- **The chat is the copy, as far as its texts go.** After a loss or on a new phone she pastes the last text of each run again, as on the first day. If that text is a correction made here, whoever its top names as taken out lies on the floor and stays in `base`, and a van without a list (⛔) is named in yellow (`changed` in `parse()`). A correction does not name who was taken out in an earlier one, and shows a one-day time, place or guest as the usual one; so the yellow box asks for the texts sent before it on that day. With the first text of the day `base` is whole.
- **A new version** is fetched while she works and takes over when every window of the page was closed; a half published one is refused by its fingerprints. An earlier version is published the same way. Both leave her lists alone, as long as each reads what the other wrote: the form of a record (`v: 1`) changes only after a version that reads both has been out for a week.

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
- Copied is not sent. `sent` changes only by "보냈어요" (I sent it), and takes the text that was on the clipboard, not the lists of that moment. While the question is open no other text can be copied, so no correction goes out without its top; if she changed something meanwhile, the question says that it is about the earlier text. A text that she pasted may be in the chat already: she is asked once whether it was sent today (`heard()`), and can take the answer back. "보냈어요" never stands where the copy button stood.
- The same words before the bracket on two vans are never settled by the page: it says where they stand too, and asks (`others()`).
- A change less than 20 minutes before the departure is marked as late in the text (`[늦게 바뀜]`), and she is reminded to call.
- An undo changes the lists and never what the chat says; a run that the chat knows cannot be undone away.
- A change holds for today. The next same weekday starts from the lists before the changes (`base`); what was changed only then (also another order of a van) is named, and she picks what holds again; who was added only then and is not picked hangs there as a hook. A child that only stays away remains in `base`. "앞으로도" (from now on, `keep()`) changes `base` on the day itself.
- A day never goes on into the next: every press asks for the date first, and the day to start from always stands there with its date.
- A press counts only when the store gives it back. A window that shows something older than the store writes nothing. A record that cannot be read is said to be there and put aside, never overwritten; when the phone has no room for the copy, no new list is written.

## Left out for the first week
Lists for tomorrow (she starts a day on that day), a search by name, a share button, two phones with the same lists, a copy of the record outside the phone, blank lines inside a run (1% of the runs), "from now on" for one half of a line with two children.
