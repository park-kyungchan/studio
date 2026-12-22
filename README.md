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

Default safety bounds (overridable via env): `STUDIO_MAX_FILES=1000`, `STUDIO_MAX_FILE_BYTES=20971520` (20 MB; larger files are skipped rather than kept/hashed and listed in findings and `export` under `skipped_at_intake`, alongside symlinks, non-regular entries, and unreadable files/folders), `STUDIO_MAX_TOTAL_BYTES=104857600` (100 MB), `STUDIO_MAX_CELLS=100000` per spreadsheet and `STUDIO_MAX_IMPORT_CELLS=250000` per import, `STUDIO_MAX_SHEET_CHARS=5000000` per spreadsheet/chat and `STUDIO_MAX_IMPORT_CHARS=10000000` per import, `STUDIO_MAX_IMPORT_SHEETS=2000` per import, `STUDIO_MAX_MESSAGES=50000` per chat and `STUDIO_MAX_IMPORT_MESSAGES=100000` per import, `STUDIO_MAX_TEXT_CHARS=100000` per PDF/OCR and `STUDIO_MAX_IMPORT_TEXT_CHARS=5000000` per import (truncated or missing/omitted-sheet files are marked `partially read`, and files skipped after hitting an import-wide cap are kept unchanged as `kept, not read`). Findings are capped per category (200 each for contradictions, similar rows, duplicate rows, empty tables/columns, duplicate files, and unread notes; 50,000 table-pair comparisons) with explicit omission counts.

`STUDIO_FILES` is bound to one database via `.store-identity` (`store_id`, `generation`, and a per-change random `state_token`, with `prev_token` for single-step post-commit crash recovery); `intake`, `confirm`, `abort`, and `destroy` refuse mismatched, diverged, or older restored databases before modifying state or reaping blobs. Formula cells keep both their cached Excel value (with `xl/styles.xml` date formatting in both `openpyxl` and stdlib readers) and formula text for `ask`, matched by worksheet name so chart sheets never shift cells.

## Test

```sh
DATABASE_URL=postgres://postgres:postgres@127.0.0.1:5432/studio_test make test
```
