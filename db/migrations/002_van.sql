BEGIN;

CREATE EXTENSION IF NOT EXISTS btree_gist;

DO $$
BEGIN
  IF to_regclass('app.applied_migration') IS NOT NULL THEN
    IF EXISTS (SELECT 1 FROM app.applied_migration WHERE name > '002_van.sql') THEN
      RAISE EXCEPTION 'migration_order_refused: newer migration already applied' USING ERRCODE = 'P0409';
    END IF;
  END IF;
END $$;

DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'studio_app_owner') THEN
    CREATE ROLE studio_app_owner NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION NOBYPASSRLS;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'studio_app') THEN
    CREATE ROLE studio_app LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION NOBYPASSRLS;
  ELSE
    ALTER ROLE studio_app LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION NOBYPASSRLS;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'studio_app_host') THEN
    CREATE ROLE studio_app_host LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION NOBYPASSRLS;
  ELSE
    ALTER ROLE studio_app_host LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION NOBYPASSRLS;
  END IF;
END $$;

CREATE SCHEMA IF NOT EXISTS app;
CREATE SCHEMA IF NOT EXISTS api;
CREATE SCHEMA IF NOT EXISTS studio_meta AUTHORIZATION studio_app_owner;
ALTER SCHEMA app OWNER TO studio_app_owner;
ALTER SCHEMA api OWNER TO studio_app_owner;
ALTER SCHEMA studio_meta OWNER TO studio_app_owner;
REVOKE ALL ON SCHEMA app FROM PUBLIC;
REVOKE ALL ON SCHEMA api FROM PUBLIC;
REVOKE ALL ON SCHEMA studio_meta FROM PUBLIC, studio_app, studio_app_host;

-- Tables (schema app). Tables marked P hold names, phones, places, or texts.

CREATE TABLE IF NOT EXISTS app.action_gate (
  action text PRIMARY KEY,
  is_open boolean NOT NULL DEFAULT false,
  updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS app.applied_migration (
  name text PRIMARY KEY,
  applied_at timestamptz NOT NULL DEFAULT now(),
  sha256 text,
  frozen_at timestamptz
);
ALTER TABLE app.applied_migration ADD COLUMN IF NOT EXISTS sha256 text;
ALTER TABLE app.applied_migration ADD COLUMN IF NOT EXISTS frozen_at timestamptz;

CREATE TABLE IF NOT EXISTS app.generation (
  id bigint PRIMARY KEY,
  started_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS app.day_version (
  day date PRIMARY KEY,
  version bigint NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS app.person (
  id text PRIMARY KEY,
  created_at timestamptz NOT NULL DEFAULT now()
);

-- P: readable label for app users (head/keeper)
CREATE TABLE IF NOT EXISTS app.person_profile (
  person_id text PRIMARY KEY REFERENCES app.person(id),
  label text NOT NULL
);

CREATE TABLE IF NOT EXISTS app.login (
  id bigserial PRIMARY KEY,
  login text UNIQUE NOT NULL,
  person_id text NOT NULL REFERENCES app.person(id),
  kind text NOT NULL DEFAULT 'tailscale' CHECK (kind IN ('tailscale')),
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS app.device (
  id text PRIMARY KEY,
  person_id text NOT NULL REFERENCES app.person(id),
  kind text NOT NULL CHECK (kind IN ('phone', 'pc')),
  state text NOT NULL CHECK (state IN ('waiting', 'approved', 'cut_off')),
  last_seen timestamptz,
  created_at timestamptz NOT NULL DEFAULT now()
);

ALTER TABLE app.device ADD COLUMN IF NOT EXISTS dev_num bigserial;
ALTER TABLE app.device ADD COLUMN IF NOT EXISTS login_id bigint REFERENCES app.login(id);
ALTER TABLE app.device ADD COLUMN IF NOT EXISTS cookie_hash bytea;
ALTER TABLE app.device ADD COLUMN IF NOT EXISTS session_expires_at timestamptz;
CREATE UNIQUE INDEX IF NOT EXISTS idx_device_dev_num ON app.device(dev_num);
CREATE UNIQUE INDEX IF NOT EXISTS idx_device_cookie_hash ON app.device(cookie_hash) WHERE cookie_hash IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_device_login_state ON app.device(login_id, state);

CREATE TABLE IF NOT EXISTS app.device_session (
  device_id text PRIMARY KEY REFERENCES app.device(id),
  opened_at timestamptz NOT NULL,
  last_seen timestamptz NOT NULL,
  expires_at timestamptz NOT NULL,
  ended_at timestamptz
);

CREATE TABLE IF NOT EXISTS app.host_word (
  action text NOT NULL,
  target text NOT NULL,
  given_at timestamptz NOT NULL DEFAULT now(),
  used_at timestamptz,
  PRIMARY KEY (action, target)
);

CREATE TABLE IF NOT EXISTS app.access_record (
  seq bigserial PRIMARY KEY,
  person_id text NOT NULL REFERENCES app.person(id),
  device_id text NOT NULL REFERENCES app.device(id),
  device_num bigint,
  what text NOT NULL,
  target_ids jsonb NOT NULL DEFAULT '[]'::jsonb,
  at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS app.role_grant (
  person_id text NOT NULL REFERENCES app.person(id),
  role text NOT NULL CHECK (role IN ('head', 'keeper')),
  granted_at timestamptz NOT NULL DEFAULT now(),
  revoked_at timestamptz,
  PRIMARY KEY (person_id, role)
);

-- P: names and tell phrases
CREATE TABLE IF NOT EXISTS app.child (
  id text PRIMARY KEY,
  label text NOT NULL,
  tell text,
  birth_year int CHECK (birth_year IS NULL OR (birth_year >= 1990 AND birth_year <= 2100)),
  preschool boolean NOT NULL DEFAULT false,
  provisional boolean NOT NULL DEFAULT false,
  deleted_at timestamptz
);

-- P: names and phone numbers
CREATE TABLE IF NOT EXISTS app.guardian (
  id text PRIMARY KEY,
  label text,
  phone text
);

CREATE TABLE IF NOT EXISTS app.child_guardian (
  child_id text NOT NULL REFERENCES app.child(id),
  person_id text NOT NULL REFERENCES app.guardian(id),
  relation text NOT NULL CHECK (relation IN ('mother', 'father', 'grandmother', 'grandfather', 'aunt', 'uncle', 'sibling', 'other')),
  is_contact boolean NOT NULL DEFAULT false,
  may_call boolean NOT NULL DEFAULT true,
  PRIMARY KEY (child_id, person_id)
);

CREATE TABLE IF NOT EXISTS app.child_guardian_log (
  seq bigserial PRIMARY KEY,
  child_id text NOT NULL,
  person_id text NOT NULL,
  relation text NOT NULL,
  is_contact boolean NOT NULL,
  may_call boolean NOT NULL,
  valid_from_at timestamptz NOT NULL
);

-- P: place labels
CREATE TABLE IF NOT EXISTS app.place (
  id text PRIMARY KEY,
  label text NOT NULL
);

CREATE TABLE IF NOT EXISTS app.vehicle (
  id text PRIMARY KEY,
  plate_number text NOT NULL,
  seats int
);

CREATE TABLE IF NOT EXISTS app.period (
  id text PRIMARY KEY,
  title text NOT NULL,
  active boolean NOT NULL DEFAULT false,
  copied_from text REFERENCES app.period(id)
);

CREATE TABLE IF NOT EXISTS app.period_span (
  id bigserial PRIMARY KEY,
  period_id text NOT NULL REFERENCES app.period(id),
  from_day date NOT NULL,
  to_day date,
  CHECK (to_day IS NULL OR from_day <= to_day),
  EXCLUDE USING gist (daterange(from_day, to_day, '[]') WITH &&)
);

CREATE TABLE IF NOT EXISTS app.press (
  id text PRIMARY KEY,
  action text NOT NULL,
  person_id text REFERENCES app.person(id),
  device_id text REFERENCES app.device(id),
  input_ids jsonb NOT NULL,
  was_val jsonb,
  pressed_at timestamptz NOT NULL,
  clock_off int NOT NULL DEFAULT 0,
  effective_at timestamptz NOT NULL,
  received_at timestamptz NOT NULL,
  came_late boolean NOT NULL DEFAULT false,
  result text NOT NULL,
  answer jsonb NOT NULL,
  meta jsonb NOT NULL DEFAULT '{}'::jsonb,
  created_seq bigserial NOT NULL,
  CHECK ((person_id IS NOT NULL AND device_id IS NOT NULL) OR (person_id IS NULL AND device_id IS NULL))
);
ALTER TABLE app.press ALTER COLUMN person_id DROP NOT NULL;
ALTER TABLE app.press ALTER COLUMN device_id DROP NOT NULL;
ALTER TABLE app.press ADD COLUMN IF NOT EXISTS line boolean NOT NULL DEFAULT true;
ALTER TABLE app.press ADD COLUMN IF NOT EXISTS saw_gen bigint;
ALTER TABLE app.press ADD COLUMN IF NOT EXISTS saw_day bigint;
ALTER TABLE app.press ADD COLUMN IF NOT EXISTS write_gen bigint;

-- P: personal fields of presses (such as chat text) with random salt beside them
CREATE TABLE IF NOT EXISTS app.press_private (
  press_id text PRIMARY KEY REFERENCES app.press(id),
  payload jsonb NOT NULL DEFAULT '{}'::jsonb,
  salt bytea NOT NULL,
  content_hash bytea NOT NULL
);

-- Append-only in-tx anchor for must-not-undo acts (synced synchronously post-commit to host JSONL).
CREATE TABLE IF NOT EXISTS app.must_not_undo_log (
  seq bigserial PRIMARY KEY,
  press_id text NOT NULL UNIQUE REFERENCES app.press(id),
  kind text NOT NULL CHECK (kind IN ('delete', 'device_off', 'device_ok', 'stop', 'go_on')),
  payload jsonb NOT NULL,
  recorded_at timestamptz NOT NULL DEFAULT now(),
  synced_at timestamptz
);

-- P: chat short name words linked to one child
CREATE TABLE IF NOT EXISTS app.short_name (
  id text PRIMARY KEY,
  word text NOT NULL,
  child_id text NOT NULL REFERENCES app.child(id)
);

CREATE TABLE IF NOT EXISTS app.child_alias (
  merged_child_id text PRIMARY KEY REFERENCES app.child(id),
  keep_child_id text NOT NULL REFERENCES app.child(id),
  press_id text REFERENCES app.press(id),
  created_at timestamptz NOT NULL DEFAULT now(),
  CHECK (merged_child_id <> keep_child_id)
);

CREATE TABLE IF NOT EXISTS app.stop (
  seq bigserial PRIMARY KEY,
  active boolean NOT NULL,
  level text NOT NULL CHECK (level IN ('all', 'outgoing')),
  reason text NOT NULL,
  since_at timestamptz NOT NULL,
  by_person_id text NOT NULL REFERENCES app.person(id),
  press_id text REFERENCES app.press(id)
);

CREATE TABLE IF NOT EXISTS app.usual_run (
  seq bigserial PRIMARY KEY,
  period_id text NOT NULL REFERENCES app.period(id),
  weekday text NOT NULL CHECK (weekday IN ('mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun')),
  run_id text NOT NULL,
  vehicle_id text NOT NULL REFERENCES app.vehicle(id),
  way text NOT NULL CHECK (way IN ('in', 'home')),
  leaves text NOT NULL,
  ends text,
  from_day date NOT NULL,
  to_day date,
  press_id text REFERENCES app.press(id),
  valid_from_at timestamptz NOT NULL DEFAULT '-infinity',
  superseded_at timestamptz,
  superseded_by_press_id text REFERENCES app.press(id),
  CHECK (to_day IS NULL OR from_day <= to_day),
  EXCLUDE USING gist (
    period_id WITH =,
    run_id WITH =,
    weekday WITH =,
    daterange(from_day, to_day, '[]') WITH &&
  ) WHERE (superseded_at IS NULL)
);

CREATE TABLE IF NOT EXISTS app.usual_ride (
  seq bigserial PRIMARY KEY,
  period_id text NOT NULL REFERENCES app.period(id),
  child_id text NOT NULL REFERENCES app.child(id),
  weekday text NOT NULL CHECK (weekday IN ('mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun')),
  way text NOT NULL CHECK (way IN ('in', 'home')),
  mode text NOT NULL CHECK (mode IN ('run', 'self', 'fetched', 'none')),
  run_id text,
  stop_id text REFERENCES app.place(id),
  receive_kind text NOT NULL CHECK (receive_kind IN ('call', 'alone', 'not_known')),
  receive_person_id text REFERENCES app.guardian(id),
  receive_source text NOT NULL DEFAULT 'table',
  source text NOT NULL DEFAULT 'table',
  ride_at text,
  please_look boolean NOT NULL DEFAULT false,
  fresh_at timestamptz,
  from_day date NOT NULL,
  to_day date,
  press_id text REFERENCES app.press(id),
  valid_from_at timestamptz NOT NULL DEFAULT '-infinity',
  superseded_at timestamptz,
  superseded_by_press_id text REFERENCES app.press(id),
  CHECK (to_day IS NULL OR from_day <= to_day),
  CHECK (receive_kind <> 'call' OR receive_person_id IS NOT NULL),
  EXCLUDE USING gist (
    period_id WITH =,
    child_id WITH =,
    weekday WITH =,
    way WITH =,
    daterange(from_day, to_day, '[]') WITH &&
  ) WHERE (superseded_at IS NULL)
);

CREATE TABLE IF NOT EXISTS app.weekday_state (
  period_id text NOT NULL REFERENCES app.period(id),
  weekday text NOT NULL CHECK (weekday IN ('mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun')),
  way text NOT NULL CHECK (way IN ('in', 'home')),
  state text NOT NULL CHECK (state IN ('draft', 'usual')),
  PRIMARY KEY (period_id, weekday, way)
);

CREATE TABLE IF NOT EXISTS app.closed_day (
  day date PRIMARY KEY,
  kind text NOT NULL CHECK (kind IN ('public_holiday', 'own')),
  state text NOT NULL CHECK (state IN ('closed', 'open', 'undecided'))
);

CREATE TABLE IF NOT EXISTS app.enrolment (
  id text PRIMARY KEY,
  child_id text NOT NULL REFERENCES app.child(id),
  subject text NOT NULL,
  joined_day date NOT NULL,
  left_day date,
  leave_reason text,
  press_id text REFERENCES app.press(id),
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_enrolment_open_unique
  ON app.enrolment(child_id, subject)
  WHERE left_day IS NULL;

CREATE TABLE IF NOT EXISTS app.enrolment_term (
  seq bigserial PRIMARY KEY,
  enrolment_id text NOT NULL REFERENCES app.enrolment(id),
  from_day date NOT NULL,
  to_day date,
  times_per_week int NOT NULL CHECK (times_per_week BETWEEN 1 AND 7),
  weekdays_json jsonb,
  press_id text REFERENCES app.press(id),
  valid_from_at timestamptz NOT NULL DEFAULT '-infinity',
  superseded_at timestamptz,
  superseded_by_press_id text REFERENCES app.press(id),
  CHECK (to_day IS NULL OR from_day <= to_day),
  EXCLUDE USING gist (
    enrolment_id WITH =,
    daterange(from_day, to_day, '[]') WITH &&
  ) WHERE (superseded_at IS NULL)
);

CREATE TABLE IF NOT EXISTS app.arrival (
  seq bigserial PRIMARY KEY,
  press_id text NOT NULL REFERENCES app.press(id),
  kind text NOT NULL CHECK (kind IN ('came', 'came_undo')),
  child_id text NOT NULL REFERENCES app.child(id),
  day date NOT NULL,
  arrival_press_id text REFERENCES app.press(id),
  effective_at timestamptz NOT NULL,
  received_at timestamptz NOT NULL
);

CREATE TABLE IF NOT EXISTS app.open_choice (
  seq bigserial PRIMARY KEY,
  press_id text NOT NULL REFERENCES app.press(id),
  day date NOT NULL,
  child_id text,
  way text,
  aspect text NOT NULL,
  mine_json jsonb,
  current_json jsonb,
  since_at timestamptz NOT NULL,
  settled_at timestamptz,
  settled_by_press_id text REFERENCES app.press(id)
);
ALTER TABLE app.open_choice DROP COLUMN IF EXISTS raw_action;
ALTER TABLE app.open_choice DROP COLUMN IF EXISTS raw_value_json;
ALTER TABLE app.open_choice ADD COLUMN IF NOT EXISTS orig_press_id text REFERENCES app.press(id);
ALTER TABLE app.open_choice ADD COLUMN IF NOT EXISTS scope text;
ALTER TABLE app.open_choice ADD COLUMN IF NOT EXISTS weekday text;

-- Frozen day records (IDs only; no names, phones, places, or texts).
CREATE TABLE IF NOT EXISTS app.day_record (
  id bigserial PRIMARY KEY,
  day date NOT NULL,
  version int NOT NULL,
  day_version bigint NOT NULL DEFAULT 0,
  rules_version text NOT NULL,
  snapshot jsonb NOT NULL,
  misses jsonb NOT NULL DEFAULT '[]'::jsonb,
  trigger_press_id text REFERENCES app.press(id),
  frozen_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (day, version)
);

CREATE TABLE IF NOT EXISTS app.run_day (
  seq bigserial PRIMARY KEY,
  day date NOT NULL,
  run_id text NOT NULL,
  kind text NOT NULL,
  vehicle_id text NOT NULL REFERENCES app.vehicle(id),
  way text NOT NULL CHECK (way IN ('in', 'home')),
  leaves text NOT NULL,
  ends text,
  press_id text REFERENCES app.press(id),
  effective_at timestamptz NOT NULL,
  received_at timestamptz NOT NULL,
  undone boolean NOT NULL DEFAULT false
);

CREATE TABLE IF NOT EXISTS app.day_change (
  seq bigserial PRIMARY KEY,
  press_id text NOT NULL REFERENCES app.press(id),
  day date NOT NULL,
  child_id text NOT NULL REFERENCES app.child(id),
  aspect text NOT NULL CHECK (aspect IN ('presence', 'way_in', 'way_home', 'receiver', 'stop')),
  way text,
  value_json jsonb NOT NULL,
  who_said text,
  effective_at timestamptz NOT NULL,
  received_at timestamptz NOT NULL
);

CREATE TABLE IF NOT EXISTS app.list_issue (
  seq bigserial PRIMARY KEY,
  id text UNIQUE NOT NULL,
  day date NOT NULL,
  runs_json jsonb NOT NULL,
  handed_at timestamptz,
  given_at timestamptz,
  withdrawn_at timestamptz,
  by_person_id text NOT NULL REFERENCES app.person(id),
  out_json jsonb NOT NULL DEFAULT '[]'::jsonb,
  in_json jsonb NOT NULL DEFAULT '[]'::jsonb,
  usual_runs_json jsonb NOT NULL DEFAULT '{}'::jsonb,
  press_id text REFERENCES app.press(id),
  received_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS app.issue_entry (
  id bigserial PRIMARY KEY,
  issue_id text NOT NULL REFERENCES app.list_issue(id),
  run_id text NOT NULL,
  child_id text NOT NULL REFERENCES app.child(id),
  stop_id text REFERENCES app.place(id),
  receive_kind text NOT NULL CHECK (receive_kind IN ('call', 'alone', 'not_known')),
  receive_person_id text REFERENCES app.guardian(id),
  entry_at text
);

-- P: exact text handed over for an issue
CREATE TABLE IF NOT EXISTS app.issue_text (
  issue_id text PRIMARY KEY REFERENCES app.list_issue(id),
  body text NOT NULL
);

-- No FK on issue_id so a driver_knows fact can wait for a missing issue (11.5 point 4).
CREATE TABLE IF NOT EXISTS app.driver_known (
  seq bigserial PRIMARY KEY,
  issue_id text NOT NULL,
  run_id text NOT NULL,
  vehicle_id text REFERENCES app.vehicle(id),
  how text NOT NULL CHECK (how IN ('he_answered', 'i_called')),
  effective_at timestamptz NOT NULL,
  received_at timestamptz NOT NULL,
  press_id text NOT NULL REFERENCES app.press(id)
);

-- Indexes
CREATE INDEX IF NOT EXISTS idx_device_person ON app.device(person_id);
CREATE INDEX IF NOT EXISTS idx_child_guardian_child ON app.child_guardian(child_id);
CREATE INDEX IF NOT EXISTS idx_usual_run_lookup ON app.usual_run(period_id, weekday);
CREATE INDEX IF NOT EXISTS idx_usual_ride_lookup ON app.usual_ride(period_id, weekday);
CREATE INDEX IF NOT EXISTS idx_usual_ride_child ON app.usual_ride(child_id) WHERE superseded_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_enrolment_child ON app.enrolment(child_id);
CREATE INDEX IF NOT EXISTS idx_enrolment_term_enr ON app.enrolment_term(enrolment_id) WHERE superseded_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_arrival_day ON app.arrival(day, effective_at, seq);
CREATE INDEX IF NOT EXISTS idx_arrival_came ON app.arrival(seq) WHERE kind = 'came';
CREATE INDEX IF NOT EXISTS idx_open_choice_day ON app.open_choice(day) WHERE settled_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_open_choice_press ON app.open_choice(press_id, aspect);
CREATE INDEX IF NOT EXISTS idx_day_record_day ON app.day_record(day, version);
CREATE INDEX IF NOT EXISTS idx_run_day_day ON app.run_day(day, effective_at, seq);
CREATE INDEX IF NOT EXISTS idx_day_change_day ON app.day_change(day, effective_at, seq);
CREATE INDEX IF NOT EXISTS idx_list_issue_day ON app.list_issue(day);
CREATE INDEX IF NOT EXISTS idx_list_issue_day_seq ON app.list_issue(day, seq);
CREATE INDEX IF NOT EXISTS idx_list_issue_day_desc ON app.list_issue(day DESC, seq DESC);
CREATE INDEX IF NOT EXISTS idx_list_issue_runs_gin ON app.list_issue USING gin (runs_json jsonb_path_ops)
  WITH (fastupdate = off);
CREATE INDEX IF NOT EXISTS idx_issue_entry_issue ON app.issue_entry(issue_id);
CREATE INDEX IF NOT EXISTS idx_driver_known_issue ON app.driver_known(issue_id);
CREATE INDEX IF NOT EXISTS idx_press_given_issues ON app.press USING gin ((meta->'given_issues'))
  WHERE action = 'list_given' AND result = 'done';
CREATE INDEX IF NOT EXISTS idx_press_given_input_issues ON app.press USING gin ((input_ids->'issues'))
  WHERE action = 'list_given' AND result = 'done';
CREATE INDEX IF NOT EXISTS idx_press_withdrawn_issues ON app.press USING gin ((meta->'withdrew_issues'))
  WHERE action = 'list_withdrawn' AND result = 'done';
CREATE INDEX IF NOT EXISTS idx_press_withdrawn_done ON app.press (created_seq)
  WHERE action = 'list_withdrawn' AND result = 'done' AND meta ? 'withdrew_issues';
CREATE INDEX IF NOT EXISTS idx_press_undo_target ON app.press ((input_ids->>'press'))
  WHERE action = 'undo' AND result = 'done';
CREATE INDEX IF NOT EXISTS idx_press_undo_withdrew_issue ON app.press ((meta->>'withdrew_issue'))
  WHERE action = 'undo' AND result = 'done' AND meta ? 'withdrew_issue';
CREATE INDEX IF NOT EXISTS idx_press_day_done ON app.press ((meta->>'date'))
  WHERE result = 'done' AND action <> 'undo';
CREATE INDEX IF NOT EXISTS idx_press_meta_dates ON app.press USING gin ((meta->'dates'))
  WHERE result = 'done' AND action <> 'undo' AND meta ? 'dates';
CREATE INDEX IF NOT EXISTS idx_press_input_day_done ON app.press ((input_ids->>'date'))
  WHERE result = 'done' AND action <> 'undo' AND NOT (meta ? 'dates') AND (meta->>'date') IS NULL;
CREATE INDEX IF NOT EXISTS idx_press_eff_day_done ON app.press (((effective_at AT TIME ZONE 'Asia/Seoul')::date))
  WHERE result = 'done' AND action <> 'undo' AND NOT (meta ? 'dates') AND (meta->>'date') IS NULL AND (input_ids->>'date') IS NULL;
CREATE INDEX IF NOT EXISTS idx_press_period_changes ON app.press (effective_at, created_seq)
  WHERE action IN ('period_open', 'period_close', 'period_again') AND result = 'done';
CREATE INDEX IF NOT EXISTS idx_press_day_closed ON app.press ((input_ids->>'date'), effective_at, created_seq)
  WHERE action = 'day_closed' AND result = 'done';

-- Seed initial generation, migration record, and closed SHUT_ACTIONS gate
INSERT INTO app.generation(id) VALUES (1) ON CONFLICT (id) DO NOTHING;
INSERT INTO app.applied_migration(name) VALUES ('002_van.sql') ON CONFLICT (name) DO NOTHING;
INSERT INTO app.action_gate(action, is_open) VALUES
  ('period_open', false),
  ('period_close', false),
  ('period_again', false),
  ('enrolment_set', false),
  ('enrolment_end', false),
  ('person_set', false),
  ('short_name_set', false),
  ('stop', false),
  ('go_on', false),
  ('device_ok', false),
  ('device_off', false),
  ('child_delete', false)
ON CONFLICT (action) DO NOTHING;

-- Inner helpers (schema app; never granted to studio_app)

CREATE OR REPLACE FUNCTION app._db_now() RETURNS timestamptz
LANGUAGE sql STABLE AS $$
  SELECT now();
$$;

CREATE OR REPLACE FUNCTION app._weekday_name(p_day date) RETURNS text
LANGUAGE sql IMMUTABLE AS $$
  SELECT (ARRAY['mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun'])[EXTRACT(ISODOW FROM p_day)::int];
$$;

CREATE OR REPLACE FUNCTION app._effective_times(
  p_pressed_at timestamptz,
  p_clock_off int,
  p_received_at timestamptz,
  OUT effective_at timestamptz,
  OUT came_late boolean
)
LANGUAGE plpgsql IMMUTABLE AS $$
DECLARE
  v_raw timestamptz;
BEGIN
  v_raw := p_pressed_at + make_interval(secs => COALESCE(p_clock_off, 0));
  IF v_raw > p_received_at + interval '2 minutes' THEN
    effective_at := p_received_at;
  ELSE
    effective_at := v_raw;
  END IF;
  came_late := (p_received_at - v_raw) > interval '24 hours';
END $$;

-- Strictly increasing effective_at per (child, day) across ALL aspects and ways,
-- and after the newest read row for whole-day operations (e.g. weekday_confirm).
CREATE OR REPLACE FUNCTION app._next_effective_at(
  p_eff_at timestamptz,
  p_rows jsonb,
  p_whole_days date[] DEFAULT NULL
) RETURNS timestamptz
LANGUAGE plpgsql STABLE AS $$
DECLARE
  v_max_eff timestamptz := p_eff_at;
  v_prev_eff timestamptz;
  v_item jsonb;
  v_day date;
  v_cids text[];
BEGIN
  IF p_whole_days IS NOT NULL AND cardinality(p_whole_days) > 0 THEN
    SELECT GREATEST(
      (SELECT max(dc.effective_at) FROM app.day_change dc WHERE dc.day = ANY(p_whole_days)),
      (SELECT max(ar.effective_at) FROM app.arrival ar WHERE ar.day = ANY(p_whole_days)),
      (SELECT max(rd.effective_at) FROM app.run_day rd WHERE rd.day = ANY(p_whole_days))
    ) INTO v_prev_eff;
    IF v_prev_eff IS NOT NULL THEN
      v_max_eff := GREATEST(v_max_eff, v_prev_eff + interval '1 microsecond');
    END IF;
  END IF;

  IF p_rows ? 'day_change' THEN
    FOR v_item IN SELECT jsonb_array_elements(p_rows->'day_change') LOOP
      v_day := (v_item->>'day')::date;
      v_cids := app._child_ids(v_item->>'child');
      SELECT GREATEST(
        (SELECT max(dc.effective_at) FROM app.day_change dc WHERE dc.day = v_day AND dc.child_id = ANY(v_cids)),
        (SELECT max(ar.effective_at) FROM app.arrival ar WHERE ar.day = v_day AND ar.child_id = ANY(v_cids))
      ) INTO v_prev_eff;
      IF v_prev_eff IS NOT NULL THEN
        v_max_eff := GREATEST(v_max_eff, v_prev_eff + interval '1 microsecond');
      END IF;
    END LOOP;
  END IF;

  IF p_rows ? 'arrival' THEN
    FOR v_item IN SELECT jsonb_array_elements(p_rows->'arrival') LOOP
      v_day := (v_item->>'day')::date;
      v_cids := app._child_ids(v_item->>'child');
      SELECT GREATEST(
        (SELECT max(ar.effective_at) FROM app.arrival ar WHERE ar.day = v_day AND ar.child_id = ANY(v_cids)),
        (SELECT max(dc.effective_at) FROM app.day_change dc WHERE dc.day = v_day AND dc.child_id = ANY(v_cids))
      ) INTO v_prev_eff;
      IF v_prev_eff IS NOT NULL THEN
        v_max_eff := GREATEST(v_max_eff, v_prev_eff + interval '1 microsecond');
      END IF;
    END LOOP;
  END IF;

  IF p_rows ? 'run_day' THEN
    FOR v_item IN SELECT jsonb_array_elements(p_rows->'run_day') LOOP
      SELECT max(rd.effective_at) INTO v_prev_eff
        FROM app.run_day rd
       WHERE rd.day = (v_item->>'date')::date
         AND rd.run_id = (v_item->>'run')
         AND NOT rd.undone;
      IF v_prev_eff IS NOT NULL THEN
        v_max_eff := GREATEST(v_max_eff, v_prev_eff + interval '1 microsecond');
      END IF;
    END LOOP;
  END IF;

  RETURN v_max_eff;
END $$;

CREATE OR REPLACE FUNCTION app._action_is_open(p_action text) RETURNS boolean
LANGUAGE sql STABLE AS $$
  SELECT COALESCE((SELECT ag.is_open FROM app.action_gate ag WHERE ag.action = p_action), true);
$$;

CREATE OR REPLACE FUNCTION app._deletion_open() RETURNS boolean
LANGUAGE sql STABLE AS $$
  SELECT COALESCE((SELECT ag.is_open FROM app.action_gate ag WHERE ag.action = 'child_delete'), false);
$$;

CREATE OR REPLACE FUNCTION app._is_host_session() RETURNS boolean
LANGUAGE sql STABLE AS $$
  SELECT session_user <> 'studio_app'
     AND (
       pg_has_role(session_user, 'studio_app_host', 'MEMBER')
       OR EXISTS (SELECT 1 FROM pg_roles WHERE rolname = session_user AND rolsuper)
     );
$$;

CREATE OR REPLACE FUNCTION app._session_ttl(p_kind text) RETURNS interval
LANGUAGE sql IMMUTABLE AS $$
  SELECT CASE WHEN p_kind = 'pc' THEN interval '12 hours' ELSE interval '30 days' END;
$$;

CREATE OR REPLACE FUNCTION app._resolve_alias(p_child_id text) RETURNS text
LANGUAGE plpgsql STABLE AS $$
DECLARE
  v_curr text := p_child_id;
  v_next text;
  v_steps int := 0;
BEGIN
  IF v_curr IS NULL THEN
    RETURN NULL;
  END IF;
  WHILE v_steps < 64 LOOP
    SELECT ca.keep_child_id INTO v_next FROM app.child_alias ca WHERE ca.merged_child_id = v_curr;
    EXIT WHEN NOT FOUND OR v_next IS NULL OR v_next = v_curr;
    v_curr := v_next;
    v_steps := v_steps + 1;
  END LOOP;
  RETURN v_curr;
END $$;

CREATE OR REPLACE FUNCTION app._child_ids(p_child_id text) RETURNS text[]
LANGUAGE sql STABLE AS $$
  SELECT COALESCE(array_agg(DISTINCT x ORDER BY x), ARRAY[]::text[])
    FROM (
      SELECT p_child_id AS x
      UNION
      SELECT app._resolve_alias(p_child_id) AS x
      UNION
      SELECT ca.merged_child_id AS x
        FROM app.child_alias ca
       WHERE app._resolve_alias(ca.merged_child_id) = app._resolve_alias(p_child_id)
    ) s
   WHERE x IS NOT NULL;
$$;

CREATE OR REPLACE FUNCTION app._is_child_deleted(p_child_id text) RETURNS boolean
LANGUAGE sql STABLE AS $$
  SELECT p_child_id IS NOT NULL AND EXISTS (
    SELECT 1 FROM app.child c
     WHERE c.id = ANY(app._child_ids(p_child_id))
       AND c.deleted_at IS NOT NULL
  );
$$;

CREATE OR REPLACE FUNCTION app._alias_map() RETURNS jsonb
LANGUAGE sql STABLE AS $$
  SELECT COALESCE((SELECT jsonb_object_agg(ca.merged_child_id, ca.keep_child_id) FROM app.child_alias ca), '{}'::jsonb);
$$;

CREATE OR REPLACE FUNCTION app._alias_times_map() RETURNS jsonb
LANGUAGE sql STABLE AS $$
  SELECT COALESCE((
    SELECT jsonb_object_agg(ca.merged_child_id, COALESCE(p.effective_at, ca.created_at))
      FROM app.child_alias ca
      LEFT JOIN app.press p ON ca.press_id IS NOT NULL AND p.id = ca.press_id
  ), '{}'::jsonb);
$$;

CREATE OR REPLACE FUNCTION app._current_stop() RETURNS jsonb
LANGUAGE sql STABLE AS $$
  WITH latest_per_level AS (
    SELECT DISTINCT ON (s.level) s.level, s.active, s.reason, s.since_at, s.by_person_id, s.seq
      FROM app.stop s
     ORDER BY s.level, s.seq DESC
  )
  SELECT jsonb_build_object(
    'active', true,
    'level', l.level,
    'reason', l.reason,
    'since', l.since_at,
    'by', l.by_person_id
  )
  FROM latest_per_level l
  WHERE l.active
  ORDER BY CASE l.level WHEN 'all' THEN 1 ELSE 2 END, l.seq DESC
  LIMIT 1;
$$;

CREATE OR REPLACE FUNCTION app._record_access(
  p_person_id text,
  p_device_id text,
  p_what text,
  p_targets jsonb DEFAULT '[]'::jsonb
) RETURNS void
LANGUAGE plpgsql AS $$
DECLARE
  v_dev_num bigint;
BEGIN
  IF p_person_id IS NULL OR p_person_id = '__host__' OR p_device_id IS NULL OR p_device_id = '__host__' THEN
    RETURN;
  END IF;
  SELECT d.dev_num INTO v_dev_num FROM app.device d WHERE d.id = p_device_id;
  IF NOT FOUND THEN
    RETURN;
  END IF;
  INSERT INTO app.access_record(person_id, device_id, device_num, what, target_ids, at)
  VALUES (p_person_id, p_device_id, v_dev_num, p_what, COALESCE(p_targets, '[]'::jsonb), app._db_now());
END $$;

CREATE OR REPLACE FUNCTION app._delete_child_data(p_child_id text, p_now timestamptz)
RETURNS text[]
LANGUAGE plpgsql AS $$
DECLARE
  v_cids text[] := app._child_ids(p_child_id);
  v_excl_guardians text[] := ARRAY[]::text[];
  v_excl_places text[] := ARRAY[]::text[];
  v_aff_issues text[] := ARRAY[]::text[];
BEGIN
  IF COALESCE(array_length(v_cids, 1), 0) = 0 THEN
    RETURN ARRAY[]::text[];
  END IF;

  -- Guardians linked exclusively to deleted children (not linked, receiver, usual ride,
  -- change, open choice, or text with any surviving child).
  WITH del_guardians AS (
    SELECT DISTINCT person_id AS gid
      FROM (
        SELECT cg.person_id FROM app.child_guardian cg WHERE cg.child_id = ANY(v_cids)
        UNION
        SELECT cgl.person_id FROM app.child_guardian_log cgl WHERE cgl.child_id = ANY(v_cids)
        UNION
        SELECT ud.receive_person_id FROM app.usual_ride ud WHERE ud.child_id = ANY(v_cids) AND ud.receive_person_id IS NOT NULL
        UNION
        SELECT ie.receive_person_id FROM app.issue_entry ie WHERE ie.child_id = ANY(v_cids) AND ie.receive_person_id IS NOT NULL
        UNION
        SELECT dc.value_json->>'who' FROM app.day_change dc WHERE dc.child_id = ANY(v_cids) AND dc.value_json->>'who' IS NOT NULL
        UNION
        SELECT dc.value_json->'receive'->>'who' FROM app.day_change dc WHERE dc.child_id = ANY(v_cids) AND dc.value_json->'receive'->>'who' IS NOT NULL
        UNION
        SELECT p.input_ids->>'person' FROM app.press p
         WHERE p.action IN ('person_new', 'person_set')
           AND (p.input_ids->>'child') = ANY(v_cids)
           AND p.input_ids->>'person' IS NOT NULL
      ) u
     WHERE person_id IS NOT NULL
  )
  SELECT COALESCE(array_agg(DISTINCT dg.gid), ARRAY[]::text[]) INTO v_excl_guardians
    FROM del_guardians dg
    JOIN app.guardian g ON g.id = dg.gid
   WHERE NOT EXISTS (
     SELECT 1 FROM app.child_guardian cg2
       JOIN app.child c2 ON c2.id = cg2.child_id
      WHERE cg2.person_id = dg.gid
        AND NOT (cg2.child_id = ANY(v_cids))
        AND c2.deleted_at IS NULL
   )
   AND NOT EXISTS (
     SELECT 1 FROM app.child_guardian_log cgl2
       JOIN app.child c2 ON c2.id = cgl2.child_id
      WHERE cgl2.person_id = dg.gid
        AND NOT (cgl2.child_id = ANY(v_cids))
        AND c2.deleted_at IS NULL
   )
   AND NOT EXISTS (
     SELECT 1 FROM app.usual_ride ud2
       JOIN app.child c2 ON c2.id = ud2.child_id
      WHERE ud2.receive_person_id = dg.gid
        AND NOT (ud2.child_id = ANY(v_cids))
        AND c2.deleted_at IS NULL
   )
   AND NOT EXISTS (
     SELECT 1 FROM app.issue_entry ie2
       JOIN app.child c2 ON c2.id = ie2.child_id
      WHERE ie2.receive_person_id = dg.gid
        AND NOT (ie2.child_id = ANY(v_cids))
        AND c2.deleted_at IS NULL
   )
   AND NOT EXISTS (
     SELECT 1 FROM app.day_change dc2
       JOIN app.child c2 ON c2.id = dc2.child_id
      WHERE NOT (dc2.child_id = ANY(v_cids))
        AND c2.deleted_at IS NULL
        AND (
          dc2.value_json->>'who' = dg.gid
          OR dc2.value_json->'receive'->>'who' = dg.gid
        )
   )
   AND NOT EXISTS (
     SELECT 1 FROM app.open_choice oc2
       JOIN app.child c2 ON c2.id = oc2.child_id
      WHERE oc2.child_id IS NOT NULL
        AND NOT (oc2.child_id = ANY(v_cids))
        AND c2.deleted_at IS NULL
        AND (
          oc2.mine_json->>'who' = dg.gid
          OR oc2.current_json->>'who' = dg.gid
        )
   )
   AND NOT EXISTS (
     SELECT 1 FROM app.issue_text it2
       JOIN app.issue_entry ie3 ON ie3.issue_id = it2.issue_id
       JOIN app.child c3 ON c3.id = ie3.child_id
      WHERE NOT (ie3.child_id = ANY(v_cids))
        AND c3.deleted_at IS NULL
        AND (
          (g.label IS NOT NULL AND g.label <> '' AND position(g.label IN it2.body) > 0)
          OR (g.phone IS NOT NULL AND g.phone <> '' AND position(g.phone IN it2.body) > 0)
        )
   );

  -- Places used ONLY by deleted children.
  WITH del_places AS (
    SELECT DISTINCT pid AS plid
      FROM (
        SELECT ud.stop_id AS pid FROM app.usual_ride ud WHERE ud.child_id = ANY(v_cids) AND ud.stop_id IS NOT NULL
        UNION
        SELECT ie.stop_id AS pid FROM app.issue_entry ie WHERE ie.child_id = ANY(v_cids) AND ie.stop_id IS NOT NULL
        UNION
        SELECT dc.value_json->>'stop' AS pid FROM app.day_change dc WHERE dc.child_id = ANY(v_cids) AND dc.value_json->>'stop' IS NOT NULL
        UNION
        SELECT dc.value_json #>> '{}' AS pid FROM app.day_change dc WHERE dc.child_id = ANY(v_cids) AND dc.aspect = 'stop' AND jsonb_typeof(dc.value_json) = 'string'
      ) u
     WHERE pid IS NOT NULL
  )
  SELECT COALESCE(array_agg(DISTINCT dp.plid), ARRAY[]::text[]) INTO v_excl_places
    FROM del_places dp
   WHERE NOT EXISTS (
     SELECT 1 FROM app.usual_ride ud2
       JOIN app.child c2 ON c2.id = ud2.child_id
      WHERE ud2.stop_id = dp.plid
        AND NOT (ud2.child_id = ANY(v_cids))
        AND c2.deleted_at IS NULL
   )
   AND NOT EXISTS (
     SELECT 1 FROM app.issue_entry ie2
       JOIN app.child c2 ON c2.id = ie2.child_id
      WHERE ie2.stop_id = dp.plid
        AND NOT (ie2.child_id = ANY(v_cids))
        AND c2.deleted_at IS NULL
   )
   AND NOT EXISTS (
     SELECT 1 FROM app.day_change dc2
       JOIN app.child c2 ON c2.id = dc2.child_id
      WHERE NOT (dc2.child_id = ANY(v_cids))
        AND c2.deleted_at IS NULL
        AND (
          dc2.value_json->>'stop' = dp.plid
          OR (dc2.aspect = 'stop' AND jsonb_typeof(dc2.value_json) = 'string' AND (dc2.value_json #>> '{}') = dp.plid)
        )
   )
   AND NOT EXISTS (
     SELECT 1 FROM app.day_record dr2,
          jsonb_array_elements(COALESCE(dr2.snapshot->'runs', '[]'::jsonb)) rj,
          jsonb_array_elements(COALESCE(rj->'entries', '[]'::jsonb)) ej
      WHERE (ej->>'stop') = dp.plid
        AND NOT ((ej->>'child') = ANY(v_cids))
   );

  -- Issues that mention any deleted child in issue_entry, out_json, in_json, or usual_runs_json.
  SELECT COALESCE(array_agg(DISTINCT iid), ARRAY[]::text[]) INTO v_aff_issues
    FROM (
      SELECT ie.issue_id AS iid FROM app.issue_entry ie WHERE ie.child_id = ANY(v_cids)
      UNION
      SELECT li.id AS iid
        FROM app.list_issue li,
             jsonb_array_elements(CASE WHEN jsonb_typeof(li.out_json) = 'array' THEN li.out_json ELSE '[]'::jsonb END) oj
       WHERE (oj->>'child') = ANY(v_cids)
      UNION
      SELECT li.id AS iid
        FROM app.list_issue li,
             jsonb_array_elements(CASE WHEN jsonb_typeof(li.in_json) = 'array' THEN li.in_json ELSE '[]'::jsonb END) ij
       WHERE (ij->>'child') = ANY(v_cids)
      UNION
      SELECT li.id AS iid
        FROM app.list_issue li,
             jsonb_each(CASE WHEN jsonb_typeof(li.usual_runs_json) = 'object' THEN li.usual_runs_json ELSE '{}'::jsonb END) ur,
             jsonb_array_elements(CASE WHEN jsonb_typeof(ur.value->'entries') = 'array' THEN ur.value->'entries' ELSE '[]'::jsonb END) ue
       WHERE (ue->>'child') = ANY(v_cids)
      UNION
      SELECT li.id AS iid
        FROM app.list_issue li,
             jsonb_each(CASE WHEN jsonb_typeof(li.usual_runs_json) = 'object' THEN li.usual_runs_json ELSE '{}'::jsonb END) ur,
             jsonb_array_elements_text(CASE WHEN jsonb_typeof(ur.value->'keep') = 'array' THEN ur.value->'keep' ELSE '[]'::jsonb END) uk
       WHERE uk = ANY(v_cids)
    ) s
   WHERE iid IS NOT NULL;

  -- Clear deleted child mentions from list_issue.usual_runs_json (entries and keep).
  IF COALESCE(array_length(v_aff_issues, 1), 0) > 0 THEN
    UPDATE app.list_issue li
       SET usual_runs_json = COALESCE((
         SELECT jsonb_object_agg(
           ur.key,
           CASE
             WHEN jsonb_typeof(ur.value) = 'object' THEN
               CASE
                 WHEN ur.value ? 'keep' THEN
                   jsonb_set(
                     jsonb_set(
                       ur.value,
                       '{entries}',
                       COALESCE((
                         SELECT jsonb_agg(ue)
                           FROM jsonb_array_elements(
                             CASE WHEN jsonb_typeof(ur.value->'entries') = 'array' THEN ur.value->'entries' ELSE '[]'::jsonb END
                           ) ue
                          WHERE NOT ((ue->>'child') = ANY(v_cids))
                       ), '[]'::jsonb)
                     ),
                     '{keep}',
                     COALESCE((
                       SELECT jsonb_agg(to_jsonb(uk))
                         FROM jsonb_array_elements_text(
                           CASE WHEN jsonb_typeof(ur.value->'keep') = 'array' THEN ur.value->'keep' ELSE '[]'::jsonb END
                         ) uk
                        WHERE NOT (uk = ANY(v_cids))
                     ), '[]'::jsonb)
                   )
                 ELSE
                   jsonb_set(
                     ur.value,
                     '{entries}',
                     COALESCE((
                       SELECT jsonb_agg(ue)
                         FROM jsonb_array_elements(
                           CASE WHEN jsonb_typeof(ur.value->'entries') = 'array' THEN ur.value->'entries' ELSE '[]'::jsonb END
                         ) ue
                        WHERE NOT ((ue->>'child') = ANY(v_cids))
                     ), '[]'::jsonb)
                   )
               END
             ELSE ur.value
           END
         )
         FROM jsonb_each(
           CASE WHEN jsonb_typeof(li.usual_runs_json) = 'object' THEN li.usual_runs_json ELSE '{}'::jsonb END
         ) ur
       ), '{}'::jsonb)
     WHERE li.id = ANY(v_aff_issues)
       AND jsonb_typeof(li.usual_runs_json) = 'object'
       AND li.usual_runs_json <> '{}'::jsonb;
  END IF;

  -- Scrub child P columns (row stays as tombstone so FKs hold and old presses answer gone).
  UPDATE app.child
     SET label = '',
         tell = NULL,
         birth_year = NULL,
         preschool = false,
         provisional = false,
         deleted_at = COALESCE(deleted_at, p_now)
   WHERE id = ANY(v_cids);

  -- Remove short names and child_guardian links for deleted children.
  DELETE FROM app.short_name WHERE child_id = ANY(v_cids);
  DELETE FROM app.child_guardian WHERE child_id = ANY(v_cids);
  DELETE FROM app.child_guardian_log WHERE child_id = ANY(v_cids);

  -- Scrub exclusive guardians (keep row for FKs in historical issue_entry/usual_ride).
  IF COALESCE(array_length(v_excl_guardians, 1), 0) > 0 THEN
    UPDATE app.guardian
       SET label = NULL,
           phone = NULL
     WHERE id = ANY(v_excl_guardians);
  END IF;

  -- Scrub exclusive places (keep row for FKs in historical issue_entry/usual_ride).
  IF COALESCE(array_length(v_excl_places, 1), 0) > 0 THEN
    UPDATE app.place
       SET label = ''
     WHERE id = ANY(v_excl_places);
  END IF;

  -- Remove exact texts of issues containing deleted child(ren) (including taken-out entries).
  IF COALESCE(array_length(v_aff_issues, 1), 0) > 0 THEN
    DELETE FROM app.issue_text WHERE issue_id = ANY(v_aff_issues);
  END IF;

  -- Remove press_private rows for presses involving deleted child(ren), exclusive guardians,
  -- exclusive places, affected issues, or structured answer_private/answer_preview items
  -- referencing any of those exact IDs (never substring LIKE matching).
  DELETE FROM app.press_private pp
   USING app.press p
   WHERE pp.press_id = p.id
     AND (
       (p.input_ids->>'child') = ANY(v_cids)
       OR (p.meta->>'child') = ANY(v_cids)
       OR (p.action = 'same_child' AND ((p.input_ids->>'keep') = ANY(v_cids) OR (p.input_ids->>'merge') = ANY(v_cids)))
       OR (p.input_ids ? 'children' AND (p.input_ids->'children') ?| v_cids)
       OR (p.action IN ('person_new', 'person_set') AND (p.input_ids->>'person') = ANY(v_excl_guardians))
       OR (p.action = 'place_new' AND (p.input_ids->>'place') = ANY(v_excl_places))
       OR (p.action = 'list_handed' AND (p.input_ids->>'issue') = ANY(v_aff_issues))
       OR (pp.payload->'was_private'->>'child') = ANY(v_cids)
       OR (p.action = 'short_name_set' AND jsonb_typeof(pp.payload->'was_private') = 'string' AND (pp.payload->>'was_private') = ANY(v_cids))
       OR EXISTS (
         SELECT 1
           FROM jsonb_array_elements(
             CASE WHEN jsonb_typeof(pp.payload #> '{answer_private,preview,items}') = 'array'
                  THEN pp.payload #> '{answer_private,preview,items}'
                  ELSE '[]'::jsonb
             END
           ) it
          WHERE (it->>'child') = ANY(v_cids)
             OR (it->'today'->>'stop') = ANY(v_excl_places)
             OR (it->'usual'->>'stop') = ANY(v_excl_places)
             OR (it->'today'->'receive'->'who'->>'id') = ANY(v_excl_guardians)
             OR (it->'usual'->'receive'->'who'->>'id') = ANY(v_excl_guardians)
       )
       OR EXISTS (
         SELECT 1
           FROM jsonb_array_elements(
             CASE WHEN jsonb_typeof(pp.payload #> '{answer_private,runs}') = 'array'
                  THEN pp.payload #> '{answer_private,runs}'
                  ELSE '[]'::jsonb
             END
           ) rj,
           jsonb_array_elements(
             CASE WHEN jsonb_typeof(rj->'entries') = 'array'
                  THEN rj->'entries'
                  ELSE '[]'::jsonb
             END
           ) ej
          WHERE (ej->>'child') = ANY(v_cids)
             OR (ej->'stop'->>'id') = ANY(v_excl_places)
             OR (ej->'receive'->'who'->>'id') = ANY(v_excl_guardians)
       )
       OR EXISTS (
         SELECT 1
           FROM jsonb_array_elements(
             CASE WHEN jsonb_typeof(pp.payload #> '{answer_preview,items}') = 'array'
                  THEN pp.payload #> '{answer_preview,items}'
                  ELSE '[]'::jsonb
             END
           ) it
          WHERE (it->>'child') = ANY(v_cids)
       )
     );

  -- Note (H34 Finding 14): frozen app.day_record rows are KEPT so other children stay intact;
  -- the deleted child stands there by number only (P columns scrubbed above).

  RETURN v_cids;
END $$;

CREATE OR REPLACE FUNCTION app._action_allowed(p_action text) RETURNS boolean
LANGUAGE sql IMMUTABLE AS $$
  SELECT p_action IN (
    'child_absent', 'child_back',
    'ride_set', 'receiver_set', 'stop_set',
    'weekday_confirm',
    'list_handed', 'list_given', 'list_withdrawn', 'driver_knows',
    'run_set', 'day_closed',
    'period_open', 'period_close', 'period_again',
    'enrolment_set', 'enrolment_end',
    'came', 'came_undo',
    'undo', 'choice_set',
    'child_new', 'child_tell', 'person_new', 'person_set', 'place_new',
    'short_name_set', 'same_child',
    'stop', 'go_on',
    'device_ok', 'device_off',
    'child_delete',
    'day_freeze'
  );
$$;

CREATE OR REPLACE FUNCTION app._check_session(p_session jsonb, p_action text)
RETURNS TABLE(person_id text, role text)
LANGUAGE plpgsql STABLE AS $$
DECLARE
  v_dev_id text;
  v_cookie_hex text;
  v_dev record;
  v_req_role text;
  v_eff_role text;
BEGIN
  IF COALESCE((p_session->>'host')::boolean, false) THEN
    IF NOT app._is_host_session() THEN
      RAISE EXCEPTION 'role_denied' USING ERRCODE = 'P0404';
    END IF;
    RETURN QUERY SELECT '__host__'::text, 'host'::text;
    RETURN;
  END IF;

  v_dev_id := NULLIF(p_session->>'device', '');
  IF v_dev_id IS NULL THEN
    RAISE EXCEPTION 'unauthenticated' USING ERRCODE = 'P0401';
  END IF;

  v_cookie_hex := NULLIF(p_session->>'cookie_hash', '');
  IF v_cookie_hex IS NULL OR v_cookie_hex !~ '^[0-9a-fA-F]{64}$' THEN
    RAISE EXCEPTION 'unauthenticated' USING ERRCODE = 'P0401';
  END IF;

  SELECT d.id, d.person_id, d.state, d.cookie_hash
    INTO v_dev
    FROM app.device d
   WHERE d.id = v_dev_id;

  IF NOT FOUND THEN
    RAISE EXCEPTION 'unauthenticated' USING ERRCODE = 'P0401';
  END IF;
  IF v_dev.cookie_hash IS NULL OR v_dev.cookie_hash <> decode(v_cookie_hex, 'hex') THEN
    RAISE EXCEPTION 'unauthenticated' USING ERRCODE = 'P0401';
  END IF;
  IF v_dev.state = 'cut_off' THEN
    RAISE EXCEPTION 'device_cut_off' USING ERRCODE = 'P0403';
  END IF;
  IF v_dev.state <> 'approved' THEN
    RAISE EXCEPTION 'device_not_approved' USING ERRCODE = 'P0402';
  END IF;

  IF NOT EXISTS (
    SELECT 1
      FROM app.device_session ds
     WHERE ds.device_id = v_dev.id
       AND ds.ended_at IS NULL
       AND app._db_now() <= ds.expires_at
  ) THEN
    RAISE EXCEPTION 'session_expired' USING ERRCODE = 'P0401';
  END IF;

  v_req_role := NULLIF(p_session->>'role', '');
  IF v_req_role IS NOT NULL THEN
    IF NOT EXISTS (
      SELECT 1 FROM app.role_grant rg
       WHERE rg.person_id = v_dev.person_id
         AND rg.role = v_req_role
         AND rg.revoked_at IS NULL
    ) THEN
      RAISE EXCEPTION 'role_denied' USING ERRCODE = 'P0404';
    END IF;
    v_eff_role := v_req_role;
  ELSE
    SELECT rg.role INTO v_eff_role
      FROM app.role_grant rg
     WHERE rg.person_id = v_dev.person_id
       AND rg.revoked_at IS NULL
     ORDER BY CASE rg.role WHEN 'head' THEN 1 ELSE 2 END
     LIMIT 1;
    IF v_eff_role IS NULL THEN
      RAISE EXCEPTION 'role_denied' USING ERRCODE = 'P0404';
    END IF;
  END IF;

  IF p_action IS DISTINCT FROM 'read' THEN
    IF p_action IS NULL OR NOT app._action_allowed(p_action) THEN
      RAISE EXCEPTION 'action_not_allowed' USING ERRCODE = 'P0405';
    END IF;
    IF p_action IN ('device_ok', 'stop', 'go_on', 'child_delete') THEN
      IF v_eff_role <> 'keeper' THEN
        RAISE EXCEPTION 'role_denied' USING ERRCODE = 'P0404';
      END IF;
    ELSIF p_action = 'device_off' THEN
      IF v_eff_role NOT IN ('head', 'keeper') THEN
        RAISE EXCEPTION 'role_denied' USING ERRCODE = 'P0404';
      END IF;
    ELSE
      IF v_eff_role <> 'head' THEN
        RAISE EXCEPTION 'role_denied' USING ERRCODE = 'P0404';
      END IF;
    END IF;
  END IF;

  RETURN QUERY SELECT v_dev.person_id, v_eff_role;
END $$;

CREATE OR REPLACE FUNCTION app._strip_personal_input(p_action text, p_input jsonb)
RETURNS jsonb
LANGUAGE sql IMMUTABLE AS $$
  SELECT CASE
    WHEN p_action = 'list_handed' THEN COALESCE(p_input, '{}'::jsonb) - 'text'
    WHEN p_action = 'child_new' THEN COALESCE(p_input, '{}'::jsonb) - 'label' - 'tell' - 'birth_year'
    WHEN p_action = 'child_tell' THEN COALESCE(p_input, '{}'::jsonb) - 'tell'
    WHEN p_action IN ('person_new', 'person_set') THEN COALESCE(p_input, '{}'::jsonb) - 'label' - 'phone'
    WHEN p_action = 'place_new' THEN COALESCE(p_input, '{}'::jsonb) - 'label'
    WHEN p_action = 'short_name_set' THEN COALESCE(p_input, '{}'::jsonb) - 'word'
    ELSE COALESCE(p_input, '{}'::jsonb)
  END;
$$;

CREATE OR REPLACE FUNCTION app._extract_personal_input(p_action text, p_input jsonb)
RETURNS jsonb
LANGUAGE sql IMMUTABLE AS $$
  SELECT CASE
    WHEN p_action = 'list_handed' AND p_input ? 'text' THEN jsonb_build_object('text', p_input->'text')
    WHEN p_action = 'child_new' THEN jsonb_strip_nulls(jsonb_build_object(
      'label', p_input->'label',
      'tell', p_input->'tell',
      'birth_year', p_input->'birth_year'
    ))
    WHEN p_action = 'child_tell' AND p_input ? 'tell' THEN jsonb_build_object('tell', p_input->'tell')
    WHEN p_action IN ('person_new', 'person_set') THEN
      (CASE WHEN p_input ? 'label' THEN jsonb_build_object('label', p_input->'label') ELSE '{}'::jsonb END)
      || (CASE WHEN p_input ? 'phone' THEN jsonb_build_object('phone', p_input->'phone') ELSE '{}'::jsonb END)
    WHEN p_action = 'place_new' AND p_input ? 'label' THEN jsonb_build_object('label', p_input->'label')
    WHEN p_action = 'short_name_set' AND p_input ? 'word' THEN jsonb_build_object('word', p_input->'word')
    ELSE '{}'::jsonb
  END;
$$;

CREATE OR REPLACE FUNCTION app._split_press_answer(
  p_answer jsonb,
  OUT answer_clean jsonb,
  OUT answer_priv jsonb
)
LANGUAGE plpgsql IMMUTABLE AS $$
DECLARE
  v_ans jsonb := COALESCE(p_answer, '{}'::jsonb);
  v_priv jsonb := '{}'::jsonb;
  v_clean jsonb;
  v_res text := v_ans->>'result';
BEGIN
  v_clean := v_ans;
  -- Move preview (may hold labels/places/guardians) into press_private.
  IF v_clean ? 'preview' THEN
    v_priv := v_priv || jsonb_build_object('preview', v_clean->'preview');
    v_clean := v_clean - 'preview';
  END IF;
  -- For stale answers, full day_run objects hold labels, phones, places, and texts.
  IF v_res = 'stale' AND v_clean ? 'runs' THEN
    v_priv := v_priv || jsonb_build_object('runs', v_clean->'runs');
    v_clean := v_clean - 'runs';
  END IF;
  -- For choose answers on child_tell, keep tell words in press_private only.
  IF v_res = 'choose' AND v_clean ? 'conflicts' AND jsonb_typeof(v_clean->'conflicts') = 'array' THEN
    IF EXISTS (
      SELECT 1 FROM jsonb_array_elements(v_clean->'conflicts') ci
       WHERE ci->>'aspect' = 'tell'
    ) THEN
      v_priv := v_priv || jsonb_build_object('conflicts', v_clean->'conflicts');
      v_clean := jsonb_set(
        v_clean,
        '{conflicts}',
        COALESCE((
          SELECT jsonb_agg(
            CASE WHEN ci->>'aspect' = 'tell'
                 THEN ci || jsonb_build_object('mine', 'null'::jsonb, 'current', 'null'::jsonb)
                 ELSE ci
            END
          )
          FROM jsonb_array_elements(v_clean->'conflicts') ci
        ), '[]'::jsonb)
      );
    END IF;
  END IF;
  answer_clean := v_clean;
  answer_priv := v_priv;
END $$;

CREATE OR REPLACE FUNCTION app._has_personal_was(p_action text, p_input jsonb DEFAULT NULL)
RETURNS boolean
LANGUAGE sql STABLE AS $$
  SELECT p_action IN ('child_tell', 'person_set', 'short_name_set')
     OR (
       p_action = 'choice_set'
       AND p_input IS NOT NULL
       AND (
         COALESCE(p_input->>'aspect', '') = 'tell'
         OR (
           p_input->>'aspect' IS NULL
           AND p_input ? 'press'
           AND EXISTS (
             SELECT 1 FROM app.open_choice oc
              WHERE oc.press_id = (p_input->>'press')
                AND oc.aspect = 'tell'
           )
         )
       )
     );
$$;

DROP FUNCTION IF EXISTS app._strip_personal_was(text, jsonb);
CREATE OR REPLACE FUNCTION app._strip_personal_was(p_action text, p_was jsonb, p_input jsonb DEFAULT NULL)
RETURNS jsonb
LANGUAGE sql STABLE AS $$
  SELECT CASE
    WHEN app._has_personal_was(p_action, p_input) THEN NULL
    ELSE p_was
  END;
$$;

DROP FUNCTION IF EXISTS app._extract_personal_was(text, jsonb);
CREATE OR REPLACE FUNCTION app._extract_personal_was(p_action text, p_was jsonb, p_input jsonb DEFAULT NULL)
RETURNS jsonb
LANGUAGE sql STABLE AS $$
  SELECT CASE
    WHEN app._has_personal_was(p_action, p_input) THEN jsonb_build_object('was_private', COALESCE(p_was, 'null'::jsonb))
    ELSE '{}'::jsonb
  END;
$$;

CREATE OR REPLACE FUNCTION app._check_press_existing(p_press jsonb)
RETURNS jsonb
LANGUAGE plpgsql STABLE AS $$
DECLARE
  v_pid text;
  v_rec record;
  v_action text;
  v_inp_clean jsonb;
  v_inp_priv jsonb;
  v_was jsonb;
  v_pressed timestamptz;
  v_first jsonb;
BEGIN
  v_pid := p_press->>'press';
  SELECT p.id, p.action, p.input_ids, p.was_val, p.pressed_at, p.answer,
         COALESCE(pp.payload, '{}'::jsonb) AS priv
    INTO v_rec
    FROM app.press p
    LEFT JOIN app.press_private pp ON pp.press_id = p.id
   WHERE p.id = v_pid;

  IF NOT FOUND THEN
    RETURN NULL;
  END IF;

  v_action := p_press->>'action';
  v_inp_clean := app._strip_personal_input(v_action, p_press->'input');
  v_inp_priv := app._extract_personal_input(v_action, p_press->'input');
  v_was := COALESCE(p_press->'was', 'null'::jsonb);
  v_pressed := (p_press->>'pressed_at')::timestamptz;

  IF v_rec.action = v_action
     AND v_rec.input_ids = v_inp_clean
     AND (v_rec.priv - 'answer_private' - 'answer_preview' - 'was_private') = v_inp_priv
     AND (CASE WHEN app._has_personal_was(v_action, p_press->'input') THEN COALESCE(v_rec.priv->'was_private', 'null'::jsonb) ELSE COALESCE(v_rec.was_val, 'null'::jsonb) END) = v_was
     AND v_rec.pressed_at = v_pressed THEN
    v_first := v_rec.answer;
    IF v_rec.priv ? 'answer_private' AND jsonb_typeof(v_rec.priv->'answer_private') = 'object' THEN
      v_first := v_first || (v_rec.priv->'answer_private');
    ELSIF v_rec.priv ? 'answer_preview' THEN
      v_first := jsonb_set(v_first, '{preview}', v_rec.priv->'answer_preview');
    END IF;
    RETURN jsonb_build_object('status', 'already', 'first', v_first);
  END IF;

  RETURN jsonb_build_object('status', 'conflict');
END $$;

CREATE OR REPLACE FUNCTION app._format_receive(p_kind text, p_person_id text, p_source text)
RETURNS jsonb
LANGUAGE sql IMMUTABLE AS $$
  SELECT CASE
    WHEN p_kind = 'call' THEN jsonb_build_object('kind', 'call', 'who', p_person_id, 'source', COALESCE(p_source, 'table'))
    ELSE jsonb_build_object('kind', p_kind, 'source', COALESCE(p_source, 'table'))
  END;
$$;

CREATE OR REPLACE FUNCTION app._periods_json()
RETURNS jsonb
LANGUAGE sql STABLE AS $$
  SELECT COALESCE((
    SELECT jsonb_agg(
      jsonb_build_object(
        'period', p.id,
        'title', p.title,
        'active', p.active,
        'copied_from', p.copied_from,
        'spans', COALESCE((
          SELECT jsonb_agg(
            jsonb_build_object('from', ps.from_day::text, 'to', ps.to_day::text)
            ORDER BY ps.from_day
          )
          FROM app.period_span ps
          WHERE ps.period_id = p.id
        ), '[]'::jsonb)
      ) ORDER BY p.id
    )
    FROM app.period p
  ), '[]'::jsonb);
$$;

CREATE OR REPLACE FUNCTION app._enrolments_json()
RETURNS jsonb
LANGUAGE sql STABLE AS $$
  SELECT COALESCE((
    SELECT jsonb_agg(
      jsonb_build_object(
        'enrolment', e.id,
        'child', e.child_id,
        'subject', e.subject,
        'joined', e.joined_day::text,
        'left', e.left_day::text,
        'leave_reason', e.leave_reason,
        'terms', COALESCE((
          SELECT jsonb_agg(
            jsonb_build_object(
              'seq', et.seq,
              'from', et.from_day::text,
              'to', et.to_day::text,
              'times_per_week', et.times_per_week,
              'weekdays', et.weekdays_json
            ) ORDER BY et.from_day, et.seq
          )
          FROM app.enrolment_term et
          WHERE et.enrolment_id = e.id AND et.superseded_at IS NULL
        ), '[]'::jsonb)
      ) ORDER BY e.id
    )
    FROM app.enrolment e
  ), '[]'::jsonb);
$$;

CREATE OR REPLACE FUNCTION app._issue_effective_times(p_seq bigint, OUT eff_given timestamptz, OUT eff_withdrawn timestamptz)
LANGUAGE plpgsql STABLE AS $$
DECLARE
  v_li record;
  v_lh_seq bigint;
  v_w_at timestamptz;
  v_w_seq bigint;
  v_post_w_at timestamptz;
  v_ack_at timestamptz;
  v_ack_seq bigint;
BEGIN
  SELECT id, given_at, withdrawn_at, press_id INTO v_li FROM app.list_issue WHERE seq = p_seq;
  IF NOT FOUND THEN
    RETURN;
  END IF;

  -- Direct textless given_at (never withdrawn by list_withdrawn; only undo sets withdrawn_at or meta.withdrew_issue).
  IF v_li.withdrawn_at IS NOT NULL THEN
    eff_withdrawn := v_li.withdrawn_at;
    eff_given := NULL;
    RETURN;
  END IF;

  SELECT up.effective_at INTO v_post_w_at
    FROM app.press up
   WHERE up.action = 'undo'
     AND up.result = 'done'
     AND up.meta->>'withdrew_issue' = v_li.id
   ORDER BY up.created_seq ASC
   LIMIT 1;
  IF v_post_w_at IS NOT NULL THEN
    eff_withdrawn := v_post_w_at;
    eff_given := NULL;
    RETURN;
  END IF;

  IF v_li.given_at IS NOT NULL THEN
    eff_given := v_li.given_at;
    eff_withdrawn := NULL;
    RETURN;
  END IF;

  -- Check when list_handed arrived so waiting presses (< v_lh_seq) obey Point 15c (last pressed wins).
  IF v_li.press_id IS NOT NULL THEN
    SELECT p.created_seq INTO v_lh_seq FROM app.press p WHERE p.id = v_li.press_id;
  END IF;

  -- Post-arrival list_withdrawn (offline while issue had neither given nor known).
  IF v_lh_seq IS NOT NULL THEN
    SELECT wp.effective_at INTO v_post_w_at
      FROM app.press wp
     WHERE wp.action = 'list_withdrawn'
       AND wp.result = 'done'
       AND (wp.meta->'withdrew_issues') @> jsonb_build_array(v_li.id)
       AND wp.created_seq > v_lh_seq
     ORDER BY wp.created_seq ASC
     LIMIT 1;
    IF v_post_w_at IS NOT NULL THEN
      eff_withdrawn := v_post_w_at;
      eff_given := NULL;
      RETURN;
    END IF;
  END IF;

  -- Waiting list_withdrawn presses (pressed before list_handed arrived).
  SELECT wp.effective_at, wp.created_seq
    INTO v_w_at, v_w_seq
    FROM app.press wp
   WHERE wp.action = 'list_withdrawn'
     AND wp.result = 'done'
     AND (wp.meta->'withdrew_issues') @> jsonb_build_array(v_li.id)
     AND (v_lh_seq IS NULL OR wp.created_seq < v_lh_seq)
   ORDER BY wp.effective_at DESC, wp.created_seq DESC
   LIMIT 1;

  IF v_w_seq IS NOT NULL THEN
    -- Compare against latest standing waiting list_given / driver_knows press.
    SELECT a.eat, a.cseq
      INTO v_ack_at, v_ack_seq
      FROM (
        SELECT gp.effective_at AS eat, gp.created_seq AS cseq
          FROM app.press gp
         WHERE gp.action = 'list_given'
           AND gp.result = 'done'
           AND (v_lh_seq IS NULL OR gp.created_seq < v_lh_seq)
           AND (
             (gp.meta->'given_issues') @> jsonb_build_array(v_li.id)
             OR (gp.input_ids->'issues') @> jsonb_build_array(v_li.id)
           )
           AND NOT EXISTS (
             SELECT 1 FROM app.press up
              WHERE up.action = 'undo'
                AND up.result = 'done'
                AND up.input_ids->>'press' = gp.id
           )
        UNION ALL
        SELECT dk.effective_at AS eat, dkp.created_seq AS cseq
          FROM app.driver_known dk
          JOIN app.press dkp ON dkp.id = dk.press_id
         WHERE dk.issue_id = v_li.id
           AND (v_lh_seq IS NULL OR dkp.created_seq < v_lh_seq)
           AND NOT EXISTS (
             SELECT 1 FROM app.press up
              WHERE up.action = 'undo'
                AND up.result = 'done'
                AND up.input_ids->>'press' = dk.press_id
           )
      ) a
     ORDER BY a.eat DESC, a.cseq DESC
     LIMIT 1;

    IF v_ack_seq IS NULL OR (v_w_at, v_w_seq) > (v_ack_at, v_ack_seq) THEN
      eff_withdrawn := v_w_at;
      eff_given := NULL;
      RETURN;
    END IF;
  END IF;

  -- Earliest standing list_given after any superseded waiting list_withdrawn.
  SELECT gp.effective_at
    INTO eff_given
    FROM app.press gp
   WHERE gp.action = 'list_given'
     AND gp.result = 'done'
     AND (
       (gp.meta->'given_issues') @> jsonb_build_array(v_li.id)
       OR (gp.input_ids->'issues') @> jsonb_build_array(v_li.id)
     )
     AND (v_w_seq IS NULL OR (gp.effective_at, gp.created_seq) > (v_w_at, v_w_seq))
     AND NOT EXISTS (
       SELECT 1 FROM app.press up
        WHERE up.action = 'undo'
          AND up.result = 'done'
          AND up.input_ids->>'press' = gp.id
     )
   ORDER BY gp.effective_at ASC, gp.created_seq ASC
   LIMIT 1;
  eff_withdrawn := NULL;
END $$;

CREATE OR REPLACE FUNCTION app._issue_to_json(p_seq bigint, p_day date)
RETURNS jsonb
LANGUAGE sql STABLE AS $$
  SELECT jsonb_build_object(
    'seq', li.seq,
    'issue', li.id,
    'date', li.day::text,
    'runs', li.runs_json,
    'handed_at', li.handed_at,
    'given_at', et.eff_given,
    'withdrawn_at', et.eff_withdrawn,
    'by', li.by_person_id,
    'out', li.out_json,
    'in', li.in_json,
    'usual_runs', li.usual_runs_json,
    'text', CASE WHEN li.day = p_day THEN (SELECT it.body FROM app.issue_text it WHERE it.issue_id = li.id) ELSE NULL END,
    'entries', CASE WHEN li.day = p_day THEN COALESCE(
      (
        SELECT jsonb_agg(
          jsonb_build_object(
            'run', ie.run_id,
            'child', ie.child_id,
            'stop', ie.stop_id,
            'receive', CASE
              WHEN ie.receive_kind = 'call' THEN jsonb_build_object('kind', 'call', 'who', ie.receive_person_id)
              ELSE jsonb_build_object('kind', ie.receive_kind)
            END,
            'at', ie.entry_at
          ) ORDER BY ie.id
        )
        FROM app.issue_entry ie
        WHERE ie.issue_id = li.id
      ),
      '[]'::jsonb
    ) ELSE '[]'::jsonb END,
    'known', COALESCE(
      (
        SELECT jsonb_agg(
          jsonb_build_object(
            'van', COALESCE(
              dk.vehicle_id,
              (SELECT rj->>'van' FROM jsonb_array_elements(li.runs_json) rj
                WHERE rj->>'run' = dk.run_id LIMIT 1),
              (SELECT rd.vehicle_id FROM app.run_day rd
                WHERE rd.day = li.day AND rd.run_id = dk.run_id AND NOT rd.undone
                ORDER BY rd.effective_at DESC, rd.seq DESC LIMIT 1)
            ),
            'at', dk.effective_at,
            'how', dk.how,
            '_press', dk.press_id
          ) ORDER BY dk.effective_at, dk.seq
        )
        FROM app.driver_known dk
        JOIN app.press dkp ON dkp.id = dk.press_id
        WHERE dk.issue_id = li.id
          AND NOT EXISTS (
            SELECT 1 FROM app.press up
             WHERE up.action = 'undo'
               AND up.result = 'done'
               AND up.input_ids->>'press' = dk.press_id
          )
          AND (
            et.eff_withdrawn IS NOT NULL
            OR li.given_at IS NOT NULL
            OR li.press_id IS NULL
            OR NOT EXISTS (
              SELECT 1 FROM app.press wp
               WHERE wp.action = 'list_withdrawn'
                 AND wp.result = 'done'
                 AND (wp.meta->'withdrew_issues') @> jsonb_build_array(li.id)
                 AND wp.created_seq < COALESCE((SELECT lhp.created_seq FROM app.press lhp WHERE lhp.id = li.press_id), 0)
                 AND (dk.effective_at, dkp.created_seq) < (wp.effective_at, wp.created_seq)
            )
          )
      ),
      '[]'::jsonb
    )
  )
  FROM app.list_issue li
  CROSS JOIN LATERAL app._issue_effective_times(li.seq) et
  WHERE li.seq = p_seq;
$$;

CREATE OR REPLACE FUNCTION app._read_day_rows_ex(
  p_day date,
  p_include_presses boolean,
  p_include_old_history boolean
)
RETURNS jsonb
LANGUAGE plpgsql STABLE AS $$
DECLARE
  v_wd text := app._weekday_name(p_day);
  v_period_id text;
  v_period_ids text[] := ARRAY[]::text[];
  v_period_changes jsonb := '[]'::jsonb;
  v_closed_day_events jsonb := '[]'::jsonb;
  v_gen bigint;
  v_ver bigint;
  v_now timestamptz := app._db_now();
  v_hist_cutoff timestamptz := (p_day::timestamp AT TIME ZONE 'Asia/Seoul') - interval '1 hour';
  v_hist_end timestamptz := (p_day::timestamp AT TIME ZONE 'Asia/Seoul') + interval '1 day';
  v_needed_runs text[] := ARRAY[]::text[];
  v_found_runs text[] := ARRAY[]::text[];
  v_active_p1_runs text[] := ARRAY[]::text[];
  v_missing_runs text[] := ARRAY[]::text[];
  v_extra_old_runs text[] := ARRAY[]::text[];
  v_seen_runs text[] := ARRAY[]::text[];
  v_recent_from date;
  v_withdrawn_issues text[] := ARRAY[]::text[];
  v_prior_seqs bigint[] := ARRAY[]::bigint[];
  v_all_seqs bigint[] := ARRAY[]::bigint[];
  v_need_given_ids text[] := ARRAY[]::text[];
  v_given_map jsonb := '{}'::jsonb;
  v_undone_dk_presses text[] := ARRAY[]::text[];
  v_texts_map jsonb := '{}'::jsonb;
  v_entries_map jsonb := '{}'::jsonb;
  v_known_map jsonb := '{}'::jsonb;
  v_issues jsonb := '[]'::jsonb;
  v_result jsonb;
  v_presses jsonb := '[]'::jsonb;
BEGIN
  SELECT COALESCE(max(id), 1) INTO v_gen FROM app.generation;
  SELECT COALESCE(version, 0) INTO v_ver FROM app.day_version WHERE day = p_day;
  v_ver := COALESCE(v_ver, 0);

  SELECT ps.period_id INTO v_period_id
    FROM app.period_span ps
   WHERE ps.from_day <= p_day AND (ps.to_day IS NULL OR ps.to_day >= p_day)
   LIMIT 1;

  -- Load period changes effective near or after p_day so look-backs (late/ready/miss)
  -- can reconstruct the period active at any earlier moment on p_day (Point 10e).
  SELECT COALESCE(jsonb_agg(
    jsonb_build_object(
      'action', p.action,
      'period', p.input_ids->>'period',
      'from', p.input_ids->>'from',
      'to', p.input_ids->>'to',
      'prev_to', CASE WHEN p.meta ? 'prev_to' THEN p.meta->'prev_to' ELSE NULL END,
      'at', p.effective_at,
      'seq', p.created_seq
    ) ORDER BY p.effective_at DESC, p.created_seq DESC
  ), '[]'::jsonb)
  INTO v_period_changes
  FROM app.press p
  WHERE p.action IN ('period_open', 'period_close', 'period_again')
    AND p.result = 'done'
    AND p.effective_at >= v_hist_cutoff;

  IF jsonb_array_length(v_period_changes) > 0 THEN
    SELECT COALESCE(array_agg(DISTINCT pid), ARRAY[]::text[]) INTO v_period_ids
      FROM (
        SELECT v_period_id AS pid WHERE v_period_id IS NOT NULL
        UNION
        SELECT pc->>'period' AS pid
          FROM jsonb_array_elements(v_period_changes) pc
         WHERE pc->>'period' IS NOT NULL
      ) pp;
  ELSIF v_period_id IS NOT NULL THEN
    v_period_ids := ARRAY[v_period_id];
  END IF;

  -- Point 14c/14e: load day_closed presses for p_day (including undo state) so rules.py
  -- can determine closed state at any look-back moment and whether p_day was opened from closed.
  SELECT COALESCE(jsonb_agg(
    jsonb_build_object(
      'press', p.id,
      'state', p.input_ids->>'state',
      'prev_state', CASE WHEN p.meta ? 'prev_state' THEN p.meta->'prev_state' ELSE NULL END,
      'had_row', COALESCE((p.meta->>'had_row')::boolean, true),
      'at', p.effective_at,
      'seq', p.created_seq,
      'undone', EXISTS (
        SELECT 1 FROM app.press up
         WHERE up.action = 'undo' AND up.result = 'done' AND up.input_ids->>'press' = p.id
      ),
      'undone_at', (
        SELECT up.effective_at FROM app.press up
         WHERE up.action = 'undo' AND up.result = 'done' AND up.input_ids->>'press' = p.id
         ORDER BY up.effective_at DESC, up.created_seq DESC
         LIMIT 1
      )
    ) ORDER BY p.effective_at ASC, p.created_seq ASC
  ), '[]'::jsonb)
  INTO v_closed_day_events
  FROM app.press p
  WHERE p.action = 'day_closed'
    AND p.result = 'done'
    AND NOT COALESCE((p.meta->>'noop')::boolean, false)
    AND p.input_ids->>'date' = p_day::text;

  -- Find eligible prior teaching tellings across ALL periods (Point 10),
  -- including runs that do not stand on p_day (Point 10d) and when p_day lies in no period.
  SELECT COALESCE(array_agg(DISTINCT r), ARRAY[]::text[]) INTO v_needed_runs
    FROM (
      SELECT ur.run_id AS r
        FROM app.usual_run ur
       WHERE ur.period_id = ANY(v_period_ids) AND ur.weekday = v_wd
      UNION
      SELECT rd.run_id AS r
        FROM app.run_day rd
       WHERE rd.day = p_day
    ) nr;

  SELECT COALESCE(array_agg(DISTINCT x.iid), ARRAY[]::text[]) INTO v_withdrawn_issues
    FROM (
      SELECT jsonb_array_elements_text(wp.meta->'withdrew_issues') AS iid
        FROM app.press wp
       WHERE wp.action = 'list_withdrawn'
         AND wp.result = 'done'
         AND wp.meta ? 'withdrew_issues'
      UNION ALL
      SELECT up.meta->>'withdrew_issue' AS iid
        FROM app.press up
       WHERE up.action = 'undo'
         AND up.result = 'done'
         AND up.meta ? 'withdrew_issue'
    ) x
   WHERE x.iid IS NOT NULL;

  -- Phase 1: check the recent 4 weeks across ALL periods (O(1) regardless of total years stored).
  v_recent_from := p_day - 28;
  WITH cand AS (
    SELECT li.seq,
           li.id,
           li.day,
           li.handed_at,
           li.given_at,
           li.runs_json,
           li.usual_runs_json,
           (li.id = ANY(v_withdrawn_issues)) AS maybe_w
      FROM app.list_issue li
     WHERE li.day < p_day
       AND li.day >= v_recent_from
       AND ((p_day - li.day) % 7) = 0
       AND li.withdrawn_at IS NULL
  ),
  scored AS (
    SELECT rj->>'run' AS run_id,
           c.seq,
           c.day,
           c.handed_at,
           c.given_at AS raw_given_at,
           CASE
             WHEN c.maybe_w THEN (SELECT et.eff_withdrawn FROM app._issue_effective_times(c.seq) et)
             ELSE NULL
           END AS eff_w,
           CASE
             WHEN c.given_at IS NOT NULL AND NOT c.maybe_w THEN c.given_at
             ELSE (SELECT et.eff_given FROM app._issue_effective_times(c.seq) et)
           END AS eff_g,
           CASE
             WHEN c.handed_at IS NOT NULL THEN NULL
             ELSE (
               SELECT dk.effective_at
                 FROM app.driver_known dk
                WHERE dk.issue_id = c.id
                  AND dk.press_id = c.id
                  AND NOT EXISTS (
                    SELECT 1 FROM app.press up
                     WHERE up.action = 'undo'
                       AND up.result = 'done'
                       AND up.input_ids->>'press' = dk.press_id
                  )
                ORDER BY dk.seq ASC LIMIT 1
             )
           END AS creator_k,
           CASE
             WHEN c.given_at IS NOT NULL AND c.handed_at IS NOT NULL THEN NULL
             ELSE (
               SELECT min(dk.effective_at)
                 FROM app.driver_known dk
                WHERE dk.issue_id = c.id
                  AND NOT EXISTS (
                    SELECT 1 FROM app.press up
                     WHERE up.action = 'undo'
                       AND up.result = 'done'
                       AND up.input_ids->>'press' = dk.press_id
                  )
             )
           END AS eff_k,
           c.usual_runs_json->(rj->>'run') AS ur
      FROM cand c
      CROSS JOIN LATERAL jsonb_array_elements(c.runs_json) rj
     WHERE (rj->>'run') = ANY(v_needed_runs)
        OR jsonb_typeof(c.usual_runs_json->(rj->>'run')) = 'object'
  ),
  active_scored AS (
    SELECT s.run_id,
           s.seq,
           s.day,
           COALESCE(s.handed_at, s.creator_k, s.raw_given_at, s.eff_k) AS ord_at,
           (
             s.eff_g IS NOT NULL
             AND s.eff_g < (p_day::timestamp AT TIME ZONE 'Asia/Seoul')
             AND jsonb_typeof(s.ur) = 'object'
             AND COALESCE((s.ur->>'usual_pair')::boolean, true)
             AND (NOT (s.ur ? 'keep') OR jsonb_array_length(s.ur->'keep') = 0)
           ) AS is_barrier,
           (jsonb_typeof(s.ur) = 'object') AS is_teaching
      FROM scored s
     WHERE s.eff_w IS NULL
       AND (s.eff_g IS NOT NULL OR s.eff_k IS NOT NULL)
  ),
  windowed AS (
    SELECT a.run_id,
           a.seq,
           a.is_barrier,
           a.is_teaching,
           SUM(CASE WHEN a.is_barrier THEN 1 ELSE 0 END) OVER (
             PARTITION BY a.run_id
             ORDER BY a.day DESC, a.ord_at DESC, a.seq DESC
             ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING
           ) AS barriers_after
      FROM active_scored a
  )
  SELECT COALESCE(array_agg(DISTINCT w.run_id) FILTER (WHERE w.is_barrier), ARRAY[]::text[]),
         COALESCE(array_agg(DISTINCT w.run_id) FILTER (WHERE w.is_teaching), ARRAY[]::text[]),
         COALESCE(array_agg(DISTINCT w.seq) FILTER (WHERE COALESCE(w.barriers_after, 0) = 0), ARRAY[]::bigint[])
    INTO v_found_runs, v_active_p1_runs, v_prior_seqs
    FROM windowed w;

  -- Phase 2: look back across all earlier same-weekday days (across all periods) for:
  -- (a) runs in v_needed_runs or seen in Phase 1 without a complete barrier in Phase 1, and
  -- (b) runs taught before v_recent_from that do not stand on p_day (Point 10d).
  SELECT COALESCE(array_agg(DISTINCT r), ARRAY[]::text[]) INTO v_seen_runs
    FROM unnest(v_needed_runs || v_active_p1_runs) r;

  SELECT COALESCE(array_agg(DISTINCT rj->>'run'), ARRAY[]::text[]) INTO v_extra_old_runs
    FROM app.list_issue li
    CROSS JOIN LATERAL jsonb_array_elements(li.runs_json) rj
   WHERE li.day < v_recent_from
     AND ((p_day - li.day) % 7) = 0
     AND li.withdrawn_at IS NULL
     AND jsonb_typeof(li.usual_runs_json->(rj->>'run')) = 'object'
     AND NOT ((rj->>'run') = ANY(v_seen_runs));

  SELECT COALESCE(array_agg(DISTINCT r), ARRAY[]::text[]) INTO v_missing_runs
    FROM unnest(v_seen_runs || v_extra_old_runs) r
   WHERE NOT (r = ANY(v_found_runs));

  IF COALESCE(array_length(v_missing_runs, 1), 0) > 0 THEN
    WITH missing_cand AS (
      SELECT mr.run_id,
             li.seq,
             li.id,
             li.day,
             li.handed_at,
             li.given_at,
             li.usual_runs_json,
             (li.id = ANY(v_withdrawn_issues)) AS maybe_w
        FROM unnest(v_missing_runs) AS mr(run_id)
        JOIN app.list_issue li
          ON li.runs_json @> jsonb_build_array(jsonb_build_object('run', mr.run_id))
       WHERE li.day < v_recent_from
         AND ((p_day - li.day) % 7) = 0
         AND li.withdrawn_at IS NULL
    ),
    missing_scored AS (
      SELECT c.run_id,
             c.seq,
             c.day,
             c.handed_at,
             c.given_at AS raw_given_at,
             CASE
               WHEN c.maybe_w THEN (SELECT et.eff_withdrawn FROM app._issue_effective_times(c.seq) et)
               ELSE NULL
             END AS eff_w,
             CASE
               WHEN c.given_at IS NOT NULL AND NOT c.maybe_w THEN c.given_at
               ELSE (SELECT et.eff_given FROM app._issue_effective_times(c.seq) et)
             END AS eff_g,
             CASE
               WHEN c.handed_at IS NOT NULL THEN NULL
               ELSE (
                 SELECT dk.effective_at
                   FROM app.driver_known dk
                  WHERE dk.issue_id = c.id
                    AND dk.press_id = c.id
                    AND NOT EXISTS (
                      SELECT 1 FROM app.press up
                       WHERE up.action = 'undo'
                         AND up.result = 'done'
                         AND up.input_ids->>'press' = dk.press_id
                    )
                  ORDER BY dk.seq ASC LIMIT 1
               )
             END AS creator_k,
             CASE
               WHEN c.given_at IS NOT NULL AND c.handed_at IS NOT NULL THEN NULL
               ELSE (
                 SELECT min(dk.effective_at)
                   FROM app.driver_known dk
                  WHERE dk.issue_id = c.id
                    AND NOT EXISTS (
                      SELECT 1 FROM app.press up
                       WHERE up.action = 'undo'
                         AND up.result = 'done'
                         AND up.input_ids->>'press' = dk.press_id
                    )
               )
             END AS eff_k,
             c.usual_runs_json->c.run_id AS ur
        FROM missing_cand c
    ),
    missing_active AS (
      SELECT s.run_id,
             s.seq,
             s.day,
             COALESCE(s.handed_at, s.creator_k, s.raw_given_at, s.eff_k) AS ord_at,
             (
               s.eff_g IS NOT NULL
               AND s.eff_g < (p_day::timestamp AT TIME ZONE 'Asia/Seoul')
               AND jsonb_typeof(s.ur) = 'object'
               AND COALESCE((s.ur->>'usual_pair')::boolean, true)
               AND (NOT (s.ur ? 'keep') OR jsonb_array_length(s.ur->'keep') = 0)
             ) AS is_barrier
        FROM missing_scored s
       WHERE s.eff_w IS NULL
         AND (s.eff_g IS NOT NULL OR s.eff_k IS NOT NULL)
    ),
    missing_windowed AS (
      SELECT a.seq,
             SUM(CASE WHEN a.is_barrier THEN 1 ELSE 0 END) OVER (
               PARTITION BY a.run_id
               ORDER BY a.day DESC, a.ord_at DESC, a.seq DESC
               ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING
             ) AS barriers_after
        FROM missing_active a
    )
    SELECT COALESCE(array_agg(DISTINCT s), ARRAY[]::bigint[]) INTO v_prior_seqs
      FROM (
        SELECT unnest(v_prior_seqs) AS s
        UNION
        SELECT mw.seq AS s FROM missing_windowed mw WHERE COALESCE(mw.barriers_after, 0) = 0
      ) u;
  END IF;

  IF p_include_presses THEN
    WITH day_presses AS (
      SELECT p.id, p.action, p.input_ids, p.effective_at, p.answer
        FROM app.press p
       WHERE p.result = 'done'
         AND p.action NOT IN ('undo', 'day_freeze', 'host_device_approve', 'host_stop', 'host_go_on')
         AND NOT (p.meta ? 'dates')
         AND p.meta->>'date' = p_day::text
      UNION ALL
      SELECT p.id, p.action, p.input_ids, p.effective_at, p.answer
        FROM app.press p
       WHERE p.result = 'done'
         AND p.action NOT IN ('undo', 'day_freeze', 'host_device_approve', 'host_stop', 'host_go_on')
         AND p.meta ? 'dates'
         AND (p.meta->'dates') @> jsonb_build_array(p_day::text)
      UNION ALL
      SELECT p.id, p.action, p.input_ids, p.effective_at, p.answer
        FROM app.press p
       WHERE p.result = 'done'
         AND p.action NOT IN ('undo', 'day_freeze', 'host_device_approve', 'host_stop', 'host_go_on')
         AND NOT (p.meta ? 'dates')
         AND (p.meta->>'date') IS NULL
         AND p.input_ids->>'date' = p_day::text
      UNION ALL
      SELECT p.id, p.action, p.input_ids, p.effective_at, p.answer
        FROM app.press p
       WHERE p.result = 'done'
         AND p.action NOT IN ('undo', 'day_freeze', 'host_device_approve', 'host_stop', 'host_go_on')
         AND NOT (p.meta ? 'dates')
         AND (p.meta->>'date') IS NULL
         AND (p.input_ids->>'date') IS NULL
         AND (p.effective_at AT TIME ZONE 'Asia/Seoul')::date = p_day
    ),
    undone_ids AS (
      SELECT DISTINCT up.input_ids->>'press' AS pid
        FROM app.press up
       WHERE up.action = 'undo'
         AND up.result = 'done'
         AND (up.input_ids->>'press') IN (SELECT dp.id FROM day_presses dp)
    )
    SELECT COALESCE((
      SELECT jsonb_agg(
        jsonb_build_object(
          'press', p.id,
          'action', p.action,
          'children', CASE
            WHEN p.input_ids ? 'children' THEN p.input_ids->'children'
            WHEN p.input_ids ? 'child' THEN jsonb_build_array(p.input_ids->'child')
            ELSE '[]'::jsonb
          END,
          'pressed_at', p.effective_at,
          'undone', (u.pid IS NOT NULL),
          'undo', COALESCE((p.answer->>'undo')::boolean, false) AND (u.pid IS NULL)
        ) ORDER BY p.effective_at, p.id
      )
      FROM day_presses p
      LEFT JOIN undone_ids u ON u.pid = p.id
    ), '[]'::jsonb) INTO v_presses;
  END IF;

  SELECT COALESCE(array_agg(DISTINCT s), ARRAY[]::bigint[]) INTO v_all_seqs
    FROM (
      SELECT li.seq AS s
        FROM app.list_issue li
       WHERE li.day = p_day
      UNION ALL
      SELECT unnest(v_prior_seqs) AS s
    ) x;

  IF COALESCE(array_length(v_all_seqs, 1), 0) > 0 THEN
    -- Batch lookup of non-undone list_given timestamps for issues with given_at IS NULL.
    SELECT COALESCE(array_agg(li.id), ARRAY[]::text[]) INTO v_need_given_ids
      FROM app.list_issue li
     WHERE li.seq = ANY(v_all_seqs)
       AND li.given_at IS NULL
       AND li.withdrawn_at IS NULL
       AND NOT (li.id = ANY(v_withdrawn_issues));

    IF COALESCE(array_length(v_need_given_ids, 1), 0) > 0 THEN
      SELECT COALESCE(jsonb_object_agg(x.iid, x.eat), '{}'::jsonb) INTO v_given_map
        FROM (
          SELECT DISTINCT ON (u.iid) u.iid, u.eat
            FROM (SELECT unnest(v_need_given_ids) AS iid) t
            JOIN LATERAL (
              SELECT t.iid, gp.created_seq AS cseq, gp.effective_at AS eat
                FROM app.press gp
               WHERE gp.action = 'list_given'
                 AND gp.result = 'done'
                 AND (
                   (gp.meta->'given_issues') @> jsonb_build_array(t.iid)
                   OR (gp.input_ids->'issues') @> jsonb_build_array(t.iid)
                 )
                 AND NOT EXISTS (
                   SELECT 1 FROM app.press up
                    WHERE up.action = 'undo'
                      AND up.result = 'done'
                      AND up.input_ids->>'press' = gp.id
                 )
            ) u ON true
           ORDER BY u.iid, u.cseq ASC
        ) x;
    END IF;

    -- Batch lookup of undone driver_known press IDs, texts, entries, and known lists.
    SELECT COALESCE(array_agg(DISTINCT up.input_ids->>'press'), ARRAY[]::text[])
      INTO v_undone_dk_presses
      FROM app.press up
     WHERE up.action = 'undo'
       AND up.result = 'done'
       AND (up.input_ids->>'press') IN (
         SELECT dk.press_id
           FROM app.driver_known dk
           JOIN app.list_issue li ON li.id = dk.issue_id
          WHERE li.seq = ANY(v_all_seqs)
       );

    SELECT COALESCE(jsonb_object_agg(it.issue_id, it.body), '{}'::jsonb)
      INTO v_texts_map
      FROM app.issue_text it
      JOIN app.list_issue li ON li.id = it.issue_id
     WHERE li.seq = ANY(v_all_seqs)
       AND li.day = p_day;

    SELECT COALESCE(jsonb_object_agg(e.issue_id, e.ents), '{}'::jsonb)
      INTO v_entries_map
      FROM (
        SELECT ie.issue_id,
               jsonb_agg(
                 jsonb_build_object(
                   'run', ie.run_id,
                   'child', ie.child_id,
                   'stop', ie.stop_id,
                   'receive', CASE
                     WHEN ie.receive_kind = 'call' THEN jsonb_build_object('kind', 'call', 'who', ie.receive_person_id)
                     ELSE jsonb_build_object('kind', ie.receive_kind)
                   END,
                   'at', ie.entry_at
                 ) ORDER BY ie.id
               ) AS ents
          FROM app.issue_entry ie
          JOIN app.list_issue li ON li.id = ie.issue_id
         WHERE li.seq = ANY(v_all_seqs)
           AND li.day = p_day
         GROUP BY ie.issue_id
      ) e;

    SELECT COALESCE(jsonb_object_agg(k.issue_id, k.ks), '{}'::jsonb)
      INTO v_known_map
      FROM (
        SELECT dk.issue_id,
               jsonb_agg(
                 jsonb_build_object(
                   'van', COALESCE(
                     dk.vehicle_id,
                     (SELECT rj->>'van' FROM jsonb_array_elements(li.runs_json) rj
                       WHERE rj->>'run' = dk.run_id LIMIT 1),
                     (SELECT rd.vehicle_id FROM app.run_day rd
                       WHERE rd.day = li.day AND rd.run_id = dk.run_id AND NOT rd.undone
                       ORDER BY rd.effective_at DESC, rd.seq DESC LIMIT 1)
                   ),
                   'at', dk.effective_at,
                   'how', dk.how,
                   '_press', dk.press_id
                 ) ORDER BY dk.effective_at, dk.seq
               ) AS ks
          FROM app.driver_known dk
          JOIN app.list_issue li ON li.id = dk.issue_id
         WHERE li.seq = ANY(v_all_seqs)
           AND NOT (dk.press_id = ANY(v_undone_dk_presses))
         GROUP BY dk.issue_id
      ) k;

    SELECT COALESCE(jsonb_agg(
      CASE
        WHEN li.withdrawn_at IS NULL AND NOT (li.id = ANY(v_withdrawn_issues)) THEN
          jsonb_build_object(
            'seq', li.seq,
            'issue', li.id,
            'date', li.day::text,
            'runs', li.runs_json,
            'handed_at', li.handed_at,
            'given_at', COALESCE(li.given_at, (v_given_map->>li.id)::timestamptz),
            'withdrawn_at', NULL,
            'by', li.by_person_id,
            'out', li.out_json,
            'in', li.in_json,
            'usual_runs', li.usual_runs_json,
            'text', CASE WHEN li.day = p_day THEN v_texts_map->>li.id ELSE NULL END,
            'entries', CASE WHEN li.day = p_day THEN COALESCE(v_entries_map->li.id, '[]'::jsonb) ELSE '[]'::jsonb END,
            'known', COALESCE(v_known_map->li.id, '[]'::jsonb)
          )
        ELSE
          app._issue_to_json(li.seq, p_day)
      END
      ORDER BY li.seq
    ), '[]'::jsonb)
      INTO v_issues
      FROM app.list_issue li
     WHERE li.seq = ANY(v_all_seqs);
  END IF;

  SELECT jsonb_build_object(
    'now', v_now,
    'generation', v_gen,
    'day_version', v_ver,
    'date', p_day::text,
    'period_id', v_period_id,
    'period_changes', v_period_changes,
    'closed_day_events', v_closed_day_events,
    'has_day_record', EXISTS (SELECT 1 FROM app.day_record dr WHERE dr.day = p_day),
    'arrivals_used', EXISTS (SELECT 1 FROM app.arrival ar WHERE ar.kind = 'came' LIMIT 1),
    'aliases', app._alias_map(),
    'alias_times', app._alias_times_map(),
    'stop', app._current_stop(),
    'periods', app._periods_json(),
    'enrolments', app._enrolments_json(),
    'closed_days', COALESCE((
      SELECT jsonb_agg(
        jsonb_build_object('date', cd.day::text, 'kind', cd.kind, 'state', cd.state)
      )
      FROM app.closed_day cd
      WHERE cd.day = p_day
    ), '[]'::jsonb),
    'vehicles', COALESCE((
      SELECT jsonb_agg(
        jsonb_build_object('van', v.id, 'number', v.plate_number, 'seats', v.seats)
        ORDER BY v.id
      )
      FROM app.vehicle v
    ), '[]'::jsonb),
    'places', COALESCE((
      SELECT jsonb_agg(
        jsonb_build_object('place', pl.id, 'label', pl.label)
        ORDER BY pl.id
      )
      FROM app.place pl
    ), '[]'::jsonb),
    'guardians', COALESCE((
      SELECT jsonb_agg(
        jsonb_build_object('person', g.id, 'label', g.label, 'phone', g.phone)
        ORDER BY g.id
      )
      FROM app.guardian g
    ), '[]'::jsonb),
    'children', COALESCE((
      SELECT jsonb_agg(
        jsonb_build_object(
          'child', c.id,
          'label', c.label,
          'tell', c.tell,
          'birth_year', c.birth_year,
          'preschool', c.preschool,
          'provisional', c.provisional
        ) ORDER BY c.id
      )
      FROM app.child c
      WHERE c.deleted_at IS NULL
    ), '[]'::jsonb),
    'deleted_children', COALESCE((
      SELECT jsonb_agg(c.id ORDER BY c.id)
      FROM app.child c
      WHERE c.deleted_at IS NOT NULL
    ), '[]'::jsonb),
    'child_guardians', COALESCE((
      SELECT jsonb_agg(
        jsonb_build_object(
          'child', cg.child_id,
          'person', cg.person_id,
          'relation', cg.relation,
          'is_contact', cg.is_contact,
          'may_call', cg.may_call
        ) ORDER BY cg.child_id, cg.person_id
      )
      FROM app.child_guardian cg
    ), '[]'::jsonb),
    'child_guardians_history', COALESCE((
      SELECT jsonb_agg(
        jsonb_build_object(
          'seq', cgl.seq,
          'child', cgl.child_id,
          'person', cgl.person_id,
          'relation', cgl.relation,
          'is_contact', cgl.is_contact,
          'may_call', cgl.may_call,
          'valid_from_at', cgl.valid_from_at
        ) ORDER BY cgl.valid_from_at, cgl.seq
      )
      FROM app.child_guardian_log cgl
    ), '[]'::jsonb),
    'weekday_states', COALESCE((
      SELECT jsonb_agg(
        jsonb_build_object(
          'period', ws.period_id,
          'weekday', ws.weekday,
          'way', ws.way,
          'state', ws.state
        )
      )
      FROM app.weekday_state ws
      WHERE ws.period_id = ANY(v_period_ids) AND ws.weekday = v_wd
    ), '[]'::jsonb),
    'usual_runs_history', COALESCE((
      SELECT jsonb_agg(
        jsonb_build_object(
          'seq', ur.seq,
          'period', ur.period_id,
          'weekday', ur.weekday,
          'run', ur.run_id,
          'van', ur.vehicle_id,
          'way', ur.way,
          'leaves', ur.leaves,
          'ends', ur.ends,
          'from', ur.from_day::text,
          'to', ur.to_day::text,
          'press_id', ur.press_id,
          'press_action', p_ur.action,
          'undo_of', CASE WHEN p_ur.action = 'undo' THEN p_ur.input_ids->>'press' ELSE NULL END,
          'undone_by_undo', COALESCE(p_ur_s.action = 'undo' AND p_ur_s.input_ids->>'press' = ur.press_id, false),
          'valid_from_at', ur.valid_from_at,
          'superseded_at', ur.superseded_at
        ) ORDER BY ur.seq
      )
      FROM app.usual_run ur
      LEFT JOIN app.press p_ur ON ur.press_id IS NOT NULL AND p_ur.id = ur.press_id
      LEFT JOIN app.press p_ur_s ON ur.superseded_by_press_id IS NOT NULL AND p_ur_s.id = ur.superseded_by_press_id
      WHERE ur.period_id = ANY(v_period_ids)
        AND ur.weekday = v_wd
        AND (p_include_old_history OR ur.superseded_at IS NULL OR (ur.superseded_at >= v_hist_cutoff AND ur.valid_from_at <= v_hist_end))
    ), '[]'::jsonb),
    -- Terms that began or ended in the time a look back can reach; empty on nearly every day.
    'enrolment_terms_history', COALESCE((
      SELECT jsonb_agg(
        jsonb_build_object(
          'enrolment', et.enrolment_id,
          'seq', et.seq,
          'from', et.from_day::text,
          'to', et.to_day::text,
          'times_per_week', et.times_per_week,
          'weekdays', et.weekdays_json,
          'valid_from_at', et.valid_from_at,
          'superseded_at', et.superseded_at
        ) ORDER BY et.from_day, et.seq
      )
      FROM app.enrolment_term et
      WHERE et.superseded_at >= v_hist_cutoff
         OR (et.superseded_at IS NULL AND et.valid_from_at >= v_hist_cutoff)
    ), '[]'::jsonb),
    'usual_rides_history', COALESCE((
      SELECT jsonb_agg(
        jsonb_build_object(
          'seq', ud.seq,
          'period', ud.period_id,
          'child', ud.child_id,
          'weekday', ud.weekday,
          'way', ud.way,
          'mode', ud.mode,
          'run', ud.run_id,
          'stop', ud.stop_id,
          'receive', app._format_receive(ud.receive_kind, ud.receive_person_id, ud.receive_source),
          'source', ud.source,
          'at', ud.ride_at,
          'please_look', ud.please_look,
          'fresh_at', ud.fresh_at,
          'from', ud.from_day::text,
          'to', ud.to_day::text,
          'press_id', ud.press_id,
          'press_action', p_ud.action,
          'undo_of', CASE WHEN p_ud.action = 'undo' THEN p_ud.input_ids->>'press' ELSE NULL END,
          'undone_by_undo', COALESCE(p_ud_s.action = 'undo' AND p_ud_s.input_ids->>'press' = ud.press_id, false),
          'valid_from_at', ud.valid_from_at,
          'superseded_at', ud.superseded_at
        ) ORDER BY ud.seq
      )
      FROM app.usual_ride ud
      LEFT JOIN app.press p_ud ON ud.press_id IS NOT NULL AND p_ud.id = ud.press_id
      LEFT JOIN app.press p_ud_s ON ud.superseded_by_press_id IS NOT NULL AND p_ud_s.id = ud.superseded_by_press_id
      WHERE ud.period_id = ANY(v_period_ids)
        AND (
          ud.weekday = v_wd
          OR EXISTS (
            SELECT 1 FROM app.open_choice ocw
             WHERE ocw.day = p_day
               AND ocw.settled_at IS NULL
               AND ocw.weekday = ud.weekday
          )
        )
        AND (p_include_old_history OR ud.superseded_at IS NULL OR (ud.superseded_at >= v_hist_cutoff AND ud.valid_from_at <= v_hist_end))
    ), '[]'::jsonb),
    'run_days', COALESCE((
      SELECT jsonb_agg(
        jsonb_build_object(
          'seq', rd.seq,
          'press', rd.press_id,
          'date', rd.day::text,
          'run', rd.run_id,
          'kind', rd.kind,
          'van', rd.vehicle_id,
          'way', rd.way,
          'leaves', rd.leaves,
          'ends', rd.ends,
          'at', rd.effective_at,
          'undone', rd.undone,
          'undone_at', CASE WHEN rd.undone THEN p_rdu.effective_at ELSE NULL END
        ) ORDER BY rd.effective_at, rd.seq
      )
      FROM app.run_day rd
      LEFT JOIN LATERAL (
        SELECT up.effective_at
          FROM app.press up
         WHERE rd.undone
           AND up.action = 'undo'
           AND up.result = 'done'
           AND up.input_ids->>'press' = rd.press_id
         ORDER BY up.created_seq DESC
         LIMIT 1
      ) p_rdu ON true
      WHERE rd.day = p_day
    ), '[]'::jsonb),
    'day_changes', COALESCE((
      SELECT jsonb_agg(
        jsonb_build_object(
          'seq', dc.seq,
          'press', dc.press_id,
          'date', dc.day::text,
          'child', dc.child_id,
          'aspect', dc.aspect,
          'way', dc.way,
          'value', dc.value_json,
          'who_said', dc.who_said,
          'at', dc.effective_at,
          'device', p_dc.device_id,
          'line', COALESCE(p_dc.line, true),
          'saw_gen', p_dc.saw_gen,
          'saw_day', p_dc.saw_day,
          'gen', p_dc.write_gen,
          'write_day', COALESCE(p_dc.meta->>'date', p_dc.input_ids->>'date'),
          'day_version', (p_dc.answer->>'day')::bigint,
          'press_action', p_dc.action,
          'undo_of', CASE WHEN p_dc.action = 'undo' THEN p_dc.input_ids->>'press' ELSE NULL END
        ) ORDER BY dc.effective_at, dc.seq
      )
      FROM app.day_change dc
      LEFT JOIN app.press p_dc ON p_dc.id = dc.press_id
      WHERE dc.day = p_day
    ), '[]'::jsonb),
    'arrivals', COALESCE((
      SELECT jsonb_agg(
        jsonb_build_object(
          'seq', ar.seq,
          'press', ar.press_id,
          'kind', ar.kind,
          'child', ar.child_id,
          'date', ar.day::text,
          'arrival_press', ar.arrival_press_id,
          'at', ar.effective_at,
          'device', p_ar.device_id,
          'line', COALESCE(p_ar.line, true),
          'saw_gen', p_ar.saw_gen,
          'saw_day', p_ar.saw_day,
          'gen', p_ar.write_gen,
          'write_day', COALESCE(p_ar.meta->>'date', p_ar.input_ids->>'date'),
          'day_version', (p_ar.answer->>'day')::bigint,
          'press_action', p_ar.action,
          'undo_of', CASE WHEN p_ar.action = 'undo' THEN p_ar.input_ids->>'press' ELSE NULL END
        ) ORDER BY ar.effective_at, ar.seq
      )
      FROM app.arrival ar
      LEFT JOIN app.press p_ar ON p_ar.id = ar.press_id
      WHERE ar.day = p_day
    ), '[]'::jsonb),
    'choices', COALESCE((
      SELECT jsonb_agg(
        jsonb_build_object(
          'seq', oc.seq,
          'press', oc.press_id,
          'orig_press_id', COALESCE(oc.orig_press_id, oc.press_id),
          'date', oc.day::text,
          'child', oc.child_id,
          'way', oc.way,
          'aspect', oc.aspect,
          'scope', COALESCE(oc.scope, 'today'),
          'weekday', oc.weekday,
          'mine', CASE WHEN oc.aspect = 'tell'
                       THEN (SELECT pp.payload #> '{answer_private,conflicts,0,mine}'
                               FROM app.press_private pp WHERE pp.press_id = oc.press_id)
                       ELSE oc.mine_json END,
          'current', CASE WHEN oc.aspect = 'tell'
                          THEN (SELECT pp.payload #> '{answer_private,conflicts,0,current}'
                                  FROM app.press_private pp WHERE pp.press_id = oc.press_id)
                          ELSE oc.current_json END,
          'since', oc.since_at,
          'settled', (oc.settled_at IS NOT NULL)
        ) ORDER BY oc.seq
      )
      FROM app.open_choice oc
      WHERE oc.day = p_day AND oc.settled_at IS NULL
    ), '[]'::jsonb),
    'issues', v_issues,
    'presses', v_presses
  ) INTO v_result;

  RETURN v_result;
END $$;

CREATE OR REPLACE FUNCTION app._read_day_rows_opt(p_day date, p_include_presses boolean)
RETURNS jsonb
LANGUAGE sql STABLE AS $$
  SELECT app._read_day_rows_ex(p_day, p_include_presses, false);
$$;

CREATE OR REPLACE FUNCTION app._read_day_rows(p_day date)
RETURNS jsonb
LANGUAGE sql STABLE AS $$
  SELECT app._read_day_rows_ex(p_day, true, true);
$$;

CREATE OR REPLACE FUNCTION app._row_kinds_allowed(p_action text)
RETURNS text[]
LANGUAGE sql IMMUTABLE AS $$
  SELECT CASE p_action
    WHEN 'child_absent'    THEN ARRAY['day_change', 'open_choice', 'day_version', 'day_record']
    WHEN 'child_back'      THEN ARRAY['day_change', 'open_choice', 'day_version', 'day_record']
    WHEN 'ride_set'        THEN ARRAY['day_change', 'open_choice', 'usual_ride', 'usual_ride_supersede', 'day_version', 'day_record']
    WHEN 'receiver_set'    THEN ARRAY['day_change', 'open_choice', 'usual_ride', 'usual_ride_supersede', 'day_version', 'day_record']
    WHEN 'stop_set'        THEN ARRAY['day_change', 'open_choice', 'usual_ride', 'usual_ride_supersede', 'day_version', 'day_record']
    WHEN 'weekday_confirm' THEN ARRAY['usual_ride', 'usual_ride_supersede', 'weekday_state', 'day_version', 'day_record']
    WHEN 'list_handed'     THEN ARRAY['list_issue', 'issue_entry', 'issue_text', 'day_version', 'day_record']
    WHEN 'list_given'      THEN ARRAY['list_issue', 'issue_entry', 'day_version', 'day_record']
    WHEN 'list_withdrawn'  THEN ARRAY['day_version', 'day_record']
    WHEN 'driver_knows'    THEN ARRAY['driver_known', 'list_issue', 'issue_entry', 'day_version', 'day_record']
    WHEN 'run_set'         THEN ARRAY['run_day', 'usual_run', 'usual_run_supersede', 'day_version', 'day_record']
    WHEN 'day_closed'      THEN ARRAY['closed_day', 'day_version', 'day_record']
    WHEN 'period_open'     THEN ARRAY['period', 'period_span', 'usual_run', 'weekday_state', 'day_version']
    WHEN 'period_close'    THEN ARRAY['period_span_close', 'day_version']
    WHEN 'period_again'    THEN ARRAY['period_span', 'period_active', 'day_version']
    WHEN 'enrolment_set'   THEN ARRAY['enrolment', 'enrolment_joined', 'enrolment_term', 'enrolment_term_supersede', 'child_clear_provisional', 'usual_ride', 'usual_ride_supersede', 'day_version', 'day_record']
    WHEN 'enrolment_end'   THEN ARRAY['enrolment_end', 'enrolment_term', 'enrolment_term_supersede', 'usual_ride', 'usual_ride_supersede', 'day_version', 'day_record']
    WHEN 'came'            THEN ARRAY['arrival', 'day_version', 'day_record']
    WHEN 'came_undo'       THEN ARRAY['arrival', 'day_version', 'day_record']
    WHEN 'undo'            THEN ARRAY['day_change', 'arrival', 'run_day_undo', 'usual_ride', 'usual_ride_supersede', 'usual_run', 'usual_run_supersede', 'closed_day', 'closed_day_delete', 'open_choice', 'day_version', 'day_record']
    WHEN 'choice_set'      THEN ARRAY['open_choice_settle', 'open_choice', 'day_change', 'usual_ride', 'usual_ride_supersede', 'child_tell', 'day_version', 'day_record']
    WHEN 'child_new'       THEN ARRAY['child', 'day_version']
    WHEN 'child_tell'      THEN ARRAY['child_tell', 'open_choice', 'day_version']
    WHEN 'person_new'      THEN ARRAY['guardian', 'child_guardian', 'day_version']
    WHEN 'person_set'      THEN ARRAY['guardian_update', 'child_guardian', 'day_version', 'day_record']
    WHEN 'place_new'       THEN ARRAY['place', 'day_version']
    WHEN 'short_name_set'  THEN ARRAY['short_name', 'day_version']
    WHEN 'same_child'      THEN ARRAY['child_alias', 'child_clear_provisional', 'day_version', 'day_record']
    WHEN 'stop'            THEN ARRAY['stop']
    WHEN 'go_on'           THEN ARRAY['stop']
    WHEN 'device_ok'       THEN ARRAY['device_state']
    WHEN 'device_off'      THEN ARRAY['device_state']
    WHEN 'child_delete'    THEN ARRAY['child_delete', 'day_version', 'day_record']
    WHEN 'day_freeze'      THEN ARRAY['day_record']
    ELSE ARRAY[]::text[]
  END;
$$;

-- Helper to load full academy data for read endpoints / previews
CREATE OR REPLACE FUNCTION app._read_common_academy()
RETURNS jsonb
LANGUAGE sql STABLE AS $$
  SELECT jsonb_build_object(
    'aliases', app._alias_map(),
    'periods', app._periods_json(),
    'enrolments', app._enrolments_json(),
    'vehicles', COALESCE((
      SELECT jsonb_agg(jsonb_build_object('van', v.id, 'number', v.plate_number, 'seats', v.seats) ORDER BY v.id)
      FROM app.vehicle v
    ), '[]'::jsonb),
    'places', COALESCE((
      SELECT jsonb_agg(jsonb_build_object('place', pl.id, 'label', pl.label) ORDER BY pl.id)
      FROM app.place pl
    ), '[]'::jsonb),
    'guardians', COALESCE((
      SELECT jsonb_agg(jsonb_build_object('person', g.id, 'label', g.label, 'phone', g.phone) ORDER BY g.id)
      FROM app.guardian g
    ), '[]'::jsonb),
    'children', COALESCE((
      SELECT jsonb_agg(
        jsonb_build_object(
          'child', c.id, 'label', c.label, 'tell', c.tell,
          'birth_year', c.birth_year, 'preschool', c.preschool, 'provisional', c.provisional
        ) ORDER BY c.id
      )
      FROM app.child c WHERE c.deleted_at IS NULL
    ), '[]'::jsonb),
    'deleted_children', COALESCE((
      SELECT jsonb_agg(c.id ORDER BY c.id) FROM app.child c WHERE c.deleted_at IS NOT NULL
    ), '[]'::jsonb),
    'child_guardians', COALESCE((
      SELECT jsonb_agg(
        jsonb_build_object(
          'child', cg.child_id, 'person', cg.person_id, 'relation', cg.relation,
          'is_contact', cg.is_contact, 'may_call', cg.may_call
        ) ORDER BY cg.child_id, cg.person_id
      )
      FROM app.child_guardian cg
    ), '[]'::jsonb)
  );
$$;

-- The three functions exposed to studio_app (schema api)

CREATE OR REPLACE FUNCTION api.read(p_session jsonb, p_what text, p_day date)
RETURNS jsonb
LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, app, api AS $$
DECLARE
  v_auth record;
  v_now timestamptz := app._db_now();
  v_period_id text;
  v_wd text;
  v_gen bigint;
  v_ver bigint;
  v_today date;
  v_ver_filter int;
  v_cand date;
  v_count int := 0;
  v_offset int := 1;
  v_days jsonb := '[]'::jsonb;
  v_login text;
  v_login_row record;
  v_cookie_hex text;
  v_dev_row record;
  v_sess_row record;
  v_role text;
  v_dev_id text;
  v_person_label text;
  v_new_exp timestamptz;
BEGIN
  -- Auth check for the web door.
  IF p_what = 'auth_login' THEN
    v_login := NULLIF(p_session->>'login', '');
    IF v_login IS NULL THEN
      RETURN jsonb_build_object('ok', false, 'reason', 'no_login');
    END IF;
    SELECT l.id, l.person_id INTO v_login_row FROM app.login l WHERE l.login = v_login;
    IF NOT FOUND THEN
      RETURN jsonb_build_object('ok', false, 'reason', 'unknown_login');
    END IF;
    v_cookie_hex := NULLIF(p_session->>'cookie_hash', '');
    IF v_cookie_hex IS NULL THEN
      RETURN jsonb_build_object('ok', false, 'reason', 'no_cookie', 'person_id', v_login_row.person_id);
    END IF;
    IF v_cookie_hex !~ '^[0-9a-fA-F]{64}$' THEN
      RETURN jsonb_build_object('ok', false, 'reason', 'unknown_device', 'person_id', v_login_row.person_id);
    END IF;
    SELECT d.id, d.dev_num, d.person_id, d.login_id, d.kind, d.state, d.last_seen, d.session_expires_at
      INTO v_dev_row
      FROM app.device d
     WHERE d.cookie_hash = decode(v_cookie_hex, 'hex');
    IF NOT FOUND THEN
      RETURN jsonb_build_object('ok', false, 'reason', 'unknown_device', 'person_id', v_login_row.person_id);
    END IF;
    IF v_dev_row.login_id IS DISTINCT FROM v_login_row.id THEN
      RETURN jsonb_build_object('ok', false, 'reason', 'login_mismatch');
    END IF;
    IF v_dev_row.state = 'cut_off' THEN
      RETURN jsonb_build_object('ok', false, 'reason', 'cut_off', 'device_num', v_dev_row.dev_num);
    END IF;
    IF v_dev_row.state <> 'approved' THEN
      RETURN jsonb_build_object('ok', false, 'reason', 'waiting', 'device', v_dev_row.id, 'device_num', v_dev_row.dev_num, 'kind', v_dev_row.kind);
    END IF;
    SELECT ds.opened_at, ds.last_seen, ds.expires_at, ds.ended_at
      INTO v_sess_row
      FROM app.device_session ds
     WHERE ds.device_id = v_dev_row.id;
    IF FOUND THEN
      IF v_sess_row.ended_at IS NOT NULL OR v_now > v_sess_row.expires_at THEN
        RETURN jsonb_build_object('ok', false, 'reason', 'ended', 'device', v_dev_row.id, 'device_num', v_dev_row.dev_num, 'kind', v_dev_row.kind);
      END IF;
      -- Renew at use, but NEVER shorten or lengthen when the clock was set back.
      IF v_now >= v_sess_row.last_seen THEN
        v_new_exp := GREATEST(v_sess_row.expires_at, v_now + app._session_ttl(v_dev_row.kind));
        UPDATE app.device_session
           SET last_seen = v_now,
               expires_at = v_new_exp
         WHERE device_id = v_dev_row.id;
        UPDATE app.device
           SET last_seen = v_now,
               session_expires_at = v_new_exp
         WHERE id = v_dev_row.id;
      ELSE
        v_new_exp := v_sess_row.expires_at;
      END IF;
    ELSE
      IF v_dev_row.session_expires_at IS NULL OR v_now > v_dev_row.session_expires_at THEN
        RETURN jsonb_build_object('ok', false, 'reason', 'ended', 'device', v_dev_row.id, 'device_num', v_dev_row.dev_num, 'kind', v_dev_row.kind);
      END IF;
      -- Backfill session row for an existing approved device with active session_expires_at.
      IF v_dev_row.last_seen IS NULL OR v_now >= v_dev_row.last_seen THEN
        v_new_exp := GREATEST(v_dev_row.session_expires_at, v_now + app._session_ttl(v_dev_row.kind));
        INSERT INTO app.device_session(device_id, opened_at, last_seen, expires_at, ended_at)
        VALUES (v_dev_row.id, v_now, v_now, v_new_exp, NULL)
        ON CONFLICT (device_id) DO UPDATE
          SET last_seen = EXCLUDED.last_seen,
              expires_at = EXCLUDED.expires_at,
              ended_at = NULL;
        UPDATE app.device
           SET last_seen = v_now,
               session_expires_at = v_new_exp
         WHERE id = v_dev_row.id;
      ELSE
        v_new_exp := v_dev_row.session_expires_at;
      END IF;
    END IF;
    SELECT rg.role INTO v_role
      FROM app.role_grant rg
     WHERE rg.person_id = v_dev_row.person_id AND rg.revoked_at IS NULL
     ORDER BY CASE rg.role WHEN 'head' THEN 1 ELSE 2 END
     LIMIT 1;
    RETURN jsonb_build_object(
      'ok', true,
      'device', v_dev_row.id,
      'device_num', v_dev_row.dev_num,
      'kind', v_dev_row.kind,
      'state', v_dev_row.state,
      'person_id', v_dev_row.person_id,
      'role', v_role,
      'session_expires_at', v_new_exp
    );
  END IF;

  IF p_what = 'host_devices' THEN
    IF NOT COALESCE((p_session->>'host')::boolean, false) OR NOT app._is_host_session() THEN
      RAISE EXCEPTION 'role_denied' USING ERRCODE = 'P0404';
    END IF;
    RETURN jsonb_build_object(
      'devices', COALESCE((
        SELECT jsonb_agg(
          jsonb_build_object(
            'device_num', d.dev_num,
            'device', d.id,
            'person', d.person_id,
            'kind', d.kind,
            'state', d.state,
            'last_seen', d.last_seen,
            'session_expires_at', d.session_expires_at
          ) ORDER BY d.dev_num
        )
        FROM app.device d
      ), '[]'::jsonb)
    );
  END IF;

  IF p_what = 'must_not_undo_pending' THEN
    IF COALESCE((p_session->>'host')::boolean, false) THEN
      IF NOT app._is_host_session() THEN
        RAISE EXCEPTION 'role_denied' USING ERRCODE = 'P0404';
      END IF;
    ELSIF NOT COALESCE((p_session->>'sync')::boolean, false) THEN
      PERFORM 1 FROM app._check_session(p_session, 'read');
    END IF;
    RETURN jsonb_build_object(
      'entries', COALESCE((
        SELECT jsonb_agg(
          jsonb_build_object(
            'seq', m.seq,
            'press_id', m.press_id,
            'kind', m.kind,
            'payload', m.payload,
            'recorded_at', m.recorded_at
          ) ORDER BY m.seq
        )
        FROM app.must_not_undo_log m
        WHERE m.synced_at IS NULL
      ), '[]'::jsonb)
    );
  END IF;

  SELECT * INTO v_auth FROM app._check_session(p_session, 'read');
  v_dev_id := NULLIF(p_session->>'device', '');

  IF p_what = 'session' THEN
    SELECT COALESCE(max(id), 1) INTO v_gen FROM app.generation;
    SELECT d.id, d.dev_num, d.kind, d.state INTO v_dev_row FROM app.device d WHERE d.id = v_dev_id;
    SELECT pp.label INTO v_person_label FROM app.person_profile pp WHERE pp.person_id = v_auth.person_id;
    PERFORM app._record_access(v_auth.person_id, v_dev_id, 'session', '[]'::jsonb);
    RETURN jsonb_build_object(
      'person', jsonb_build_object('person', v_auth.person_id, 'label', COALESCE(v_person_label, v_auth.person_id)),
      'device', jsonb_build_object('device', v_dev_row.id, 'kind', v_dev_row.kind, 'state', v_dev_row.state),
      'device_num', v_dev_row.dev_num,
      'role', v_auth.role,
      'now', v_now,
      'generation', v_gen,
      'stop', app._current_stop()
    );

  ELSIF p_what = 'devices' THEN
    PERFORM app._record_access(v_auth.person_id, v_dev_id, 'devices', '[]'::jsonb);
    RETURN jsonb_build_object(
      'now', v_now,
      'devices', COALESCE((
        SELECT jsonb_agg(
          jsonb_build_object(
            'device', d.id,
            'kind', d.kind,
            'state', d.state,
            'last_seen', d.last_seen
          ) ORDER BY d.dev_num, d.id
        )
        FROM app.device d
      ), '[]'::jsonb)
    );

  ELSIF p_what = 'changes' THEN
    IF p_day IS NULL THEN
      RAISE EXCEPTION 'invalid_input' USING ERRCODE = '22023';
    END IF;
    SELECT COALESCE(max(id), 1) INTO v_gen FROM app.generation;
    SELECT COALESCE(version, 0) INTO v_ver FROM app.day_version WHERE day = p_day;
    v_ver := COALESCE(v_ver, 0);
    -- H34 Finding 18: waiting on /api/changes that brings nothing writes no access_record row.
    RETURN jsonb_build_object('gen', v_gen, 'date', p_day::text, 'version', v_ver);

  ELSIF p_what = 'day' THEN
    IF p_day IS NULL THEN
      RAISE EXCEPTION 'invalid_input' USING ERRCODE = '22023';
    END IF;
    PERFORM app._record_access(v_auth.person_id, v_dev_id, 'day', jsonb_build_array(p_day::text));
    RETURN app._read_day_rows_ex(p_day, true, COALESCE((p_session->>'history')::boolean, false));

  ELSIF p_what = 'held' THEN
    PERFORM app._record_access(v_auth.person_id, v_dev_id, 'held', COALESCE(p_session->'presses', '[]'::jsonb));
    RETURN jsonb_build_object(
      'held',
      COALESCE((
        SELECT jsonb_agg(
          jsonb_build_object(
            'press', x.pid,
            'state', CASE WHEN EXISTS (SELECT 1 FROM app.press p WHERE p.id = x.pid) THEN 'in_database' ELSE 'unknown' END
          ) ORDER BY x.ord
        )
        FROM jsonb_array_elements_text(COALESCE(p_session->'presses', '[]'::jsonb)) WITH ORDINALITY AS x(pid, ord)
      ), '[]'::jsonb)
    );

  ELSIF p_what = 'periods' THEN
    PERFORM app._record_access(v_auth.person_id, v_dev_id, 'periods', '[]'::jsonb);
    RETURN jsonb_build_object('now', v_now, 'periods', app._periods_json());

  ELSIF p_what = 'enrolments' THEN
    PERFORM app._record_access(v_auth.person_id, v_dev_id, 'enrolments', '[]'::jsonb);
    RETURN jsonb_build_object('now', v_now, 'enrolments', app._enrolments_json());

  ELSIF p_what = 'usual' THEN
    v_period_id := NULLIF(p_session->>'period', '');
    v_wd := NULLIF(p_session->>'weekday', '');
    IF v_period_id IS NULL OR v_wd IS NULL THEN
      RAISE EXCEPTION 'invalid_input' USING ERRCODE = '22023';
    END IF;
    PERFORM app._record_access(v_auth.person_id, v_dev_id, 'usual', jsonb_build_array(v_period_id, v_wd));
    RETURN app._read_common_academy() || jsonb_build_object(
      'now', v_now,
      'period', v_period_id,
      'weekday', v_wd,
      'period_exists', EXISTS (SELECT 1 FROM app.period p WHERE p.id = v_period_id),
      'weekday_states', COALESCE((
        SELECT jsonb_agg(
          jsonb_build_object('period', ws.period_id, 'weekday', ws.weekday, 'way', ws.way, 'state', ws.state)
        )
        FROM app.weekday_state ws
        WHERE ws.period_id = v_period_id AND ws.weekday = v_wd
      ), '[]'::jsonb),
      'usual_runs', COALESCE((
        SELECT jsonb_agg(
          jsonb_build_object(
            'period', ur.period_id, 'weekday', ur.weekday, 'run', ur.run_id, 'van', ur.vehicle_id,
            'way', ur.way, 'leaves', ur.leaves, 'ends', ur.ends,
            'from', ur.from_day::text, 'to', ur.to_day::text
          ) ORDER BY ur.leaves, ur.run_id, ur.seq
        )
        FROM app.usual_run ur
        WHERE ur.period_id = v_period_id AND ur.weekday = v_wd AND ur.superseded_at IS NULL
      ), '[]'::jsonb),
      'usual_rides', COALESCE((
        SELECT jsonb_agg(
          jsonb_build_object(
            'period', ud.period_id, 'child', ud.child_id, 'weekday', ud.weekday, 'way', ud.way,
            'mode', ud.mode, 'run', ud.run_id, 'stop', ud.stop_id,
            'receive', app._format_receive(ud.receive_kind, ud.receive_person_id, ud.receive_source),
            'source', ud.source, 'at', ud.ride_at, 'please_look', ud.please_look,
            'from', ud.from_day::text, 'to', ud.to_day::text
          ) ORDER BY ud.child_id, ud.way, ud.seq
        )
        FROM app.usual_ride ud
        WHERE ud.period_id = v_period_id AND ud.superseded_at IS NULL
      ), '[]'::jsonb)
    );

  ELSIF p_what = 'keep' THEN
    SELECT COALESCE(max(id), 1) INTO v_gen FROM app.generation;
    v_today := (v_now AT TIME ZONE 'Asia/Seoul')::date;
    PERFORM app._record_access(v_auth.person_id, v_dev_id, 'keep', jsonb_build_array(v_today::text));
    v_days := jsonb_build_array(app._read_day_rows(v_today));
    v_count := 1;
    v_offset := 1;
    WHILE v_count < 4 AND v_offset <= 30 LOOP
      v_cand := v_today + v_offset;
      v_offset := v_offset + 1;
      IF app._weekday_name(v_cand) IN ('sat', 'sun') THEN
        CONTINUE;
      END IF;
      IF EXISTS (SELECT 1 FROM app.closed_day cd WHERE cd.day = v_cand AND cd.state = 'closed') THEN
        CONTINUE;
      END IF;
      IF NOT EXISTS (
        SELECT 1 FROM app.period_span ps
         WHERE ps.from_day <= v_cand AND (ps.to_day IS NULL OR ps.to_day >= v_cand)
      ) THEN
        CONTINUE;
      END IF;
      v_days := v_days || jsonb_build_array(app._read_day_rows(v_cand));
      v_count := v_count + 1;
    END LOOP;

    SELECT ps.period_id INTO v_period_id
      FROM app.period_span ps
     WHERE ps.from_day <= v_today AND (ps.to_day IS NULL OR ps.to_day >= v_today)
     LIMIT 1;

    RETURN app._read_common_academy() || jsonb_build_object(
      'now', v_now,
      'today', v_today::text,
      'generation', v_gen,
      'active_period', v_period_id,
      'day_snapshots', v_days,
      'closed_days', COALESCE((
        SELECT jsonb_agg(jsonb_build_object('date', cd.day::text, 'kind', cd.kind, 'state', cd.state) ORDER BY cd.day)
        FROM app.closed_day cd
        WHERE cd.day >= v_today AND cd.day <= v_today + 30
      ), '[]'::jsonb),
      'weekday_states', COALESCE((
        SELECT jsonb_agg(
          jsonb_build_object('period', ws.period_id, 'weekday', ws.weekday, 'way', ws.way, 'state', ws.state)
        )
        FROM app.weekday_state ws
        WHERE ws.period_id = v_period_id
      ), '[]'::jsonb),
      'usual_runs', COALESCE((
        SELECT jsonb_agg(
          jsonb_build_object(
            'period', ur.period_id, 'weekday', ur.weekday, 'run', ur.run_id, 'van', ur.vehicle_id,
            'way', ur.way, 'leaves', ur.leaves, 'ends', ur.ends,
            'from', ur.from_day::text, 'to', ur.to_day::text
          ) ORDER BY ur.leaves, ur.run_id, ur.seq
        )
        FROM app.usual_run ur
        WHERE ur.period_id = v_period_id AND ur.superseded_at IS NULL
      ), '[]'::jsonb),
      'usual_rides', COALESCE((
        SELECT jsonb_agg(
          jsonb_build_object(
            'period', ud.period_id, 'child', ud.child_id, 'weekday', ud.weekday, 'way', ud.way,
            'mode', ud.mode, 'run', ud.run_id, 'stop', ud.stop_id,
            'receive', app._format_receive(ud.receive_kind, ud.receive_person_id, ud.receive_source),
            'source', ud.source, 'at', ud.ride_at, 'please_look', ud.please_look,
            'from', ud.from_day::text, 'to', ud.to_day::text
          ) ORDER BY ud.child_id, ud.way, ud.seq
        )
        FROM app.usual_ride ud
        WHERE ud.period_id = v_period_id AND ud.superseded_at IS NULL
      ), '[]'::jsonb)
    );

  ELSIF p_what = 'day_record' THEN
    IF p_day IS NULL THEN
      RAISE EXCEPTION 'invalid_input' USING ERRCODE = '22023';
    END IF;
    v_ver_filter := NULLIF(p_session->>'version', '')::int;
    RETURN app._read_common_academy() || jsonb_build_object(
      'now', v_now,
      'date', p_day::text,
      'records', COALESCE((
        SELECT jsonb_agg(
          jsonb_build_object(
            'day', dr.day::text,
            'version', dr.version,
            'day_version', dr.day_version,
            'rules_version', dr.rules_version,
            'snapshot', dr.snapshot,
            'misses', dr.misses,
            'trigger_press_id', dr.trigger_press_id,
            'frozen_at', dr.frozen_at
          ) ORDER BY dr.version
        )
        FROM app.day_record dr
        WHERE dr.day = p_day
          AND (v_ver_filter IS NULL OR dr.version = v_ver_filter)
      ), '[]'::jsonb)
    );

  ELSE
    RAISE EXCEPTION 'invalid_what' USING ERRCODE = '22023';
  END IF;
END $$;

CREATE OR REPLACE FUNCTION api.begin(p_session jsonb, p_press jsonb)
RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, app, api AS $$
DECLARE
  v_auth record;
  v_action text;
  v_existing jsonb;
  v_received_at timestamptz;
  v_eff_at timestamptz;
  v_came_late boolean;
  v_pressed_at timestamptz;
  v_clock_off int;
  v_inp jsonb;
  v_day date;
  v_extra_days jsonb := '{}'::jsonb;
  v_extra jsonb := '{}'::jsonb;
  v_choice_extra jsonb := '{}'::jsonb;
  v_load_action text;
  v_load_inp jsonb;
  v_orig record;
  v_wd_days date[];
  v_d date;
  v_target_id text;
  v_target record;
  v_t_date text;
  v_t_dates jsonb;
  v_ch record;
  v_cid text;
  v_period_id text;
  v_span_from date;
  v_wd text;
BEGIN
  v_action := p_press->>'action';
  SELECT * INTO v_auth FROM app._check_session(p_session, v_action);

  IF v_auth.role <> 'host' AND NOT app._action_is_open(v_action) THEN
    RETURN jsonb_build_object('status', 'refused', 'code', 'not_open');
  END IF;
  IF v_action = 'child_delete' AND NOT app._deletion_open() THEN
    RETURN jsonb_build_object('status', 'refused', 'code', 'not_open');
  END IF;

  -- Lock first so txid binding and all reads happen under the transaction lock (A-08).
  PERFORM pg_advisory_xact_lock(727001);

  IF v_action <> 'day_freeze' THEN
    v_existing := app._check_press_existing(p_press);
    IF v_existing IS NOT NULL THEN
      RETURN v_existing;
    END IF;
  END IF;

  -- Active emergency stop (level = 'all') pauses all actions except stop/go_on.
  IF v_action NOT IN ('stop', 'go_on', 'day_freeze') THEN
    DECLARE
      v_stop_now jsonb := app._current_stop();
    BEGIN
      IF v_stop_now IS NOT NULL AND (v_stop_now->>'level') = 'all' THEN
        RETURN jsonb_build_object('status', 'later', 'reason', v_stop_now->>'reason');
      END IF;
    END;
  END IF;

  -- Stamp transaction-local begin binding GUCs for api.commit verification (R21 / A-08).
  PERFORM set_config('studio.begin_txid', txid_current()::text, true);
  PERFORM set_config('studio.begin_press_id', COALESCE(p_press->>'press', ''), true);
  PERFORM set_config('studio.begin_action', v_action, true);

  -- Database clock alone (ignores any session-supplied 'now').
  v_received_at := app._db_now();
  v_pressed_at := COALESCE(NULLIF(p_press->>'pressed_at', '')::timestamptz, v_received_at);
  v_clock_off := COALESCE((p_press->>'clock_off')::int, 0);
  SELECT e.effective_at, e.came_late INTO v_eff_at, v_came_late
    FROM app._effective_times(v_pressed_at, v_clock_off, v_received_at) e;

  v_inp := COALESCE(p_press->'input', '{}'::jsonb);
  v_load_action := v_action;
  v_load_inp := v_inp;

  -- For choice_set, load the choice + its original press and reuse that action's data loader.
  IF v_action = 'choice_set' THEN
    IF NOT (v_inp ? 'weekday') THEN
      DECLARE
        v_open_cnt int;
      BEGIN
        SELECT count(*) INTO v_open_cnt
          FROM app.open_choice oc
         WHERE oc.settled_at IS NULL
           AND oc.press_id = (v_inp->>'press')
           AND (
             oc.child_id IS NOT DISTINCT FROM NULLIF(v_inp->>'child', '')
             OR (oc.child_id IS NOT NULL AND app._resolve_alias(oc.child_id) IS NOT DISTINCT FROM app._resolve_alias(NULLIF(v_inp->>'child', '')))
           )
           AND (NULLIF(v_inp->>'aspect', '') IS NULL OR oc.aspect = (v_inp->>'aspect'));
        IF v_open_cnt > 1 THEN
          v_extra := jsonb_build_object('choice', NULL, 'ambiguous', true);
          RETURN jsonb_build_object(
            'status', 'new',
            'person_id', v_auth.person_id,
            'role', v_auth.role,
            'received_at', v_received_at,
            'effective_at', v_eff_at,
            'came_late', v_came_late,
            'days', v_extra_days,
            'extra', v_extra
          );
        END IF;
      END;
    END IF;
    SELECT oc.* INTO v_ch
      FROM app.open_choice oc
     WHERE oc.press_id = (v_inp->>'press')
       AND (
         oc.child_id IS NOT DISTINCT FROM NULLIF(v_inp->>'child', '')
         OR (oc.child_id IS NOT NULL AND app._resolve_alias(oc.child_id) IS NOT DISTINCT FROM app._resolve_alias(NULLIF(v_inp->>'child', '')))
       )
       AND (NULLIF(v_inp->>'aspect', '') IS NULL OR oc.aspect = (v_inp->>'aspect'))
       AND (NOT (v_inp ? 'weekday') OR oc.weekday IS NOT DISTINCT FROM NULLIF(v_inp->>'weekday', ''))
     ORDER BY (oc.settled_at IS NOT NULL), oc.seq DESC
     LIMIT 1;
    IF NOT FOUND THEN
      v_extra := jsonb_build_object('choice', NULL);
      RETURN jsonb_build_object(
        'status', 'new',
        'person_id', v_auth.person_id,
        'role', v_auth.role,
        'received_at', v_received_at,
        'effective_at', v_eff_at,
        'came_late', v_came_late,
        'days', v_extra_days,
        'extra', v_extra
      );
    END IF;
    DECLARE
      v_orig_priv jsonb;
    BEGIN
      SELECT p.* INTO v_orig FROM app.press p WHERE p.id = COALESCE(v_ch.orig_press_id, v_ch.press_id);
      SELECT COALESCE(pp.payload, '{}'::jsonb) INTO v_orig_priv FROM app.press_private pp WHERE pp.press_id = COALESCE(v_ch.orig_press_id, v_ch.press_id);
      v_orig_priv := COALESCE(v_orig_priv, '{}'::jsonb);
      IF NOT (v_extra_days ? v_ch.day::text) THEN
        v_extra_days := v_extra_days || jsonb_build_object(v_ch.day::text, app._read_day_rows_opt(v_ch.day, false));
      END IF;
      v_choice_extra := jsonb_build_object(
        'choice', jsonb_build_object(
          'seq', v_ch.seq,
          'press', v_ch.press_id,
          'orig_press_id', COALESCE(v_ch.orig_press_id, v_ch.press_id),
          'date', v_ch.day::text,
          'child', v_ch.child_id,
          'way', v_ch.way,
          'aspect', v_ch.aspect,
          'scope', COALESCE(v_ch.scope, 'today'),
          'weekday', v_ch.weekday,
          'mine', CASE WHEN v_ch.aspect = 'tell'
                       THEN (SELECT pp.payload #> '{answer_private,conflicts,0,mine}'
                               FROM app.press_private pp WHERE pp.press_id = v_ch.press_id)
                       ELSE v_ch.mine_json END,
          'current', CASE WHEN v_ch.aspect = 'tell'
                          THEN (SELECT pp.payload #> '{answer_private,conflicts,0,current}'
                                  FROM app.press_private pp WHERE pp.press_id = v_ch.press_id)
                          ELSE v_ch.current_json END,
          'settled', (v_ch.settled_at IS NOT NULL)
        ),
        'child_deleted', (v_ch.child_id IS NOT NULL AND app._is_child_deleted(v_ch.child_id)),
        'orig_press', CASE WHEN v_orig.id IS NOT NULL THEN jsonb_build_object(
          'press', v_orig.id,
          'action', v_orig.action,
          'input', v_orig.input_ids || (v_orig_priv - 'answer_private' - 'answer_preview' - 'was_private'),
          'was', CASE WHEN v_orig_priv ? 'was_private' THEN v_orig_priv->'was_private' ELSE v_orig.was_val END,
          'pressed_at', v_orig.pressed_at,
          'clock_off', v_orig.clock_off,
          'meta', v_orig.meta
        ) ELSE NULL END
      );
      IF v_orig.id IS NOT NULL THEN
        v_load_action := v_orig.action;
        v_load_inp := v_orig.input_ids || (v_orig_priv - 'answer_private' - 'answer_preview' - 'was_private');
      END IF;
    END;
  END IF;

  IF v_load_inp ? 'date' AND NULLIF(v_load_inp->>'date', '') IS NOT NULL THEN
    v_day := (v_load_inp->>'date')::date;
    IF NOT (v_extra_days ? v_day::text) THEN
      v_extra_days := v_extra_days || jsonb_build_object(v_day::text, app._read_day_rows_opt(v_day, false));
    END IF;
  END IF;

  IF v_load_action IN ('list_given', 'list_withdrawn') AND v_load_inp ? 'issues' THEN
    FOR v_d IN
      SELECT DISTINCT li.day
        FROM app.list_issue li
       WHERE li.id IN (SELECT jsonb_array_elements_text(v_inp->'issues'))
       ORDER BY li.day
    LOOP
      IF NOT (v_extra_days ? v_d::text) THEN
        v_extra_days := v_extra_days || jsonb_build_object(v_d::text, app._read_day_rows_opt(v_d, false));
      END IF;
    END LOOP;
    v_extra := jsonb_build_object(
      'issues_meta', COALESCE((
        SELECT jsonb_agg(
          jsonb_build_object(
            'issue', li.id,
            'date', li.day::text,
            'given_at', et.eff_given,
            'withdrawn_at', et.eff_withdrawn,
            'has_known', EXISTS (
              SELECT 1 FROM app.driver_known dk
               WHERE dk.issue_id = li.id
                 AND NOT EXISTS (
                   SELECT 1 FROM app.press up
                    WHERE up.action = 'undo' AND up.result = 'done' AND up.input_ids->>'press' = dk.press_id
                 )
            )
          )
        )
        FROM app.list_issue li
        CROSS JOIN LATERAL app._issue_effective_times(li.seq) et
        WHERE li.id IN (SELECT jsonb_array_elements_text(v_inp->'issues'))
      ), '[]'::jsonb)
    );

  ELSIF v_action = 'driver_knows' AND v_inp ? 'issue' THEN
    SELECT li.day INTO v_d FROM app.list_issue li WHERE li.id = (v_inp->>'issue');
    IF FOUND AND NOT (v_extra_days ? v_d::text) THEN
      v_extra_days := v_extra_days || jsonb_build_object(v_d::text, app._read_day_rows_opt(v_d, false));
    END IF;

  ELSIF v_load_action IN ('ride_set', 'receiver_set', 'stop_set') AND (v_load_inp->>'scope') = 'from_date' THEN
    v_day := (v_load_inp->>'date')::date;
    SELECT ps.period_id INTO v_period_id
      FROM app.period_span ps
     WHERE ps.from_day <= v_day AND (ps.to_day IS NULL OR ps.to_day >= v_day)
     LIMIT 1;
    v_extra := jsonb_build_object(
      'period_id', v_period_id,
      'aliases', app._alias_map(),
      'usual_runs_for_period', COALESCE((
        SELECT jsonb_agg(
          jsonb_build_object(
            'period', ur.period_id,
            'weekday', ur.weekday,
            'run', ur.run_id,
            'way', ur.way,
            'from', ur.from_day::text,
            'to', ur.to_day::text
          ) ORDER BY ur.seq
        )
        FROM app.usual_run ur
        WHERE ur.period_id = v_period_id AND ur.superseded_at IS NULL
      ), '[]'::jsonb),
      'usual_rides_for_period', COALESCE((
        SELECT jsonb_agg(
          jsonb_build_object(
            'seq', ud.seq,
            'period', ud.period_id,
            'child', ud.child_id,
            'weekday', ud.weekday,
            'way', ud.way,
            'mode', ud.mode,
            'run', ud.run_id,
            'stop', ud.stop_id,
            'receive', app._format_receive(ud.receive_kind, ud.receive_person_id, ud.receive_source),
            'source', ud.source,
            'at', ud.ride_at,
            'please_look', ud.please_look,
            'fresh_at', ud.fresh_at,
            'from', ud.from_day::text,
            'to', ud.to_day::text,
            'press_id', ud.press_id,
            'device', p_ud.device_id,
            'line', COALESCE(p_ud.line, true),
            'saw_gen', p_ud.saw_gen,
            'saw_day', p_ud.saw_day,
            'press_action', p_ud.action,
            'press_input', p_ud.input_ids
          ) ORDER BY ud.seq
        )
        FROM app.usual_ride ud
        LEFT JOIN app.press p_ud ON p_ud.id = ud.press_id
        WHERE ud.period_id = v_period_id AND ud.superseded_at IS NULL
      ), '[]'::jsonb)
    );

  ELSIF v_action = 'weekday_confirm' THEN
    v_period_id := v_inp->>'period';
    v_wd := v_inp->>'weekday';
    v_day := (v_inp->>'first_day')::date;
    IF NOT (v_extra_days ? v_day::text) THEN
      v_extra_days := v_extra_days || jsonb_build_object(v_day::text, app._read_day_rows_opt(v_day, false));
    END IF;
    SELECT ps.from_day INTO v_span_from
      FROM app.period_span ps
     WHERE ps.period_id = v_period_id
       AND ps.from_day <= v_day
       AND (ps.to_day IS NULL OR ps.to_day >= v_day)
     ORDER BY ps.from_day DESC
     LIMIT 1;
    IF v_span_from IS NULL THEN
      SELECT ps.from_day INTO v_span_from
        FROM app.period_span ps
       WHERE ps.period_id = v_period_id
         AND ps.from_day <= v_day
       ORDER BY ps.from_day DESC
       LIMIT 1;
    END IF;
    v_span_from := COALESCE(v_span_from, v_day);
    v_wd_days := ARRAY(
      SELECT d::date
        FROM generate_series(v_span_from, v_day, interval '1 day') d
       WHERE app._weekday_name(d::date) = v_wd
    );
    v_eff_at := app._next_effective_at(v_eff_at, '{}'::jsonb, v_wd_days);

    v_extra := jsonb_build_object(
      'period_exists', EXISTS (SELECT 1 FROM app.period p WHERE p.id = v_period_id),
      'span_from', v_span_from::text,
      'all_day_changes', COALESCE((
        SELECT jsonb_agg(
          jsonb_build_object(
            'seq', dc.seq, 'press', dc.press_id, 'date', dc.day::text, 'child', dc.child_id,
            'aspect', dc.aspect, 'way', dc.way, 'value', dc.value_json,
            'who_said', dc.who_said, 'at', dc.effective_at,
            'press_action', p_dc.action,
            'undo_of', CASE WHEN p_dc.action = 'undo' THEN p_dc.input_ids->>'press' ELSE NULL END
          ) ORDER BY dc.effective_at, dc.seq
        )
        FROM app.day_change dc
        LEFT JOIN app.press p_dc ON p_dc.id = dc.press_id
        WHERE dc.day = ANY(v_wd_days)
      ), '[]'::jsonb),
      'all_arrivals', COALESCE((
        SELECT jsonb_agg(
          jsonb_build_object(
            'seq', ar.seq, 'press', ar.press_id, 'kind', ar.kind, 'child', ar.child_id,
            'date', ar.day::text, 'arrival_press', ar.arrival_press_id, 'at', ar.effective_at
          ) ORDER BY ar.effective_at, ar.seq
        )
        FROM app.arrival ar
        WHERE ar.day = ANY(v_wd_days)
      ), '[]'::jsonb),
      'all_run_days', COALESCE((
        SELECT jsonb_agg(
          jsonb_build_object(
            'seq', rd.seq, 'press', rd.press_id, 'date', rd.day::text, 'run', rd.run_id,
            'kind', rd.kind, 'van', rd.vehicle_id, 'way', rd.way, 'leaves', rd.leaves,
            'ends', rd.ends, 'at', rd.effective_at, 'undone', rd.undone
          ) ORDER BY rd.effective_at, rd.seq
        )
        FROM app.run_day rd
        WHERE rd.day = ANY(v_wd_days)
      ), '[]'::jsonb)
    );

  ELSIF v_action IN ('period_open', 'period_close', 'period_again') THEN
    v_extra := jsonb_build_object(
      'periods', app._periods_json(),
      'copy_runs', CASE
        WHEN v_action = 'period_open' AND NULLIF(v_inp->>'copy_runs_from', '') IS NOT NULL THEN
          COALESCE((
            SELECT jsonb_agg(
              jsonb_build_object(
                'period', ur.period_id, 'weekday', ur.weekday, 'run', ur.run_id, 'van', ur.vehicle_id,
                'way', ur.way, 'leaves', ur.leaves, 'ends', ur.ends, 'from', ur.from_day::text
              ) ORDER BY ur.from_day DESC, ur.seq DESC
            )
            FROM app.usual_run ur
            WHERE ur.period_id = (v_inp->>'copy_runs_from') AND ur.superseded_at IS NULL
          ), '[]'::jsonb)
        ELSE '[]'::jsonb
      END
    );

  ELSIF v_action = 'enrolment_set' THEN
    v_cid := app._resolve_alias(v_inp->>'child');
    v_day := (v_inp->>'from')::date;
    IF NOT (v_extra_days ? v_day::text) THEN
      v_extra_days := v_extra_days || jsonb_build_object(v_day::text, app._read_day_rows_opt(v_day, false));
    END IF;
    v_extra := jsonb_build_object(
      'enrolments', app._enrolments_json(),
      'aliases', app._alias_map(),
      'child_exists', EXISTS (SELECT 1 FROM app.child c WHERE c.id = ANY(app._child_ids(v_cid)) AND c.deleted_at IS NULL),
      'child_deleted', app._is_child_deleted(v_inp->>'child'),
      'enrolment_writer', (
        SELECT jsonb_build_object(
          'device', p.device_id,
          'line', COALESCE(p.line, true),
          'saw_gen', p.saw_gen,
          'saw_day', p.saw_day,
          'at', p.received_at,
          'day', COALESCE(p.meta->>'date', p.input_ids->>'from', p.input_ids->>'left'),
          'day_version', (p.answer->>'day')::bigint,
          'gen', p.write_gen
        )
          FROM app.press p
         WHERE p.result = 'done'
           AND NOT COALESCE((p.meta->>'noop')::boolean, false)
           AND p.action IN ('enrolment_set', 'enrolment_end')
           AND p.input_ids->>'enrolment' = (v_inp->>'enrolment')
           AND (p.action <> 'enrolment_set' OR NOT COALESCE((p.input_ids->>'preview')::boolean, false))
         ORDER BY p.received_at DESC, p.created_seq DESC
         LIMIT 1
      ),
      'enrolment_end_writer', (
        SELECT jsonb_build_object(
          'device', p.device_id,
          'line', COALESCE(p.line, true),
          'saw_gen', p.saw_gen,
          'saw_day', p.saw_day,
          'at', p.received_at,
          'day', COALESCE(p.meta->>'date', p.input_ids->>'left'),
          'day_version', (p.answer->>'day')::bigint,
          'gen', p.write_gen
        )
          FROM app.press p
         WHERE p.result = 'done'
           AND NOT COALESCE((p.meta->>'noop')::boolean, false)
           AND p.action = 'enrolment_end'
           AND p.input_ids->>'enrolment' = (v_inp->>'enrolment')
         ORDER BY p.received_at DESC, p.created_seq DESC
         LIMIT 1
      ),
      'child_rides', COALESCE((
        SELECT jsonb_agg(
          jsonb_build_object(
            'seq', ud.seq, 'period', ud.period_id, 'child', ud.child_id, 'weekday', ud.weekday,
            'way', ud.way, 'mode', ud.mode, 'run', ud.run_id, 'stop', ud.stop_id,
            'receive', app._format_receive(ud.receive_kind, ud.receive_person_id, ud.receive_source),
            'source', ud.source, 'at', ud.ride_at, 'please_look', ud.please_look,
            'from', ud.from_day::text, 'to', ud.to_day::text
          ) ORDER BY ud.seq
        )
        FROM app.usual_ride ud
        WHERE ud.child_id = ANY(app._child_ids(v_cid)) AND ud.superseded_at IS NULL
      ), '[]'::jsonb)
    );

  ELSIF v_action = 'enrolment_end' THEN
    v_day := (v_inp->>'left')::date;
    IF NOT (v_extra_days ? v_day::text) THEN
      v_extra_days := v_extra_days || jsonb_build_object(v_day::text, app._read_day_rows_opt(v_day, false));
    END IF;
    SELECT e.child_id INTO v_cid FROM app.enrolment e WHERE e.id = (v_inp->>'enrolment');
    v_extra := jsonb_build_object(
      'enrolments', app._enrolments_json(),
      'aliases', app._alias_map(),
      'child_deleted', (v_cid IS NOT NULL AND app._is_child_deleted(v_cid)),
      'enrolment_writer', (
        SELECT jsonb_build_object(
          'device', p.device_id,
          'line', COALESCE(p.line, true),
          'saw_gen', p.saw_gen,
          'saw_day', p.saw_day,
          'at', p.received_at,
          'day', COALESCE(p.meta->>'date', p.input_ids->>'from', p.input_ids->>'left'),
          'day_version', (p.answer->>'day')::bigint,
          'gen', p.write_gen
        )
          FROM app.press p
         WHERE p.result = 'done'
           AND NOT COALESCE((p.meta->>'noop')::boolean, false)
           AND p.action IN ('enrolment_set', 'enrolment_end')
           AND p.input_ids->>'enrolment' = (v_inp->>'enrolment')
           AND (p.action <> 'enrolment_set' OR NOT COALESCE((p.input_ids->>'preview')::boolean, false))
         ORDER BY p.received_at DESC, p.created_seq DESC
         LIMIT 1
      ),
      'enrolment_end_writer', (
        SELECT jsonb_build_object(
          'device', p.device_id,
          'line', COALESCE(p.line, true),
          'saw_gen', p.saw_gen,
          'saw_day', p.saw_day,
          'at', p.received_at,
          'day', COALESCE(p.meta->>'date', p.input_ids->>'left'),
          'day_version', (p.answer->>'day')::bigint,
          'gen', p.write_gen
        )
          FROM app.press p
         WHERE p.result = 'done'
           AND NOT COALESCE((p.meta->>'noop')::boolean, false)
           AND p.action = 'enrolment_end'
           AND p.input_ids->>'enrolment' = (v_inp->>'enrolment')
         ORDER BY p.received_at DESC, p.created_seq DESC
         LIMIT 1
      ),
      'child_rides', CASE WHEN v_cid IS NOT NULL THEN
        COALESCE((
          SELECT jsonb_agg(
            jsonb_build_object(
              'seq', ud.seq, 'period', ud.period_id, 'child', ud.child_id, 'weekday', ud.weekday,
              'way', ud.way, 'mode', ud.mode, 'run', ud.run_id, 'stop', ud.stop_id,
              'receive', app._format_receive(ud.receive_kind, ud.receive_person_id, ud.receive_source),
              'source', ud.source, 'at', ud.ride_at, 'please_look', ud.please_look,
              'from', ud.from_day::text, 'to', ud.to_day::text
            ) ORDER BY ud.seq
          )
          FROM app.usual_ride ud
          WHERE ud.child_id = ANY(app._child_ids(v_cid)) AND ud.superseded_at IS NULL
        ), '[]'::jsonb)
      ELSE '[]'::jsonb END
    );

  ELSIF v_action = 'run_set' THEN
    v_day := (v_inp->>'date')::date;
    IF (v_inp->>'kind') = 'usual' THEN
      v_period_id := v_inp->>'period';
      v_wd := v_inp->>'weekday';
    ELSE
      SELECT ps.period_id INTO v_period_id
        FROM app.period_span ps
       WHERE ps.from_day <= v_day AND (ps.to_day IS NULL OR ps.to_day >= v_day)
       LIMIT 1;
      v_wd := app._weekday_name(v_day);
    END IF;
    v_extra := jsonb_build_object(
      'run_days', COALESCE((
        SELECT jsonb_agg(
          jsonb_build_object(
            'seq', rd.seq, 'press', rd.press_id, 'date', rd.day::text, 'run', rd.run_id,
            'kind', rd.kind, 'van', rd.vehicle_id, 'way', rd.way, 'leaves', rd.leaves,
            'ends', rd.ends, 'at', rd.effective_at, 'undone', rd.undone,
            'device', p_rd.device_id, 'received_at', p_rd.received_at,
            'line', COALESCE(p_rd.line, true),
            'saw_gen', p_rd.saw_gen,
            'saw_day', p_rd.saw_day,
            'day', COALESCE(p_rd.meta->>'date', p_rd.input_ids->>'date'),
            'day_version', (p_rd.answer->>'day')::bigint,
            'gen', p_rd.write_gen
          ) ORDER BY rd.effective_at, rd.seq
        )
        FROM app.run_day rd
        LEFT JOIN app.press p_rd ON p_rd.id = rd.press_id
        WHERE rd.day = v_day AND rd.run_id = (v_inp->>'run')
      ), '[]'::jsonb),
      'usual_run_writer', (
        SELECT jsonb_build_object(
          'device', p.device_id,
          'line', COALESCE(p.line, true),
          'saw_gen', p.saw_gen,
          'saw_day', p.saw_day,
          'at', p.received_at,
          'day', COALESCE(p.meta->>'date', p.input_ids->>'date'),
          'day_version', (p.answer->>'day')::bigint,
          'gen', p.write_gen,
          'seq', p.created_seq
        )
          FROM app.press p
         WHERE p.result = 'done'
           AND NOT COALESCE((p.meta->>'noop')::boolean, false)
           AND (
             (p.action = 'run_set'
              AND p.input_ids->>'kind' = 'usual'
              AND p.input_ids->>'period' = v_period_id
              AND p.input_ids->>'weekday' = v_wd
              AND p.input_ids->>'run' = (v_inp->>'run'))
             OR
             (p.action = 'undo' AND EXISTS (
               SELECT 1 FROM app.press tp
                WHERE tp.id = p.input_ids->>'press'
                  AND tp.action = 'run_set'
                  AND tp.input_ids->>'kind' = 'usual'
                  AND tp.input_ids->>'period' = v_period_id
                  AND tp.input_ids->>'weekday' = v_wd
                  AND tp.input_ids->>'run' = (v_inp->>'run')
             ))
           )
         ORDER BY p.received_at DESC, p.created_seq DESC
         LIMIT 1
      ),
      'usual_runs', COALESCE((
        SELECT jsonb_agg(
          jsonb_build_object(
            'seq', ur.seq, 'period', ur.period_id, 'weekday', ur.weekday, 'run', ur.run_id,
            'van', ur.vehicle_id, 'way', ur.way, 'leaves', ur.leaves, 'ends', ur.ends,
            'from', ur.from_day::text, 'to', ur.to_day::text,
            'device', p_ur.device_id, 'received_at', p_ur.received_at
          ) ORDER BY ur.seq
        )
        FROM app.usual_run ur
        LEFT JOIN app.press p_ur ON p_ur.id = ur.press_id
        WHERE ur.superseded_at IS NULL
          AND ur.period_id = v_period_id
          AND ur.weekday = v_wd
          AND ur.run_id = (v_inp->>'run')
      ), '[]'::jsonb)
    );

  ELSIF v_action = 'day_closed' THEN
    v_day := (v_inp->>'date')::date;
    v_extra := jsonb_build_object(
      'day_closed_writer', (
        SELECT jsonb_build_object(
          'device', p.device_id,
          'line', COALESCE(p.line, true),
          'saw_gen', p.saw_gen,
          'saw_day', p.saw_day,
          'at', p.received_at,
          'day', COALESCE(p.meta->>'date', p.input_ids->>'date'),
          'day_version', (p.answer->>'day')::bigint,
          'gen', p.write_gen
        )
          FROM app.press p
         WHERE p.result = 'done'
           AND NOT COALESCE((p.meta->>'noop')::boolean, false)
           AND p.action = 'day_closed'
           AND p.input_ids->>'date' = v_day::text
           AND NOT EXISTS (
             SELECT 1 FROM app.press up
              WHERE up.action = 'undo' AND up.result = 'done' AND up.input_ids->>'press' = p.id
           )
         ORDER BY p.received_at DESC, p.created_seq DESC
         LIMIT 1
      )
    );

  ELSIF v_load_action = 'undo' THEN
    v_target_id := v_load_inp->>'press';
    SELECT p.* INTO v_target FROM app.press p WHERE p.id = v_target_id;
    IF NOT FOUND THEN
      v_extra := jsonb_build_object('target', NULL);
    ELSE
      v_t_date := COALESCE(v_target.meta->>'date', v_target.input_ids->>'date');
      IF v_t_date IS NOT NULL AND NOT (v_extra_days ? v_t_date) THEN
        v_extra_days := v_extra_days || jsonb_build_object(v_t_date, app._read_day_rows_opt(v_t_date::date, false));
      END IF;
      v_t_dates := v_target.meta->'dates';
      IF v_t_dates IS NOT NULL AND jsonb_typeof(v_t_dates) = 'array' THEN
        FOR v_d IN SELECT (x)::date FROM jsonb_array_elements_text(v_t_dates) x ORDER BY 1 LOOP
          IF NOT (v_extra_days ? v_d::text) THEN
            v_extra_days := v_extra_days || jsonb_build_object(v_d::text, app._read_day_rows_opt(v_d, false));
          END IF;
        END LOOP;
      END IF;
      v_extra := jsonb_build_object(
        'target', jsonb_build_object(
          'press', v_target.id,
          'action', v_target.action,
          'input', v_target.input_ids,
          'was', v_target.was_val,
          'effective_at', v_target.effective_at,
          'received_at', v_target.received_at,
          'result', v_target.result,
          'answer', v_target.answer,
          'meta', v_target.meta
        ),
        'already_undone', EXISTS (
          SELECT 1 FROM app.press up
           WHERE up.action = 'undo' AND up.result = 'done' AND up.input_ids->>'press' = v_target_id
        ),
        'later_day_closed', (
          v_target.action = 'day_closed'
          AND EXISTS (
            SELECT 1 FROM app.press p2
             WHERE p2.action = 'day_closed'
               AND p2.result = 'done'
               AND NOT COALESCE((p2.meta->>'noop')::boolean, false)
               AND p2.input_ids->>'date' = v_t_date
               AND p2.id <> v_target_id
               AND (p2.effective_at, p2.created_seq) >= (v_target.effective_at, v_target.created_seq)
               AND NOT EXISTS (
                 SELECT 1 FROM app.press up2
                  WHERE up2.action = 'undo' AND up2.result = 'done' AND up2.input_ids->>'press' = p2.id
               )
          )
        ),
        'current_usual_runs_for_target', COALESCE((
          SELECT jsonb_agg(
            jsonb_build_object(
              'seq', ur.seq, 'period', ur.period_id, 'weekday', ur.weekday, 'run', ur.run_id,
              'van', ur.vehicle_id, 'way', ur.way, 'leaves', ur.leaves, 'ends', ur.ends,
              'from', ur.from_day::text, 'to', ur.to_day::text, 'press_id', ur.press_id
            ) ORDER BY ur.seq
          )
          FROM app.usual_run ur
          WHERE ur.superseded_at IS NULL
            AND v_target.action = 'run_set'
            AND ur.period_id = (v_target.meta->>'period')
            AND ur.weekday = (v_target.meta->>'weekday')
            AND ur.run_id = (v_target.meta->>'run')
        ), '[]'::jsonb),
        'current_usual_rides_for_target', COALESCE((
          SELECT jsonb_agg(
            jsonb_build_object(
              'seq', ud.seq, 'period', ud.period_id, 'child', ud.child_id, 'weekday', ud.weekday,
              'way', ud.way, 'mode', ud.mode, 'run', ud.run_id, 'stop', ud.stop_id,
              'receive', app._format_receive(ud.receive_kind, ud.receive_person_id, ud.receive_source),
              'source', ud.source, 'at', ud.ride_at, 'please_look', ud.please_look,
              'from', ud.from_day::text, 'to', ud.to_day::text,
              'press_id', ud.press_id
            ) ORDER BY ud.seq
          )
          FROM app.usual_ride ud
          WHERE ud.superseded_at IS NULL AND ud.period_id = COALESCE(
            NULLIF(v_target.meta->>'period', ''),
            (
              SELECT ps.period_id FROM app.period_span ps
               WHERE ps.from_day <= COALESCE(v_t_date::date, CURRENT_DATE)
                 AND (ps.to_day IS NULL OR ps.to_day >= COALESCE(v_t_date::date, CURRENT_DATE))
               LIMIT 1
            )
          )
        ), '[]'::jsonb),
        'target_issues', COALESCE((
          SELECT jsonb_agg(
            jsonb_build_object(
              'issue', li.id,
              'date', li.day::text,
              'has_known', EXISTS (
                SELECT 1 FROM app.driver_known dk
                 WHERE dk.issue_id = li.id
                   AND NOT EXISTS (
                     SELECT 1 FROM app.press up
                      WHERE up.action = 'undo' AND up.result = 'done' AND up.input_ids->>'press' = dk.press_id
                   )
              ),
              'has_other_given', EXISTS (
                SELECT 1 FROM app.press gp
                 WHERE gp.action = 'list_given'
                   AND gp.result = 'done'
                   AND gp.id <> v_target.id
                   AND (
                     (gp.meta->'given_issues') @> jsonb_build_array(li.id)
                     OR (gp.input_ids->'issues') @> jsonb_build_array(li.id)
                   )
                   AND NOT EXISTS (
                     SELECT 1 FROM app.press up
                      WHERE up.action = 'undo' AND up.result = 'done' AND up.input_ids->>'press' = gp.id
                   )
              )
            )
          )
          FROM app.list_issue li
          WHERE li.id = (v_target.meta->>'created_issue')
             OR li.id = (v_target.meta->>'issue')
             OR li.id IN (SELECT jsonb_array_elements_text(COALESCE(v_target.meta->'given_issues', '[]'::jsonb)))
        ), '[]'::jsonb)
      );
    END IF;

  ELSIF v_action = 'day_freeze' THEN
    v_day := (v_inp->>'date')::date;
    v_eff_at := app._next_effective_at(v_eff_at, '{}'::jsonb, ARRAY[v_day]);
    v_extra := jsonb_build_object(
      'latest_record', (
        SELECT jsonb_build_object(
          'version', dr.version,
          'day_version', dr.day_version,
          'rules_version', dr.rules_version
        )
        FROM app.day_record dr
        WHERE dr.day = v_day
        ORDER BY dr.version DESC
        LIMIT 1
      )
    );

  ELSIF v_action = 'child_new' THEN
    v_day := (v_received_at AT TIME ZONE 'Asia/Seoul')::date;
    IF NOT (v_extra_days ? v_day::text) THEN
      v_extra_days := v_extra_days || jsonb_build_object(v_day::text, app._read_day_rows_opt(v_day, false));
    END IF;
    v_cid := app._resolve_alias(v_inp->>'child');
    v_extra := jsonb_build_object(
      'child_exists', EXISTS (SELECT 1 FROM app.child c WHERE c.id = v_cid),
      'child_deleted', app._is_child_deleted(v_inp->>'child'),
      'aliases', app._alias_map(),
      'today', v_day::text
    );

  ELSIF v_load_action = 'child_tell' THEN
    v_day := (v_received_at AT TIME ZONE 'Asia/Seoul')::date;
    IF NOT (v_extra_days ? v_day::text) THEN
      v_extra_days := v_extra_days || jsonb_build_object(v_day::text, app._read_day_rows_opt(v_day, false));
    END IF;
    v_cid := app._resolve_alias(v_load_inp->>'child');
    v_extra := jsonb_build_object(
      'child_resolved', v_cid,
      'child_exists', EXISTS (SELECT 1 FROM app.child c WHERE c.id = v_cid AND c.deleted_at IS NULL),
      'child_deleted', app._is_child_deleted(v_load_inp->>'child'),
      'child_tell', (SELECT c.tell FROM app.child c WHERE c.id = v_cid),
      'child_tell_writer', (
        SELECT jsonb_build_object(
          'device', p.device_id,
          'line', COALESCE(p.line, true),
          'saw_gen', p.saw_gen,
          'saw_day', p.saw_day,
          'at', p.received_at,
          'day', p.meta->>'date',
          'day_version', (p.answer->>'day')::bigint,
          'gen', p.write_gen
        )
          FROM app.press p
         WHERE p.result = 'done'
           AND NOT COALESCE((p.meta->>'noop')::boolean, false)
           AND (
             (p.action = 'child_tell' AND app._resolve_alias(p.meta->>'child') = v_cid)
             OR (
               p.action = 'choice_set'
               AND p.input_ids->>'aspect' = 'tell'
               AND p.input_ids->>'pick' = 'mine'
               AND app._resolve_alias(p.meta->>'child') = v_cid
             )
           )
         ORDER BY p.received_at DESC, p.created_seq DESC
         LIMIT 1
      ),
      'today', v_day::text
    );

  ELSIF v_action = 'person_new' THEN
    v_day := (v_received_at AT TIME ZONE 'Asia/Seoul')::date;
    IF NOT (v_extra_days ? v_day::text) THEN
      v_extra_days := v_extra_days || jsonb_build_object(v_day::text, app._read_day_rows_opt(v_day, false));
    END IF;
    v_cid := app._resolve_alias(NULLIF(v_inp->>'child', ''));
    v_extra := jsonb_build_object(
      'guardian_exists', EXISTS (SELECT 1 FROM app.guardian g WHERE g.id = (v_inp->>'person')),
      'child_resolved', v_cid,
      'child_exists', v_cid IS NOT NULL AND EXISTS (SELECT 1 FROM app.child c WHERE c.id = ANY(app._child_ids(v_cid))),
      'child_deleted', (NULLIF(v_inp->>'child', '') IS NOT NULL AND app._is_child_deleted(NULLIF(v_inp->>'child', ''))),
      'link_exists', v_cid IS NOT NULL AND EXISTS (
        SELECT 1 FROM app.child_guardian cg WHERE cg.child_id = ANY(app._child_ids(v_cid)) AND cg.person_id = (v_inp->>'person')
      ),
      'today', v_day::text
    );

  ELSIF v_action = 'person_set' THEN
    v_day := (v_received_at AT TIME ZONE 'Asia/Seoul')::date;
    IF NOT (v_extra_days ? v_day::text) THEN
      v_extra_days := v_extra_days || jsonb_build_object(v_day::text, app._read_day_rows_opt(v_day, false));
    END IF;
    v_cid := app._resolve_alias(NULLIF(v_inp->>'child', ''));
    v_extra := jsonb_build_object(
      'guardian_exists', EXISTS (SELECT 1 FROM app.guardian g WHERE g.id = (v_inp->>'person')),
      'guardian', (
        SELECT jsonb_build_object('label', g.label, 'phone', g.phone)
          FROM app.guardian g WHERE g.id = (v_inp->>'person')
      ),
      'guardian_writer', (
        SELECT jsonb_build_object(
          'device', p.device_id,
          'line', COALESCE(p.line, true),
          'saw_gen', p.saw_gen,
          'saw_day', p.saw_day,
          'at', p.received_at,
          'day', p.meta->>'date',
          'day_version', (p.answer->>'day')::bigint,
          'gen', p.write_gen
        )
          FROM app.press p
         WHERE p.result = 'done'
           AND NOT COALESCE((p.meta->>'noop')::boolean, false)
           AND p.action IN ('person_new', 'person_set')
           AND p.input_ids->>'person' = (v_inp->>'person')
           AND COALESCE((p.meta->>'g_wrote')::boolean, true)
         ORDER BY p.received_at DESC, p.created_seq DESC
         LIMIT 1
      ),
      'child_resolved', v_cid,
      'child_deleted', (NULLIF(v_inp->>'child', '') IS NOT NULL AND app._is_child_deleted(NULLIF(v_inp->>'child', ''))),
      'link_exists', v_cid IS NOT NULL AND EXISTS (
        SELECT 1 FROM app.child_guardian cg WHERE cg.child_id = ANY(app._child_ids(v_cid)) AND cg.person_id = (v_inp->>'person')
      ),
      'link', CASE WHEN v_cid IS NOT NULL THEN (
        SELECT jsonb_build_object('relation', cg.relation, 'is_contact', cg.is_contact, 'may_call', cg.may_call)
          FROM app.child_guardian cg
         WHERE cg.child_id = ANY(app._child_ids(v_cid)) AND cg.person_id = (v_inp->>'person')
         LIMIT 1
      ) ELSE NULL END,
      'link_writer', CASE WHEN v_cid IS NOT NULL THEN (
        SELECT jsonb_build_object(
          'device', p.device_id,
          'line', COALESCE(p.line, true),
          'saw_gen', p.saw_gen,
          'saw_day', p.saw_day,
          'at', p.received_at,
          'day', p.meta->>'date',
          'day_version', (p.answer->>'day')::bigint,
          'gen', p.write_gen
        )
          FROM app.press p
         WHERE p.result = 'done'
           AND NOT COALESCE((p.meta->>'noop')::boolean, false)
           AND p.action IN ('person_new', 'person_set')
           AND p.input_ids->>'person' = (v_inp->>'person')
           AND COALESCE(p.meta->>'child', p.input_ids->>'child') = ANY(app._child_ids(v_cid))
           AND COALESCE((p.meta->>'lk_wrote')::boolean, true)
         ORDER BY p.received_at DESC, p.created_seq DESC
         LIMIT 1
      ) ELSE NULL END,
      'today', v_day::text
    );

  ELSIF v_action = 'place_new' THEN
    v_day := (v_received_at AT TIME ZONE 'Asia/Seoul')::date;
    IF NOT (v_extra_days ? v_day::text) THEN
      v_extra_days := v_extra_days || jsonb_build_object(v_day::text, app._read_day_rows_opt(v_day, false));
    END IF;
    v_extra := jsonb_build_object(
      'place_exists', EXISTS (SELECT 1 FROM app.place pl WHERE pl.id = (v_inp->>'place')),
      'today', v_day::text
    );

  ELSIF v_action = 'short_name_set' THEN
    v_day := (v_received_at AT TIME ZONE 'Asia/Seoul')::date;
    IF NOT (v_extra_days ? v_day::text) THEN
      v_extra_days := v_extra_days || jsonb_build_object(v_day::text, app._read_day_rows_opt(v_day, false));
    END IF;
    v_cid := app._resolve_alias(v_inp->>'child');
    v_extra := jsonb_build_object(
      'child_resolved', v_cid,
      'child_deleted', app._is_child_deleted(v_inp->>'child'),
      'child_exists', EXISTS (SELECT 1 FROM app.child c WHERE c.id = ANY(app._child_ids(v_cid))),
      'short_name', (
        SELECT jsonb_build_object('word', sn.word, 'child', app._resolve_alias(sn.child_id))
          FROM app.short_name sn WHERE sn.id = (v_inp->>'short_name')
      ),
      'short_name_writer', (
        SELECT jsonb_build_object(
          'device', p.device_id,
          'line', COALESCE(p.line, true),
          'saw_gen', p.saw_gen,
          'saw_day', p.saw_day,
          'at', p.received_at,
          'day', p.meta->>'date',
          'day_version', (p.answer->>'day')::bigint,
          'gen', p.write_gen
        )
          FROM app.press p
         WHERE p.result = 'done'
           AND NOT COALESCE((p.meta->>'noop')::boolean, false)
           AND p.action = 'short_name_set'
           AND p.input_ids->>'short_name' = (v_inp->>'short_name')
         ORDER BY p.received_at DESC, p.created_seq DESC
         LIMIT 1
      ),
      'today', v_day::text
    );

  ELSIF v_action = 'same_child' THEN
    v_extra := jsonb_build_object(
      'aliases', app._alias_map(),
      'keep_resolved', app._resolve_alias(v_inp->>'keep'),
      'merge_raw', v_inp->>'merge',
      'keep_exists', EXISTS (SELECT 1 FROM app.child c WHERE c.id = app._resolve_alias(v_inp->>'keep')),
      'merge_exists', EXISTS (SELECT 1 FROM app.child c WHERE c.id = (v_inp->>'merge')),
      'keep_deleted', app._is_child_deleted(v_inp->>'keep'),
      'merge_deleted', app._is_child_deleted(v_inp->>'merge'),
      'keep_has_enrolment', EXISTS (
        SELECT 1 FROM app.enrolment e
         WHERE app._resolve_alias(e.child_id) IN (app._resolve_alias(v_inp->>'keep'), app._resolve_alias(v_inp->>'merge'))
      )
    );

  ELSIF v_action IN ('device_ok', 'device_off') THEN
    v_extra := jsonb_build_object(
      'device_exists', EXISTS (SELECT 1 FROM app.device d WHERE d.id = (v_inp->>'device')),
      'device_state', (SELECT d.state FROM app.device d WHERE d.id = (v_inp->>'device'))
    );

  ELSIF v_action = 'child_delete' THEN
    v_cid := app._resolve_alias(v_inp->>'child');
    v_extra := jsonb_build_object(
      'child_resolved', v_cid,
      'child_ids', to_jsonb(app._child_ids(v_inp->>'child')),
      'child_exists', EXISTS (SELECT 1 FROM app.child c WHERE c.id = ANY(app._child_ids(v_cid)) AND c.deleted_at IS NULL),
      'child_deleted', app._is_child_deleted(v_inp->>'child'),
      'has_host_word', EXISTS (
        SELECT 1 FROM app.host_word hw
         WHERE hw.action = 'child_delete'
           AND hw.target = ANY(app._child_ids(v_inp->>'child'))
           AND hw.used_at IS NULL
      )
    );

  ELSIF v_action IN ('stop', 'go_on') THEN
    v_extra := jsonb_build_object('stop', app._current_stop());
  END IF;

  IF v_choice_extra <> '{}'::jsonb THEN
    v_extra := v_extra || v_choice_extra;
  END IF;

  RETURN jsonb_build_object(
    'status', 'new',
    'person_id', v_auth.person_id,
    'role', v_auth.role,
    'device', p_session->>'device',
    'received_at', v_received_at,
    'effective_at', v_eff_at,
    'came_late', v_came_late,
    'days', v_extra_days,
    'extra', v_extra
  );
END $$;

CREATE OR REPLACE FUNCTION api.commit(p_session jsonb, p_press jsonb, p_rows jsonb)
RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, app, api AS $$
DECLARE
  v_auth record;
  v_action text;
  v_allowed text[];
  v_key text;
  v_existing jsonb;
  v_pid text;
  v_dev_id text;
  v_received_at timestamptz;
  v_pressed_at timestamptz;
  v_clock_off int;
  v_eff_at timestamptz;
  v_came_late boolean;
  v_inp_clean jsonb;
  v_inp_priv jsonb;
  v_salt bytea;
  v_hash bytea;
  v_answer jsonb;
  v_answer_stored jsonb;
  v_meta jsonb;
  v_result text;
  v_item jsonb;
  v_d date;
  v_new_ver bigint;
  v_last_ver bigint := NULL;
  v_dr_ver int;
  v_prev_dr record;
  v_copy_from text;
  v_new_pid text;
  v_from_d date;
  v_login_row record;
  v_wait_cnt int;
  v_new_dev_id text;
  v_new_dev_num bigint;
  v_stop_now jsonb;
  v_by_person text;
  v_new_gen bigint;
  v_keep_root text;
  v_merge_raw text;
  v_del_target text;
  v_del_cids text[];
  v_target_dev text;
BEGIN
  v_action := p_press->>'action';

  -- Host-only acts go through api.commit with a host session that studio_app can never have.
  IF v_action IN ('host_login_add', 'host_word', 'host_device_approve', 'host_stop', 'host_go_on', 'host_restore_begins', 'host_freeze_schema') THEN
    IF NOT COALESCE((p_session->>'host')::boolean, false) OR NOT app._is_host_session() THEN
      RAISE EXCEPTION 'role_denied' USING ERRCODE = 'P0404';
    END IF;
    PERFORM pg_advisory_xact_lock(727001);
    v_received_at := app._db_now();

    IF v_action = 'host_freeze_schema' THEN
      DECLARE
        v_mig_name text := COALESCE(NULLIF(p_rows->>'name', ''), '002_van.sql');
        v_sha text := NULLIF(p_rows->>'sha256', '');
        v_prev_sha text;
      BEGIN
        IF v_sha IS NULL THEN
          RAISE EXCEPTION 'invalid_input' USING ERRCODE = '22023';
        END IF;
        SELECT am.sha256 INTO v_prev_sha FROM app.applied_migration am WHERE am.name = v_mig_name;
        IF v_prev_sha IS NOT NULL AND v_prev_sha <> v_sha THEN
          RAISE EXCEPTION 'schema_frozen_mismatch' USING ERRCODE = 'P0409';
        END IF;
        INSERT INTO app.applied_migration(name, sha256, frozen_at)
        VALUES (v_mig_name, v_sha, v_received_at)
        ON CONFLICT (name) DO UPDATE
          SET sha256 = COALESCE(app.applied_migration.sha256, EXCLUDED.sha256),
              frozen_at = COALESCE(app.applied_migration.frozen_at, EXCLUDED.frozen_at);
        RETURN jsonb_build_object('status', 'ok', 'name', v_mig_name, 'sha256', v_sha, 'frozen_at', v_received_at);
      END;

    ELSIF v_action = 'host_login_add' THEN
      INSERT INTO app.person(id) VALUES (p_rows->>'person') ON CONFLICT (id) DO NOTHING;
      IF NULLIF(p_rows->>'label', '') IS NOT NULL THEN
        INSERT INTO app.person_profile(person_id, label)
        VALUES (p_rows->>'person', p_rows->>'label')
        ON CONFLICT (person_id) DO UPDATE SET label = EXCLUDED.label;
      END IF;
      IF NULLIF(p_rows->>'role', '') IS NOT NULL THEN
        INSERT INTO app.role_grant(person_id, role)
        VALUES (p_rows->>'person', p_rows->>'role')
        ON CONFLICT (person_id, role) DO UPDATE SET revoked_at = NULL;
      END IF;
      INSERT INTO app.login(login, person_id, kind)
      VALUES (p_rows->>'login', p_rows->>'person', COALESCE(NULLIF(p_rows->>'kind', ''), 'tailscale'))
      ON CONFLICT (login) DO UPDATE SET person_id = EXCLUDED.person_id
      RETURNING id INTO v_new_gen;
      RETURN jsonb_build_object('status', 'ok', 'login_id', v_new_gen, 'person', p_rows->>'person', 'role', p_rows->>'role');

    ELSIF v_action = 'host_word' THEN
      IF COALESCE(p_rows->>'action', '') = 'child_delete' AND NOT app._deletion_open() THEN
        RAISE EXCEPTION 'not_open' USING ERRCODE = 'P0404';
      END IF;
      INSERT INTO app.host_word(action, target, given_at, used_at)
      VALUES (p_rows->>'action', p_rows->>'target', v_received_at, NULL)
      ON CONFLICT (action, target) DO UPDATE SET given_at = EXCLUDED.given_at, used_at = NULL;
      RETURN jsonb_build_object('status', 'ok', 'action', p_rows->>'action', 'target', p_rows->>'target');

    ELSIF v_action = 'host_device_approve' THEN
      IF p_rows ? 'dev_num' AND p_rows->>'dev_num' IS NOT NULL THEN
        SELECT d.id, d.dev_num, d.kind, d.state INTO v_login_row
          FROM app.device d WHERE d.dev_num = (p_rows->>'dev_num')::bigint;
      ELSE
        SELECT d.id, d.dev_num, d.kind, d.state INTO v_login_row
          FROM app.device d WHERE d.id = (p_rows->>'device');
      END IF;
      IF NOT FOUND THEN
        RETURN jsonb_build_object('status', 'not_found');
      END IF;
      IF v_login_row.state = 'cut_off' THEN
        RETURN jsonb_build_object('status', 'cut_off', 'device', v_login_row.id, 'device_num', v_login_row.dev_num);
      END IF;
      UPDATE app.device
         SET state = 'approved',
             last_seen = v_received_at,
             session_expires_at = v_received_at + app._session_ttl(v_login_row.kind)
       WHERE id = v_login_row.id;
      INSERT INTO app.device_session(device_id, opened_at, last_seen, expires_at, ended_at)
      VALUES (v_login_row.id, v_received_at, v_received_at, v_received_at + app._session_ttl(v_login_row.kind), NULL)
      ON CONFLICT (device_id) DO UPDATE
        SET opened_at = EXCLUDED.opened_at,
            last_seen = EXCLUDED.last_seen,
            expires_at = EXCLUDED.expires_at,
            ended_at = NULL;
      DECLARE
        v_host_pid text := 'host_device_approve_' || replace(gen_random_uuid()::text, '-', '');
      BEGIN
        INSERT INTO app.press(
          id, action, person_id, device_id, input_ids, was_val,
          pressed_at, clock_off, effective_at, received_at, came_late,
          result, answer, meta, line, saw_gen, saw_day, write_gen
        ) VALUES (
          v_host_pid, 'host_device_approve', NULL, NULL,
          jsonb_build_object('device', v_login_row.id), NULL,
          v_received_at, 0, v_received_at, v_received_at, false,
          'done', jsonb_build_object('status', 'approved', 'device', v_login_row.id), '{}'::jsonb,
          true, NULL, NULL, (SELECT COALESCE(max(id), 1) FROM app.generation)
        );
        INSERT INTO app.must_not_undo_log(press_id, kind, payload, recorded_at)
        VALUES (
          v_host_pid,
          'device_ok',
          jsonb_build_object('device', v_login_row.id, 'at', v_received_at),
          v_received_at
        );
      END;
      RETURN jsonb_build_object('status', 'approved', 'device', v_login_row.id, 'device_num', v_login_row.dev_num);

    ELSIF v_action = 'host_stop' THEN
      SELECT rg.person_id INTO v_by_person FROM app.role_grant rg WHERE rg.role = 'keeper' AND rg.revoked_at IS NULL LIMIT 1;
      IF v_by_person IS NULL THEN
        SELECT p.id INTO v_by_person FROM app.person p ORDER BY p.id LIMIT 1;
      END IF;
      DECLARE
        v_host_pid text := 'host_stop_' || replace(gen_random_uuid()::text, '-', '');
        v_lvl text := COALESCE(NULLIF(p_rows->>'level', ''), 'all');
        v_rsn text := COALESCE(NULLIF(p_rows->>'reason', ''), 'incident');
      BEGIN
        INSERT INTO app.press(
          id, action, person_id, device_id, input_ids, was_val,
          pressed_at, clock_off, effective_at, received_at, came_late,
          result, answer, meta, line, saw_gen, saw_day, write_gen
        ) VALUES (
          v_host_pid, 'host_stop', NULL, NULL,
          jsonb_build_object('level', v_lvl, 'reason', v_rsn), NULL,
          v_received_at, 0, v_received_at, v_received_at, false,
          'done', jsonb_build_object('status', 'stopped'), '{}'::jsonb,
          true, NULL, NULL, (SELECT COALESCE(max(id), 1) FROM app.generation)
        );
        INSERT INTO app.stop(active, level, reason, since_at, by_person_id, press_id)
        VALUES (true, v_lvl, v_rsn, v_received_at, v_by_person, v_host_pid);
        INSERT INTO app.must_not_undo_log(press_id, kind, payload, recorded_at)
        VALUES (
          v_host_pid,
          'stop',
          jsonb_build_object('level', v_lvl, 'reason', v_rsn, 'at', v_received_at),
          v_received_at
        );
      END;
      RETURN jsonb_build_object('status', 'stopped');

    ELSIF v_action = 'host_go_on' THEN
      SELECT rg.person_id INTO v_by_person FROM app.role_grant rg WHERE rg.role = 'keeper' AND rg.revoked_at IS NULL LIMIT 1;
      IF v_by_person IS NULL THEN
        SELECT p.id INTO v_by_person FROM app.person p ORDER BY p.id LIMIT 1;
      END IF;
      DECLARE
        v_host_pid text := 'host_go_on_' || replace(gen_random_uuid()::text, '-', '');
        v_lvl text := COALESCE(NULLIF(p_rows->>'level', ''), 'all');
        v_rsn text := COALESCE(NULLIF(p_rows->>'reason', ''), 'incident');
      BEGIN
        INSERT INTO app.press(
          id, action, person_id, device_id, input_ids, was_val,
          pressed_at, clock_off, effective_at, received_at, came_late,
          result, answer, meta, line, saw_gen, saw_day, write_gen
        ) VALUES (
          v_host_pid, 'host_go_on', NULL, NULL,
          jsonb_build_object('level', v_lvl, 'reason', v_rsn), NULL,
          v_received_at, 0, v_received_at, v_received_at, false,
          'done', jsonb_build_object('status', 'running'), '{}'::jsonb,
          true, NULL, NULL, (SELECT COALESCE(max(id), 1) FROM app.generation)
        );
        INSERT INTO app.stop(active, level, reason, since_at, by_person_id, press_id)
        VALUES (false, v_lvl, v_rsn, v_received_at, v_by_person, v_host_pid);
        INSERT INTO app.must_not_undo_log(press_id, kind, payload, recorded_at)
        VALUES (
          v_host_pid,
          'go_on',
          jsonb_build_object('level', v_lvl, 'reason', v_rsn, 'at', v_received_at),
          v_received_at
        );
      END;
      RETURN jsonb_build_object('status', 'running');

    ELSIF v_action = 'host_restore_begins' THEN
      -- 1. New generation number.
      SELECT COALESCE(max(id), 0) + 1 INTO v_new_gen FROM app.generation;
      INSERT INTO app.generation(id, started_at) VALUES (v_new_gen, v_received_at);

      -- 2. All sessions void, all devices wait (cut-off ones stay cut off).
      UPDATE app.device_session
         SET ended_at = COALESCE(ended_at, v_received_at);
      UPDATE app.device
         SET session_expires_at = NULL,
             state = CASE WHEN state = 'cut_off' THEN 'cut_off' ELSE 'waiting' END;

      -- 3. Apply outside must-not-undo list: cut-offs, deletions (including unknown numbers!), stops.
      IF p_rows ? 'cut_offs' THEN
        FOR v_item IN SELECT jsonb_array_elements(p_rows->'cut_offs') LOOP
          UPDATE app.device SET state = 'cut_off', session_expires_at = NULL WHERE id = (v_item #>> '{}');
          UPDATE app.device_session SET ended_at = COALESCE(ended_at, v_received_at) WHERE device_id = (v_item #>> '{}');
        END LOOP;
      END IF;
      IF p_rows ? 'deletions' AND app._deletion_open() THEN
        FOR v_item IN SELECT jsonb_array_elements(p_rows->'deletions') LOOP
          v_del_target := NULLIF(v_item #>> '{}', '');
          IF v_del_target IS NOT NULL THEN
            INSERT INTO app.child(id, label, tell, birth_year, preschool, provisional, deleted_at)
            VALUES (v_del_target, '', NULL, NULL, false, false, v_received_at)
            ON CONFLICT (id) DO UPDATE
              SET deleted_at = COALESCE(app.child.deleted_at, EXCLUDED.deleted_at);
            PERFORM app._delete_child_data(v_del_target, v_received_at);
          END IF;
        END LOOP;
      END IF;
      IF p_rows ? 'stop' AND jsonb_typeof(p_rows->'stop') = 'object' THEN
        SELECT rg.person_id INTO v_by_person FROM app.role_grant rg WHERE rg.role = 'keeper' AND rg.revoked_at IS NULL LIMIT 1;
        IF v_by_person IS NULL THEN
          SELECT p.id INTO v_by_person FROM app.person p ORDER BY p.id LIMIT 1;
        END IF;
        IF v_by_person IS NOT NULL THEN
          INSERT INTO app.stop(active, level, reason, since_at, by_person_id, press_id)
          VALUES (
            COALESCE((p_rows->'stop'->>'active')::boolean, true),
            COALESCE(NULLIF(p_rows->'stop'->>'level', ''), 'all'),
            COALESCE(NULLIF(p_rows->'stop'->>'reason', ''), 'incident'),
            v_received_at,
            v_by_person,
            NULL
          );
        END IF;
      END IF;

      RETURN jsonb_build_object(
        'status', 'ok',
        'gen', v_new_gen,
        'generation', v_new_gen,
        'now', v_received_at,
        'stop', app._current_stop()
      );
    END IF;
  END IF;

  -- Mark must_not_undo_log entries synced after post-commit fsync (R23; sets synced_at ONLY).
  IF v_action = 'must_not_undo_mark_synced' THEN
    IF COALESCE((p_session->>'host')::boolean, false) THEN
      IF NOT app._is_host_session() THEN
        RAISE EXCEPTION 'role_denied' USING ERRCODE = 'P0404';
      END IF;
    ELSIF NOT COALESCE((p_session->>'sync')::boolean, false) THEN
      RAISE EXCEPTION 'role_denied' USING ERRCODE = 'P0404';
    END IF;
    v_received_at := app._db_now();
    DECLARE
      v_marked int := 0;
    BEGIN
      IF p_rows ? 'seqs' AND jsonb_typeof(p_rows->'seqs') = 'array' THEN
        UPDATE app.must_not_undo_log m
           SET synced_at = COALESCE(m.synced_at, v_received_at)
         WHERE m.seq IN (SELECT (x #>> '{}')::bigint FROM jsonb_array_elements(p_rows->'seqs') AS x)
           AND m.synced_at IS NULL;
        GET DIAGNOSTICS v_marked = ROW_COUNT;
      END IF;
      RETURN jsonb_build_object('status', 'ok', 'marked', v_marked);
    END;
  END IF;

  -- Reopen an ended session for an approved device with its own login (POST /api/session).
  IF v_action = 'session_open' THEN
    IF NOT COALESCE((p_session->>'reopen')::boolean, false) THEN
      RAISE EXCEPTION 'role_denied' USING ERRCODE = 'P0404';
    END IF;
    PERFORM pg_advisory_xact_lock(727001);
    v_received_at := app._db_now();
    SELECT l.id, l.person_id INTO v_login_row
      FROM app.login l
     WHERE l.login = NULLIF(p_session->>'login', '');
    IF NOT FOUND THEN
      RETURN jsonb_build_object('ok', false, 'reason', 'unknown_login');
    END IF;
    DECLARE
      v_ch_hex text := NULLIF(p_session->>'cookie_hash', '');
      v_dr record;
      v_exp timestamptz;
      v_r text;
    BEGIN
      IF v_ch_hex IS NULL THEN
        RETURN jsonb_build_object('ok', false, 'reason', 'no_cookie');
      END IF;
      IF v_ch_hex !~ '^[0-9a-fA-F]{64}$' THEN
        RETURN jsonb_build_object('ok', false, 'reason', 'unknown_device');
      END IF;
      SELECT d.id, d.dev_num, d.person_id, d.login_id, d.kind, d.state
        INTO v_dr
        FROM app.device d
       WHERE d.cookie_hash = decode(v_ch_hex, 'hex');
      IF NOT FOUND THEN
        RETURN jsonb_build_object('ok', false, 'reason', 'unknown_device');
      END IF;
      IF v_dr.login_id IS DISTINCT FROM v_login_row.id THEN
        RETURN jsonb_build_object('ok', false, 'reason', 'login_mismatch');
      END IF;
      IF v_dr.state = 'cut_off' THEN
        RETURN jsonb_build_object('ok', false, 'reason', 'cut_off', 'device_num', v_dr.dev_num);
      END IF;
      IF v_dr.state <> 'approved' THEN
        RETURN jsonb_build_object('ok', false, 'reason', 'waiting', 'device_num', v_dr.dev_num);
      END IF;
      v_exp := v_received_at + app._session_ttl(v_dr.kind);
      INSERT INTO app.device_session(device_id, opened_at, last_seen, expires_at, ended_at)
      VALUES (v_dr.id, v_received_at, v_received_at, v_exp, NULL)
      ON CONFLICT (device_id) DO UPDATE
        SET opened_at = EXCLUDED.opened_at,
            last_seen = EXCLUDED.last_seen,
            expires_at = EXCLUDED.expires_at,
            ended_at = NULL;
      UPDATE app.device
         SET last_seen = v_received_at,
             session_expires_at = v_exp
       WHERE id = v_dr.id;
      SELECT rg.role INTO v_r
        FROM app.role_grant rg
       WHERE rg.person_id = v_dr.person_id AND rg.revoked_at IS NULL
       ORDER BY CASE rg.role WHEN 'head' THEN 1 ELSE 2 END
       LIMIT 1;
      RETURN jsonb_build_object(
        'ok', true,
        'device', v_dr.id,
        'device_num', v_dr.dev_num,
        'kind', v_dr.kind,
        'state', v_dr.state,
        'person_id', v_dr.person_id,
        'role', v_r,
        'session_expires_at', v_exp
      );
    END;
  END IF;

  -- Unapproved device registration for a known login (at most 5 waiting devices per login).
  IF v_action = 'device_register' THEN
    IF NOT COALESCE((p_session->>'register')::boolean, false) THEN
      RAISE EXCEPTION 'role_denied' USING ERRCODE = 'P0404';
    END IF;
    PERFORM pg_advisory_xact_lock(727001);
    v_received_at := app._db_now();
    SELECT l.id, l.person_id INTO v_login_row FROM app.login l WHERE l.login = NULLIF(p_session->>'login', '');
    IF NOT FOUND THEN
      RAISE EXCEPTION 'role_denied' USING ERRCODE = 'P0404';
    END IF;
    SELECT count(*) INTO v_wait_cnt
      FROM app.device d
     WHERE d.login_id = v_login_row.id
       AND d.state = 'waiting';
    IF v_wait_cnt >= 5 THEN
      RAISE EXCEPTION 'too_many_waiting_devices' USING ERRCODE = 'P0429';
    END IF;
    v_new_dev_id := p_rows->>'device';
    INSERT INTO app.device(id, person_id, login_id, kind, state, cookie_hash, last_seen, session_expires_at)
    VALUES (
      v_new_dev_id,
      v_login_row.person_id,
      v_login_row.id,
      p_rows->>'kind',
      'waiting',
      decode(p_rows->>'cookie_hash', 'hex'),
      NULL,
      NULL
    )
    RETURNING dev_num INTO v_new_dev_num;
    RETURN jsonb_build_object('status', 'registered', 'device', v_new_dev_id, 'device_num', v_new_dev_num, 'state', 'waiting');
  END IF;

  PERFORM pg_advisory_xact_lock(727001);

  SELECT * INTO v_auth FROM app._check_session(p_session, v_action);

  IF v_auth.role <> 'host' AND NOT app._action_is_open(v_action) THEN
    RAISE EXCEPTION 'not_open' USING ERRCODE = 'P0404';
  END IF;
  IF v_action = 'child_delete' AND NOT app._deletion_open() THEN
    RAISE EXCEPTION 'not_open' USING ERRCODE = 'P0404';
  END IF;

  -- Enforce lock-first api.begin -> api.commit transaction binding for all non-host calls (R21 / A-08).
  IF v_auth.role <> 'host' THEN
    IF current_setting('studio.begin_txid', true) IS DISTINCT FROM txid_current()::text
       OR current_setting('studio.begin_press_id', true) IS DISTINCT FROM COALESCE(p_press->>'press', '')
       OR current_setting('studio.begin_action', true) IS DISTINCT FROM v_action THEN
      RAISE EXCEPTION 'begin_required' USING ERRCODE = 'P0409';
    END IF;
    PERFORM set_config('studio.begin_txid', '', true);
    PERFORM set_config('studio.begin_press_id', '', true);
    PERFORM set_config('studio.begin_action', '', true);
  END IF;

  -- Check every non-envelope key against the action's allowed row kinds BEFORE writing anything.
  v_allowed := app._row_kinds_allowed(v_action);
  FOR v_key IN SELECT jsonb_object_keys(COALESCE(p_rows, '{}'::jsonb)) LOOP
    IF left(v_key, 1) <> '_' AND NOT (v_key = ANY(v_allowed)) THEN
      RAISE EXCEPTION 'row_kind_not_allowed:%', v_key USING ERRCODE = 'P0406';
    END IF;
  END LOOP;

  -- Database clock alone (ignores any session 'now' or p_rows '_received_at').
  v_received_at := app._db_now();
  v_pid := p_press->>'press';
  v_dev_id := p_session->>'device';

  -- Internal day_freeze path: writes app.press audit row + app.day_record with monotonic day_version (R21).
  IF v_action = 'day_freeze' THEN
    IF p_rows ? 'day_record' THEN
      FOR v_item IN SELECT jsonb_array_elements(p_rows->'day_record') LOOP
        DECLARE
          v_cur_dv bigint;
          v_req_dv bigint;
          v_exp_dv bigint;
          v_audit_pid text;
        BEGIN
          v_d := (v_item->>'day')::date;
          SELECT COALESCE((SELECT dv.version FROM app.day_version dv WHERE dv.day = v_d), 0) INTO v_cur_dv;
          v_req_dv := COALESCE((v_item->>'day_version')::bigint, 0);
          IF v_item ? 'expected_day_version' AND v_item->>'expected_day_version' IS NOT NULL THEN
            v_exp_dv := (v_item->>'expected_day_version')::bigint;
            IF v_exp_dv <> v_cur_dv THEN
              RAISE EXCEPTION 'stale_day_version' USING ERRCODE = 'P0409';
            END IF;
          END IF;
          IF v_req_dv <> v_cur_dv THEN
            RAISE EXCEPTION 'stale_day_version' USING ERRCODE = 'P0409';
          END IF;
          SELECT dr.version, dr.day_version, dr.rules_version
            INTO v_prev_dr
            FROM app.day_record dr
           WHERE dr.day = v_d
           ORDER BY dr.version DESC
           LIMIT 1;
          IF FOUND AND v_req_dv < v_prev_dr.day_version THEN
            RAISE EXCEPTION 'stale_day_version' USING ERRCODE = 'P0409';
          END IF;
          IF FOUND
             AND v_prev_dr.day_version = v_req_dv
             AND v_prev_dr.rules_version = (v_item->>'rules_version') THEN
            v_dr_ver := v_prev_dr.version;
          ELSE
            v_dr_ver := COALESCE(v_prev_dr.version, 0) + 1;
            v_audit_pid := CASE
              WHEN v_pid IS NOT NULL AND NOT EXISTS (SELECT 1 FROM app.press p WHERE p.id = v_pid) THEN v_pid
              ELSE COALESCE(v_pid, 'freeze_' || v_d::text) || ':v' || v_dr_ver::text
            END;
            INSERT INTO app.press(
              id, action, person_id, device_id, input_ids, was_val,
              pressed_at, clock_off, effective_at, received_at, came_late,
              result, answer, meta, line, saw_gen, saw_day, write_gen
            ) VALUES (
              v_audit_pid,
              'day_freeze',
              CASE WHEN v_auth.role = 'host' THEN NULL ELSE v_auth.person_id END,
              CASE WHEN v_auth.role = 'host' THEN NULL ELSE v_dev_id END,
              jsonb_build_object('date', v_d::text, 'day_version', v_req_dv),
              NULL,
              v_received_at, 0, v_received_at, v_received_at, false,
              'done',
              jsonb_build_object('day', v_d::text, 'version', v_dr_ver, 'day_version', v_req_dv),
              '{}'::jsonb,
              true, NULL, v_req_dv,
              (SELECT COALESCE(max(id), 1) FROM app.generation)
            );
            INSERT INTO app.day_record(day, version, day_version, rules_version, snapshot, misses, trigger_press_id, frozen_at)
            VALUES (
              v_d,
              v_dr_ver,
              v_req_dv,
              v_item->>'rules_version',
              v_item->'snapshot',
              COALESCE(v_item->'misses', '[]'::jsonb),
              v_audit_pid,
              v_received_at
            );
          END IF;
        END;
      END LOOP;
    END IF;
    IF v_dev_id IS NOT NULL THEN
      UPDATE app.device SET last_seen = v_received_at WHERE id = v_dev_id;
    END IF;
    RETURN jsonb_build_object('status', 'committed', 'answer', jsonb_build_object('day', v_d::text, 'version', v_dr_ver));
  END IF;

  v_existing := app._check_press_existing(p_press);
  IF v_existing IS NOT NULL THEN
    IF v_existing->>'status' = 'already' THEN
      RETURN v_existing;
    END IF;
    RAISE EXCEPTION 'press_conflict' USING ERRCODE = 'P0409';
  END IF;

  -- Active emergency stop (level = 'all') pauses all actions except stop/go_on without storing the press.
  IF v_action NOT IN ('stop', 'go_on') THEN
    v_stop_now := app._current_stop();
    IF v_stop_now IS NOT NULL AND (v_stop_now->>'level') = 'all' THEN
      RETURN jsonb_build_object('status', 'later', 'reason', v_stop_now->>'reason');
    END IF;
  END IF;

  v_pressed_at := (p_press->>'pressed_at')::timestamptz;
  v_clock_off := COALESCE((p_press->>'clock_off')::int, 0);
  SELECT e.effective_at, e.came_late INTO v_eff_at, v_came_late
    FROM app._effective_times(v_pressed_at, v_clock_off, v_received_at) e;

  v_inp_clean := app._strip_personal_input(v_action, p_press->'input');
  v_inp_priv := app._extract_personal_input(v_action, p_press->'input')
             || app._extract_personal_was(v_action, p_press->'was', p_press->'input');
  v_answer := COALESCE(p_rows->'_answer', '{}'::jsonb);
  v_meta := COALESCE(p_rows->'_meta', '{}'::jsonb);
  v_result := COALESCE(NULLIF(v_answer->>'result', ''), 'done');

  -- H34 Finding 13: any act about a deleted child answers gone and stores NOTHING
  -- (no app.press row, no app.press_private row, no day_version bump).
  IF v_result = 'gone' THEN
    RETURN jsonb_build_object('status', 'committed', 'answer', v_answer, 'came_late', v_came_late);
  END IF;

  -- H34 Finding 5: press.answer holds codes, numbers, versions, and IDs only.
  -- What else an answer said (preview, full stale runs, etc.) lies in press_private.
  DECLARE
    v_split record;
  BEGIN
    SELECT * INTO v_split FROM app._split_press_answer(v_answer);
    v_answer_stored := v_split.answer_clean;
    IF v_split.answer_priv <> '{}'::jsonb THEN
      v_inp_priv := v_inp_priv || jsonb_build_object('answer_private', v_split.answer_priv);
    END IF;
  END;

  -- Rule 1 (time): strictly increasing effective_at per (child, day) across all aspects/ways.
  v_eff_at := app._next_effective_at(v_eff_at, p_rows);

  -- Validate per-row expected_day_version across touched rows BEFORE bumping day_version (R21 / A-08).
  DECLARE
    v_chk_cur bigint;
    v_chk_d date;
  BEGIN
    IF p_rows ? 'day_version' THEN
      FOR v_item IN SELECT jsonb_array_elements(p_rows->'day_version') LOOP
        IF v_item ? 'expected_day_version' AND v_item->>'expected_day_version' IS NOT NULL THEN
          v_chk_d := (v_item->>'day')::date;
          SELECT COALESCE((SELECT dv.version FROM app.day_version dv WHERE dv.day = v_chk_d), 0) INTO v_chk_cur;
          IF v_chk_cur <> (v_item->>'expected_day_version')::bigint THEN
            RAISE EXCEPTION 'stale_day_version' USING ERRCODE = 'P0409';
          END IF;
        END IF;
      END LOOP;
    END IF;
    IF p_rows ? 'day_change' THEN
      FOR v_item IN SELECT jsonb_array_elements(p_rows->'day_change') LOOP
        IF v_item ? 'expected_day_version' AND v_item->>'expected_day_version' IS NOT NULL THEN
          v_chk_d := (v_item->>'day')::date;
          SELECT COALESCE((SELECT dv.version FROM app.day_version dv WHERE dv.day = v_chk_d), 0) INTO v_chk_cur;
          IF v_chk_cur <> (v_item->>'expected_day_version')::bigint THEN
            RAISE EXCEPTION 'stale_day_version' USING ERRCODE = 'P0409';
          END IF;
        END IF;
        IF NOT EXISTS (SELECT 1 FROM app.child c WHERE c.id = (v_item->>'child') AND c.deleted_at IS NULL) THEN
          RAISE EXCEPTION 'target_not_found' USING ERRCODE = 'P0409';
        END IF;
      END LOOP;
    END IF;
    IF p_rows ? 'arrival' THEN
      FOR v_item IN SELECT jsonb_array_elements(p_rows->'arrival') LOOP
        IF v_item ? 'expected_day_version' AND v_item->>'expected_day_version' IS NOT NULL THEN
          v_chk_d := (v_item->>'day')::date;
          SELECT COALESCE((SELECT dv.version FROM app.day_version dv WHERE dv.day = v_chk_d), 0) INTO v_chk_cur;
          IF v_chk_cur <> (v_item->>'expected_day_version')::bigint THEN
            RAISE EXCEPTION 'stale_day_version' USING ERRCODE = 'P0409';
          END IF;
        END IF;
        IF NOT EXISTS (SELECT 1 FROM app.child c WHERE c.id = (v_item->>'child') AND c.deleted_at IS NULL) THEN
          RAISE EXCEPTION 'target_not_found' USING ERRCODE = 'P0409';
        END IF;
      END LOOP;
    END IF;
    IF p_rows ? 'run_day' THEN
      FOR v_item IN SELECT jsonb_array_elements(p_rows->'run_day') LOOP
        IF v_item ? 'expected_day_version' AND v_item->>'expected_day_version' IS NOT NULL THEN
          v_chk_d := (v_item->>'date')::date;
          SELECT COALESCE((SELECT dv.version FROM app.day_version dv WHERE dv.day = v_chk_d), 0) INTO v_chk_cur;
          IF v_chk_cur <> (v_item->>'expected_day_version')::bigint THEN
            RAISE EXCEPTION 'stale_day_version' USING ERRCODE = 'P0409';
          END IF;
        END IF;
        IF NOT EXISTS (SELECT 1 FROM app.vehicle v WHERE v.id = (v_item->>'van')) THEN
          RAISE EXCEPTION 'target_not_found' USING ERRCODE = 'P0409';
        END IF;
      END LOOP;
    END IF;
    IF p_rows ? 'list_issue' THEN
      FOR v_item IN SELECT jsonb_array_elements(p_rows->'list_issue') LOOP
        IF v_item ? 'expected_day_version' AND v_item->>'expected_day_version' IS NOT NULL THEN
          v_chk_d := (v_item->>'day')::date;
          SELECT COALESCE((SELECT dv.version FROM app.day_version dv WHERE dv.day = v_chk_d), 0) INTO v_chk_cur;
          IF v_chk_cur <> (v_item->>'expected_day_version')::bigint THEN
            RAISE EXCEPTION 'stale_day_version' USING ERRCODE = 'P0409';
          END IF;
        END IF;
      END LOOP;
    END IF;
    IF p_rows ? 'day_record' THEN
      FOR v_item IN SELECT jsonb_array_elements(p_rows->'day_record') LOOP
        IF v_item ? 'expected_day_version' AND v_item->>'expected_day_version' IS NOT NULL THEN
          v_chk_d := (v_item->>'day')::date;
          SELECT COALESCE((SELECT dv.version FROM app.day_version dv WHERE dv.day = v_chk_d), 0) INTO v_chk_cur;
          IF v_chk_cur <> (v_item->>'expected_day_version')::bigint THEN
            RAISE EXCEPTION 'stale_day_version' USING ERRCODE = 'P0409';
          END IF;
        END IF;
      END LOOP;
    END IF;
  END;

  -- Bump day_version first if requested so the stored answer holds the exact DB version.
  IF p_rows ? 'day_version' THEN
    FOR v_item IN SELECT jsonb_array_elements(p_rows->'day_version') LOOP
      v_d := (v_item->>'day')::date;
      INSERT INTO app.day_version(day, version)
      VALUES (v_d, 1)
      ON CONFLICT (day) DO UPDATE SET version = app.day_version.version + 1
      RETURNING version INTO v_new_ver;
      v_last_ver := v_new_ver;
    END LOOP;
    IF v_last_ver IS NOT NULL AND v_answer ? 'day' THEN
      v_answer := jsonb_set(v_answer, '{day}', to_jsonb(v_last_ver));
      v_answer_stored := jsonb_set(v_answer_stored, '{day}', to_jsonb(v_last_ver));
    END IF;
  END IF;

  INSERT INTO app.press(
    id, action, person_id, device_id, input_ids, was_val,
    pressed_at, clock_off, effective_at, received_at, came_late,
    result, answer, meta, line, saw_gen, saw_day, write_gen
  ) VALUES (
    v_pid, v_action,
    CASE WHEN v_auth.role = 'host' THEN NULL ELSE v_auth.person_id END,
    CASE WHEN v_auth.role = 'host' THEN NULL ELSE v_dev_id END,
    v_inp_clean, app._strip_personal_was(v_action, p_press->'was', p_press->'input'),
    v_pressed_at, v_clock_off, v_eff_at, v_received_at, v_came_late,
    v_result, v_answer_stored, v_meta,
    COALESCE((p_press->>'line')::boolean, true),
    NULLIF(p_press->'saw'->>'gen', '')::bigint,
    NULLIF(p_press->'saw'->>'day', '')::bigint,
    (SELECT COALESCE(max(id), 1) FROM app.generation)
  );

  v_salt := decode(replace(gen_random_uuid()::text, '-', ''), 'hex');
  v_hash := sha256(v_salt || convert_to(v_inp_priv::text, 'UTF8'));
  INSERT INTO app.press_private(press_id, payload, salt, content_hash)
  VALUES (v_pid, v_inp_priv, v_salt, v_hash);

  -- Supersede existing bitemporal rows BEFORE inserting replacement/split rows.
  IF p_rows ? 'usual_run_supersede' THEN
    UPDATE app.usual_run ur
       SET superseded_at = v_received_at,
           superseded_by_press_id = v_pid
      FROM jsonb_to_recordset(p_rows->'usual_run_supersede') AS x(seq bigint)
     WHERE ur.seq = x.seq
       AND ur.superseded_at IS NULL;
  END IF;

  IF p_rows ? 'usual_ride_supersede' THEN
    UPDATE app.usual_ride ud
       SET superseded_at = v_received_at,
           superseded_by_press_id = v_pid
      FROM jsonb_to_recordset(p_rows->'usual_ride_supersede') AS x(seq bigint)
     WHERE ud.seq = x.seq
       AND ud.superseded_at IS NULL;
  END IF;

  IF p_rows ? 'enrolment_term_supersede' THEN
    UPDATE app.enrolment_term et
       SET superseded_at = v_received_at,
           superseded_by_press_id = v_pid
      FROM jsonb_to_recordset(p_rows->'enrolment_term_supersede') AS x(seq bigint)
     WHERE et.seq = x.seq
       AND et.superseded_at IS NULL;
  END IF;

  -- Periods & spans (EXCLUDE constraint enforces no overlap)
  IF p_rows ? 'period' THEN
    FOR v_item IN SELECT jsonb_array_elements(p_rows->'period') LOOP
      v_new_pid := v_item->>'period';
      v_copy_from := NULLIF(v_item->>'copy_runs_from', '');
      v_from_d := NULLIF(v_item->>'from', '')::date;
      INSERT INTO app.period(id, title, active, copied_from)
      VALUES (v_new_pid, v_item->>'title', COALESCE((v_item->>'active')::boolean, true), v_copy_from);
    END LOOP;
  END IF;

  IF p_rows ? 'period_active' THEN
    FOR v_item IN SELECT jsonb_array_elements(p_rows->'period_active') LOOP
      UPDATE app.period SET active = COALESCE((v_item->>'active')::boolean, true)
       WHERE id = v_item->>'period';
    END LOOP;
  END IF;

  IF p_rows ? 'period_span' THEN
    FOR v_item IN SELECT jsonb_array_elements(p_rows->'period_span') LOOP
      INSERT INTO app.period_span(period_id, from_day, to_day)
      VALUES (
        v_item->>'period',
        (v_item->>'from')::date,
        NULLIF(v_item->>'to', '')::date
      );
    END LOOP;
  END IF;

  IF p_rows ? 'period_span_close' THEN
    FOR v_item IN SELECT jsonb_array_elements(p_rows->'period_span_close') LOOP
      UPDATE app.period_span
         SET to_day = (v_item->>'to')::date
       WHERE id = (
         SELECT ps.id FROM app.period_span ps
          WHERE ps.period_id = (v_item->>'period')
          ORDER BY ps.from_day DESC, ps.id DESC
          LIMIT 1
       );
    END LOOP;
  END IF;

  -- Usual runs
  IF p_rows ? 'usual_run' THEN
    INSERT INTO app.usual_run(
      period_id, weekday, run_id, vehicle_id, way, leaves, ends,
      from_day, to_day, press_id, valid_from_at
    )
    SELECT
      x.period,
      x.weekday,
      x.run,
      x.van,
      x.way,
      x.leaves,
      NULLIF(x.ends, ''),
      x."from"::date,
      NULLIF(x."to", '')::date,
      v_pid,
      v_received_at
    FROM jsonb_to_recordset(p_rows->'usual_run') AS x(
      period text, weekday text, run text, van text, way text,
      leaves text, ends text, "from" text, "to" text
    );
  END IF;

  -- Usual rides
  IF p_rows ? 'usual_ride' THEN
    INSERT INTO app.usual_ride(
      period_id, child_id, weekday, way, mode, run_id, stop_id,
      receive_kind, receive_person_id, receive_source, source,
      ride_at, please_look, fresh_at, from_day, to_day, press_id, valid_from_at
    )
    SELECT
      x.period,
      x.child,
      x.weekday,
      x.way,
      x.mode,
      NULLIF(x.run, ''),
      NULLIF(x.stop, ''),
      x.receive->>'kind',
      NULLIF(x.receive->>'who', ''),
      COALESCE(NULLIF(x.receive->>'source', ''), 'manual'),
      COALESCE(NULLIF(x.source, ''), 'manual'),
      NULLIF(x.at, ''),
      COALESCE(x.please_look, false),
      CASE WHEN COALESCE(x.fresh, false) THEN v_eff_at ELSE NULL END,
      x."from"::date,
      NULLIF(x."to", '')::date,
      CASE WHEN COALESCE(x.keep_press_id, false) THEN NULLIF(x.press_id, '') ELSE v_pid END,
      v_received_at
    FROM jsonb_to_recordset(p_rows->'usual_ride') AS x(
      period text, child text, weekday text, way text, mode text,
      run text, stop text, receive jsonb, source text, at text,
      please_look boolean, fresh boolean, "from" text, "to" text,
      press_id text, keep_press_id boolean
    );
  END IF;

  -- Weekday state
  IF p_rows ? 'weekday_state' THEN
    INSERT INTO app.weekday_state(period_id, weekday, way, state)
    SELECT x.period, x.weekday, x.way, x.state
      FROM jsonb_to_recordset(p_rows->'weekday_state') AS x(
        period text, weekday text, way text, state text
      )
    ON CONFLICT (period_id, weekday, way) DO UPDATE SET state = EXCLUDED.state;
  END IF;

  -- Closed days
  IF p_rows ? 'closed_day' THEN
    FOR v_item IN SELECT jsonb_array_elements(p_rows->'closed_day') LOOP
      INSERT INTO app.closed_day(day, kind, state)
      VALUES ((v_item->>'date')::date, COALESCE(NULLIF(v_item->>'kind', ''), 'own'), v_item->>'state')
      ON CONFLICT (day) DO UPDATE SET state = EXCLUDED.state;
    END LOOP;
  END IF;

  IF p_rows ? 'closed_day_delete' THEN
    FOR v_item IN SELECT jsonb_array_elements(p_rows->'closed_day_delete') LOOP
      DELETE FROM app.closed_day WHERE day = (v_item->>'date')::date;
    END LOOP;
  END IF;

  -- Enrolments & terms
  IF p_rows ? 'enrolment' THEN
    FOR v_item IN SELECT jsonb_array_elements(p_rows->'enrolment') LOOP
      INSERT INTO app.enrolment(id, child_id, subject, joined_day, left_day, leave_reason, press_id)
      VALUES (
        v_item->>'enrolment',
        v_item->>'child',
        v_item->>'subject',
        (v_item->>'joined')::date,
        NULLIF(v_item->>'left', '')::date,
        NULLIF(v_item->>'leave_reason', ''),
        v_pid
      );
    END LOOP;
  END IF;

  IF p_rows ? 'enrolment_joined' THEN
    FOR v_item IN SELECT jsonb_array_elements(p_rows->'enrolment_joined') LOOP
      UPDATE app.enrolment
         SET joined_day = LEAST(joined_day, (v_item->>'joined')::date)
       WHERE id = v_item->>'enrolment';
    END LOOP;
  END IF;

  IF p_rows ? 'enrolment_end' THEN
    FOR v_item IN SELECT jsonb_array_elements(p_rows->'enrolment_end') LOOP
      UPDATE app.enrolment
         SET left_day = (v_item->>'left')::date,
             leave_reason = v_item->>'reason'
       WHERE id = v_item->>'enrolment';
    END LOOP;
  END IF;

  IF p_rows ? 'enrolment_term' THEN
    FOR v_item IN SELECT jsonb_array_elements(p_rows->'enrolment_term') LOOP
      INSERT INTO app.enrolment_term(enrolment_id, from_day, to_day, times_per_week, weekdays_json, press_id, valid_from_at)
      VALUES (
        v_item->>'enrolment',
        (v_item->>'from')::date,
        NULLIF(v_item->>'to', '')::date,
        (v_item->>'times_per_week')::int,
        CASE WHEN v_item->'weekdays' IS NULL OR jsonb_typeof(v_item->'weekdays') = 'null' THEN NULL ELSE v_item->'weekdays' END,
        v_pid,
        v_received_at
      );
    END LOOP;
  END IF;

  IF p_rows ? 'child_clear_provisional' THEN
    FOR v_item IN SELECT jsonb_array_elements(p_rows->'child_clear_provisional') LOOP
      UPDATE app.child SET provisional = false WHERE id = v_item->>'child';
    END LOOP;
  END IF;

  -- Run day overrides
  IF p_rows ? 'run_day' THEN
    FOR v_item IN SELECT jsonb_array_elements(p_rows->'run_day') LOOP
      INSERT INTO app.run_day(
        day, run_id, kind, vehicle_id, way, leaves, ends, press_id, effective_at, received_at, undone
      ) VALUES (
        (v_item->>'date')::date,
        v_item->>'run',
        v_item->>'kind',
        v_item->>'van',
        v_item->>'way',
        v_item->>'leaves',
        NULLIF(v_item->>'ends', ''),
        v_pid,
        v_eff_at,
        v_received_at,
        false
      );
    END LOOP;
  END IF;

  IF p_rows ? 'run_day_undo' THEN
    FOR v_item IN SELECT jsonb_array_elements(p_rows->'run_day_undo') LOOP
      UPDATE app.run_day SET undone = true WHERE press_id = v_item->>'target_press';
    END LOOP;
  END IF;

  -- Issues
  IF p_rows ? 'list_issue' THEN
    FOR v_item IN SELECT jsonb_array_elements(p_rows->'list_issue') LOOP
      INSERT INTO app.list_issue(
        id, day, runs_json, handed_at, given_at, withdrawn_at,
        by_person_id, out_json, in_json, usual_runs_json, press_id, received_at
      ) VALUES (
        v_item->>'id',
        (v_item->>'day')::date,
        v_item->'runs',
        NULLIF(v_item->>'handed_at', '')::timestamptz,
        NULLIF(v_item->>'given_at', '')::timestamptz,
        NULLIF(v_item->>'withdrawn_at', '')::timestamptz,
        v_auth.person_id,
        COALESCE(v_item->'out', '[]'::jsonb),
        COALESCE(v_item->'in', '[]'::jsonb),
        COALESCE(v_item->'usual_runs', '{}'::jsonb),
        v_pid,
        v_received_at
      );
    END LOOP;
  END IF;

  IF p_rows ? 'issue_entry' THEN
    FOR v_item IN SELECT jsonb_array_elements(p_rows->'issue_entry') LOOP
      INSERT INTO app.issue_entry(
        issue_id, run_id, child_id, stop_id, receive_kind, receive_person_id, entry_at
      ) VALUES (
        v_item->>'issue_id',
        v_item->>'run',
        v_item->>'child',
        NULLIF(v_item->>'stop', ''),
        v_item->'receive'->>'kind',
        NULLIF(v_item->'receive'->>'who', ''),
        NULLIF(v_item->>'at', '')
      );
    END LOOP;
  END IF;

  IF p_rows ? 'issue_text' THEN
    FOR v_item IN SELECT jsonb_array_elements(p_rows->'issue_text') LOOP
      INSERT INTO app.issue_text(issue_id, body)
      VALUES (v_item->>'issue_id', v_item->>'body');
    END LOOP;
  END IF;

  -- Day changes
  IF p_rows ? 'day_change' THEN
    FOR v_item IN SELECT jsonb_array_elements(p_rows->'day_change') LOOP
      INSERT INTO app.day_change(
        press_id, day, child_id, aspect, way, value_json, who_said, effective_at, received_at
      ) VALUES (
        v_pid,
        (v_item->>'day')::date,
        v_item->>'child',
        v_item->>'aspect',
        NULLIF(v_item->>'way', ''),
        v_item->'value',
        NULLIF(v_item->>'who_said', ''),
        v_eff_at,
        v_received_at
      );
    END LOOP;
  END IF;

  -- Arrivals
  IF p_rows ? 'arrival' THEN
    FOR v_item IN SELECT jsonb_array_elements(p_rows->'arrival') LOOP
      INSERT INTO app.arrival(
        press_id, kind, child_id, day, arrival_press_id, effective_at, received_at
      ) VALUES (
        v_pid,
        v_item->>'kind',
        v_item->>'child',
        (v_item->>'day')::date,
        NULLIF(v_item->>'arrival_press', ''),
        v_eff_at,
        v_received_at
      );
    END LOOP;
  END IF;

  -- Open choices (one row per press; raw_action/raw_value removed per H36 rule 2)
  IF p_rows ? 'open_choice' THEN
    FOR v_item IN SELECT jsonb_array_elements(p_rows->'open_choice') LOOP
      INSERT INTO app.open_choice(
        press_id, orig_press_id, day, child_id, way, aspect, scope, weekday, mine_json, current_json, since_at
      ) VALUES (
        v_pid,
        COALESCE(NULLIF(v_item->>'orig_press_id', ''), v_pid),
        (v_item->>'day')::date,
        NULLIF(v_item->>'child', ''),
        NULLIF(v_item->>'way', ''),
        v_item->>'aspect',
        COALESCE(NULLIF(v_item->>'scope', ''), 'today'),
        NULLIF(v_item->>'weekday', ''),
        CASE WHEN v_item->>'aspect' = 'tell' THEN NULL ELSE v_item->'mine' END,
        CASE WHEN v_item->>'aspect' = 'tell' THEN NULL ELSE v_item->'current' END,
        v_received_at
      );
    END LOOP;
  END IF;

  IF p_rows ? 'open_choice_settle' THEN
    FOR v_item IN SELECT jsonb_array_elements(p_rows->'open_choice_settle') LOOP
      UPDATE app.open_choice
         SET settled_at = v_received_at,
             settled_by_press_id = v_pid
       WHERE settled_at IS NULL
         AND (
           (v_item ? 'press' AND press_id = (v_item->>'press'))
           OR (NOT (v_item ? 'press') AND seq = (v_item->>'seq')::bigint)
         );
    END LOOP;
  END IF;

  -- Driver known
  IF p_rows ? 'driver_known' THEN
    FOR v_item IN SELECT jsonb_array_elements(p_rows->'driver_known') LOOP
      INSERT INTO app.driver_known(
        issue_id, run_id, vehicle_id, how, effective_at, received_at, press_id
      ) VALUES (
        v_item->>'issue_id',
        v_item->>'run',
        NULLIF(v_item->>'van', ''),
        v_item->>'how',
        v_eff_at,
        v_received_at,
        v_pid
      );
    END LOOP;
  END IF;

  -- Frozen day record versions (late press on an already-frozen day appends version N+1)
  IF p_rows ? 'day_record' THEN
    FOR v_item IN SELECT jsonb_array_elements(p_rows->'day_record') LOOP
      v_d := (v_item->>'day')::date;
      SELECT COALESCE(max(dr.version), 0) + 1 INTO v_dr_ver
        FROM app.day_record dr
       WHERE dr.day = v_d;
      INSERT INTO app.day_record(day, version, day_version, rules_version, snapshot, misses, trigger_press_id, frozen_at)
      VALUES (
        v_d,
        v_dr_ver,
        COALESCE(v_last_ver, (v_item->>'day_version')::bigint, 0),
        v_item->>'rules_version',
        v_item->'snapshot',
        COALESCE(v_item->'misses', '[]'::jsonb),
        v_pid,
        v_received_at
      );
    END LOOP;
  END IF;

  -- New provisional child
  IF p_rows ? 'child' THEN
    FOR v_item IN SELECT jsonb_array_elements(p_rows->'child') LOOP
      INSERT INTO app.child(id, label, tell, birth_year, preschool, provisional)
      VALUES (
        v_item->>'child',
        v_item->>'label',
        NULLIF(v_item->>'tell', ''),
        NULLIF(v_item->>'birth_year', '')::int,
        COALESCE((v_item->>'preschool')::boolean, false),
        true
      )
      ON CONFLICT (id) DO NOTHING;
    END LOOP;
  END IF;

  -- Update child telling word (child_tell)
  IF p_rows ? 'child_tell' THEN
    FOR v_item IN SELECT jsonb_array_elements(p_rows->'child_tell') LOOP
      UPDATE app.child
         SET tell = NULLIF(v_item->>'tell', '')
       WHERE id = app._resolve_alias(v_item->>'child')
         AND deleted_at IS NULL;
    END LOOP;
  END IF;

  -- New guardian
  IF p_rows ? 'guardian' THEN
    FOR v_item IN SELECT jsonb_array_elements(p_rows->'guardian') LOOP
      INSERT INTO app.guardian(id, label, phone)
      VALUES (
        v_item->>'person',
        v_item->>'label',
        v_item->>'phone'
      )
      ON CONFLICT (id) DO NOTHING;
    END LOOP;
  END IF;

  -- Update guardian (person_set)
  IF p_rows ? 'guardian_update' THEN
    FOR v_item IN SELECT jsonb_array_elements(p_rows->'guardian_update') LOOP
      UPDATE app.guardian
         SET label = v_item->>'label',
             phone = v_item->>'phone'
       WHERE id = v_item->>'person';
    END LOOP;
  END IF;

  -- Child-guardian link (append bitemporal history row so past run snapshots stay exact)
  IF p_rows ? 'child_guardian' THEN
    FOR v_item IN SELECT jsonb_array_elements(p_rows->'child_guardian') LOOP
      DECLARE
        v_cg_cid text := app._resolve_alias(v_item->>'child');
        v_cg_pid text := v_item->>'person';
        v_prev_cg record;
      BEGIN
        SELECT cg.relation, cg.is_contact, cg.may_call INTO v_prev_cg
          FROM app.child_guardian cg
         WHERE cg.child_id = v_cg_cid AND cg.person_id = v_cg_pid;
        IF FOUND AND NOT EXISTS (
          SELECT 1 FROM app.child_guardian_log cgl
           WHERE cgl.child_id = v_cg_cid AND cgl.person_id = v_cg_pid
        ) THEN
          INSERT INTO app.child_guardian_log(child_id, person_id, relation, is_contact, may_call, valid_from_at)
          VALUES (v_cg_cid, v_cg_pid, v_prev_cg.relation, v_prev_cg.is_contact, v_prev_cg.may_call, '-infinity');
        END IF;
        INSERT INTO app.child_guardian(child_id, person_id, relation, is_contact, may_call)
        VALUES (
          v_cg_cid,
          v_cg_pid,
          v_item->>'relation',
          COALESCE((v_item->>'is_contact')::boolean, false),
          COALESCE((v_item->>'may_call')::boolean, true)
        )
        ON CONFLICT (child_id, person_id) DO UPDATE
          SET relation = EXCLUDED.relation,
              is_contact = EXCLUDED.is_contact,
              may_call = EXCLUDED.may_call;
        INSERT INTO app.child_guardian_log(child_id, person_id, relation, is_contact, may_call, valid_from_at)
        VALUES (
          v_cg_cid,
          v_cg_pid,
          v_item->>'relation',
          COALESCE((v_item->>'is_contact')::boolean, false),
          COALESCE((v_item->>'may_call')::boolean, true),
          v_eff_at
        );
      END;
    END LOOP;
  END IF;

  -- New place
  IF p_rows ? 'place' THEN
    FOR v_item IN SELECT jsonb_array_elements(p_rows->'place') LOOP
      INSERT INTO app.place(id, label)
      VALUES (v_item->>'place', v_item->>'label')
      ON CONFLICT (id) DO NOTHING;
    END LOOP;
  END IF;

  -- Short name
  IF p_rows ? 'short_name' THEN
    FOR v_item IN SELECT jsonb_array_elements(p_rows->'short_name') LOOP
      INSERT INTO app.short_name(id, word, child_id)
      VALUES (
        v_item->>'short_name',
        v_item->>'word',
        app._resolve_alias(v_item->>'child')
      )
      ON CONFLICT (id) DO UPDATE
        SET word = EXCLUDED.word,
            child_id = EXCLUDED.child_id;
    END LOOP;
  END IF;

  -- Join two children (same_child) with cycle refusal
  IF p_rows ? 'child_alias' THEN
    FOR v_item IN SELECT jsonb_array_elements(p_rows->'child_alias') LOOP
      v_keep_root := app._resolve_alias(v_item->>'keep');
      v_merge_raw := v_item->>'merge';
      IF (v_item->>'keep') = v_merge_raw THEN
        CONTINUE;
      END IF;
      -- Cycle check: if merge is the root of keep, refuse.
      IF v_merge_raw = v_keep_root THEN
        RAISE EXCEPTION 'alias_cycle' USING ERRCODE = 'P0409';
      END IF;
      IF NOT EXISTS (SELECT 1 FROM app.child_alias ca WHERE ca.merged_child_id = v_merge_raw) THEN
        INSERT INTO app.child_alias(merged_child_id, keep_child_id, press_id, created_at)
        VALUES (v_merge_raw, v_keep_root, v_pid, v_received_at);
        -- Move non-conflicting guardian links to kept child.
        INSERT INTO app.child_guardian(child_id, person_id, relation, is_contact, may_call)
        SELECT v_keep_root, cg.person_id, cg.relation, cg.is_contact, cg.may_call
          FROM app.child_guardian cg
         WHERE cg.child_id = v_merge_raw
        ON CONFLICT (child_id, person_id) DO NOTHING;
        DELETE FROM app.child_guardian WHERE child_id = v_merge_raw;
      END IF;
    END LOOP;
  END IF;

  -- Emergency stop / go_on (anchored atomically in app.must_not_undo_log)
  IF p_rows ? 'stop' THEN
    FOR v_item IN SELECT jsonb_array_elements(p_rows->'stop') LOOP
      INSERT INTO app.stop(active, level, reason, since_at, by_person_id, press_id)
      VALUES (
        COALESCE((v_item->>'active')::boolean, true),
        v_item->>'level',
        v_item->>'reason',
        v_received_at,
        v_auth.person_id,
        v_pid
      );
      INSERT INTO app.must_not_undo_log(press_id, kind, payload, recorded_at)
      VALUES (
        v_pid,
        CASE WHEN COALESCE((v_item->>'active')::boolean, true) THEN 'stop' ELSE 'go_on' END,
        CASE WHEN COALESCE((v_item->>'active')::boolean, true) THEN
          jsonb_build_object('level', v_item->>'level', 'reason', COALESCE(v_item->>'reason', 'incident'), 'at', v_received_at)
        ELSE
          jsonb_build_object('level', v_item->>'level', 'at', v_received_at)
        END,
        v_received_at
      )
      ON CONFLICT (press_id) DO NOTHING;
    END LOOP;
  END IF;

  -- Device approval / cut off (anchored atomically in app.must_not_undo_log)
  IF p_rows ? 'device_state' THEN
    FOR v_item IN SELECT jsonb_array_elements(p_rows->'device_state') LOOP
      v_target_dev := v_item->>'device';
      UPDATE app.device
         SET state = v_item->>'state',
             session_expires_at = CASE
               WHEN (v_item->>'state') = 'cut_off' THEN NULL
               WHEN (v_item->>'state') = 'approved' THEN v_received_at + app._session_ttl(kind)
               ELSE session_expires_at
             END
       WHERE id = v_target_dev;
      IF (v_item->>'state') = 'approved' THEN
        INSERT INTO app.device_session(device_id, opened_at, last_seen, expires_at, ended_at)
        SELECT d.id, v_received_at, v_received_at, v_received_at + app._session_ttl(d.kind), NULL
          FROM app.device d WHERE d.id = v_target_dev
        ON CONFLICT (device_id) DO UPDATE
          SET opened_at = EXCLUDED.opened_at,
              last_seen = EXCLUDED.last_seen,
              expires_at = EXCLUDED.expires_at,
              ended_at = NULL;
        INSERT INTO app.must_not_undo_log(press_id, kind, payload, recorded_at)
        VALUES (
          v_pid,
          'device_ok',
          jsonb_build_object('device', v_target_dev, 'at', v_received_at),
          v_received_at
        )
        ON CONFLICT (press_id) DO NOTHING;
      ELSIF (v_item->>'state') = 'cut_off' THEN
        UPDATE app.device_session SET ended_at = COALESCE(ended_at, v_received_at) WHERE device_id = v_target_dev;
        INSERT INTO app.must_not_undo_log(press_id, kind, payload, recorded_at)
        VALUES (
          v_pid,
          'device_off',
          jsonb_build_object('device', v_target_dev, 'at', v_received_at),
          v_received_at
        )
        ON CONFLICT (press_id) DO NOTHING;
      END IF;
    END LOOP;
  END IF;

  -- Child deletion (13.7): requires unused host word; anchored atomically in app.must_not_undo_log
  IF p_rows ? 'child_delete' THEN
    FOR v_item IN SELECT jsonb_array_elements(p_rows->'child_delete') LOOP
      v_del_target := app._resolve_alias(v_item->>'child');
      UPDATE app.host_word
         SET used_at = v_received_at
       WHERE action = 'child_delete'
         AND target = ANY(app._child_ids(v_del_target))
         AND used_at IS NULL;
      IF NOT FOUND THEN
        RAISE EXCEPTION 'host_word_required' USING ERRCODE = 'P0404';
      END IF;
      v_del_cids := app._delete_child_data(v_del_target, v_received_at);
      INSERT INTO app.must_not_undo_log(press_id, kind, payload, recorded_at)
      VALUES (
        v_pid,
        'delete',
        jsonb_build_object('child', v_del_target, 'children', to_jsonb(v_del_cids), 'at', v_received_at),
        v_received_at
      )
      ON CONFLICT (press_id) DO NOTHING;
    END LOOP;
  END IF;

  IF v_dev_id IS NOT NULL THEN
    UPDATE app.device SET last_seen = GREATEST(COALESCE(last_seen, v_received_at), v_received_at) WHERE id = v_dev_id;
  END IF;

  RETURN jsonb_build_object('status', 'committed', 'answer', v_answer, 'came_late', v_came_late);
END $$;

-- Transfer ownership of all schemas, tables, views, sequences, and functions in raw, app, and api
-- off superuser to studio_app_owner (R18 / A-09).
DO $$
DECLARE
  r record;
BEGIN
  IF EXISTS (SELECT 1 FROM pg_namespace WHERE nspname = 'raw') THEN
    EXECUTE 'ALTER SCHEMA raw OWNER TO studio_app_owner';
  END IF;
  EXECUTE 'CREATE SCHEMA IF NOT EXISTS studio_meta AUTHORIZATION studio_app_owner';
  EXECUTE 'ALTER SCHEMA studio_meta OWNER TO studio_app_owner';
  EXECUTE 'REVOKE ALL ON SCHEMA studio_meta FROM PUBLIC, studio_app, studio_app_host';
  IF to_regclass('studio_meta.first_load_manifest') IS NOT NULL THEN
    EXECUTE 'ALTER TABLE studio_meta.first_load_manifest OWNER TO studio_app_owner';
    EXECUTE 'REVOKE ALL ON TABLE studio_meta.first_load_manifest FROM PUBLIC, studio_app, studio_app_host';
  END IF;
  IF to_regclass('studio_meta.trial_mark') IS NOT NULL THEN
    EXECUTE 'REVOKE ALL ON TABLE studio_meta.trial_mark FROM PUBLIC, studio_app, studio_app_host';
    EXECUTE 'GRANT SELECT ON TABLE studio_meta.trial_mark TO studio_app_owner';
  END IF;
  FOR r IN
    SELECT schemaname, tablename
      FROM pg_tables
     WHERE schemaname IN ('raw', 'app', 'api')
  LOOP
    EXECUTE format('ALTER TABLE %I.%I OWNER TO studio_app_owner', r.schemaname, r.tablename);
  END LOOP;
  FOR r IN
    SELECT schemaname, viewname
      FROM pg_views
     WHERE schemaname IN ('raw', 'app', 'api')
  LOOP
    EXECUTE format('ALTER VIEW %I.%I OWNER TO studio_app_owner', r.schemaname, r.viewname);
  END LOOP;
  FOR r IN
    SELECT sequence_schema, sequence_name
      FROM information_schema.sequences
     WHERE sequence_schema IN ('raw', 'app', 'api')
  LOOP
    EXECUTE format('ALTER SEQUENCE %I.%I OWNER TO studio_app_owner', r.sequence_schema, r.sequence_name);
  END LOOP;
  FOR r IN
    SELECT n.nspname, p.proname, pg_get_function_identity_arguments(p.oid) AS args
      FROM pg_proc p
      JOIN pg_namespace n ON n.oid = p.pronamespace
     WHERE n.nspname IN ('raw', 'app', 'api')
  LOOP
    EXECUTE format('ALTER FUNCTION %I.%I(%s) OWNER TO studio_app_owner', r.nspname, r.proname, r.args);
  END LOOP;
END $$;

-- Reconcile raw intake roles with studio_app when 001_intake.sql is present (R18).
DO $$
DECLARE
  r text;
BEGIN
  FOREACH r IN ARRAY ARRAY['studio_intake_writer', 'studio_raw_reader', 'studio_look_reader'] LOOP
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
      EXECUTE format('GRANT %I TO studio_app', r);
    END IF;
  END LOOP;
END $$;

-- Lock down privileges: studio_app and studio_app_host may call ONLY the three functions in schema api.
REVOKE ALL ON ALL TABLES IN SCHEMA app FROM PUBLIC;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA app FROM PUBLIC;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA app FROM PUBLIC;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA api FROM PUBLIC;
REVOKE ALL ON SCHEMA app FROM studio_app, studio_app_host;
REVOKE ALL ON ALL TABLES IN SCHEMA app FROM studio_app, studio_app_host;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA app FROM studio_app, studio_app_host;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA app FROM studio_app, studio_app_host;
REVOKE ALL ON SCHEMA public FROM studio_app, studio_app_host;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA public FROM studio_app, studio_app_host;
REVOKE ALL ON TABLE app.action_gate FROM PUBLIC, studio_app, studio_app_host;
REVOKE UPDATE, DELETE, TRUNCATE ON TABLE app.must_not_undo_log FROM PUBLIC, studio_app, studio_app_host;

DO $$
BEGIN
  EXECUTE format('REVOKE TEMP, CREATE ON DATABASE %I FROM PUBLIC', current_database());
  EXECUTE format('REVOKE TEMP, CREATE ON DATABASE %I FROM studio_app', current_database());
  EXECUTE format('REVOKE TEMP, CREATE ON DATABASE %I FROM studio_app_host', current_database());
  EXECUTE format('GRANT TEMP ON DATABASE %I TO studio_app_owner', current_database());
END $$;

GRANT USAGE ON SCHEMA api TO studio_app, studio_app_host;
GRANT EXECUTE ON FUNCTION api.read(jsonb, text, date) TO studio_app, studio_app_host;
GRANT EXECUTE ON FUNCTION api.begin(jsonb, jsonb) TO studio_app, studio_app_host;
GRANT EXECUTE ON FUNCTION api.commit(jsonb, jsonb, jsonb) TO studio_app, studio_app_host;

-- Allow studio_app_host (NOINHERIT) to opt into studio_app_owner strictly inside
-- first_load transactions (SET LOCAL ROLE studio_app_owner) while keeping default
-- studio_app_host sessions restricted to api.{read,begin,commit} ONLY (R18).
GRANT pg_read_all_settings TO studio_app_owner WITH INHERIT TRUE;
GRANT studio_app_owner TO studio_app_host WITH INHERIT FALSE, SET TRUE;

-- Fail migration if any table, view, or function in raw, app, or api remains owned by a superuser (R18).
DO $$
DECLARE
  v_bad text;
BEGIN
  SELECT string_agg(obj, ', ') INTO v_bad FROM (
    SELECT format('table %I.%I (owner=%I)', t.schemaname, t.tablename, t.tableowner) AS obj
      FROM pg_tables t
      JOIN pg_roles r ON r.rolname = t.tableowner
     WHERE t.schemaname IN ('raw', 'app', 'api') AND r.rolsuper
    UNION ALL
    SELECT format('view %I.%I (owner=%I)', v.schemaname, v.viewname, v.viewowner) AS obj
      FROM pg_views v
      JOIN pg_roles r ON r.rolname = v.viewowner
     WHERE v.schemaname IN ('raw', 'app', 'api') AND r.rolsuper
    UNION ALL
    SELECT format('func %I.%I(%s) (owner=%I)', n.nspname, p.proname, pg_get_function_identity_arguments(p.oid), r.rolname) AS obj
      FROM pg_proc p
      JOIN pg_namespace n ON n.oid = p.pronamespace
      JOIN pg_roles r ON r.oid = p.proowner
     WHERE n.nspname IN ('raw', 'app', 'api') AND r.rolsuper
  ) s;
  IF v_bad IS NOT NULL THEN
    RAISE EXCEPTION 'superuser_owned_objects_remaining: %', v_bad USING ERRCODE = 'P0409';
  END IF;
END $$;

COMMIT;
