# Studio — Raw Intake (Step 1)

Intake for arbitrary business folders into PostgreSQL 17 (`raw` schema) with content-addressed immutable originals (`STUDIO_FILES`), isolated per-file reading, PostgreSQL-based table comparisons, and bounded findings.

## Commands

- `bin/studio init` (installs `db/migrations/001_intake.sql` on a fresh database)
- `bin/studio intake <folder> [--purpose "..."] [--who "..."] [--json]`
- `bin/studio look <import_id> [--html out.html] [--json]`
- `bin/studio orphans [--json]`
- `bin/studio purge-orphans [--yes] [--json]`
- `bin/studio ask <import_id> "<question>" [--max-chars 16000]`
- `bin/studio confirm <import_id>`
- `bin/studio abort <import_id>`
- `bin/studio export <import_id> <dest>` (refuses a non-empty `<dest>`)
- `bin/studio destroy <import_id>`
- `bin/studio serve <import_id> [--host 127.0.0.1] [--port 8080]`

## Design Guarantees

1. **Originals are write-once and never auto-deleted**: every regular file is hashed and copied by streaming to `STUDIO_FILES/<sha[:2]>/<sha>` (owner-only permissions: `0700` for directories, `0600` for files). Nothing deletes an original except explicit `destroy` or `purge-orphans --yes`, both coordinating with `intake` via a PostgreSQL advisory lock held through unlink. `destroy` removes only the files of that import that no other import names, and refreshes/clears planner statistics (`pg_stats`) of the `raw` tables; note that PostgreSQL write-ahead log (WAL) files and database backups keep traces of destroyed data until they are recycled or expired. Aborted or cut imports leave their originals on disk; `look`, `orphans`, and `purge-orphans` (without `--yes`) list unreferenced originals and leftover `.tmp.*` files, and `purge-orphans --yes` removes them.
2. **Disk check before start; only reading has limits**: `intake` refuses to start when the folder exceeds half of free disk. Every file is kept regardless of size.
3. **Isolated child reader**: each supported file is read in a child process capped at ~600 MB (`RLIMIT_AS`) and 60 s, streaming NDJSON rows (with upfront `sheet_list` and per-sheet `sheet_done` markers) to a temporary file cleaned up on exit or interruption. Over-limit or killed reads never blame completed sheets; only started incomplete sheets are marked truncated, unfinished sheets are named in `unread_parts`, and `read up to row n` names the sheet for multi-sheet workbooks. Each file's DB writes are savepoint-isolated (rolling back partial rows on `kept, not read`). Paths over 1,000 UTF-8 bytes are stored under `_long_<hash>/<name>` with a finding recording the original path prefix (`export` writes under the shortened path).
4. **Spreadsheets via `openpyxl` only (`.xlsx`) plus `.csv`**: loaded via `openpyxl`'s `ExcelReader` (`data_only=False`) and `data_only=True` (stale `<dimension>` reset), matched by title, streaming rows without materializing a full-sheet copy. Values and formulas stored inside merged ranges are preserved (never cleared); zero, negative, and out-of-range date serials keep their stored numbers; formulas without cached values show as formulas; sheet titles are capped at 120 chars; and missing/dropped sheet parts, chart sheets, macros, charts, media, comments, drawings, pivots, embedded objects, unclosed CSV quotes, and limit-omitted sheets are named in `unread_parts` (never marked plain `read`). `.xls` is not parsed (`kept, not read`).
5. **Honest text, PDF, photo & bounded findings**: `.txt` chat parsing drops no header lines (unmatched/system lines stay under `sheet: "unmatched"` with exact file line numbers in `ask`, never falling back to `chat` on prefix cuts); PDF pages without text and cut PDF/OCR text use `partial (...)` (never `read up to row 1` or plain `read`); damaged EXIF marks `place_status` as `unchecked`. `raw.add_finding` caps each kind (200) and summary length (putting the file path first); SQL comparisons pick matching rows from one shared key, treat whitespace-only cells (including tabs/newlines) as blank, never round missing cells to 100%, and cap HTML strings/lists with `외 n개`.
6. **Least-privilege roles**: no role can write tables directly; `studio_raw_reader` reads raw data and `studio_look_reader` sees only look views and orphan checks.

## Setup & Testing

```bash
pip install --require-hashes -r requirements.txt
DATABASE_URL=postgres://... bin/studio init
DATABASE_URL=postgres://... make test
```
