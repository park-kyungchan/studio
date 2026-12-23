# Studio — Raw Intake (Step 1)

Intake for arbitrary business folders into PostgreSQL 17 (`raw` schema) with content-addressed immutable originals (`STUDIO_FILES`), isolated per-file reading, human-decided sheet headers, PostgreSQL-based table comparisons, and bounded findings.

## Commands

- `bin/studio init` (installs `db/migrations/001_intake.sql` on a fresh database)
- `bin/studio intake <folder> [--purpose "..."] [--who "..."] [--json]`
- `bin/studio header <import_id> <file> <sheet> <row|rows|none> [--who "..."]` (decides or changes header rows, e.g. `2`, `2-3`, `none`)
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

1. **Originals are write-once and never auto-deleted**: every regular file is hashed and copied by streaming to `STUDIO_FILES/<sha[:2]>/<sha>` (owner-only permissions: `0700` for directories, `0600` for files). Nothing deletes an original except explicit `destroy` or `purge-orphans --yes`, both coordinating with `intake` via a PostgreSQL advisory lock held through unlink. All value-holding columns in `raw.*` have `SET STATISTICS 0` so user values never enter planner statistics (`pg_stats`). After `destroy` and `purge-orphans --yes`, the `raw` tables are vacuumed (`VACUUM` with a 3 s `lock_timeout`; any table that could not be vacuumed is listed in `not_vacuumed` with a stderr warning suggesting a later `purge-orphans --yes`, which still runs `VACUUM` even with no orphans). Note what can still keep traces after `destroy` and `purge-orphans --yes`: PostgreSQL write-ahead log (WAL) files until recycled, database backups or snapshots until expired, freed space inside PostgreSQL heap/index pages until overwritten or rewritten (`VACUUM FULL`), and unallocated filesystem/SSD blocks (or OS swap/logs). Aborted or cut imports leave their originals on disk; `look`, `orphans`, and `purge-orphans` (without `--yes`) list unreferenced originals, leftover `.tmp.*` files, and unlocked leftover reader files under `STUDIO_FILES/.reader_tmp/`, and `purge-orphans --yes` removes them without touching files of a running load.
2. **No automatic header guessing**: after `intake`, no sheet has a header; the preview shows each sheet's first 6 rows as they stand with row numbers, column letters (`A, B, C`), merged/blank markers, and the count of non-empty rows ("내용이 있는 줄 수"). A person decides headers with `studio header` (stored with actor and timestamp, changeable). Cross-sheet comparisons (likely keys, conflicts, similar rows) run only between sheets whose headers a person decided and only on columns with the same name, re-running whenever a header is decided or changed.
3. **Disk check before start; only reading has limits**: `intake` refuses to start when the folder exceeds half of free disk. Every file is kept regardless of size. `intake` handles `SIGHUP` like `SIGTERM`.
4. **Isolated child reader**: each supported file is read in a child process capped at ~600 MB (`RLIMIT_AS`) and 60 s, streaming NDJSON rows (with upfront `sheet_list` and per-sheet `sheet_done` markers) to a locked `0600` file under `STUDIO_FILES/.reader_tmp/` (`0700`), cleaned up on exit or interruption. Over-limit or killed reads never blame completed sheets; only started incomplete sheets are marked truncated, unfinished sheets are named in `unread_parts`, and `read up to row n` names the sheet for multi-sheet workbooks. Each file's DB writes are savepoint-isolated (rolling back partial rows on `kept, not read`). Paths over 1,000 UTF-8 bytes are stored under `_long_<hash>/<name>` with a finding recording the original path prefix (`export` writes under the shortened path).
5. **Spreadsheets via `openpyxl` only (`.xlsx`) plus `.csv`**: loaded via `openpyxl`'s `ExcelReader` (`data_only=False`) and `data_only=True` (stale `<dimension>` reset), matched by title, streaming rows without materializing a full-sheet copy. Values and formulas stored inside merged ranges are preserved (never cleared); zero, negative, and out-of-range date serials keep their stored numbers; formulas without cached values show as formulas; sheet titles are capped at 120 chars; and missing/dropped sheet parts, chart sheets, macros, charts, media, comments, drawings, pivots, embedded objects, unclosed CSV quotes, and limit-omitted sheets are named in `unread_parts` (never marked plain `read`). `.xls` is not parsed (`kept, not read`).
6. **Honest text, PDF, photo & bounded findings**: `.txt` chat parsing drops no header lines (unmatched/system lines stay under `sheet: "unmatched"` with exact file line numbers in `ask`, never falling back to `chat` on prefix cuts); PDF pages without text and cut PDF/OCR text use `partial (...)` (never `read up to row 1` or plain `read`); damaged EXIF marks `place_status` as `unchecked`. `raw.add_finding` caps each kind (200) and summary length (putting the file path first); SQL comparisons pick matching rows from one shared key, treat whitespace-only cells (including tabs/newlines) as blank, never round missing cells to 100%, and cap HTML strings/lists with `외 n개`.
7. **Least-privilege roles**: no role can write tables directly; `studio_raw_reader` reads raw data and `studio_look_reader` sees only look views and orphan checks.

## Setup & Testing

```bash
pip install --require-hashes -r requirements.txt
DATABASE_URL=postgres://... bin/studio init
DATABASE_URL=postgres://... make test
```
