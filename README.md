# Studio — Raw Intake (Step 1)

Intake for arbitrary business folders into PostgreSQL 17 (`raw` schema) with content-addressed immutable originals (`STUDIO_FILES`), isolated per-file reading, PostgreSQL-based table comparisons, and bounded findings.

## Commands

- `bin/studio intake <folder> [--purpose "..."] [--who "..."] [--json]`
- `bin/studio look <import_id> [--html out.html] [--json]`
- `bin/studio orphans [--json]`
- `bin/studio ask <import_id> "<question>" [--max-chars 16000]`
- `bin/studio confirm <import_id>`
- `bin/studio abort <import_id>`
- `bin/studio export <import_id> <dest>`
- `bin/studio destroy <import_id>`
- `bin/studio serve <import_id> [--host 127.0.0.1] [--port 8080]`

## Design Guarantees

1. **Originals are write-once and never auto-deleted**: every regular file is hashed and copied by streaming to `STUDIO_FILES/<sha[:2]>/<sha>`. Nothing deletes an original except `destroy`, which removes only the files of that import that no other import names. Aborted or cut imports leave their originals on disk; `look` and `orphans` count and list unreferenced originals.
2. **Disk check before start; only reading has limits**: `intake` refuses to start when the folder exceeds half of free disk. Every file is kept regardless of size.
3. **Isolated child reader**: each supported file is read in a child process capped at ~600 MB (`RLIMIT_AS`) and 60 s, streaming NDJSON rows to a temporary file so the parent never holds a whole import. Over-limit or killed reads are marked `kept, not read` or `read up to row n`.
4. **Spreadsheets via `openpyxl` only**: loaded with `data_only=False` and `data_only=True`, matched by sheet title. Formulas without stored values show as formulas; chart sheets, macros, embedded charts/images/pivots, and unread elements are named as unread.
5. **Single bounded findings function & PostgreSQL comparisons**: `raw.add_finding` caps each finding kind (200) and records omitted counts. Cross-table and within-table comparisons run in PostgreSQL over `raw.cell`.
6. **Least-privilege roles**: no role can write tables directly; `studio_raw_reader` reads raw data and `studio_look_reader` sees only look views and orphan checks.

## Testing

```bash
pip install --require-hashes -r requirements.txt
DATABASE_URL=postgres://... make test
```
