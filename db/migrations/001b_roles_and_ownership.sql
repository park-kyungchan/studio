BEGIN;

-- 1. Create and enforce least-privilege roles (R4, M-07, A-09, R2-01).
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'studio_app_owner') THEN
    CREATE ROLE studio_app_owner NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION NOBYPASSRLS;
  ELSE
    ALTER ROLE studio_app_owner NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION NOBYPASSRLS;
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

DO $$
DECLARE
  r text;
BEGIN
  FOREACH r IN ARRAY ARRAY['studio_intake_writer', 'studio_raw_reader', 'studio_look_reader'] LOOP
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
      EXECUTE format('CREATE ROLE %I NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION NOBYPASSRLS', r);
    ELSE
      EXECUTE format('ALTER ROLE %I NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION NOBYPASSRLS', r);
    END IF;
  END LOOP;
END $$;

-- 2. Transfer schema raw and ALL its tables, views, sequences, and functions off superuser to studio_app_owner.
ALTER SCHEMA raw OWNER TO studio_app_owner;

DO $$
DECLARE
  r record;
BEGIN
  FOR r IN
    SELECT schemaname, tablename
      FROM pg_tables
     WHERE schemaname = 'raw'
     ORDER BY tablename
  LOOP
    EXECUTE format('ALTER TABLE %I.%I OWNER TO studio_app_owner', r.schemaname, r.tablename);
  END LOOP;

  FOR r IN
    SELECT schemaname, viewname
      FROM pg_views
     WHERE schemaname = 'raw'
     ORDER BY viewname
  LOOP
    EXECUTE format('ALTER VIEW %I.%I OWNER TO studio_app_owner', r.schemaname, r.viewname);
  END LOOP;

  FOR r IN
    SELECT n.nspname AS sequence_schema, c.relname AS sequence_name
      FROM pg_class c
      JOIN pg_namespace n ON n.oid = c.relnamespace
     WHERE n.nspname = 'raw'
       AND c.relkind = 'S'
     ORDER BY c.relname
  LOOP
    EXECUTE format('ALTER SEQUENCE %I.%I OWNER TO studio_app_owner', r.sequence_schema, r.sequence_name);
  END LOOP;

  FOR r IN
    SELECT n.nspname, p.proname, pg_get_function_identity_arguments(p.oid) AS args
      FROM pg_proc p
      JOIN pg_namespace n ON n.oid = p.pronamespace
     WHERE n.nspname = 'raw'
     ORDER BY p.proname, args
  LOOP
    EXECUTE format('ALTER FUNCTION %I.%I(%s) OWNER TO studio_app_owner', r.nspname, r.proname, r.args);
  END LOOP;
END $$;

-- 3. Revoke PUBLIC privileges and lock down direct grants on raw/public/database.
REVOKE ALL ON SCHEMA raw FROM PUBLIC;
REVOKE ALL ON ALL TABLES IN SCHEMA raw FROM PUBLIC;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA raw FROM PUBLIC;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA raw FROM PUBLIC;

REVOKE ALL ON SCHEMA raw FROM studio_app, studio_app_host;
REVOKE ALL ON ALL TABLES IN SCHEMA raw FROM studio_app, studio_app_host;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA raw FROM studio_app, studio_app_host;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA raw FROM studio_app, studio_app_host;

REVOKE CREATE ON SCHEMA public FROM PUBLIC;
REVOKE ALL ON SCHEMA public FROM studio_app, studio_app_host;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA public FROM studio_app, studio_app_host;

DO $$
BEGIN
  EXECUTE format('REVOKE TEMP, CREATE ON DATABASE %I FROM PUBLIC', current_database());
  EXECUTE format('REVOKE TEMP, CREATE ON DATABASE %I FROM studio_app, studio_app_host', current_database());
  EXECUTE format('GRANT CONNECT ON DATABASE %I TO studio_app, studio_app_host', current_database());
  -- A-09: raw.recompare_import (SECURITY DEFINER owned by studio_app_owner) creates TEMP tables _mv/_kr/_kd.
  EXECUTE format('GRANT TEMP ON DATABASE %I TO studio_app_owner', current_database());
END $$;

-- 4. Grant role memberships for SET LOCAL ROLE in studio/cli.py (M-07).
GRANT studio_intake_writer, studio_raw_reader, studio_look_reader TO studio_app;

-- Ensure studio_app_host does not hold raw role memberships.
REVOKE studio_app_owner, studio_app, studio_intake_writer, studio_raw_reader, studio_look_reader FROM studio_app_host;

-- Minimal api grants for studio_app_host only when schema api exists (R2-01).
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_namespace WHERE nspname = 'api') THEN
    GRANT USAGE ON SCHEMA api TO studio_app_host;
    IF to_regprocedure('api.read(jsonb,text,date)') IS NOT NULL THEN
      GRANT EXECUTE ON FUNCTION api.read(jsonb, text, date) TO studio_app_host;
    END IF;
    IF to_regprocedure('api.begin(jsonb,jsonb)') IS NOT NULL THEN
      GRANT EXECUTE ON FUNCTION api.begin(jsonb, jsonb) TO studio_app_host;
    END IF;
    IF to_regprocedure('api.commit(jsonb,jsonb,jsonb)') IS NOT NULL THEN
      GRANT EXECUTE ON FUNCTION api.commit(jsonb, jsonb, jsonb) TO studio_app_host;
    END IF;
  END IF;
END $$;

-- 5. Fail closed if any schema, table, view, sequence, or function in raw remains owned by a superuser.
DO $$
DECLARE
  v_bad text;
BEGIN
  SELECT string_agg(kind || ':' || name || ' (owner=' || owner || ')', ', ')
    INTO v_bad
    FROM (
      SELECT 'schema' AS kind, n.nspname AS name, r.rolname AS owner
        FROM pg_namespace n
        JOIN pg_roles r ON r.oid = n.nspowner
       WHERE n.nspname = 'raw'
         AND r.rolsuper
      UNION ALL
      SELECT CASE c.relkind
               WHEN 'r' THEN 'table'
               WHEN 'p' THEN 'table'
               WHEN 'v' THEN 'view'
               WHEN 'm' THEN 'matview'
               WHEN 'S' THEN 'sequence'
               ELSE 'rel'
             END AS kind,
             n.nspname || '.' || c.relname AS name,
             r.rolname AS owner
        FROM pg_class c
        JOIN pg_namespace n ON n.oid = c.relnamespace
        JOIN pg_roles r ON r.oid = c.relowner
       WHERE n.nspname = 'raw'
         AND c.relkind IN ('r', 'p', 'v', 'm', 'S')
         AND r.rolsuper
      UNION ALL
      SELECT CASE WHEN p.prosecdef THEN 'secdef_func' ELSE 'func' END AS kind,
             n.nspname || '.' || p.proname || '(' || pg_get_function_identity_arguments(p.oid) || ')' AS name,
             r.rolname AS owner
        FROM pg_proc p
        JOIN pg_namespace n ON n.oid = p.pronamespace
        JOIN pg_roles r ON r.oid = p.proowner
       WHERE n.nspname = 'raw'
         AND r.rolsuper
    ) q;

  IF v_bad IS NOT NULL THEN
    RAISE EXCEPTION 'superuser_owned_raw_objects: %', v_bad USING ERRCODE = 'P0403';
  END IF;
END $$;

COMMIT;
