# [draft] Studio Van Security & Durability Gate (`P0-4`, `R18`–`R23`)

- **Scope:** Active Studio PR stack (`PRs #16`–`#20`, `origin/studio/pr-{a1,a2,b1,b2,c}-*`).
- **Status:** `[draft]` pre-merge security & durability gate specification (Part II-D of `ws-data-arch-phase0`).
- **Rule alignment:** Matches `SPEC.md` `R18`–`R23`, `A-07`, `A-08`, `A-09`, `R2-01`.

## Gates

### Gate 1 — `raw.*` Ownership, `TEMP` Grant, `studio_app_host` Login & `-u postgres` (`R18`, `A-09`, `R2-01`)
- `db/migrations/002_van.sql` transfers ownership of schema `raw` (when present), `app`, and `api` — including every table (`pg_tables`), every view (`pg_views`, including all 5 `raw.v_*` views), every sequence, and every function (`pg_proc`) — off superuser `studio` to `studio_app_owner`.
- After `REVOKE TEMP, CREATE ON DATABASE ... FROM PUBLIC`, `002_van.sql` executes `GRANT TEMP ON DATABASE <current_database> TO studio_app_owner;` so `raw.analyze_import` and `raw.recompare_import` (`CREATE TEMP TABLE _mv/_kr/_kd`) succeed under `studio_app_owner`.
- `002_van.sql` reconciles `studio_intake_writer`, `studio_raw_reader`, and `studio_look_reader` grants to `studio_app` when present.
- `studio_app_host` is `LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION NOBYPASSRLS` with `USAGE ON SCHEMA api` and `EXECUTE ON FUNCTION api.{read,begin,commit}` ONLY in default sessions, so `app._is_host_session()` works for host-admin acts without superuser. `002_van.sql` creates `studio_meta` owned by `studio_app_owner`, grants `pg_read_all_settings` to `studio_app_owner` (`WITH INHERIT TRUE`), and grants `studio_app_owner` to `studio_app_host` (`WITH INHERIT FALSE, SET TRUE`) so `studio.first_load` opts in transaction-locally via `SET LOCAL ROLE studio_app_owner` while direct `studio_app_host` queries on `app.*` still fail `42501`.
- `deploy/pg/pg_hba.conf`, `deploy/pg/pg_ident.conf`, and `deploy/pg/check_rules.py` enforce `R2` (`studio_admin postgres studio`, `studio_host root studio_app_host`, `studio_app studio-app studio_app`, `studio_app root studio_app`, `local studio all reject`).
- `studio/copies.py`, `deploy/app-install`, `deploy/app-trial-end`, and `deploy/install` use `docker exec -u postgres` (never `-u root`), and `studio/app_host.py`, `studio/first_load.py`, and `deploy/README.md` point host DSNs to `postgres://studio_app_host@/studio?host=/var/lib/studio/run`.
- A final `DO $$ ... END $$` block in `002_van.sql` fails migration if any table, view, or function in `raw`, `app`, or `api` remains owned by a `rolsuper = true` role.

### Gate 2 — PG-Side `cookie_hash` & `EXISTS` Active `device_session` (`R19`, `A-07`)
- `app._check_session(p_session, p_action)` requires a valid 64-hex `p_session->>'cookie_hash'` matching `app.device.cookie_hash` AND `EXISTS (SELECT 1 FROM app.device_session ds WHERE ds.device_id = d.id AND ds.ended_at IS NULL AND app._db_now() <= ds.expires_at)` on every non-host call (`api.read`, `api.begin`, `api.commit`), raising `P0401` (`unauthenticated` / `session_expired`) otherwise.
- `studio/service.py:_session()` passes `cookie_hash` on all DB calls; `studio/web.py` passes the SHA-256 of the HTTP `Cookie` token on every service request.

### Gate 3 — PG `SHUT_ACTIONS`, Lock-First `txid` `api.begin`->`api.commit` Binding & `day_freeze` Audit (`R20`, `R21`, `A-08`)
- `app.action_gate(action text PRIMARY KEY, is_open boolean NOT NULL DEFAULT false, updated_at timestamptz NOT NULL DEFAULT now())` is owned by `studio_app_owner` (`REVOKE ALL FROM studio_app, studio_app_host`) and seeded with all 12 `SHUT_ACTIONS` closed (`false`). Both `api.begin` and `api.commit` refuse closed actions for non-host callers with `not_open`.
- `open_all_actions=True` is forbidden in production startup (`studio/web.py` and `studio/service.py`).
- `api.begin` acquires `pg_advisory_xact_lock(727001)` first and stamps transaction-local GUCs (`studio.begin_txid = txid_current()::text`, `studio.begin_press_id`, `studio.begin_action`) via `set_config(..., true)`.
- `api.commit` rejects any non-host call lacking matching `txid_current()`, `press_id`, and `action` with `P0409` (`begin_required`), consumes the single-use token, validates per-row `expected_day_version` and target FK existence for touched rows, and requires `day_freeze` to write an `app.press` audit row (`trigger_press_id IS NOT NULL`) with monotonic `day_version`.

### Gate 4 — Remove `app.test_clock` from Production Migrations (`R22`)
- `db/migrations/002_van.sql` neither creates nor references `app.test_clock`.
- Production `app._db_now()` returns `now()`, and `app._deletion_open()` reads `app.action_gate` (`action = 'child_delete'`).
- Test clock overrides live strictly in `tests/fixtures/test_clock.sql`. `deploy/install`, `deploy/app-install`, and `deploy/app-trial-end` refuse deployment if any file under `db/migrations/` references `test_clock`.

### Gate 5 — Dual-Anchored `must-not-undo` Durability (`R23`)
- Zero filesystem writes to `must-not-undo` occur before `COMMIT` (`_record_must_not_undo_before_commit` is removed from `studio/service.py`, and pre-commit writes are removed from `studio/app_host.py`).
- `app.must_not_undo_log` (append-only; `REVOKE UPDATE, DELETE, TRUNCATE FROM PUBLIC, studio_app, studio_app_host`) is written atomically inside `api.commit` for `delete`, `device_off`, `device_ok`, `stop`, and `go_on` (both app presses and host acts).
- Immediately after `COMMIT` and synchronously before returning HTTP `200` (and in `studio/app_host.py`), unsynced (`synced_at IS NULL`) rows are `fsync`-appended idempotently to `/var/lib/studio-app/must-not-undo.jsonl` (and copy-place manifest when configured), then marked `synced_at` in PG. Sync failure raises `OutcomeUnknown` (`503`) rather than returning `200`, and replays idempotently on retry/startup.
