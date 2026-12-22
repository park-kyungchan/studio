BEGIN;
CREATE SCHEMA IF NOT EXISTS raw;
REVOKE ALL ON SCHEMA raw FROM PUBLIC;
DO $$ DECLARE r text; BEGIN
  FOREACH r IN ARRAY ARRAY['studio_intake_writer','studio_raw_reader','studio_look_reader'] LOOP
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
      EXECUTE format('CREATE ROLE %I NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS', r);
    END IF;
  END LOOP;
END $$;

CREATE TABLE IF NOT EXISTS raw.blob (sha256 text PRIMARY KEY, size_bytes bigint NOT NULL CHECK (size_bytes >= 0), created_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE IF NOT EXISTS raw.store_meta (
  id boolean PRIMARY KEY DEFAULT true CHECK (id),
  store_id uuid NOT NULL DEFAULT gen_random_uuid(),
  generation bigint NOT NULL DEFAULT 0,
  state_token uuid NOT NULL DEFAULT gen_random_uuid(),
  prev_token uuid
);
ALTER TABLE raw.store_meta ADD COLUMN IF NOT EXISTS state_token uuid NOT NULL DEFAULT gen_random_uuid();
ALTER TABLE raw.store_meta ADD COLUMN IF NOT EXISTS prev_token uuid;
INSERT INTO raw.store_meta(id) VALUES (true) ON CONFLICT (id) DO NOTHING;
CREATE TABLE IF NOT EXISTS raw.import (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(), source text NOT NULL, imported_at timestamptz NOT NULL DEFAULT now(),
  actor text NOT NULL, purpose text NOT NULL DEFAULT 'unknown',
  state text NOT NULL DEFAULT 'open' CHECK (state IN ('open','committed','aborted')), committed_at timestamptz, aborted_at timestamptz
);
CREATE TABLE IF NOT EXISTS raw.file (
  id bigserial PRIMARY KEY, import_id uuid NOT NULL REFERENCES raw.import(id) ON DELETE CASCADE,
  rel_path text NOT NULL, sha256 text NOT NULL REFERENCES raw.blob(sha256), size_bytes bigint NOT NULL CHECK (size_bytes >= 0),
  kind text NOT NULL, read_status text NOT NULL, file_mtime timestamptz, taken_at text,
  place_status text NOT NULL DEFAULT 'absent' CHECK (place_status IN ('present','absent','unchecked')),
  extracted_text text, meta jsonb NOT NULL DEFAULT '{}'::jsonb, UNIQUE (import_id, rel_path)
);
ALTER TABLE raw.file DROP CONSTRAINT IF EXISTS file_place_status_check;
ALTER TABLE raw.file ADD CONSTRAINT file_place_status_check CHECK (place_status IN ('present','absent','unchecked'));
CREATE TABLE IF NOT EXISTS raw.sheet (
  id bigserial PRIMARY KEY, import_id uuid NOT NULL REFERENCES raw.import(id) ON DELETE CASCADE,
  file_id bigint NOT NULL REFERENCES raw.file(id) ON DELETE CASCADE, sheet_index int NOT NULL, sheet_name text NOT NULL, header_row_count int NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS raw.cell (
  id bigserial PRIMARY KEY, import_id uuid NOT NULL REFERENCES raw.import(id) ON DELETE CASCADE,
  sheet_id bigint NOT NULL REFERENCES raw.sheet(id) ON DELETE CASCADE, row_num int NOT NULL, col_num int NOT NULL, col_ref text NOT NULL,
  raw_value text, formula text, is_formula boolean NOT NULL DEFAULT false, is_merged boolean NOT NULL DEFAULT false, merge_range text, is_header boolean NOT NULL DEFAULT false
);
CREATE INDEX IF NOT EXISTS idx_raw_cell_sheet ON raw.cell(import_id, sheet_id, row_num, col_num);
CREATE TABLE IF NOT EXISTS raw.chat_message (
  id bigserial PRIMARY KEY, import_id uuid NOT NULL REFERENCES raw.import(id) ON DELETE CASCADE,
  file_id bigint NOT NULL REFERENCES raw.file(id) ON DELETE CASCADE, seq int NOT NULL, sent_at_text text NOT NULL, sender text NOT NULL, body text NOT NULL
);
CREATE TABLE IF NOT EXISTS raw.look_file (
  id bigserial PRIMARY KEY, import_id uuid NOT NULL REFERENCES raw.import(id) ON DELETE CASCADE, rel_path text NOT NULL, sha256 text NOT NULL,
  size_bytes bigint NOT NULL, kind text NOT NULL, read_status text NOT NULL, file_mtime timestamptz, taken_at text, place_status text NOT NULL
);
CREATE TABLE IF NOT EXISTS raw.look_table (
  id bigserial PRIMARY KEY, import_id uuid NOT NULL REFERENCES raw.import(id) ON DELETE CASCADE, rel_path text NOT NULL,
  sheet_name text NOT NULL, row_count int NOT NULL, header_row_count int NOT NULL, columns jsonb NOT NULL, likely_keys jsonb NOT NULL,
  truncated boolean NOT NULL DEFAULT false
);
ALTER TABLE raw.look_table ADD COLUMN IF NOT EXISTS truncated boolean NOT NULL DEFAULT false;
CREATE TABLE IF NOT EXISTS raw.look_finding (
  id bigserial PRIMARY KEY, import_id uuid NOT NULL REFERENCES raw.import(id) ON DELETE CASCADE,
  kind text NOT NULL, is_guess boolean NOT NULL DEFAULT false, summary text NOT NULL, detail jsonb NOT NULL DEFAULT '{}'::jsonb
);

CREATE OR REPLACE VIEW raw.v_look_imports WITH (security_invoker = true) AS
SELECT i.id, i.source, i.imported_at, i.actor, i.purpose, i.state, i.committed_at, (SELECT count(*) FROM raw.look_file f WHERE f.import_id = i.id) AS file_count FROM raw.import i;
CREATE OR REPLACE VIEW raw.v_committed_imports WITH (security_invoker = true) AS SELECT * FROM raw.v_look_imports WHERE state = 'committed';
CREATE OR REPLACE VIEW raw.v_look_files WITH (security_invoker = true) AS SELECT import_id, rel_path, sha256, size_bytes, kind, read_status, file_mtime, taken_at, place_status FROM raw.look_file;
CREATE OR REPLACE VIEW raw.v_look_tables WITH (security_invoker = true) AS SELECT import_id, rel_path, sheet_name, row_count, header_row_count, columns, likely_keys, truncated FROM raw.look_table;
CREATE OR REPLACE VIEW raw.v_look_findings WITH (security_invoker = true) AS SELECT id, import_id, kind, is_guess, summary, detail FROM raw.look_finding;

DROP FUNCTION IF EXISTS raw.store_identity();
CREATE OR REPLACE FUNCTION raw.store_identity()
RETURNS TABLE(store_id uuid, generation bigint, state_token uuid, prev_token uuid) LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, raw AS $$
  SELECT store_id, generation, state_token, prev_token FROM raw.store_meta WHERE id = true;
$$;

CREATE OR REPLACE FUNCTION raw.open_import(p_source text, p_actor text, p_purpose text DEFAULT 'unknown')
RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, raw AS $$
DECLARE v_id uuid; BEGIN
  UPDATE raw.store_meta SET prev_token = state_token, state_token = gen_random_uuid(), generation = generation + 1 WHERE id = true;
  INSERT INTO raw.import(source, actor, purpose, state)
  VALUES (p_source, COALESCE(NULLIF(trim(p_actor),''),'unknown'), COALESCE(NULLIF(trim(p_purpose),''),'unknown'), 'open') RETURNING id INTO v_id;
  RETURN v_id;
END $$;

CREATE OR REPLACE FUNCTION raw.add_file(
  p_import_id uuid, p_rel_path text, p_sha256 text, p_size bigint, p_kind text, p_read_status text,
  p_mtime timestamptz, p_taken_at text, p_place_status text, p_extracted_text text, p_meta jsonb
) RETURNS bigint LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, raw AS $$
DECLARE v_id bigint; BEGIN
  IF NOT EXISTS (SELECT 1 FROM raw.import WHERE id = p_import_id AND state = 'open') THEN RAISE EXCEPTION 'import_not_open' USING ERRCODE = 'P0002'; END IF;
  INSERT INTO raw.blob(sha256, size_bytes) VALUES (p_sha256, p_size) ON CONFLICT (sha256) DO NOTHING;
  INSERT INTO raw.file(import_id,rel_path,sha256,size_bytes,kind,read_status,file_mtime,taken_at,place_status,extracted_text,meta)
  VALUES (p_import_id,p_rel_path,p_sha256,p_size,p_kind,p_read_status,p_mtime,p_taken_at,p_place_status,p_extracted_text,COALESCE(p_meta,'{}'::jsonb)) RETURNING id INTO v_id;
  INSERT INTO raw.look_file(import_id,rel_path,sha256,size_bytes,kind,read_status,file_mtime,taken_at,place_status)
  VALUES (p_import_id,p_rel_path,p_sha256,p_size,p_kind,p_read_status,p_mtime,p_taken_at,p_place_status);
  RETURN v_id;
END $$;

CREATE OR REPLACE FUNCTION raw.add_sheet_cells(p_import_id uuid, p_file_id bigint, p_idx int, p_name text, p_hdr int, p_cells jsonb)
RETURNS bigint LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, raw AS $$
DECLARE v_sid bigint; BEGIN
  IF NOT EXISTS (SELECT 1 FROM raw.import WHERE id = p_import_id AND state = 'open') THEN RAISE EXCEPTION 'import_not_open' USING ERRCODE = 'P0002'; END IF;
  IF NOT EXISTS (SELECT 1 FROM raw.file WHERE id = p_file_id AND import_id = p_import_id) THEN RAISE EXCEPTION 'file_not_in_import' USING ERRCODE = 'P0002'; END IF;
  INSERT INTO raw.sheet(import_id,file_id,sheet_index,sheet_name,header_row_count) VALUES (p_import_id,p_file_id,p_idx,p_name,p_hdr) RETURNING id INTO v_sid;
  INSERT INTO raw.cell(import_id,sheet_id,row_num,col_num,col_ref,raw_value,formula,is_formula,is_merged,merge_range,is_header)
  SELECT p_import_id,v_sid,x.r,x.c,x.ref,x.v,x.f,COALESCE(x.isf,false),COALESCE(x.ism,false),x.mr,COALESCE(x.ish,false)
  FROM jsonb_to_recordset(p_cells) AS x(r int,c int,ref text,v text,f text,isf boolean,ism boolean,mr text,ish boolean);
  RETURN v_sid;
END $$;

CREATE OR REPLACE FUNCTION raw.add_messages(p_import_id uuid, p_file_id bigint, p_msgs jsonb)
RETURNS int LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, raw AS $$
DECLARE v_n int; BEGIN
  IF NOT EXISTS (SELECT 1 FROM raw.import WHERE id = p_import_id AND state = 'open') THEN RAISE EXCEPTION 'import_not_open' USING ERRCODE = 'P0002'; END IF;
  IF NOT EXISTS (SELECT 1 FROM raw.file WHERE id = p_file_id AND import_id = p_import_id) THEN RAISE EXCEPTION 'file_not_in_import' USING ERRCODE = 'P0002'; END IF;
  INSERT INTO raw.chat_message(import_id,file_id,seq,sent_at_text,sender,body)
  SELECT p_import_id,p_file_id,x.seq,x.t,x.s,x.b FROM jsonb_to_recordset(p_msgs) AS x(seq int,t text,s text,b text);
  GET DIAGNOSTICS v_n = ROW_COUNT; RETURN v_n;
END $$;

CREATE OR REPLACE FUNCTION raw.save_look(p_import_id uuid, p_tables jsonb, p_findings jsonb)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, raw AS $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM raw.import WHERE id = p_import_id AND state = 'open') THEN RAISE EXCEPTION 'import_not_open' USING ERRCODE = 'P0002'; END IF;
  INSERT INTO raw.look_table(import_id,rel_path,sheet_name,row_count,header_row_count,columns,likely_keys,truncated)
  SELECT p_import_id,x.rel_path,x.sheet_name,x.row_count,x.header_row_count,x.columns,x.likely_keys,COALESCE(x.truncated,false)
  FROM jsonb_to_recordset(p_tables) AS x(rel_path text,sheet_name text,row_count int,header_row_count int,columns jsonb,likely_keys jsonb,truncated boolean);
  INSERT INTO raw.look_finding(import_id,kind,is_guess,summary,detail)
  SELECT p_import_id,x.kind,COALESCE(x.is_guess,false),x.summary,COALESCE(x.detail,'{}'::jsonb)
  FROM jsonb_to_recordset(p_findings) AS x(kind text,is_guess boolean,summary text,detail jsonb);
END $$;

CREATE OR REPLACE FUNCTION raw.orphan_blobs(p_shas jsonb)
RETURNS jsonb LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, raw AS $$
  SELECT COALESCE(jsonb_agg(s), '[]'::jsonb)
  FROM jsonb_array_elements_text(COALESCE(p_shas, '[]'::jsonb)) AS s
  WHERE NOT EXISTS (SELECT 1 FROM raw.blob b WHERE b.sha256 = s);
$$;

CREATE OR REPLACE FUNCTION raw.confirm_import(p_import_id uuid)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, raw AS $$ BEGIN
  UPDATE raw.import SET state = 'committed', committed_at = now() WHERE id = p_import_id AND state = 'open';
  IF NOT FOUND THEN RAISE EXCEPTION 'import_not_open' USING ERRCODE = 'P0002'; END IF; RETURN true;
END $$;

CREATE OR REPLACE FUNCTION raw._purge_import(p_import_id uuid, p_only_open boolean)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, raw AS $$
DECLARE v_shas text[]; v_del text[]; v_f int; v_s int; v_c int; v_m int; v_st text; BEGIN
  UPDATE raw.store_meta SET prev_token = state_token, state_token = gen_random_uuid(), generation = generation + 1 WHERE id = true;
  SELECT state INTO v_st FROM raw.import WHERE id = p_import_id FOR UPDATE;
  IF v_st IS NULL THEN RAISE EXCEPTION 'import_not_found' USING ERRCODE = 'P0002'; END IF;
  IF p_only_open AND v_st <> 'open' THEN RAISE EXCEPTION 'import_not_open' USING ERRCODE = 'P0002'; END IF;
  IF p_only_open THEN UPDATE raw.import SET state = 'aborted', aborted_at = now() WHERE id = p_import_id; END IF;
  SELECT COALESCE(array_agg(DISTINCT sha256),ARRAY[]::text[]), count(*) INTO v_shas, v_f FROM raw.file WHERE import_id = p_import_id;
  SELECT count(*) INTO v_s FROM raw.sheet WHERE import_id = p_import_id;
  SELECT count(*) INTO v_c FROM raw.cell WHERE import_id = p_import_id;
  SELECT count(*) INTO v_m FROM raw.chat_message WHERE import_id = p_import_id;
  DELETE FROM raw.import WHERE id = p_import_id;
  WITH gone AS (DELETE FROM raw.blob b WHERE b.sha256 = ANY(v_shas) AND NOT EXISTS (SELECT 1 FROM raw.file f WHERE f.sha256 = b.sha256) RETURNING b.sha256)
  SELECT COALESCE(array_agg(sha256),ARRAY[]::text[]) INTO v_del FROM gone;
  RETURN jsonb_build_object('import_id',p_import_id::text,'prior_state',v_st,'deleted_files',v_f,'deleted_sheets',v_s,'deleted_cells',v_c,
    'deleted_messages',v_m,'removed_sha256s',to_jsonb(v_del),'removed_blobs',COALESCE(array_length(v_del,1),0),
    'kept_shared_blobs',COALESCE(array_length(v_shas,1),0)-COALESCE(array_length(v_del,1),0));
END $$;

CREATE OR REPLACE FUNCTION raw.abort_import(p_import_id uuid) RETURNS jsonb LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, raw AS $$ SELECT raw._purge_import(p_import_id, true); $$;
CREATE OR REPLACE FUNCTION raw.destroy_import(p_import_id uuid) RETURNS jsonb LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, raw AS $$ SELECT raw._purge_import(p_import_id, false); $$;

REVOKE ALL ON ALL TABLES IN SCHEMA raw FROM PUBLIC; REVOKE ALL ON ALL FUNCTIONS IN SCHEMA raw FROM PUBLIC;
GRANT USAGE ON SCHEMA raw TO studio_intake_writer, studio_raw_reader, studio_look_reader;
GRANT SELECT ON raw.blob,raw.import,raw.file,raw.sheet,raw.cell,raw.chat_message,raw.look_file,raw.look_table,raw.look_finding,
  raw.v_look_imports,raw.v_committed_imports,raw.v_look_files,raw.v_look_tables,raw.v_look_findings TO studio_raw_reader;
GRANT SELECT ON raw.import,raw.look_file,raw.look_table,raw.look_finding,
  raw.v_look_imports,raw.v_committed_imports,raw.v_look_files,raw.v_look_tables,raw.v_look_findings TO studio_look_reader;
GRANT EXECUTE ON FUNCTION raw.store_identity() TO studio_intake_writer, studio_raw_reader;
GRANT EXECUTE ON FUNCTION raw.open_import(text,text,text), raw.add_file(uuid,text,text,bigint,text,text,timestamptz,text,text,text,jsonb),
  raw.add_sheet_cells(uuid,bigint,int,text,int,jsonb), raw.add_messages(uuid,bigint,jsonb), raw.save_look(uuid,jsonb,jsonb),
  raw.orphan_blobs(jsonb), raw.confirm_import(uuid), raw.abort_import(uuid), raw.destroy_import(uuid) TO studio_intake_writer;
COMMIT;
