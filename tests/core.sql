-- tests/core.sql: zero-framework PostgreSQL 17 acceptance suite for 001_core.sql
-- Runs on a clean database after 001_core.sql; INVENTED DATA ONLY.
\set ON_ERROR_STOP on

DO $$
DECLARE
  v_b1 uuid; v_b2 uuid;
  v_owner uuid; v_mgr1 uuid; v_desk1 uuid; v_tchr1 uuid; v_guard1 uuid; v_ward1 uuid; v_other1 uuid; v_agent1 uuid;
  v_dup1 uuid; v_c_person uuid; v_mgr2 uuid; v_guard2 uuid; v_ward2 uuid;
  t_owner text; t_mgr1 text; t_desk1 text; t_tchr1 text; t_guard1 text; t_agent1 text; t_mgr2 text; t_revoked text;
  v_res jsonb; v_res2 jsonb; v_req uuid; v_log action_log%ROWTYPE;
  v_cnt int; v_state text; v_val jsonb; v_claims jsonb; v_c1 uuid; v_c2 uuid;
  v_r text; v_tbl text; v_denied boolean;
BEGIN
  -- 1. Roles check: 6 NOLOGIN + 1 LOGIN app role, all NOBYPASSRLS
  SELECT COUNT(*) INTO v_cnt FROM pg_roles
  WHERE rolname IN ('owner','manager','desk','teacher','guardian','agent') AND NOT rolcanlogin AND NOT rolbypassrls AND NOT rolsuper;
  IF v_cnt <> 6 THEN RAISE EXCEPTION 'expected 6 NOLOGIN NOBYPASSRLS roles, got %', v_cnt; END IF;
  SELECT COUNT(*) INTO v_cnt FROM pg_roles WHERE rolname = 'studio_app' AND rolcanlogin AND NOT rolbypassrls AND NOT rolsuper;
  IF v_cnt <> 1 THEN RAISE EXCEPTION 'studio_app must be LOGIN NOBYPASSRLS'; END IF;

  SELECT branch_id, person_id, token INTO v_b1, v_owner, t_owner FROM studio_auth.bootstrap_owner('North Studio', 'Owner North', 'Asia/Seoul');

  -- 2. Direct writes MUST be refused for EVERY role on EVERY table
  FOREACH v_r IN ARRAY ARRAY['studio_app','owner','manager','desk','teacher','guardian','agent'] LOOP
    EXECUTE format('SET LOCAL ROLE %I', v_r);
    FOREACH v_tbl IN ARRAY ARRAY['branch','person','guardianship','consent','claim','needed_fact','action_log','outbox','ontology_meta'] LOOP
      v_denied := false; BEGIN EXECUTE format('DELETE FROM %I WHERE false', v_tbl); EXCEPTION WHEN insufficient_privilege THEN v_denied := true; END;
      IF NOT v_denied THEN RAISE EXCEPTION 'DELETE not refused for % on %', v_r, v_tbl; END IF;
      v_denied := false; BEGIN EXECUTE format('INSERT INTO %I DEFAULT VALUES', v_tbl); EXCEPTION WHEN insufficient_privilege THEN v_denied := true; END;
      IF NOT v_denied THEN RAISE EXCEPTION 'INSERT not refused for % on %', v_r, v_tbl; END IF;
    END LOOP;
    RESET ROLE;
  END LOOP;

  -- 3. Set up two branches and invented principals through actions only
  SET LOCAL ROLE studio_app;
  PERFORM sign_in(t_owner, true, 'studio-setup');
  v_b2       := (open_branch(gen_random_uuid(), 'South Studio', 'Asia/Seoul')->>'branch_id')::uuid;
  v_mgr1     := (register_person(gen_random_uuid(), 'Manager North', 'staff', v_b1)->>'person_id')::uuid;
  v_desk1    := (register_person(gen_random_uuid(), 'Desk North', 'staff', v_b1)->>'person_id')::uuid;
  v_tchr1    := (register_person(gen_random_uuid(), 'Teacher North', 'staff', v_b1)->>'person_id')::uuid;
  v_guard1   := (register_person(gen_random_uuid(), 'Guardian North', 'guardian', v_b1)->>'person_id')::uuid;
  v_ward1    := (register_person(gen_random_uuid(), 'Ward North', 'member', v_b1)->>'person_id')::uuid;
  v_other1   := (register_person(gen_random_uuid(), 'Other Member North', 'member', v_b1)->>'person_id')::uuid;
  v_dup1     := (register_person(gen_random_uuid(), 'Ward North Dup', 'member', v_b1)->>'person_id')::uuid;
  v_c_person := (register_person(gen_random_uuid(), 'Third Member North', 'member', v_b1)->>'person_id')::uuid;
  v_agent1   := (register_person(gen_random_uuid(), 'Bot North', 'agent', v_b1)->>'person_id')::uuid;
  v_mgr2     := (register_person(gen_random_uuid(), 'Manager South', 'staff', v_b2)->>'person_id')::uuid;
  v_guard2   := (register_person(gen_random_uuid(), 'Guardian South', 'guardian', v_b2)->>'person_id')::uuid;
  v_ward2    := (register_person(gen_random_uuid(), 'Ward South', 'member', v_b2)->>'person_id')::uuid;

  RESET ROLE;
  t_mgr1 := studio_auth.mint_token(v_mgr1, 'manager', v_b1);
  t_desk1 := studio_auth.mint_token(v_desk1, 'desk', v_b1);
  t_tchr1 := studio_auth.mint_token(v_tchr1, 'teacher', v_b1);
  t_guard1 := studio_auth.mint_token(v_guard1, 'guardian', v_b1);
  t_agent1 := studio_auth.mint_token(v_agent1, 'agent', v_b1);
  t_mgr2 := studio_auth.mint_token(v_mgr2, 'manager', v_b2);
  t_revoked := studio_auth.mint_token(v_owner, 'owner', v_b1);
  PERFORM studio_auth.revoke_token(t_revoked);

  -- 4. Forged settings MUST NOT raise rights
  SET LOCAL ROLE studio_app;
  PERFORM sign_out(true);
  IF (SELECT COUNT(*) FROM person) <> 0 THEN RAISE EXCEPTION 'unsigned-in saw rows'; END IF;
  v_denied := false; BEGIN PERFORM register_person(gen_random_uuid(), 'Intruder', 'member', v_b1); EXCEPTION WHEN SQLSTATE '28000' THEN v_denied := true; END;
  IF NOT v_denied THEN RAISE EXCEPTION 'unsigned-in action not rejected'; END IF;

  PERFORM set_config('app.person_id', v_owner::text, true);
  PERFORM set_config('app.role', 'owner', true);
  PERFORM set_config('app.branch_id', v_b1::text, true);
  PERFORM set_config('app.token_id', gen_random_uuid()::text, true);
  PERFORM set_config('app.application', 'forged-app', true);
  PERFORM set_config('app.session_sig', 'deadbeef', true);
  IF current_app_role() IS NOT NULL OR (SELECT COUNT(*) FROM person) <> 0 THEN RAISE EXCEPTION 'forged owner setting accepted'; END IF;
  v_denied := false; BEGIN PERFORM open_branch(gen_random_uuid(), 'Forged'); EXCEPTION WHEN SQLSTATE '28000' THEN v_denied := true; END;
  IF NOT v_denied THEN RAISE EXCEPTION 'forged owner action succeeded'; END IF;

  PERFORM sign_in(t_guard1, true, 'portal');
  IF current_app_role() <> 'guardian' THEN RAISE EXCEPTION 'guardian sign_in failed'; END IF;
  PERFORM set_config('app.role', 'owner', true);
  IF current_app_role() IS NOT NULL OR (SELECT COUNT(*) FROM person) <> 0 THEN RAISE EXCEPTION 'role escalation via SET succeeded'; END IF;

  v_denied := false; BEGIN PERFORM sign_in(t_revoked, true); EXCEPTION WHEN SQLSTATE '28000' THEN v_denied := true; END;
  IF NOT v_denied THEN RAISE EXCEPTION 'revoked token accepted'; END IF;
  v_denied := false; BEGIN PERFORM * FROM studio_auth.runtime_secret; EXCEPTION WHEN insufficient_privilege THEN v_denied := true; END;
  IF NOT v_denied THEN RAISE EXCEPTION 'studio_app read runtime_secret'; END IF;

  -- 5. Actions, idempotency, merge_person keeping both keys, decision lineage, halfway failure
  PERFORM sign_in(t_desk1, true, 'desk-web');
  v_req := gen_random_uuid();
  v_res := set_guardian(v_req, v_ward1, v_guard1, 'parent', true, true,
    jsonb_build_object('options_shown', jsonb_build_array('link_parent','skip'), 'chosen_option', 'link_parent'));
  IF NOT (v_res->>'ok')::boolean THEN RAISE EXCEPTION 'set_guardian failed: %', v_res; END IF;
  v_res2 := set_guardian(v_req, v_ward1, v_guard1, 'parent', true, true);
  IF v_res2 IS DISTINCT FROM v_res THEN RAISE EXCEPTION 'idempotent replay differed'; END IF;
  IF (SELECT COUNT(*) FROM guardianship WHERE ward_id = v_ward1) <> 1
     OR (SELECT COUNT(*) FROM action_log WHERE request_id = v_req) <> 1 THEN RAISE EXCEPTION 'idempotency violated'; END IF;

  -- Verify decision lineage stored on action_log
  SELECT * INTO v_log FROM action_log WHERE request_id = v_req;
  IF v_log.actor_id <> v_desk1 OR v_log.actor_role <> 'desk' OR v_log.application <> 'desk-web'
     OR v_log.ontology_version <> 1 OR v_log.chosen_option <> 'link_parent'
     OR jsonb_array_length(v_log.options_shown) <> 2 OR jsonb_array_length(v_log.objects_read) <> 2 THEN
    RAISE EXCEPTION 'decision lineage incomplete: %', row_to_json(v_log);
  END IF;

  -- merge_person keeps both keys, bumps version, is idempotent
  v_req := gen_random_uuid();
  v_res := merge_person(v_req, v_dup1, v_ward1);
  IF NOT (v_res->>'ok')::boolean OR merge_person(v_req, v_dup1, v_ward1) IS DISTINCT FROM v_res THEN RAISE EXCEPTION 'merge_person failed'; END IF;
  IF (SELECT COUNT(*) FROM person WHERE id IN (v_dup1, v_ward1)) <> 2
     OR (SELECT merged_into_id FROM person WHERE id = v_dup1) IS DISTINCT FROM v_ward1
     OR (SELECT version FROM person WHERE id = v_dup1) <> 2 THEN RAISE EXCEPTION 'merge_person state wrong'; END IF;

  -- Halfway failure in merge_person: step 1 writes, step 2 detects merged target -> rollback + failed log row
  v_req := gen_random_uuid();
  v_res := merge_person(v_req, v_c_person, v_dup1);
  IF (v_res->>'ok')::boolean OR (v_res->>'outcome') <> 'failed' THEN RAISE EXCEPTION 'expected halfway failure, got %', v_res; END IF;
  IF (SELECT merged_into_id FROM person WHERE id = v_c_person) IS NOT NULL THEN RAISE EXCEPTION 'halfway write NOT rolled back'; END IF;
  IF (SELECT COUNT(*) FROM action_log WHERE request_id = v_req AND outcome = 'failed') <> 1 THEN RAISE EXCEPTION 'halfway failure missing log row'; END IF;

  -- Mid-INSERT NOT NULL failure in register_person still leaves 1 failed log row
  v_req := gen_random_uuid();
  v_res := register_person(v_req, NULL, 'member', v_b1);
  IF (v_res->>'ok')::boolean OR (SELECT COUNT(*) FROM action_log WHERE request_id = v_req AND outcome = 'failed') <> 1 THEN
    RAISE EXCEPTION 'failed register_person missing log row';
  END IF;

  -- 6. Claims: all 6 computed states (unknown, not_applicable, guess, contradiction, stale, known)
  SELECT state, value INTO v_state, v_val FROM read_claim(v_ward1, 'never_set');
  IF v_state <> 'unknown' OR v_val IS NOT NULL THEN RAISE EXCEPTION 'unrecorded fact not unknown'; END IF;
  PERFORM record_claim(gen_random_uuid(), v_ward1, 'explicit_unk', NULL, 'intake', 'unknown');
  IF (SELECT state FROM read_claim(v_ward1, 'explicit_unk')) <> 'unknown' THEN RAISE EXCEPTION 'explicit unknown failed'; END IF;
  PERFORM record_claim(gen_random_uuid(), v_ward1, 'allergies', NULL, 'guardian', 'not_applicable');
  IF (SELECT state FROM read_claim(v_ward1, 'allergies')) <> 'not_applicable' THEN RAISE EXCEPTION 'not_applicable failed'; END IF;
  PERFORM record_claim(gen_random_uuid(), v_ward1, 'preferred_day', '"sat"'::jsonb, 'guess', 'guess');
  IF (SELECT state FROM read_claim(v_ward1, 'preferred_day')) <> 'guess' THEN RAISE EXCEPTION 'guess failed'; END IF;
  PERFORM record_claim(gen_random_uuid(), v_ward1, 'tier', '"basic"'::jsonb, 'import', 'asserted', now() - interval '1 hour');
  IF (SELECT state FROM read_claim(v_ward1, 'tier')) <> 'stale' THEN RAISE EXCEPTION 'stale failed'; END IF;

  v_c1 := (record_claim(gen_random_uuid(), v_ward1, 'level', '"beginner"'::jsonb, 'intake', 'asserted')->>'claim_id')::uuid;
  v_c2 := (record_claim(gen_random_uuid(), v_ward1, 'level', '"advanced"'::jsonb, 'teacher', 'asserted')->>'claim_id')::uuid;
  SELECT state, value, claims INTO v_state, v_val, v_claims FROM read_claim(v_ward1, 'level');
  IF v_state <> 'contradiction' OR v_val IS NOT NULL OR jsonb_array_length(v_claims) <> 2 THEN
    RAISE EXCEPTION 'contradiction did not show both: % / %', v_state, v_claims;
  END IF;
  PERFORM record_claim(gen_random_uuid(), v_ward1, 'level', '"intermediate"'::jsonb, 'override', 'asserted', NULL, ARRAY[v_c1, v_c2], 'confirmed');
  IF (SELECT state FROM read_claim(v_ward1, 'level')) <> 'known' THEN RAISE EXCEPTION 'resolved claim not known'; END IF;

  -- 7. needed_fact (should & must), gaps auto-clearing, and withdrawn consent stopping outbox
  v_res := record_consent(gen_random_uuid(), v_ward1, 'send_notice', 'written_v1', v_guard1);
  IF NOT (v_res->>'ok')::boolean THEN RAISE EXCEPTION 'record_consent failed: %', v_res; END IF;
  IF (SELECT COUNT(*) FROM gaps WHERE action_name = 'record_consent' AND fact_name = 'under_14') <> 1 THEN RAISE EXCEPTION 'expected gap for under_14'; END IF;
  PERFORM record_claim(gen_random_uuid(), v_ward1, 'under_14', 'false'::jsonb, 'guardian', 'asserted');
  IF (SELECT COUNT(*) FROM gaps WHERE action_name = 'record_consent' AND fact_name = 'under_14') <> 0 THEN RAISE EXCEPTION 'gap did not vanish'; END IF;

  v_res := queue_outbox(gen_random_uuid(), v_ward1, 'alimtalk', 'send_notice', '{"body":"hello"}'::jsonb);
  IF (v_res->>'ok')::boolean OR (v_res->>'error') <> 'missing_required_fact' THEN RAISE EXCEPTION 'must fact did not block'; END IF;
  PERFORM record_claim(gen_random_uuid(), v_ward1, 'contact_target', '"010-0000-0001"'::jsonb, 'guardian', 'asserted');
  v_res := queue_outbox(gen_random_uuid(), v_ward1, 'alimtalk', 'send_notice', '{"body":"hello"}'::jsonb);
  IF NOT (v_res->>'ok')::boolean OR NOT has_active_consent(v_ward1, 'send_notice') THEN RAISE EXCEPTION 'queue_outbox failed'; END IF;

  PERFORM sign_in(t_guard1, true, 'guardian-link');
  v_res := withdraw_consent(gen_random_uuid(), v_ward1, 'send_notice', 'parent_request');
  IF NOT (v_res->>'ok')::boolean OR (v_res->>'cancelled_outbox')::int <> 1 OR has_active_consent(v_ward1, 'send_notice') THEN
    RAISE EXCEPTION 'withdraw_consent failed: %', v_res;
  END IF;
  PERFORM sign_in(t_desk1, true, 'desk-web');
  IF (SELECT COUNT(*) FROM outbox WHERE person_id = v_ward1 AND status = 'pending') <> 0 THEN RAISE EXCEPTION 'pending outbox survived withdrawal'; END IF;
  v_res := queue_outbox(gen_random_uuid(), v_ward1, 'alimtalk', 'send_notice', '{"body":"blocked"}'::jsonb);
  IF (v_res->>'ok')::boolean OR (v_res->>'error') <> 'consent_required' THEN RAISE EXCEPTION 'withdrawn consent did not block'; END IF;

  -- Seed Branch 2 & self claims for teacher/agent so RLS tests prove 0 foreign rows per role
  PERFORM sign_in(t_mgr2, true, 'mgr-web');
  PERFORM set_guardian(gen_random_uuid(), v_ward2, v_guard2, 'parent', true, true);
  PERFORM record_consent(gen_random_uuid(), v_ward2, 'send_notice', 'written_v1', v_guard2);
  PERFORM record_claim(gen_random_uuid(), v_ward2, 'contact_target', '"010-0000-0002"'::jsonb, 'guardian', 'asserted');
  PERFORM queue_outbox(gen_random_uuid(), v_ward2, 'alimtalk', 'send_notice', '{"body":"south"}'::jsonb);
  PERFORM sign_in(t_tchr1, true, 'teacher-web'); PERFORM record_claim(gen_random_uuid(), v_tchr1, 'bio', '"piano"'::jsonb, 'staff', 'asserted');
  PERFORM sign_in(t_agent1, true, 'agent-cli'); PERFORM record_claim(gen_random_uuid(), v_agent1, 'note', '"ok"'::jsonb, 'guess', 'guess');

  -- 8. Row security isolation: EVERY role sees 0 rows that are not its own
  PERFORM sign_in(t_mgr1, true);
  IF (SELECT COUNT(*) FROM branch WHERE id <> v_b1) + (SELECT COUNT(*) FROM person WHERE branch_id <> v_b1)
     + (SELECT COUNT(*) FROM guardianship WHERE branch_id <> v_b1) + (SELECT COUNT(*) FROM consent WHERE branch_id <> v_b1)
     + (SELECT COUNT(*) FROM claim WHERE branch_id <> v_b1) + (SELECT COUNT(*) FROM action_log WHERE branch_id <> v_b1)
     + (SELECT COUNT(*) FROM outbox WHERE branch_id <> v_b1) <> 0 THEN RAISE EXCEPTION 'manager saw foreign branch rows'; END IF;

  PERFORM sign_in(t_desk1, true);
  IF (SELECT COUNT(*) FROM branch WHERE id <> v_b1) + (SELECT COUNT(*) FROM person WHERE branch_id <> v_b1)
     + (SELECT COUNT(*) FROM outbox WHERE branch_id <> v_b1) + (SELECT COUNT(*) FROM action_log WHERE actor_id <> v_desk1) <> 0 THEN
    RAISE EXCEPTION 'desk saw foreign rows';
  END IF;

  PERFORM sign_in(t_tchr1, true);
  IF (SELECT COUNT(*) FROM branch WHERE id <> v_b1) + (SELECT COUNT(*) FROM person WHERE id <> v_tchr1)
     + (SELECT COUNT(*) FROM guardianship) + (SELECT COUNT(*) FROM consent WHERE person_id <> v_tchr1)
     + (SELECT COUNT(*) FROM claim WHERE subject <> v_tchr1) + (SELECT COUNT(*) FROM action_log WHERE actor_id <> v_tchr1)
     + (SELECT COUNT(*) FROM outbox) <> 0 THEN RAISE EXCEPTION 'teacher saw foreign rows'; END IF;

  PERFORM sign_in(t_guard1, true);
  IF (SELECT COUNT(*) FROM branch WHERE id <> v_b1) + (SELECT COUNT(*) FROM person WHERE id NOT IN (v_guard1, v_ward1))
     + (SELECT COUNT(*) FROM guardianship WHERE guardian_id <> v_guard1) + (SELECT COUNT(*) FROM consent WHERE person_id NOT IN (v_guard1, v_ward1))
     + (SELECT COUNT(*) FROM claim WHERE subject NOT IN (v_guard1, v_ward1)) + (SELECT COUNT(*) FROM action_log WHERE actor_id <> v_guard1)
     + (SELECT COUNT(*) FROM outbox) <> 0 THEN RAISE EXCEPTION 'guardian saw foreign rows'; END IF;
  v_req := gen_random_uuid();
  v_res := register_person(v_req, 'Unauthorized', 'member', v_b1);
  IF (v_res->>'ok')::boolean OR (SELECT COUNT(*) FROM action_log WHERE request_id = v_req AND outcome = 'refused') <> 1 THEN
    RAISE EXCEPTION 'refused guardian action missing log row';
  END IF;

  PERFORM sign_in(t_agent1, true);
  IF (SELECT COUNT(*) FROM branch WHERE id <> v_b1) + (SELECT COUNT(*) FROM person WHERE id <> v_agent1)
     + (SELECT COUNT(*) FROM guardianship) + (SELECT COUNT(*) FROM consent)
     + (SELECT COUNT(*) FROM claim WHERE subject <> v_agent1) + (SELECT COUNT(*) FROM action_log WHERE actor_id <> v_agent1)
     + (SELECT COUNT(*) FROM outbox) <> 0 THEN RAISE EXCEPTION 'agent saw foreign rows'; END IF;

  PERFORM sign_in(t_owner, true);
  IF (SELECT COUNT(*) FROM branch) <> 2 THEN RAISE EXCEPTION 'owner did not see both branches'; END IF;
  RESET ROLE; SET LOCAL ROLE owner; PERFORM sign_in(t_guard1, true);
  IF (SELECT COUNT(*) FROM person) <> 0 THEN RAISE EXCEPTION 'SET ROLE owner with guardian token leaked rows'; END IF;
  RESET ROLE;

  -- 9. action_log append-only trigger blocks UPDATE/DELETE even as DB owner
  v_denied := false; BEGIN DELETE FROM action_log WHERE true; EXCEPTION WHEN SQLSTATE '55000' THEN v_denied := true; END;
  IF NOT v_denied THEN RAISE EXCEPTION 'action_log DELETE not blocked'; END IF;

  RAISE NOTICE 'ALL CORE TESTS PASSED';
END $$;
