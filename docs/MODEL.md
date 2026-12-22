# Studio Core Model

## What the core promises

1. **Declared Ontology first.** `ontology/studio.ontology.json` is the single source for object types, properties, interfaces, link types, views, functions, action types, `needed_fact` rules, and row-security policies. `tools/check_ontology.py` runs on every PR and fails if the file and PostgreSQL 17 diverge in either direction. See [ONTOLOGY.md](ONTOLOGY.md) for Palantir citations and gaps.
2. **One database per business; `branch_id` on every domain row.** Cross-business isolation is physical; cross-branch and per-person isolation is enforced by PostgreSQL Row-Level Security (RLS).
3. **Meaningless keys, row versions, and UTC time.** Every object uses a `uuid` primary key and an integer `version` bumped on mutation. All timestamps are `timestamptz` (UTC) with branch timezone defaulting to `Asia/Seoul`.
4. **Writes only through typed actions with decision lineage.** Direct DML is revoked from `studio_app` and all six domain roles (`owner`, `manager`, `desk`, `teacher`, `guardian`, `agent`). Every action is one atomic `SECURITY DEFINER` function, idempotent by `request_id`, stamping one append-only `action_log` row with `actor_id`, `actor_role`, `application`, `ontology_version`, `objects_read` (with versions), `options_shown`, `chosen_option`, `facts_used`, and `facts_missing`—including on halfway failures via subtransaction rollback.
5. **Missing data is first-class; gaps auto-clear.** Epistemic facts live in `claim` and compute via `claim_state` / `read_claim(subject, name)` to `unknown`, `not_applicable`, `guess`, `contradiction` (showing all conflicting claims), `stale`, or `known`. `needed_fact` marks facts `must` (blocks) or `should` (proceeds and logs a gap). `gaps` counts unresolved missing facts and vanishes automatically when the claim becomes `known`/`not_applicable` or its `needed_fact` rule is removed.
6. **Consent gates effects; outbox sends nothing here.** Withdrawing consent flips `has_active_consent` to `false`, cancels pending `outbox` items for that person and purpose, and refuses further `queue_outbox` calls.

## Adding a new type or action in one migration

Update `ontology/studio.ontology.json` (bumping `version`, keeping <= 15 object types and <= 10 actions/type) and add `db/migrations/010_<feature>.sql`:

1. **Metadata:** `UPDATE ontology_meta SET version = <new_version>, installed_at = now() WHERE id = true;`
2. **Table & RLS:** Add `id uuid`, `branch_id uuid REFERENCES branch(id)`, `version integer NOT NULL DEFAULT 1`, and domain columns. Enable RLS, add `FOR SELECT` policies using `current_app_role()`, `current_person_id()`, `current_branch_id()`, and grant `SELECT` only. To extend `teacher` reads to assigned students, add a new `PERMISSIVE` `FOR SELECT` policy on `person`, `consent`, or `claim`.
3. **Needed facts:** `INSERT INTO needed_fact ...` matching `action_types.<name>.needed_facts`.
4. **Action function:** One `SECURITY DEFINER` function (`SET search_path = pg_catalog, public`) with `p_request_id uuid` first and `p_context jsonb DEFAULT '{}'::jsonb` last:
   - Verify `_session_valid(current_user)` (reject `28000` if NULL) and `core_action_replay(...)`.
   - Inside `BEGIN ... EXCEPTION WHEN OTHERS THEN ... END`, check role/scope, record read rows into `v_reads`, check `core_check_facts(...)`, mutate state (bumping `version`), and call `core_log_action(..., 'applied', ...)`.
   - In `EXCEPTION`, call `core_log_action(..., 'refused'|'failed', ...)` and return `{"ok": false, ...}`.
   - Grant `EXECUTE` to `studio_app` and the six roles, then run `make test-core`.

## Growth limits & invariants

Scale limits (100 / 1,000 / 10,000 persons) are measured and updated here by Package D. Never rewritten on growth: UUID keys, action pattern, `action_log` lineage, RLS, export, and additive migrations.

## What must never be done

- Never grant `INSERT`, `UPDATE`, `DELETE`, `TRUNCATE`, or `BYPASSRLS` to `studio_app` or the six domain roles.
- Never trust `current_setting('app.*')` directly; always use `current_person_id()`, `current_app_role()`, `current_branch_id()`.
- Never coerce `unknown`, `stale`, or `contradiction` claims to `0`, `false`, or an arbitrary winner.
- Never mutate `action_log`, drop keys on `merge_person`, omit `security_invoker = true` on views, or commit real PII/credentials.
