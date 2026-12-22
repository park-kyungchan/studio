# studio

Raw folder intake, preview, cited agent Q&A, export, and destruction on Python 3 and PostgreSQL 17.

## Commands

Set `DATABASE_URL` (PostgreSQL 17) and `STUDIO_FILES` (content-addressed blob store), then run `bin/studio`:

- `bin/studio intake <folder> [--purpose "..."] [--who "..."] [--json]`
- `bin/studio look <import_id> [--html out.html] [--json]`
- `bin/studio ask <import_id> "<question>" [--max-chars 16000]`
- `bin/studio confirm <import_id>` / `bin/studio abort <import_id>`
- `bin/studio export <import_id> <dest>` / `bin/studio destroy <import_id>`
- `bin/studio serve <import_id> [--host 127.0.0.1] [--port 8080]`

Default safety bounds (overridable via env): `STUDIO_MAX_FILES=1000`, `STUDIO_MAX_FILE_BYTES=20971520` (20 MB; larger files are skipped rather than kept/hashed and listed in findings and `export` under `skipped_at_intake`, alongside symlinks, non-regular entries, and unreadable files/folders), `STUDIO_MAX_TOTAL_BYTES=104857600` (100 MB), `STUDIO_MAX_CELLS=100000` per sheet, `STUDIO_MAX_SHEET_CHARS=5000000` per spreadsheet, `STUDIO_MAX_MESSAGES=50000` per chat, `STUDIO_MAX_TEXT_CHARS=100000` for PDF/OCR (truncated or missing-sheet files are marked `partially read`).

`STUDIO_FILES` is bound to one database via `.store-identity` (`store_id` and monotonic `generation`); `intake`, `abort`, and `destroy` refuse mismatched or older restored databases before modifying or reaping blobs. Formula cells keep both their cached Excel value (when stored) and formula text for `ask`.

## Test

```sh
DATABASE_URL=postgres://postgres:postgres@127.0.0.1:5432/studio_test make test
```
