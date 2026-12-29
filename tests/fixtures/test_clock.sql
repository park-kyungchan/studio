-- Test-only clock override fixture (NEVER shipped in db/migrations/).
-- Applied solely by tests/pg.py Cluster.install_test_clock() / set_clock().
BEGIN;

CREATE TABLE IF NOT EXISTS app.test_clock (
  id boolean PRIMARY KEY DEFAULT true CHECK (id),
  enabled boolean NOT NULL DEFAULT false,
  now_at timestamptz
);

REVOKE ALL ON TABLE app.test_clock FROM PUBLIC, studio_app, studio_app_host, studio_app_owner;
GRANT SELECT ON TABLE app.test_clock TO studio_app_owner;

CREATE OR REPLACE FUNCTION app._db_now() RETURNS timestamptz
LANGUAGE sql STABLE AS $$
  SELECT COALESCE(
    (SELECT tc.now_at FROM app.test_clock tc WHERE tc.id AND tc.enabled AND tc.now_at IS NOT NULL),
    now()
  );
$$;

ALTER FUNCTION app._db_now() OWNER TO studio_app_owner;
REVOKE ALL ON FUNCTION app._db_now() FROM PUBLIC, studio_app, studio_app_host;

COMMIT;
