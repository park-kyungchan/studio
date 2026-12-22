-- 001_core.sql: PostgreSQL 17 engine implementing ontology/studio.ontology.json (v1)
BEGIN;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;

-- 1. Roles: six NOLOGIN domain roles + one LOGIN app role without BYPASSRLS
DO $$
DECLARE r text;
BEGIN
  FOREACH r IN ARRAY ARRAY['owner','manager','desk','teacher','guardian','agent'] LOOP
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
      EXECUTE format('CREATE ROLE %I NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS', r);
    END IF;
  END LOOP;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'studio_app') THEN
    CREATE ROLE studio_app LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS;
  END IF;
END $$;

-- 2. Private auth schema & declared ontology metadata
CREATE SCHEMA IF NOT EXISTS studio_auth;
REVOKE ALL ON SCHEMA studio_auth FROM PUBLIC;
CREATE TABLE studio_auth.runtime_secret (id boolean PRIMARY KEY DEFAULT true CHECK (id), secret text NOT NULL);
INSERT INTO studio_auth.runtime_secret VALUES (true, gen_random_uuid()::text || gen_random_uuid()::text);
CREATE TABLE ontology_meta (
  id boolean PRIMARY KEY DEFAULT true CHECK (id), domain text NOT NULL,
  version integer NOT NULL CHECK (version > 0), installed_at timestamptz NOT NULL DEFAULT now()
);
INSERT INTO ontology_meta (id, domain, version) VALUES (true, 'studio', 1);

-- 3. Core domain tables (meaningless UUID keys, UTC time, row version, branch_id)
CREATE TABLE branch (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(), name text NOT NULL CHECK (length(trim(name)) > 0),
  timezone text NOT NULL DEFAULT 'Asia/Seoul', active boolean NOT NULL DEFAULT true,
  version integer NOT NULL DEFAULT 1, created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE person (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(), branch_id uuid NOT NULL REFERENCES branch(id),
  display_name text NOT NULL CHECK (length(trim(display_name)) > 0),
  kind text NOT NULL DEFAULT 'member' CHECK (kind IN ('member','staff','guardian','agent')),
  merged_into_id uuid REFERENCES person(id) CHECK (merged_into_id IS DISTINCT FROM id),
  version integer NOT NULL DEFAULT 1, created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX idx_person_branch ON person(branch_id);

CREATE TABLE guardianship (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(), branch_id uuid NOT NULL REFERENCES branch(id),
  ward_id uuid NOT NULL REFERENCES person(id), guardian_id uuid NOT NULL REFERENCES person(id),
  relation text NOT NULL CHECK (length(trim(relation)) > 0),
  can_consent boolean NOT NULL DEFAULT true, can_pay boolean NOT NULL DEFAULT true,
  version integer NOT NULL DEFAULT 1, created_at timestamptz NOT NULL DEFAULT now(), revoked_at timestamptz,
  CHECK (ward_id <> guardian_id)
);
CREATE UNIQUE INDEX idx_guardianship_active ON guardianship(ward_id, guardian_id) WHERE revoked_at IS NULL;
CREATE INDEX idx_guardianship_guardian ON guardianship(guardian_id) WHERE revoked_at IS NULL;

CREATE TABLE consent (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(), branch_id uuid NOT NULL REFERENCES branch(id),
  person_id uuid NOT NULL REFERENCES person(id), guardian_id uuid REFERENCES person(id),
  purpose text NOT NULL CHECK (length(trim(purpose)) > 0), basis text NOT NULL CHECK (length(trim(basis)) > 0),
  version integer NOT NULL DEFAULT 1, granted_at timestamptz NOT NULL DEFAULT now(), withdrawn_at timestamptz
);
CREATE INDEX idx_consent_active ON consent(person_id, purpose) WHERE withdrawn_at IS NULL;

CREATE TABLE claim (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(), branch_id uuid NOT NULL REFERENCES branch(id),
  subject uuid NOT NULL, name text NOT NULL CHECK (length(trim(name)) > 0), value jsonb,
  kind text NOT NULL DEFAULT 'asserted' CHECK (kind IN ('asserted','guess','not_applicable','unknown')),
  source text NOT NULL CHECK (length(trim(source)) > 0), said_by uuid REFERENCES person(id),
  said_at timestamptz NOT NULL DEFAULT now(), good_until timestamptz,
  superseded_by uuid REFERENCES claim(id) CHECK (superseded_by IS DISTINCT FROM id),
  reason text, version integer NOT NULL DEFAULT 1,
  CHECK ((kind IN ('not_applicable','unknown') AND value IS NULL) OR (kind IN ('asserted','guess') AND value IS NOT NULL))
);
CREATE INDEX idx_claim_live ON claim(branch_id, subject, name) WHERE superseded_by IS NULL;

CREATE TABLE needed_fact (
  action_name text NOT NULL, fact_name text NOT NULL,
  requirement text NOT NULL CHECK (requirement IN ('must','should')), description text NOT NULL DEFAULT '',
  PRIMARY KEY (action_name, fact_name)
);

CREATE TABLE action_log (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(), request_id uuid NOT NULL UNIQUE,
  branch_id uuid REFERENCES branch(id), action_name text NOT NULL,
  actor_id uuid REFERENCES person(id), actor_role text NOT NULL,
  application text NOT NULL DEFAULT 'sql', ontology_version integer NOT NULL,
  subject_id uuid, occurred_at timestamptz NOT NULL DEFAULT now(),
  outcome text NOT NULL CHECK (outcome IN ('applied','refused','failed')),
  objects_read jsonb NOT NULL DEFAULT '[]'::jsonb, options_shown jsonb NOT NULL DEFAULT '[]'::jsonb,
  chosen_option text NOT NULL, facts_used jsonb NOT NULL DEFAULT '{}'::jsonb,
  facts_missing jsonb NOT NULL DEFAULT '[]'::jsonb, error_code text, error_message text,
  result jsonb NOT NULL DEFAULT '{}'::jsonb
);
CREATE INDEX idx_action_log_branch ON action_log(branch_id, occurred_at DESC);
CREATE FUNCTION prevent_action_log_mutation() RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
BEGIN RAISE EXCEPTION 'action_log is append-only' USING ERRCODE = '55000'; END $$;
CREATE TRIGGER trg_action_log_append_only BEFORE UPDATE OR DELETE ON action_log FOR EACH ROW EXECUTE FUNCTION prevent_action_log_mutation();
CREATE TRIGGER trg_action_log_no_truncate BEFORE TRUNCATE ON action_log FOR EACH STATEMENT EXECUTE FUNCTION prevent_action_log_mutation();

CREATE TABLE outbox (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(), branch_id uuid NOT NULL REFERENCES branch(id),
  person_id uuid NOT NULL REFERENCES person(id), channel text NOT NULL CHECK (length(trim(channel)) > 0),
  purpose text NOT NULL CHECK (length(trim(purpose)) > 0), payload jsonb NOT NULL,
  status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','sent','cancelled','failed')),
  request_id uuid NOT NULL UNIQUE, version integer NOT NULL DEFAULT 1,
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX idx_outbox_pending ON outbox(branch_id, person_id, purpose) WHERE status = 'pending';

-- 4. Auth tokens & HMAC-signed session settings (forged settings never raise rights)
CREATE TABLE studio_auth.auth_token (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(), token_hash bytea NOT NULL UNIQUE,
  person_id uuid NOT NULL REFERENCES public.person(id),
  role text NOT NULL CHECK (role IN ('owner','manager','desk','teacher','guardian','agent')),
  branch_id uuid NOT NULL REFERENCES public.branch(id),
  created_at timestamptz NOT NULL DEFAULT now(), expires_at timestamptz, revoked_at timestamptz
);
CREATE FUNCTION studio_auth.sign_session_sig(p_token_id uuid, p_person_id uuid, p_role text, p_branch_id uuid, p_app text)
RETURNS text LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, studio_auth AS $$
  SELECT encode(sha256(convert_to(s.secret || '|' || pg_backend_pid() || '|' || p_token_id || '|' || p_person_id || '|' || p_role || '|' || p_branch_id || '|' || p_app, 'utf8')), 'hex')
  FROM studio_auth.runtime_secret s WHERE s.id = true;
$$;
CREATE FUNCTION sign_out(p_local boolean DEFAULT false) RETURNS void LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
BEGIN
  PERFORM set_config('app.person_id','',p_local), set_config('app.role','',p_local), set_config('app.branch_id','',p_local),
          set_config('app.token_id','',p_local), set_config('app.application','',p_local), set_config('app.session_sig','',p_local);
END $$;
CREATE FUNCTION sign_in(p_token text, p_local boolean DEFAULT false, p_application text DEFAULT 'sql') RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, studio_auth AS $$
DECLARE v_tok studio_auth.auth_token%ROWTYPE; v_app text := COALESCE(NULLIF(trim(p_application), ''), 'sql');
BEGIN
  PERFORM public.sign_out(p_local);
  IF coalesce(p_token,'') = '' THEN RAISE EXCEPTION 'invalid_credentials' USING ERRCODE = '28000'; END IF;
  SELECT t.* INTO v_tok FROM studio_auth.auth_token t JOIN public.person p ON p.id = t.person_id
  WHERE t.token_hash = sha256(convert_to(p_token, 'utf8')) AND t.revoked_at IS NULL
    AND (t.expires_at IS NULL OR t.expires_at > now()) AND p.merged_into_id IS NULL;
  IF NOT FOUND THEN RAISE EXCEPTION 'invalid_credentials' USING ERRCODE = '28000'; END IF;
  PERFORM set_config('app.person_id', v_tok.person_id::text, p_local), set_config('app.role', v_tok.role, p_local),
          set_config('app.branch_id', v_tok.branch_id::text, p_local), set_config('app.token_id', v_tok.id::text, p_local),
          set_config('app.application', v_app, p_local),
          set_config('app.session_sig', studio_auth.sign_session_sig(v_tok.id, v_tok.person_id, v_tok.role, v_tok.branch_id, v_app), p_local);
END $$;
CREATE FUNCTION _session_valid(p_invoker text DEFAULT current_user)
RETURNS TABLE(person_id uuid, role text, branch_id uuid, application text)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, public, studio_auth AS $$
DECLARE
  v_pid_t text := current_setting('app.person_id',true); v_role text := current_setting('app.role',true);
  v_bid_t text := current_setting('app.branch_id',true); v_tid_t text := current_setting('app.token_id',true);
  v_app text := COALESCE(NULLIF(current_setting('app.application',true),''), 'sql');
  v_sig text := current_setting('app.session_sig',true); v_pid uuid; v_bid uuid; v_tid uuid;
BEGIN
  IF coalesce(v_pid_t,'')='' OR coalesce(v_role,'')='' OR coalesce(v_bid_t,'')='' OR coalesce(v_tid_t,'')='' OR coalesce(v_sig,'')='' THEN RETURN; END IF;
  IF p_invoker IN ('owner','manager','desk','teacher','guardian','agent') AND p_invoker <> v_role THEN RETURN; END IF;
  BEGIN v_pid := v_pid_t::uuid; v_bid := v_bid_t::uuid; v_tid := v_tid_t::uuid; EXCEPTION WHEN invalid_text_representation THEN RETURN; END;
  IF v_sig IS DISTINCT FROM studio_auth.sign_session_sig(v_tid, v_pid, v_role, v_bid, v_app) THEN RETURN; END IF;
  IF NOT EXISTS (SELECT 1 FROM studio_auth.auth_token t JOIN public.person p ON p.id = t.person_id
    WHERE t.id = v_tid AND t.person_id = v_pid AND t.role = v_role AND t.branch_id = v_bid
      AND t.revoked_at IS NULL AND (t.expires_at IS NULL OR t.expires_at > now()) AND p.merged_into_id IS NULL) THEN RETURN; END IF;
  RETURN QUERY SELECT v_pid, v_role, v_bid, v_app;
END $$;
CREATE FUNCTION current_person_id() RETURNS uuid LANGUAGE sql STABLE SECURITY INVOKER SET search_path = pg_catalog, public AS $$ SELECT person_id FROM _session_valid(current_user); $$;
CREATE FUNCTION current_app_role() RETURNS text LANGUAGE sql STABLE SECURITY INVOKER SET search_path = pg_catalog, public AS $$ SELECT role FROM _session_valid(current_user); $$;
CREATE FUNCTION current_branch_id() RETURNS uuid LANGUAGE sql STABLE SECURITY INVOKER SET search_path = pg_catalog, public AS $$ SELECT branch_id FROM _session_valid(current_user); $$;

CREATE FUNCTION studio_auth.mint_token(p_person_id uuid, p_role text, p_branch_id uuid DEFAULT NULL, p_expires_at timestamptz DEFAULT NULL)
RETURNS text LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, studio_auth AS $$
DECLARE v_branch uuid; v_plain text := encode(sha256(convert_to(gen_random_uuid()::text || clock_timestamp()::text, 'utf8')), 'hex');
BEGIN
  SELECT COALESCE(p_branch_id, p.branch_id) INTO v_branch FROM public.person p WHERE p.id = p_person_id AND p.merged_into_id IS NULL;
  IF v_branch IS NULL THEN RAISE EXCEPTION 'person_not_found' USING ERRCODE = 'P0002'; END IF;
  INSERT INTO studio_auth.auth_token (token_hash, person_id, role, branch_id, expires_at)
  VALUES (sha256(convert_to(v_plain, 'utf8')), p_person_id, p_role, v_branch, p_expires_at);
  RETURN v_plain;
END $$;
CREATE FUNCTION studio_auth.revoke_token(p_token text) RETURNS void LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, studio_auth AS $$
  UPDATE studio_auth.auth_token SET revoked_at = now() WHERE token_hash = sha256(convert_to(p_token, 'utf8')) AND revoked_at IS NULL;
$$;
CREATE FUNCTION studio_auth.bootstrap_owner(p_branch_name text, p_owner_name text, p_timezone text DEFAULT 'Asia/Seoul')
RETURNS TABLE(branch_id uuid, person_id uuid, token text) LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, studio_auth AS $$
DECLARE v_bid uuid; v_pid uuid;
BEGIN
  INSERT INTO public.branch (name, timezone) VALUES (p_branch_name, p_timezone) RETURNING id INTO v_bid;
  INSERT INTO public.person (branch_id, display_name, kind) VALUES (v_bid, p_owner_name, 'staff') RETURNING id INTO v_pid;
  RETURN QUERY SELECT v_bid, v_pid, studio_auth.mint_token(v_pid, 'owner', v_bid);
END $$;

-- 5. Computed claim state, read_claim, consent check, and self-clearing gaps view
CREATE VIEW claim_state WITH (security_invoker = true) AS
WITH live AS (
  SELECT id, branch_id, subject, name, value, kind, source, said_by, said_at, good_until, reason,
         (good_until IS NOT NULL AND good_until <= now()) AS is_stale
  FROM claim WHERE superseded_by IS NULL
), agg AS (
  SELECT branch_id, subject, name,
    COUNT(*) FILTER (WHERE NOT is_stale) AS fresh_cnt,
    COUNT(*) FILTER (WHERE NOT is_stale AND kind <> 'unknown') AS fresh_subst_cnt,
    COUNT(DISTINCT ROW(kind = 'not_applicable', value)) FILTER (WHERE NOT is_stale AND kind <> 'unknown') AS fresh_distinct_cnt,
    BOOL_AND(kind = 'not_applicable') FILTER (WHERE NOT is_stale AND kind <> 'unknown') AS all_na,
    BOOL_AND(kind = 'guess' OR source = 'guess') FILTER (WHERE NOT is_stale AND kind <> 'unknown') AS all_guess,
    (ARRAY_AGG(value ORDER BY said_at DESC, id DESC) FILTER (WHERE NOT is_stale AND kind <> 'unknown'))[1] AS fresh_val,
    (ARRAY_AGG(value ORDER BY said_at DESC, id DESC))[1] AS latest_val,
    jsonb_agg(jsonb_build_object('id',id,'value',value,'kind',kind,'source',source,'said_by',said_by,'said_at',said_at,'good_until',good_until,'stale',is_stale,'reason',reason) ORDER BY said_at DESC, id DESC) AS claims
  FROM live GROUP BY branch_id, subject, name
)
SELECT branch_id, subject, name,
  CASE WHEN fresh_cnt = 0 THEN 'stale' WHEN fresh_subst_cnt = 0 THEN 'unknown' WHEN fresh_distinct_cnt > 1 THEN 'contradiction'
       WHEN all_na THEN 'not_applicable' WHEN all_guess THEN 'guess' ELSE 'known' END AS state,
  CASE WHEN fresh_cnt = 0 THEN latest_val WHEN fresh_subst_cnt = 0 OR fresh_distinct_cnt > 1 OR all_na THEN NULL ELSE fresh_val END AS value,
  claims
FROM agg;

CREATE FUNCTION read_claim(p_subject uuid, p_name text) RETURNS TABLE(subject uuid, name text, state text, value jsonb, claims jsonb)
LANGUAGE sql STABLE SECURITY INVOKER SET search_path = pg_catalog, public AS $$
  SELECT cs.subject, cs.name, cs.state, cs.value, cs.claims FROM claim_state cs WHERE cs.subject = p_subject AND cs.name = p_name
  UNION ALL
  SELECT p_subject, p_name, 'unknown'::text, NULL::jsonb, '[]'::jsonb
  WHERE NOT EXISTS (SELECT 1 FROM claim_state cs WHERE cs.subject = p_subject AND cs.name = p_name) LIMIT 1;
$$;
CREATE FUNCTION has_active_consent(p_person_id uuid, p_purpose text) RETURNS boolean
LANGUAGE sql STABLE SECURITY INVOKER SET search_path = pg_catalog, public AS $$
  SELECT EXISTS (SELECT 1 FROM consent WHERE person_id = p_person_id AND purpose = p_purpose AND withdrawn_at IS NULL);
$$;
CREATE VIEW gaps WITH (security_invoker = true) AS
SELECT al.branch_id, al.action_name, mf.fact AS fact_name, nf.requirement, COUNT(*) AS miss_count,
  COUNT(*) FILTER (WHERE al.outcome IN ('refused','failed')) AS bad_outcome_count, MAX(al.occurred_at) AS last_seen_at
FROM action_log al
CROSS JOIN LATERAL jsonb_to_recordset(al.facts_missing) AS mf(fact text, requirement text, state text)
JOIN needed_fact nf ON nf.action_name = al.action_name AND nf.fact_name = mf.fact
LEFT JOIN claim_state cs ON cs.branch_id = al.branch_id AND cs.subject = al.subject_id AND cs.name = mf.fact
WHERE COALESCE(cs.state, 'unknown') NOT IN ('known','not_applicable')
GROUP BY al.branch_id, al.action_name, mf.fact, nf.requirement;

-- 6. Row-level security (SELECT only; zero direct writes for any role)
ALTER TABLE branch ENABLE ROW LEVEL SECURITY; ALTER TABLE person ENABLE ROW LEVEL SECURITY;
ALTER TABLE guardianship ENABLE ROW LEVEL SECURITY; ALTER TABLE consent ENABLE ROW LEVEL SECURITY;
ALTER TABLE claim ENABLE ROW LEVEL SECURITY; ALTER TABLE action_log ENABLE ROW LEVEL SECURITY;
ALTER TABLE outbox ENABLE ROW LEVEL SECURITY;

CREATE POLICY branch_read ON branch FOR SELECT USING (current_app_role() = 'owner' OR (current_app_role() IN ('manager','desk','teacher','guardian','agent') AND id = current_branch_id()));
CREATE POLICY person_read ON person FOR SELECT USING (
  current_app_role() = 'owner' OR (current_app_role() IN ('manager','desk') AND branch_id = current_branch_id())
  OR (current_app_role() IN ('teacher','agent') AND id = current_person_id())
  OR (current_app_role() = 'guardian' AND (id = current_person_id() OR EXISTS (SELECT 1 FROM guardianship g WHERE g.guardian_id = current_person_id() AND g.ward_id = person.id AND g.revoked_at IS NULL))));
CREATE POLICY guardianship_read ON guardianship FOR SELECT USING (
  current_app_role() = 'owner' OR (current_app_role() IN ('manager','desk') AND branch_id = current_branch_id())
  OR (current_app_role() IN ('teacher','guardian') AND (guardian_id = current_person_id() OR ward_id = current_person_id())));
CREATE POLICY consent_read ON consent FOR SELECT USING (
  current_app_role() = 'owner' OR (current_app_role() IN ('manager','desk') AND branch_id = current_branch_id())
  OR (current_app_role() = 'teacher' AND person_id = current_person_id())
  OR (current_app_role() = 'guardian' AND (person_id = current_person_id() OR guardian_id = current_person_id()
      OR EXISTS (SELECT 1 FROM guardianship g WHERE g.guardian_id = current_person_id() AND g.ward_id = consent.person_id AND g.revoked_at IS NULL))));
CREATE POLICY claim_read ON claim FOR SELECT USING (
  current_app_role() = 'owner' OR (current_app_role() IN ('manager','desk') AND branch_id = current_branch_id())
  OR (current_app_role() IN ('teacher','agent') AND subject = current_person_id())
  OR (current_app_role() = 'guardian' AND (subject = current_person_id() OR EXISTS (SELECT 1 FROM guardianship g WHERE g.guardian_id = current_person_id() AND g.ward_id = claim.subject AND g.revoked_at IS NULL))));
CREATE POLICY action_log_read ON action_log FOR SELECT USING (
  current_app_role() = 'owner' OR (current_app_role() = 'manager' AND branch_id = current_branch_id())
  OR (current_app_role() IN ('desk','teacher','guardian','agent') AND actor_id = current_person_id()));
CREATE POLICY outbox_read ON outbox FOR SELECT USING (current_app_role() = 'owner' OR (current_app_role() IN ('manager','desk') AND branch_id = current_branch_id()));

-- 7. Reusable action building blocks (for core and migrations B/C/D; revoked from PUBLIC)
CREATE FUNCTION core_action_replay(p_request_id uuid, p_action_name text, p_actor_id uuid) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
DECLARE v_row action_log%ROWTYPE;
BEGIN
  IF p_request_id IS NULL THEN RAISE EXCEPTION 'request_id_required' USING ERRCODE = '22004'; END IF;
  SELECT * INTO v_row FROM action_log WHERE request_id = p_request_id;
  IF NOT FOUND THEN RETURN NULL; END IF;
  IF v_row.actor_id IS DISTINCT FROM p_actor_id OR v_row.action_name <> p_action_name THEN RAISE EXCEPTION 'request_id_conflict' USING ERRCODE = '23505'; END IF;
  RETURN v_row.result;
END $$;

CREATE FUNCTION core_check_facts(p_action_name text, p_branch_id uuid, p_subject uuid)
RETURNS TABLE(blocked boolean, facts_used jsonb, facts_missing jsonb)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
DECLARE v_nf needed_fact%ROWTYPE; v_state text; v_val jsonb; v_used jsonb := '{}'; v_missing jsonb := '[]'; v_blocked boolean := false;
BEGIN
  FOR v_nf IN SELECT * FROM needed_fact WHERE action_name = p_action_name ORDER BY fact_name LOOP
    SELECT cs.state, cs.value INTO v_state, v_val FROM claim_state cs WHERE cs.branch_id = p_branch_id AND cs.subject = p_subject AND cs.name = v_nf.fact_name;
    v_state := COALESCE(v_state, 'unknown');
    IF v_state IN ('known','not_applicable') THEN v_used := v_used || jsonb_build_object(v_nf.fact_name, jsonb_build_object('state', v_state, 'value', v_val));
    ELSE
      v_missing := v_missing || jsonb_build_array(jsonb_build_object('fact', v_nf.fact_name, 'requirement', v_nf.requirement, 'state', v_state));
      IF v_nf.requirement = 'must' THEN v_blocked := true; END IF;
    END IF;
  END LOOP;
  RETURN QUERY SELECT v_blocked, v_used, v_missing;
END $$;

CREATE FUNCTION core_log_action(
  p_request_id uuid, p_branch_id uuid, p_action_name text, p_actor_id uuid, p_actor_role text, p_application text,
  p_subject_id uuid, p_outcome text, p_objects_read jsonb, p_context jsonb, p_facts_used jsonb, p_facts_missing jsonb,
  p_error_code text, p_error_message text, p_result jsonb
) RETURNS uuid LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
  INSERT INTO action_log (request_id, branch_id, action_name, actor_id, actor_role, application, ontology_version, subject_id,
    outcome, objects_read, options_shown, chosen_option, facts_used, facts_missing, error_code, error_message, result)
  VALUES (p_request_id, p_branch_id, p_action_name, p_actor_id, p_actor_role,
    COALESCE(NULLIF(p_context->>'application',''), NULLIF(p_application,''), 'sql'),
    (SELECT version FROM ontology_meta WHERE id = true), p_subject_id, p_outcome,
    COALESCE(p_objects_read,'[]'::jsonb) || COALESCE(p_context->'objects_read','[]'::jsonb),
    COALESCE(p_context->'options_shown','[]'::jsonb), COALESCE(NULLIF(p_context->>'chosen_option',''), p_action_name),
    COALESCE(p_facts_used,'{}'::jsonb), COALESCE(p_facts_missing,'[]'::jsonb), p_error_code, p_error_message, COALESCE(p_result,'{}'::jsonb))
  RETURNING id;
$$;

CREATE FUNCTION core_fail_action(
  p_request_id uuid, p_branch_id uuid, p_action_name text, p_actor_id uuid, p_actor_role text, p_application text,
  p_subject_id uuid, p_objects_read jsonb, p_context jsonb, p_facts_used jsonb, p_facts_missing jsonb, p_sqlstate text, p_sqlerrm text
) RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
DECLARE v_out text := CASE WHEN p_sqlstate = '42501' THEN 'refused' ELSE 'failed' END;
  v_res jsonb := jsonb_build_object('ok', false, 'outcome', v_out, 'error', p_sqlerrm, 'facts_missing', COALESCE(p_facts_missing,'[]'::jsonb));
BEGIN
  PERFORM core_log_action(p_request_id, p_branch_id, p_action_name, p_actor_id, p_actor_role, p_application,
    p_subject_id, v_out, p_objects_read, p_context, p_facts_used, p_facts_missing, p_sqlstate, p_sqlerrm, v_res);
  RETURN v_res;
END $$;

-- 8. Core actions: one database function each, idempotent by request_id, full decision lineage
CREATE FUNCTION open_branch(p_request_id uuid, p_name text, p_timezone text DEFAULT 'Asia/Seoul', p_context jsonb DEFAULT '{}'::jsonb)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
DECLARE v_actor uuid; v_role text; v_branch uuid; v_app text; v_replay jsonb; v_id uuid; v_res jsonb;
BEGIN
  SELECT person_id, role, branch_id, application INTO v_actor, v_role, v_branch, v_app FROM _session_valid(current_user);
  IF v_actor IS NULL THEN RAISE EXCEPTION 'unauthenticated' USING ERRCODE = '28000'; END IF;
  v_replay := core_action_replay(p_request_id, 'open_branch', v_actor); IF v_replay IS NOT NULL THEN RETURN v_replay; END IF;
  BEGIN
    IF v_role <> 'owner' THEN RAISE EXCEPTION 'role_not_allowed' USING ERRCODE = '42501'; END IF;
    INSERT INTO branch (name, timezone) VALUES (p_name, p_timezone) RETURNING id INTO v_id;
    v_res := jsonb_build_object('ok', true, 'outcome', 'applied', 'branch_id', v_id);
    PERFORM core_log_action(p_request_id, v_id, 'open_branch', v_actor, v_role, v_app, v_id, 'applied', '[]', p_context, '{}', '[]', NULL, NULL, v_res);
    RETURN v_res;
  EXCEPTION WHEN OTHERS THEN RETURN core_fail_action(p_request_id, v_branch, 'open_branch', v_actor, v_role, v_app, NULL, '[]', p_context, '{}', '[]', SQLSTATE, SQLERRM);
  END;
END $$;

CREATE FUNCTION register_person(p_request_id uuid, p_display_name text, p_kind text DEFAULT 'member', p_branch_id uuid DEFAULT NULL, p_context jsonb DEFAULT '{}'::jsonb)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
DECLARE v_actor uuid; v_role text; v_branch uuid; v_app text; v_tb uuid; v_replay jsonb; v_id uuid; v_res jsonb; v_br branch%ROWTYPE; v_reads jsonb := '[]';
BEGIN
  SELECT person_id, role, branch_id, application INTO v_actor, v_role, v_branch, v_app FROM _session_valid(current_user);
  IF v_actor IS NULL THEN RAISE EXCEPTION 'unauthenticated' USING ERRCODE = '28000'; END IF;
  v_replay := core_action_replay(p_request_id, 'register_person', v_actor); IF v_replay IS NOT NULL THEN RETURN v_replay; END IF;
  v_tb := COALESCE(p_branch_id, v_branch);
  BEGIN
    IF v_role NOT IN ('owner','manager','desk') THEN RAISE EXCEPTION 'role_not_allowed' USING ERRCODE = '42501'; END IF;
    IF v_role <> 'owner' AND v_tb <> v_branch THEN RAISE EXCEPTION 'cross_branch_denied' USING ERRCODE = '42501'; END IF;
    SELECT * INTO v_br FROM branch WHERE id = v_tb; IF v_br.id IS NULL THEN RAISE EXCEPTION 'branch_not_found' USING ERRCODE = 'P0002'; END IF;
    v_reads := jsonb_build_array(jsonb_build_object('type','branch','id',v_br.id,'version',v_br.version));
    INSERT INTO person (branch_id, display_name, kind) VALUES (v_tb, p_display_name, p_kind) RETURNING id INTO v_id;
    v_res := jsonb_build_object('ok', true, 'outcome', 'applied', 'person_id', v_id, 'branch_id', v_tb);
    PERFORM core_log_action(p_request_id, v_tb, 'register_person', v_actor, v_role, v_app, v_id, 'applied', v_reads, p_context, '{}', '[]', NULL, NULL, v_res);
    RETURN v_res;
  EXCEPTION WHEN OTHERS THEN RETURN core_fail_action(p_request_id, v_branch, 'register_person', v_actor, v_role, v_app, NULL, v_reads, p_context, '{}', '[]', SQLSTATE, SQLERRM);
  END;
END $$;

CREATE FUNCTION merge_person(p_request_id uuid, p_source_id uuid, p_target_id uuid, p_context jsonb DEFAULT '{}'::jsonb)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, studio_auth AS $$
DECLARE v_actor uuid; v_role text; v_branch uuid; v_app text; v_replay jsonb; v_res jsonb; v_src person%ROWTYPE; v_tgt person%ROWTYPE; v_reads jsonb := '[]';
BEGIN
  SELECT person_id, role, branch_id, application INTO v_actor, v_role, v_branch, v_app FROM _session_valid(current_user);
  IF v_actor IS NULL THEN RAISE EXCEPTION 'unauthenticated' USING ERRCODE = '28000'; END IF;
  v_replay := core_action_replay(p_request_id, 'merge_person', v_actor); IF v_replay IS NOT NULL THEN RETURN v_replay; END IF;
  BEGIN
    IF v_role NOT IN ('owner','manager','desk') THEN RAISE EXCEPTION 'role_not_allowed' USING ERRCODE = '42501'; END IF;
    SELECT * INTO v_src FROM person WHERE id = p_source_id; SELECT * INTO v_tgt FROM person WHERE id = p_target_id;
    IF v_src.id IS NULL OR v_tgt.id IS NULL THEN RAISE EXCEPTION 'person_not_found' USING ERRCODE = 'P0002'; END IF;
    v_reads := jsonb_build_array(jsonb_build_object('type','person','id',v_src.id,'version',v_src.version), jsonb_build_object('type','person','id',v_tgt.id,'version',v_tgt.version));
    IF v_src.branch_id <> v_tgt.branch_id OR (v_role <> 'owner' AND v_src.branch_id <> v_branch) THEN RAISE EXCEPTION 'cross_branch_denied' USING ERRCODE = '42501'; END IF;
    IF v_src.merged_into_id IS NOT NULL THEN RAISE EXCEPTION 'source_already_merged' USING ERRCODE = 'P0001'; END IF;
    UPDATE person SET merged_into_id = p_target_id, version = version + 1 WHERE id = p_source_id;
    IF v_tgt.merged_into_id IS NOT NULL THEN RAISE EXCEPTION 'target_already_merged' USING ERRCODE = 'P0001'; END IF;
    UPDATE studio_auth.auth_token SET revoked_at = now() WHERE person_id = p_source_id AND revoked_at IS NULL;
    v_res := jsonb_build_object('ok', true, 'outcome', 'applied', 'source_id', p_source_id, 'target_id', p_target_id);
    PERFORM core_log_action(p_request_id, v_src.branch_id, 'merge_person', v_actor, v_role, v_app, p_target_id, 'applied', v_reads, p_context, '{}', '[]', NULL, NULL, v_res);
    RETURN v_res;
  EXCEPTION WHEN OTHERS THEN RETURN core_fail_action(p_request_id, v_branch, 'merge_person', v_actor, v_role, v_app, p_source_id, v_reads, p_context, '{}', '[]', SQLSTATE, SQLERRM);
  END;
END $$;

CREATE FUNCTION set_guardian(p_request_id uuid, p_ward_id uuid, p_guardian_id uuid, p_relation text DEFAULT 'parent', p_can_consent boolean DEFAULT true, p_can_pay boolean DEFAULT true, p_context jsonb DEFAULT '{}'::jsonb)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
DECLARE v_actor uuid; v_role text; v_branch uuid; v_app text; v_replay jsonb; v_res jsonb; v_id uuid;
  v_ward person%ROWTYPE; v_guard person%ROWTYPE; v_reads jsonb := '[]'; v_blocked boolean := false; v_used jsonb := '{}'; v_missing jsonb := '[]';
BEGIN
  SELECT person_id, role, branch_id, application INTO v_actor, v_role, v_branch, v_app FROM _session_valid(current_user);
  IF v_actor IS NULL THEN RAISE EXCEPTION 'unauthenticated' USING ERRCODE = '28000'; END IF;
  v_replay := core_action_replay(p_request_id, 'set_guardian', v_actor); IF v_replay IS NOT NULL THEN RETURN v_replay; END IF;
  BEGIN
    IF v_role NOT IN ('owner','manager','desk') THEN RAISE EXCEPTION 'role_not_allowed' USING ERRCODE = '42501'; END IF;
    SELECT * INTO v_ward FROM person WHERE id = p_ward_id AND merged_into_id IS NULL;
    SELECT * INTO v_guard FROM person WHERE id = p_guardian_id AND merged_into_id IS NULL;
    IF v_ward.id IS NULL OR v_guard.id IS NULL THEN RAISE EXCEPTION 'person_not_found' USING ERRCODE = 'P0002'; END IF;
    v_reads := jsonb_build_array(jsonb_build_object('type','person','id',v_ward.id,'version',v_ward.version), jsonb_build_object('type','person','id',v_guard.id,'version',v_guard.version));
    IF v_ward.branch_id <> v_guard.branch_id OR (v_role <> 'owner' AND v_ward.branch_id <> v_branch) THEN RAISE EXCEPTION 'cross_branch_denied' USING ERRCODE = '42501'; END IF;
    SELECT blocked, facts_used, facts_missing INTO v_blocked, v_used, v_missing FROM core_check_facts('set_guardian', v_ward.branch_id, p_ward_id);
    IF v_blocked THEN RAISE EXCEPTION 'missing_required_fact' USING ERRCODE = '42501'; END IF;
    INSERT INTO guardianship (branch_id, ward_id, guardian_id, relation, can_consent, can_pay) VALUES (v_ward.branch_id, p_ward_id, p_guardian_id, p_relation, p_can_consent, p_can_pay) RETURNING id INTO v_id;
    v_res := jsonb_build_object('ok', true, 'outcome', 'applied', 'guardianship_id', v_id);
    PERFORM core_log_action(p_request_id, v_ward.branch_id, 'set_guardian', v_actor, v_role, v_app, p_ward_id, 'applied', v_reads, p_context, v_used, v_missing, NULL, NULL, v_res);
    RETURN v_res;
  EXCEPTION WHEN OTHERS THEN RETURN core_fail_action(p_request_id, v_branch, 'set_guardian', v_actor, v_role, v_app, p_ward_id, v_reads, p_context, v_used, v_missing, SQLSTATE, SQLERRM);
  END;
END $$;

CREATE FUNCTION record_consent(p_request_id uuid, p_person_id uuid, p_purpose text, p_basis text, p_guardian_id uuid DEFAULT NULL, p_context jsonb DEFAULT '{}'::jsonb)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
DECLARE v_actor uuid; v_role text; v_branch uuid; v_app text; v_replay jsonb; v_res jsonb; v_id uuid;
  v_subj person%ROWTYPE; v_gid uuid; v_g guardianship%ROWTYPE; v_reads jsonb := '[]'; v_blocked boolean := false; v_used jsonb := '{}'; v_missing jsonb := '[]';
BEGIN
  SELECT person_id, role, branch_id, application INTO v_actor, v_role, v_branch, v_app FROM _session_valid(current_user);
  IF v_actor IS NULL THEN RAISE EXCEPTION 'unauthenticated' USING ERRCODE = '28000'; END IF;
  v_replay := core_action_replay(p_request_id, 'record_consent', v_actor); IF v_replay IS NOT NULL THEN RETURN v_replay; END IF;
  BEGIN
    IF v_role NOT IN ('owner','manager','desk','guardian') THEN RAISE EXCEPTION 'role_not_allowed' USING ERRCODE = '42501'; END IF;
    SELECT * INTO v_subj FROM person WHERE id = p_person_id AND merged_into_id IS NULL; IF v_subj.id IS NULL THEN RAISE EXCEPTION 'person_not_found' USING ERRCODE = 'P0002'; END IF;
    v_reads := jsonb_build_array(jsonb_build_object('type','person','id',v_subj.id,'version',v_subj.version));
    IF v_role IN ('manager','desk') AND v_subj.branch_id <> v_branch THEN RAISE EXCEPTION 'cross_branch_denied' USING ERRCODE = '42501'; END IF;
    v_gid := p_guardian_id;
    IF v_role = 'guardian' AND p_person_id <> v_actor THEN
      v_gid := COALESCE(p_guardian_id, v_actor); IF v_gid <> v_actor THEN RAISE EXCEPTION 'guardian_mismatch' USING ERRCODE = '42501'; END IF;
    END IF;
    IF v_gid IS NOT NULL THEN
      SELECT * INTO v_g FROM guardianship g WHERE g.branch_id = v_subj.branch_id AND g.ward_id = p_person_id AND g.guardian_id = v_gid AND g.can_consent AND g.revoked_at IS NULL;
      IF v_g.id IS NULL THEN RAISE EXCEPTION 'guardian_not_authorized' USING ERRCODE = '42501'; END IF;
      v_reads := v_reads || jsonb_build_array(jsonb_build_object('type','guardianship','id',v_g.id,'version',v_g.version));
    END IF;
    SELECT blocked, facts_used, facts_missing INTO v_blocked, v_used, v_missing FROM core_check_facts('record_consent', v_subj.branch_id, p_person_id);
    IF v_blocked THEN RAISE EXCEPTION 'missing_required_fact' USING ERRCODE = '42501'; END IF;
    IF (v_used->'under_14'->>'value') = 'true' AND v_gid IS NULL THEN RAISE EXCEPTION 'minor_requires_guardian_consent' USING ERRCODE = '42501'; END IF;
    INSERT INTO consent (branch_id, person_id, guardian_id, purpose, basis) VALUES (v_subj.branch_id, p_person_id, v_gid, p_purpose, p_basis) RETURNING id INTO v_id;
    v_res := jsonb_build_object('ok', true, 'outcome', 'applied', 'consent_id', v_id, 'facts_missing', v_missing);
    PERFORM core_log_action(p_request_id, v_subj.branch_id, 'record_consent', v_actor, v_role, v_app, p_person_id, 'applied', v_reads, p_context, v_used, v_missing, NULL, NULL, v_res);
    RETURN v_res;
  EXCEPTION WHEN OTHERS THEN RETURN core_fail_action(p_request_id, COALESCE(v_subj.branch_id, v_branch), 'record_consent', v_actor, v_role, v_app, p_person_id, v_reads, p_context, v_used, v_missing, SQLSTATE, SQLERRM);
  END;
END $$;

CREATE FUNCTION withdraw_consent(p_request_id uuid, p_person_id uuid, p_purpose text, p_reason text DEFAULT '', p_context jsonb DEFAULT '{}'::jsonb)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
DECLARE v_actor uuid; v_role text; v_branch uuid; v_app text; v_replay jsonb; v_res jsonb;
  v_subj person%ROWTYPE; v_withdrawn int; v_cancelled int; v_reads jsonb := '[]';
BEGIN
  SELECT person_id, role, branch_id, application INTO v_actor, v_role, v_branch, v_app FROM _session_valid(current_user);
  IF v_actor IS NULL THEN RAISE EXCEPTION 'unauthenticated' USING ERRCODE = '28000'; END IF;
  v_replay := core_action_replay(p_request_id, 'withdraw_consent', v_actor); IF v_replay IS NOT NULL THEN RETURN v_replay; END IF;
  BEGIN
    IF v_role NOT IN ('owner','manager','desk','guardian') THEN RAISE EXCEPTION 'role_not_allowed' USING ERRCODE = '42501'; END IF;
    SELECT * INTO v_subj FROM person WHERE id = p_person_id; IF v_subj.id IS NULL THEN RAISE EXCEPTION 'person_not_found' USING ERRCODE = 'P0002'; END IF;
    v_reads := jsonb_build_array(jsonb_build_object('type','person','id',v_subj.id,'version',v_subj.version));
    IF v_role IN ('manager','desk') AND v_subj.branch_id <> v_branch THEN RAISE EXCEPTION 'cross_branch_denied' USING ERRCODE = '42501'; END IF;
    IF v_role = 'guardian' AND p_person_id <> v_actor AND NOT EXISTS (
      SELECT 1 FROM guardianship g WHERE g.branch_id = v_subj.branch_id AND g.ward_id = p_person_id AND g.guardian_id = v_actor AND g.can_consent AND g.revoked_at IS NULL
    ) THEN RAISE EXCEPTION 'guardian_not_authorized' USING ERRCODE = '42501'; END IF;
    UPDATE consent SET withdrawn_at = now(), version = version + 1 WHERE person_id = p_person_id AND purpose = p_purpose AND withdrawn_at IS NULL;
    GET DIAGNOSTICS v_withdrawn = ROW_COUNT; IF v_withdrawn = 0 THEN RAISE EXCEPTION 'consent_not_found' USING ERRCODE = '42501'; END IF;
    UPDATE outbox SET status = 'cancelled', version = version + 1, updated_at = now() WHERE person_id = p_person_id AND purpose = p_purpose AND status = 'pending';
    GET DIAGNOSTICS v_cancelled = ROW_COUNT;
    v_res := jsonb_build_object('ok', true, 'outcome', 'applied', 'withdrawn', v_withdrawn, 'cancelled_outbox', v_cancelled);
    PERFORM core_log_action(p_request_id, v_subj.branch_id, 'withdraw_consent', v_actor, v_role, v_app, p_person_id, 'applied', v_reads, p_context, '{}', '[]', NULL, NULL, v_res);
    RETURN v_res;
  EXCEPTION WHEN OTHERS THEN RETURN core_fail_action(p_request_id, COALESCE(v_subj.branch_id, v_branch), 'withdraw_consent', v_actor, v_role, v_app, p_person_id, v_reads, p_context, '{}', '[]', SQLSTATE, SQLERRM);
  END;
END $$;

CREATE FUNCTION record_claim(
  p_request_id uuid, p_subject uuid, p_name text, p_value jsonb, p_source text, p_kind text DEFAULT 'asserted',
  p_good_until timestamptz DEFAULT NULL, p_supersedes uuid[] DEFAULT NULL, p_reason text DEFAULT NULL, p_branch_id uuid DEFAULT NULL, p_context jsonb DEFAULT '{}'::jsonb
) RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
DECLARE v_actor uuid; v_role text; v_branch uuid; v_app text; v_tb uuid; v_replay jsonb; v_id uuid; v_res jsonb; v_reads jsonb := '[]';
BEGIN
  SELECT person_id, role, branch_id, application INTO v_actor, v_role, v_branch, v_app FROM _session_valid(current_user);
  IF v_actor IS NULL THEN RAISE EXCEPTION 'unauthenticated' USING ERRCODE = '28000'; END IF;
  v_replay := core_action_replay(p_request_id, 'record_claim', v_actor); IF v_replay IS NOT NULL THEN RETURN v_replay; END IF;
  v_tb := COALESCE(p_branch_id, (SELECT branch_id FROM person WHERE id = p_subject), v_branch);
  BEGIN
    IF v_role IN ('manager','desk') AND v_tb <> v_branch THEN RAISE EXCEPTION 'cross_branch_denied' USING ERRCODE = '42501';
    ELSIF v_role IN ('teacher','agent') AND p_subject <> v_actor THEN RAISE EXCEPTION 'subject_not_allowed' USING ERRCODE = '42501';
    ELSIF v_role = 'guardian' AND p_subject <> v_actor AND NOT EXISTS (SELECT 1 FROM guardianship g WHERE g.guardian_id = v_actor AND g.ward_id = p_subject AND g.revoked_at IS NULL) THEN RAISE EXCEPTION 'subject_not_allowed' USING ERRCODE = '42501'; END IF;
    SELECT COALESCE(jsonb_agg(jsonb_build_object('type','person','id',p.id,'version',p.version)), '[]'::jsonb) INTO v_reads FROM person p WHERE p.id = p_subject;
    INSERT INTO claim (branch_id, subject, name, value, kind, source, said_by, good_until, reason) VALUES (v_tb, p_subject, p_name, p_value, p_kind, p_source, v_actor, p_good_until, p_reason) RETURNING id INTO v_id;
    IF p_supersedes IS NOT NULL AND array_length(p_supersedes, 1) > 0 THEN
      UPDATE claim SET superseded_by = v_id, version = version + 1 WHERE id = ANY(p_supersedes) AND branch_id = v_tb AND subject = p_subject AND name = p_name AND superseded_by IS NULL;
    END IF;
    v_res := jsonb_build_object('ok', true, 'outcome', 'applied', 'claim_id', v_id);
    PERFORM core_log_action(p_request_id, v_tb, 'record_claim', v_actor, v_role, v_app, p_subject, 'applied', v_reads, p_context, '{}', '[]', NULL, NULL, v_res);
    RETURN v_res;
  EXCEPTION WHEN OTHERS THEN RETURN core_fail_action(p_request_id, v_branch, 'record_claim', v_actor, v_role, v_app, p_subject, v_reads, p_context, '{}', '[]', SQLSTATE, SQLERRM);
  END;
END $$;

CREATE FUNCTION queue_outbox(p_request_id uuid, p_person_id uuid, p_channel text, p_purpose text, p_payload jsonb, p_context jsonb DEFAULT '{}'::jsonb)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
DECLARE v_actor uuid; v_role text; v_branch uuid; v_app text; v_replay jsonb; v_id uuid; v_res jsonb;
  v_subj person%ROWTYPE; v_reads jsonb := '[]'; v_blocked boolean := false; v_used jsonb := '{}'; v_missing jsonb := '[]';
BEGIN
  SELECT person_id, role, branch_id, application INTO v_actor, v_role, v_branch, v_app FROM _session_valid(current_user);
  IF v_actor IS NULL THEN RAISE EXCEPTION 'unauthenticated' USING ERRCODE = '28000'; END IF;
  v_replay := core_action_replay(p_request_id, 'queue_outbox', v_actor); IF v_replay IS NOT NULL THEN RETURN v_replay; END IF;
  BEGIN
    IF v_role NOT IN ('owner','manager','desk') THEN RAISE EXCEPTION 'role_not_allowed' USING ERRCODE = '42501'; END IF;
    SELECT * INTO v_subj FROM person WHERE id = p_person_id AND merged_into_id IS NULL; IF v_subj.id IS NULL THEN RAISE EXCEPTION 'person_not_found' USING ERRCODE = 'P0002'; END IF;
    v_reads := jsonb_build_array(jsonb_build_object('type','person','id',v_subj.id,'version',v_subj.version));
    IF v_role <> 'owner' AND v_subj.branch_id <> v_branch THEN RAISE EXCEPTION 'cross_branch_denied' USING ERRCODE = '42501'; END IF;
    SELECT blocked, facts_used, facts_missing INTO v_blocked, v_used, v_missing FROM core_check_facts('queue_outbox', v_subj.branch_id, p_person_id);
    IF v_blocked THEN RAISE EXCEPTION 'missing_required_fact' USING ERRCODE = '42501'; END IF;
    IF NOT has_active_consent(p_person_id, p_purpose) THEN RAISE EXCEPTION 'consent_required' USING ERRCODE = '42501'; END IF;
    INSERT INTO outbox (branch_id, person_id, channel, purpose, payload, request_id) VALUES (v_subj.branch_id, p_person_id, p_channel, p_purpose, p_payload, p_request_id) RETURNING id INTO v_id;
    v_res := jsonb_build_object('ok', true, 'outcome', 'applied', 'outbox_id', v_id);
    PERFORM core_log_action(p_request_id, v_subj.branch_id, 'queue_outbox', v_actor, v_role, v_app, p_person_id, 'applied', v_reads, p_context, v_used, v_missing, NULL, NULL, v_res);
    RETURN v_res;
  EXCEPTION WHEN OTHERS THEN RETURN core_fail_action(p_request_id, COALESCE(v_subj.branch_id, v_branch), 'queue_outbox', v_actor, v_role, v_app, p_person_id, v_reads, p_context, v_used, v_missing, SQLSTATE, SQLERRM);
  END;
END $$;

-- 9. Default needed_fact rules matching ontology/studio.ontology.json & least-privilege grants
INSERT INTO needed_fact (action_name, fact_name, requirement, description) VALUES
  ('record_consent', 'under_14', 'should', 'Confirm minor status to enforce guardian consent rules'),
  ('queue_outbox', 'contact_target', 'must', 'Verified delivery target required before queuing a notice');

REVOKE ALL ON ALL TABLES IN SCHEMA public FROM PUBLIC;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA public FROM PUBLIC;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA studio_auth FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO studio_app, owner, manager, desk, teacher, guardian, agent;
GRANT SELECT ON ontology_meta, branch, person, guardianship, consent, claim, needed_fact, action_log, outbox, claim_state, gaps
  TO studio_app, owner, manager, desk, teacher, guardian, agent;
GRANT EXECUTE ON FUNCTION
  sign_in(text, boolean, text), sign_out(boolean), _session_valid(text), current_person_id(), current_app_role(), current_branch_id(),
  read_claim(uuid, text), has_active_consent(uuid, text),
  open_branch(uuid, text, text, jsonb), register_person(uuid, text, text, uuid, jsonb), merge_person(uuid, uuid, uuid, jsonb),
  set_guardian(uuid, uuid, uuid, text, boolean, boolean, jsonb), record_consent(uuid, uuid, text, text, uuid, jsonb),
  withdraw_consent(uuid, uuid, text, text, jsonb), record_claim(uuid, uuid, text, jsonb, text, text, timestamptz, uuid[], text, uuid, jsonb),
  queue_outbox(uuid, uuid, text, text, jsonb, jsonb)
TO studio_app, owner, manager, desk, teacher, guardian, agent;

COMMIT;
