# Studio Contract (version 2)

This directory defines the single shared message format that the screens and the server both stand on. It describes form, not behavior: no server, no database, and no list rules live here.

## Files

- `api.schema.json` — JSON Schema (draft 2020-12) holding all 10 operations, 33 press actions, 7 press results, `error_answer`, enumerations, error codes, `text_case_file`, and the `academy` fixture format.
- `check.py` — standard-library validator supporting exactly the keywords used by `api.schema.json`. Unknown keywords fail as errors. Errors report only `path` and `code`, never values.
- `invented/academy.json` — invented children, guardians (`010-0000-NNNN`, unnamed as `null` with relation), `u01`/`u02`, devices (`phone`, `pc`), enrolments with terms, 2 vans with numbers, `closed_days` (one confirmed and one undecided public holiday), `term-2027-1` (Mon–Thu confirmed, Fri draft; includes two of one name on one van on one weekday and one weekly pick-up with school times), and `winter-2027`.
- `cases/*.json` — executable contract cases validated against `#/$defs/case_file`.
- `cases/text.json` — standalone driver-text cases validated against `#/$defs/text_case_file` (entries, driver has, what must stand in order, and what must not, without fixing wording).
- `play.py` — standard-library player running cases against a target object or `--url http://127.0.0.1:<port>` (sending `X-Contract: 2` and bypassing environment proxies). Supports `save`/`put`/`$var`/`{var}`, `host` (`/test/host`), moment comparisons, `error_answer` checks on HTTP >= 400, clock-back refusal, strict missing-path failure, and `result: "done"` on seed presses.
- `__init__.py` — empty package marker.

## Validation

```python
from studio.contract.check import validate
errors = validate(payload, "#/$defs/press")
```

```bash
python3 -m studio.contract.check path/to/file.json
```

## Headers and Refusals

- Requests send `X-Contract: 2` so the server can serve older versions until clients move.
- A refused `POST /api/press` answers HTTP 200 with `press_answer_refused` (`result: "refused"`).
- A refused `GET` or `POST /api/held` answers HTTP 401 (`unauthenticated`), 403 (`device_not_approved`, `device_cut_off`, `role_denied`), or 404 with `error_answer` (`{contract, code}`).
- Replay equality for `POST /api/press` compares only `action`, `input`, `was`, and `pressed_at` (never `line`).

## Personal Fields

Every field holding a name, a birth year, a place, a phone number, a human-facing label beside an ID, or a text for a person carries `"x-personal": true`. Nothing else does. Money (section 9) is omitted with no placeholder.

## Key Semantics

- `clock_off`: server minus device seconds; true time = `pressed_at` + `clock_off`.
- `was` on `child_absent` / `child_back` is `none | absent | came` (independent of clock-derived expectation). For `from_date` changes (`ride_set`, `receiver_set`, `stop_set`), `was` is the usual value she saw for that child, way, and weekday (not the value of today); if it differs from the usual that holds now and the new value differs too, answer `choose`.
- `day_answer` carries every child enrolled on that day, `ready_now` (with `changed_since`), `presses` (with `undone` and `undo`), `closed` (`closed | open | undecided | null`), and `choices` (settled by `choice_set`).
- A `from_date` press over several weekdays (or a group press over several children) applies non-conflicting entries at once and opens one question per conflicting `(child, weekday)` (or `child`). Each such `conflict_item` and `open_choice` carries optional `weekday` (for `from_date`). `choice_set.input` accepts optional `weekday` and settles/replays only that single `(child, weekday)` question, leaving sibling questions open and untouched.
- Undo compares every field the undone press wrote (presence including `came`, mode, run, stop, receive, `at`) against newer decisions from any action; when another press wrote any of them afterwards, online undo answers `refused`/`changed_since` and offline undo answers `choose` with `mine`/`current` showing every field `"mine"` would write.
- Only computed lists mask a receiver marked not to be called (`may_call: false`) as `not_known`; what was told (`issue_entry` and `run_has`) stays as it was told. `receiver_not_called` concerns the way home by van only.
- `van_gone` and `same_name` are hard attention codes. `run_time` in an issue and `run_has` carry `van`.
- A usual run carries `from` and `to`; `run_set` of kind `usual` names its first day in `date`. `run_entry`, `issue_entry`, `usual_ride`, and `ride_set` accept optional `at` (pickup minute or `null`).
- `ride_set` omits `stop`/`receive` to keep each child's existing value; `null` or `not_known` sets it explicitly.
- Undo is built for every change of today, `run_set`, `came`, `list_given`, and `driver_knows`; otherwise answers return `undo: false` and undoing returns `refused` with `undo_not_possible`.
- `list_withdrawn` drops an unconfirmed copied text that was not sent (refused with `changed_since` if already given or known).
- `day_closed` decides a date as `closed` or `open`.
- `stop` and `go_on` carry `level: all`; `later` is returned while `all` is stopped.
- `child_delete` accepts no `host_confirmed` flag; his typed word is given only on the host.
- `child_tell` sets or clears a child's telling word (`aspect: "tell"`, `was` = previous word or `null`, personal `x-personal` on `tell` and `was`, `choose` on stale `was`, not undoable). `child_new` for an existing child ID from another press is refused with `child_exists`.
- `child_new`, `child_tell`, `person_new`, `person_set`, `place_new`, and `short_name_set` bump today's day version so waiting `/api/changes` polls wake up without making another device's `saw.day` stale.
- Requests with `X-Contract` not equal to `2` return HTTP 400 `version_mismatch` on every `/api/` path including `/api/session`; without `X-Contract`, `/api/session` answers as normal.
- `case_step_request` and `case_step_look` accept optional `contract` to send a specific `X-Contract` header.
- Taken out of the contract for now: `role_set`, `gate_open`, `export`, `stop`/`go_on` level `outgoing`, `make_usual`, and `double_run`.
- Run `python3 -m unittest tests.test_contract tests.test_cases -v` after any change.

## Versioning

- `contract` is `2` after the round-4 rule changes.
- Once built, adding an optional field, action, or operation keeps the current version; removing, renaming, tightening required fields, or changing meanings/enums bumps `contract`.
