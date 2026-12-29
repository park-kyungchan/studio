# [draft] Studio PostgreSQL deployment, role isolation, and auth closure (`deploy-pg`)

Status: `[draft]` (Part II-A / `W1-P0-1`, slimmed per Counsel R1; staged at `deploy/specs/deploy-pg.md` to respect `.github/workflows/rust.yml` top-level allowlist without modifying CI workflows).

Purpose: manage `studio-pg` under systemd (`studio-pg.service`), unify host and container OS identity as `studio-app` (`uid:975`, `gid:975`), remove PostgreSQL superuser `studio` from host peer login and `deploy/studio`, transfer all `raw` schema objects off superuser to `studio_app_owner`, and enforce a single shared rule/permission definition across `deploy/install` and `studio-pg.service`.

## Requirements

- **R1 (`studio-pg.service` container lifecycle & shared install rules — `A-03`, `M-04`):**
  - `studio-pg` MUST be managed by `/etc/systemd/system/studio-pg.service` (replacing unmanaged `--restart unless-stopped`), preserving `--network none`, `--cpus 1`, `--memory 512m --memory-swap 512m`, `--shm-size 128m`, `-c listen_addresses=`, and systemd hardening (`NoNewPrivileges=yes`, `ProtectSystem=full`, `RestrictSUIDSGID=yes`).
  - `deploy/install` MUST install `/etc/systemd/system/studio-pg.service` and activate it under systemd (`systemctl daemon-reload`, `systemctl enable studio-pg.service`, and `systemctl start` if inactive or `systemctl restart` if updated, never swallowing `systemctl` errors with `|| true`) so `studio-pg` has immediate crash supervision without waiting for reboot.
  - `studio remove-all --yes` MUST disable/stop `studio-pg.service` before removing `studio-pg`, unlink `/etc/systemd/system/studio-pg.service`, and run `systemctl daemon-reload` so `Restart=on-failure` cannot respawn the container after deletion.
  - `studio-pg.service` `ExecStartPost` and `deploy/install` MUST share one rule/permission definition (`deploy/pg/reconcile.sh` + `deploy/pg/check_rules.py`):
    - Ensure OS user and group `studio-app` (`uid:975`, `gid:975`, GECOS `"studio-app service"`, home `/nonexistent`, shell `/usr/sbin/nologin`, unified with `APP_USER="studio-app"`) exist on host and inside `studio-pg`, failing closed on any UID/GID collision or mismatch.
    - Reconcile `pg_hba.conf` and `pg_ident.conf` (mode `0600`, owned by the PostgreSQL data directory UID:GID), reload PostgreSQL, and verify `0` errors in `pg_hba_file_rules` and `pg_ident_file_mappings`.
    - Set `/var/lib/studio` to `0750 root:studio-app` and `/var/lib/studio/{inbox,files,export}` to `0770 root:studio-app`, never clobbering permissions back to `0700`.

- **R2 (`studio-pg` auth closure — `M-05`, `R2-01`):**
  - `deploy/pg/pg_hba.conf` and `deploy/pg/pg_ident.conf` MUST enforce exactly these rules (zero `trust`, `host`, `replication`, or host `root -> studio` superuser mappings):
    - `local all studio peer map=studio_admin` with `studio_admin postgres studio` (in-container `uid 999` break-glass only).
    - `local studio studio_app_host peer map=studio_host` with `studio_host root studio_app_host` (non-superuser host-admin login).
    - `local studio studio_app peer map=studio_app` with `studio_app studio-app studio_app` (`uid 975`) and `studio_app root studio_app` (non-superuser `studio_app` only, preserving `/root` path arguments for `studio intake`/`export`).
    - `local studio all reject`.

- **R3 (Retired):**
  - Append-only `lifecycle-platform` Studio backups are retired per Counsel R1 (`M-02`) to preserve 35-day erasure retention; 35-day-pruning `studio/copies.py` owns Studio backups.

- **R4 (`db/migrations/001b_roles_and_ownership.sql` — `M-07`, `A-09`, `R2-01`):**
  - Create and enforce attributes on:
    - `studio_app_owner` (`NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION NOBYPASSRLS`)
    - `studio_app` (`LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION NOBYPASSRLS`)
    - `studio_app_host` (`LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION NOBYPASSRLS`)
  - Transfer ownership of schema `raw`, all tables (`pg_tables`), all 5 views (`raw.v_look_imports`, `raw.v_committed_imports`, `raw.v_look_files`, `raw.v_look_tables`, `raw.v_look_findings`), all sequences, and all functions (all 15+ `SECURITY DEFINER` functions and helper functions) off superuser to `studio_app_owner`.
  - Grant `TEMP` on `current_database()` to `studio_app_owner` (`A-09`, required by `CREATE TEMP TABLE _mv/_kr/_kd` in `raw.recompare_import`), while revoking `TEMP` and `CREATE` from `PUBLIC`, `studio_app`, and `studio_app_host`.
  - Execute `GRANT studio_intake_writer, studio_raw_reader, studio_look_reader TO studio_app;` (`M-07`, required by `SET LOCAL ROLE` in `studio/cli.py`).
  - Grant `studio_app_host` minimal `api` schema usage and `EXECUTE` on `api.{read,begin,commit}` only when schema `api` and those functions exist (`R2-01`); grant `studio_app_host` zero privileges on `raw`.
  - Revoke `PUBLIC` privileges on `raw` and `public` schemas, tables, sequences, and functions.
  - Assert at the end of the migration that `0` superuser-owned schemas, tables, views, sequences, or functions exist in `raw`.

- **R5 (`deploy/studio` superuser removal & child privilege drop):**
  - `deploy/studio` MUST build `DATABASE_URL` as `postgres://studio_app@/studio?host=/var/lib/studio/run` (never `postgres://studio@`).
  - `_serve_phone` `serve_proc` (while `ts_proc` stays `root`) and read/serve commands (`serve`, `list`, `look`, `find`, `rows`, `orphans`) MUST drop to `uid:975`/`gid:975` (`studio-app`, empty supplementary groups) when invoked as `root`.
  - `intake` and `export` connect to PostgreSQL as non-superuser `studio_app` without breaking `/root` file path arguments; `remove-all` stays `root`.

## Verification

- `python3 -m unittest tests.test_deploy -v`: verifies `studio-pg.service` hardening and shared `reconcile.sh`/`check_rules.py` usage, `pg_hba.conf`/`pg_ident.conf` closure (host `root -> studio` refused, `studio_app` and `studio_app_host` allowed), rollback on invalid rules/open logins/signals, and `deploy/studio` `studio_app` URL + `uid:975`/`gid:975` child drop.
- `python3 -m unittest tests.test_intake -v`: verifies `0` superuser-owned objects in `raw`, all 5 views and 15+ `SECURITY DEFINER` functions owned by `studio_app_owner`, `TEMP` privilege on database for `studio_app_owner` only, `SET LOCAL ROLE` + `raw.analyze_import` + `raw.recompare_import` `CREATE TEMP TABLE` pass as `studio_app`, and `studio_app_host` is non-superuser with zero `raw` access.
- `tests/live_db_login.sh` (throwaway PG17 containers only, never touching live `studio-pg` or `/var/lib/studio`): verifies real peer authentication (`current_user = 'studio_app'`, `rolsuper = false`, `rolbypassrls = false`, `RESET ROLE` cannot escalate, `studio-app` uid `975` peer login passes, `root -> studio_app_host` passes as non-superuser, host `root -> studio` fails closed, `nobody` fails closed).

## Rollback

- Stop `studio-pg.service`, restore prior `pg_hba.conf`/`pg_ident.conf` backup, and reload PostgreSQL (`< 30s`; `/var/lib/studio/pg` data remains untouched).
