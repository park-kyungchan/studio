# web/list: the van lists of one day, on one phone

She writes the list of each van run into the chat by copying the last text and changing it, about 2.4 times for each list; whoever reads has to find the difference alone. Here she pastes the last text of each run once, changes the lists by touch, and copies a text that names on top who was taken out and who was added. The chat stays the place where drivers and teachers read. No server, no login, no dependency; the names stay in the storage of that phone.

## The idea
The day is one great mobile. Every run is a van on a wire, every child a piece of metal that hangs from it, with the place and the person to call on a tag below. The wall has the light of a window, and the shadows move with the hour. One rule carries every state, and it is a rule of form, not of colour:
- **solid**: the chat says it. **Paper**: the chat does not say it yet, or nobody knows. **A bare hook**: does not ride today.
- **A van hangs straight only when the newest text of it in the chat says what hangs here.** Every other van is offered to her as a text to send, crooked if the chat may say something else. It swings level when she says that the new text was sent. The side that lost a child goes up.
- Whoever fell out of every list lies on **the yellow floor** above the thumb until she decides.

Colour says only which van. The sister page `web/run` carries one run from the first child to the last; this one makes the lists before it.

## What the chat may hold
The page cannot see the chat. So it keeps for each van one thing, `chat[id]`: **the set of all texts that may be the newest one of that van there.** `null` in the set is a text that this page has not seen, or none at all; a van of which nothing is known has only that. What happens changes the set and nothing else does:

| What happens | The set |
| --- | --- |
| a text is copied, or put in and asked about | until she answers it counts as one more (`may()`) |
| she says that it is the last one there | exactly that text (of a list by hand put in with an older text of this page: both, because she was not asked which one is later) |
| she says that it is not sent | as it was before |
| she says that later ones were sent, or that not all of them are the last | joined by the texts she put in, and by `null` |
| she puts in a text, and keeps what hangs here (`지금 이 화면`) | joined by that text |
| two vans turn out to be one | both sets, without what is known to be older |
| an undo, a tap, a new time | stays |
| the storage is lost, a new day | empty: what the pasted texts and her answers say |

Everything about the chat follows from the set and the list of now: `status()` (straight if every text in it says the same as the list), `toSend()`, `top()` (what is new against any of them), and by which time a van that does not go is told. **There is no second memory of the chat; do not add one.** A van that does not go is told to the chat also when nothing is known of it: after a loss the chat may have a list of it, and the page cannot know.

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
| `../test/list.days.mjs` | the world beside the page: the true chat, and a person who forgets, answers late or answers wrongly. After every step it looks whether what hangs straight is true and whether what is wrong is offered. `list.test.mjs` plays it |
| `../test/list.walk.mjs` | two Tuesdays in a real browser with pictures; by hand, needs Playwright. Fails if the browser asks for anything but the page's own files; `AT=https://...` walks at the real address |
| `../test/list.address.mjs` | the link in the chat, both kinds of phone, a loss in the middle of the day, a new version in the middle of the week, the way back, a slow line; by hand |

A new change of a list: one function in `list.js` through `change()`, a line in `top()` if the chat has to hear of it, one entry in `ACTS` and a button in `DOCK`.

## Her address, and where her lists lie
The page is a handful of files at an address of its own: `sw.js`, `kept.js` and the files that `kept.js` names, nothing else. A browser keeps the lists by address and by window, so:
- **The address never changes after her first use**, and no other page ever stands there: it could read her lists. If the page is taken away for good, the line in the DNS goes first, then the hosting; a line that points at a host where nobody claims the name can be claimed by a stranger, who would then own her lists.
- **In the window of a chat program she cannot begin.** Its store is not that of the phone's browser. One press leads out (`kakaotalk://web/openExternal`; KakaoTalk does not promise it, so its own menu and the copied address stand beside it).
- **An iPhone** clears what a page keeps in a tab after seven days of use of the browser without a visit, and gives a page on the home screen a store of its own that is spared (webkit.org/tracking-prevention). So in a tab she is asked to put the page on the home screen before the first list; whoever goes on in the tab is not asked again once a text or a list is there, because the icon would open empty.
- **An Android phone** has one store for the tab and the icon, and clears it only when the phone is full, the longest unused first. The icon is offered when everything is sent.
- **The chat is the copy.** After a loss or on a new phone she pastes the texts of the day back, in any order, at once or one by one. See "The newest text wins".
- **A new version** is fetched while she works and takes over when every window of the page was closed; a half published one is refused by its fingerprints. An earlier version is published the same way. Both leave her lists alone, as long as each reads what the other wrote: the form of a record (`v: 1`) changes only after a version that reads both has been out for a week. (The version that only the owner has opened kept one text for each van, `sent`; `load()` turns such a record into this form. That version cannot read this one: it says so and puts the record aside.)

## The newest text wins
One principle for every text that is pasted, after a loss and on any other day (`parse()`, `weigh()`, `paste()`): **the newest text of a van is its list. When the page cannot know which one is the newest, it asks.**
- **A pasted text goes in as it stands, and what the page remembers of the chat (`chat`, `pasted`) is that text, letter for letter,** never one that the page shortened. Whatever differs from it is a change made here, like a tap: the van hangs crooked and the next text says so.
- **A text says when it was written.** Its last line is `✏️ 1/5 오후 2:05에 쓴 글 (K7R)` (written on 1/5 at 2:05 pm). The three letters fit only the lines above it. She writes a list by copying the last one and changing it, so the line would travel along with a wrong time; a text that was changed by hand no longer fits its letters and counts as one without a time. No two texts of a day have the same minute (`clock`).
- **She is asked, by one tap for each van,** when a text without a time (by hand, cut, or of the time before this line) says something else than the newest text or than what hangs here; and when what hangs here was changed since. An older text with a time never asks and never wins. An answer belongs to the options she saw: when they change, she is asked again.
- **A name on two vans is asked about** (`어느 차에 타요?`), unless one text of this page shows it on both. The child then stays away from the van she did not choose, and that van hangs crooked if the chat has the child on it. In the real chat a name stands on two lists on 49 of 1,384 child-days, about once a day, so the question is rare.
- **Whoever stands in a pasted text and rides nowhere lies on the floor** until she decides, also when the chat already said that the child stays away: a text may be missing.
- **The usual list comes from the oldest text.** Out of a correction it is what its top tells of the time before (`before()`); then the yellow box asks for the first text of the day. A van that got another time is still the same van (`was`); two vans that stand in one text never become one, also when one takes the time of the other.
- The line begins with ✏️ because every earlier version of this page skips such a line.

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
- No pasted text changes a van without a word: either it is newer by its own line, or she chose it. What is true of all orders is tested in all orders (720 of them, at once and one by one).
- Copied is not sent. Only her word makes a text the one in the chat, and it is the text that was on the clipboard, not the lists of that moment. While the question is open no other text can be copied, so no correction goes out without its top; if she changed something meanwhile, the question says that it is about the earlier text. A text that she pasted may be in the chat already: she is asked whether it was sent today (`asking()`, `heard()`): `마지막 글이에요` (it is the last one), `뒤에 또 보냈어요` (I sent others after it; of several texts `아닌 것도 있어요`, not all of them), `아직 안 보냈어요` (not yet). Without the middle one a true answer could make an old text the last one. She can take the answer back. As long as one of the two questions is open, no other text is copied or pasted, and no van hangs straight against the open text. "보냈어요" never stands where the copy button stood.
- The same words before the bracket on two vans are never settled by the page: it says where they stand too, and asks (`others()` when a child is put in, `weigh()` when a text is pasted).
- A change less than 20 minutes before the departure is marked as late in the text (`[늦게 바뀜]`), and she is reminded to call.
- The text of every van can be copied at any time, also of one that hangs straight or does not go: so a wrong answer is set right by the next text that she truly sends.
- An undo changes the lists and never what the chat says; a run that the chat knows cannot be undone away.
- A change holds for today. The next same weekday starts from the lists before the changes (`base`); what was changed only then (also another order of a van) is named, and she picks what holds again; who was added only then and is not picked hangs there as a hook. A child that only stays away remains in `base`. "앞으로도" (from now on, `keep()`) changes `base` on the day itself.
- A day never goes on into the next: every press asks for the date first, and the day to start from always stands there with its date.
- A press counts only when the store gives it back. A window that shows something older than the store writes nothing. A record that cannot be read is said to be there and put aside, never overwritten; when the phone has no room for the copy, no new list is written.

## What the page cannot promise
- A text that she writes into the chat and never puts in here, one that somebody else writes, one that she deletes there, and a copied text that goes out after she said "아직이요" (not yet): of these the page does not know, and a van can hang straight against them.
- After a loss, two texts of one van with different times are two vans here, unless one of the texts says that the time was changed.
- That a driver has read it.

## Left out for the first week
Lists for tomorrow (she starts a day on that day), a search by name, a share button, two phones with the same lists, a copy of the record outside the phone, blank lines inside a run (1% of the runs), "from now on" for one half of a line with two children.
