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
3. **Isolated child reader**: each supported file is read in a child process capped at ~600 MB (`RLIMIT_AS`) and 60 s, streaming NDJSON rows to a temporary file (cleaned up on exit or interruption) so the parent never holds a whole import. Over-limit or killed reads are marked `kept, not read` or `read up to row n` (complete rows only), and each file's DB writes are savepoint-isolated so one hostile file costs at most itself.
4. **Spreadsheets via `openpyxl` only**: loaded with `data_only=False` and `data_only=True` (with stale `<dimension>` reset), matched by sheet title. Formulas without stored values show as formulas (never Python object reprs); chart sheets, macros, embedded charts, images/media, cell comments, drawings, pivots, embedded objects, and limit-omitted sheets are named as unread.
5. **Single bounded findings function & PostgreSQL comparisons**: `raw.add_finding` caps each finding kind (200) and records omitted counts. Cross-table and within-table comparisons run in PostgreSQL over `raw.cell`. Missing cells are never rounded away to 100%, and mobile HTML caps columns, keys, tables, and file rows with `외 n개`.
6. **Least-privilege roles**: no role can write tables directly; `studio_raw_reader` reads raw data and `studio_look_reader` sees only look views and orphan checks.

## Setup & Testing

```bash
pip install --require-hashes -r requirements.txt
DATABASE_URL=postgres://... bin/studio init
DATABASE_URL=postgres://... make test
```
