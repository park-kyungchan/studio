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
| `sw.js`, `kept.js` | the page opens without signal. After every change here: `node web/make/list-kept.mjs` |
| `../test/list.test.mjs` | `node --test web/test/list.test.mjs`; the hosted check runs it through `tests/test_list_page.py` |
| `../test/list.walk.mjs` | two Tuesdays in a real browser with pictures; by hand, needs Playwright |

A new change of a list: one function in `list.js` through `change()`, a line in `top()` if the chat has to hear of it, one entry in `ACTS` and a button in `DOCK`.

## Her text, measured on 1,127 messages with 2,377 runs (counts only)
- A heading `4시30분 1호차`, then one line for each stop: `name(place and person)`; 98% of the lines have that form. No numbers, no morning or afternoon. A blank line between runs; 75% of the messages hold two or more.
- About 5% of the lines name two or three children. Whoever stays away alone gets a line of their own (`apart()`); she picks the word, the page never says which word is a name.
- 97% of the messages come back letter for letter; in 3% a line stands above the first heading and she is asked.
- Two thirds of the changed lists differ by one line, the order of the rest stays, and three of four new children stand not at the end but at the top or in the middle: the order is the way of the van. So a child that is put in gets a place (`여기`).

## What must stay true
- Two children on one line that were separated become one line again only when neither half has changed since and the chat does not have them on two lines (`on()`); otherwise whoever comes back gets a line of its own. The top (`top()`) compares each part with what the chat says of it, names it with its own van, and is never empty for a van that changed.
- A line is kept as she wrote it. The word before the bracket is only shown larger. A line above the first heading is named in yellow, and left out only by a button that says so.
- Every child stands in exactly one run, whatever its state (`load()` refuses a day in which that is not so). Nobody leaves a list: a child is marked as not riding, moved, or lies on the floor (`lost()`).
- Copied is not sent. `sent` changes only by "보냈어요" (I sent it), and takes the text that was on the clipboard, not the lists of that moment. While the question is open no other text can be copied, so no correction goes out without its top; if she changed something meanwhile, the question says that it is about the earlier text. A text that she pasted may be in the chat already: she is asked once (`heard()`). "보냈어요" never stands where the copy button stood.
- The same words before the bracket on two vans are never settled by the page: it says where they stand too, and asks (`others()`).
- A change less than 20 minutes before the departure is marked as late in the text (`[늦게 바뀜]`), and she is reminded to call.
- An undo changes the lists and never what the chat says; a run that the chat knows cannot be undone away.
- A change holds for today. The next same weekday starts from the lists before the changes (`base`); what was changed only then (also another order of a van) is named, and she picks what holds again; who was added only then and is not picked hangs there as a hook. A child that only stays away remains in `base`. "앞으로도" (from now on, `keep()`) changes `base` on the day itself.
- A day never goes on into the next: every press asks for the date first, and the day to start from always stands there with its date.
- A press counts only when the store gives it back. A window that shows something older than the store writes nothing. A record that cannot be read is said to be there and put aside, never overwritten; when the phone has no room for the copy, no new list is written.

## Left out for the first week
Lists for tomorrow (she starts a day on that day), a search by name, a share button, two phones with the same lists, a copy of the record outside the phone, blank lines inside a run (1% of the runs), "from now on" for one half of a line with two children.
