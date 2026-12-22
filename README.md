# Studio — Raw Intake (Step 1)

Intake for arbitrary business folders into PostgreSQL 17 (`raw` schema) with content-addressed immutable originals (`STUDIO_FILES`), isolated per-file reading, PostgreSQL-based table comparisons, and bounded findings.

## Commands

- `bin/studio init` (installs `db/migrations/001_intake.sql` on a fresh database)
- `bin/studio intake <folder> [--purpose "..."] [--who "..."] [--json]`
- `bin/studio look <import_id> [--html out.html] [--json]`
- `bin/studio orphans [--json]`
- `bin/studio ask <import_id> "<question>" [--max-chars 16000]`
- `bin/studio confirm <import_id>`
- `bin/studio abort <import_id>`
- `bin/studio export <import_id> <dest>` (refuses a non-empty `<dest>`)
- `bin/studio destroy <import_id>`
- `bin/studio serve <import_id> [--host 127.0.0.1] [--port 8080]`

## Design Guarantees

1. **Originals are write-once and never auto-deleted**: every regular file is hashed and copied by streaming to `STUDIO_FILES/<sha[:2]>/<sha>`. Nothing deletes an original except `destroy`, which coordinates with `intake` via a PostgreSQL advisory lock held through unlink and removes only the files of that import that no other import names. Aborted or cut imports leave their originals on disk; `look` and `orphans` count and list unreferenced originals and leftover `.tmp.*` files.
2. **Disk check before start; only reading has limits**: `intake` refuses to start when the folder exceeds half of free disk. Every file is kept regardless of size.
3. **Isolated child reader**: each supported file is read in a child process capped at ~600 MB (`RLIMIT_AS`) and 60 s, streaming NDJSON rows to a temporary file (cleaned up on exit or interruption). Over-limit or killed reads are marked `kept, not read`, `partial (...)`, or `read up to row n` (complete rows only, naming the sheet for multi-sheet workbooks); each file's DB writes are savepoint-isolated (rolling back partial rows on `kept, not read`) and stored paths are capped at 1,000 UTF-8 bytes.
4. **Spreadsheets via `openpyxl` only (`.xlsx`) plus `.csv`**: loaded with `data_only=False` and `data_only=True` (stale `<dimension>` reset), matched by title; out-of-range/negative date serials keep their stored numbers, formulas without cached values show as formulas, sheet titles are capped at 120 chars (truncation noted), and chart sheets, macros, charts, media, comments, drawings, pivots, embedded objects, unclosed CSV quotes, and limit-omitted sheets (including first-row hits) are named as unread. `.xls` is not parsed (`kept, not read`).
5. **Honest text, PDF, photo & bounded findings**: `.txt` chat parsing drops no header lines (unmatched/system lines are kept under `sheet: "unmatched"` with exact file line numbers in `ask`, and text truncation is noted); PDF pages without text are named in `unread_parts` (never plain `read`); damaged EXIF marks `place_status` as `unchecked`. `raw.add_finding` caps each kind (200) and summary length; SQL comparisons pick matching rows from one shared key, treat whitespace-only cells as blank, never round missing cells to 100%, and cap HTML strings/lists with `외 n개`.
6. **Least-privilege roles**: no role can write tables directly; `studio_raw_reader` reads raw data and `studio_look_reader` sees only look views and orphan checks.

## Setup & Testing

```bash
pip install --require-hashes -r requirements.txt
DATABASE_URL=postgres://... bin/studio init
DATABASE_URL=postgres://... make test
```
