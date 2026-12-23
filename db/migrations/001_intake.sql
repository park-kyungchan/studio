BEGIN;
CREATE SCHEMA IF NOT EXISTS raw; REVOKE ALL ON SCHEMA raw FROM PUBLIC;
DO $$ DECLARE r text; BEGIN FOREACH r IN ARRAY ARRAY['studio_intake_writer','studio_raw_reader','studio_look_reader'] LOOP
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname=r) THEN EXECUTE format('CREATE ROLE %I NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS', r); END IF;
END LOOP; END $$;
CREATE TABLE IF NOT EXISTS raw.import (id uuid PRIMARY KEY DEFAULT gen_random_uuid(), source text NOT NULL, imported_at timestamptz NOT NULL DEFAULT now(), actor text NOT NULL, purpose text NOT NULL DEFAULT 'unknown', state text NOT NULL DEFAULT 'open' CHECK (state IN ('open','committed','aborted')), committed_at timestamptz);
CREATE TABLE IF NOT EXISTS raw.file (id bigserial PRIMARY KEY, import_id uuid NOT NULL REFERENCES raw.import(id) ON DELETE CASCADE, rel_path text NOT NULL, sha256 text NOT NULL, size_bytes bigint NOT NULL CHECK (size_bytes>=0), kind text NOT NULL, read_status text NOT NULL, file_mtime timestamptz, taken_at text, place_status text NOT NULL DEFAULT 'absent' CHECK (place_status IN ('present','absent','unchecked')), extracted_text text, meta jsonb NOT NULL DEFAULT '{}'::jsonb, UNIQUE(import_id, rel_path));
CREATE INDEX IF NOT EXISTS idx_raw_file_sha ON raw.file(sha256);
CREATE TABLE IF NOT EXISTS raw.sheet (id bigserial PRIMARY KEY, import_id uuid NOT NULL REFERENCES raw.import(id) ON DELETE CASCADE, file_id bigint NOT NULL REFERENCES raw.file(id) ON DELETE CASCADE, sheet_index int NOT NULL, sheet_name text NOT NULL, header_row_count int NOT NULL DEFAULT 1, truncated boolean NOT NULL DEFAULT false, is_hidden boolean NOT NULL DEFAULT false);
ALTER TABLE raw.sheet ADD COLUMN IF NOT EXISTS is_hidden boolean NOT NULL DEFAULT false;
CREATE TABLE IF NOT EXISTS raw.sheet_col (import_id uuid NOT NULL REFERENCES raw.import(id) ON DELETE CASCADE, sheet_id bigint NOT NULL REFERENCES raw.sheet(id) ON DELETE CASCADE, col_num int NOT NULL, col_name text NOT NULL, PRIMARY KEY(sheet_id, col_num));
CREATE TABLE IF NOT EXISTS raw.cell (id bigserial PRIMARY KEY, import_id uuid NOT NULL REFERENCES raw.import(id) ON DELETE CASCADE, sheet_id bigint NOT NULL REFERENCES raw.sheet(id) ON DELETE CASCADE, row_num int NOT NULL, col_num int NOT NULL, col_ref text NOT NULL, raw_value text, formula text, is_formula boolean NOT NULL DEFAULT false, is_merged boolean NOT NULL DEFAULT false, merge_range text, is_header boolean NOT NULL DEFAULT false);
CREATE INDEX IF NOT EXISTS idx_raw_cell_sheet ON raw.cell(sheet_id, row_num, col_num); CREATE INDEX IF NOT EXISTS idx_raw_cell_imp ON raw.cell(import_id, sheet_id);
CREATE TABLE IF NOT EXISTS raw.chat_message (id bigserial PRIMARY KEY, import_id uuid NOT NULL REFERENCES raw.import(id) ON DELETE CASCADE, file_id bigint NOT NULL REFERENCES raw.file(id) ON DELETE CASCADE, seq int NOT NULL, sent_at_text text NOT NULL, sender text NOT NULL, body text NOT NULL);
CREATE TABLE IF NOT EXISTS raw.look_file (id bigserial PRIMARY KEY, import_id uuid NOT NULL REFERENCES raw.import(id) ON DELETE CASCADE, file_id bigint NOT NULL REFERENCES raw.file(id) ON DELETE CASCADE, rel_path text NOT NULL, sha256 text NOT NULL, size_bytes bigint NOT NULL, kind text NOT NULL, read_status text NOT NULL, file_mtime timestamptz, taken_at text, place_status text NOT NULL, read_reason text);
ALTER TABLE raw.look_file ADD COLUMN IF NOT EXISTS read_reason text;
CREATE TABLE IF NOT EXISTS raw.look_table (id bigserial PRIMARY KEY, import_id uuid NOT NULL REFERENCES raw.import(id) ON DELETE CASCADE, sheet_id bigint NOT NULL REFERENCES raw.sheet(id) ON DELETE CASCADE, rel_path text NOT NULL, sheet_name text NOT NULL, row_count int NOT NULL, header_row_count int NOT NULL, columns jsonb NOT NULL, likely_keys jsonb NOT NULL, truncated boolean NOT NULL DEFAULT false, is_hidden boolean NOT NULL DEFAULT false);
ALTER TABLE raw.look_table ADD COLUMN IF NOT EXISTS is_hidden boolean NOT NULL DEFAULT false;
CREATE TABLE IF NOT EXISTS raw.look_finding (id bigserial PRIMARY KEY, import_id uuid NOT NULL REFERENCES raw.import(id) ON DELETE CASCADE, kind text NOT NULL, is_guess boolean NOT NULL DEFAULT false, summary text NOT NULL, detail jsonb NOT NULL DEFAULT '{}'::jsonb);
CREATE TABLE IF NOT EXISTS raw.look_stat (import_id uuid NOT NULL REFERENCES raw.import(id) ON DELETE CASCADE, kind text NOT NULL, emitted int NOT NULL DEFAULT 0, omitted int NOT NULL DEFAULT 0, PRIMARY KEY(import_id, kind));
CREATE OR REPLACE VIEW raw.v_look_imports WITH (security_invoker=true) AS SELECT i.id,i.source,i.imported_at,i.actor,i.purpose,i.state,i.committed_at,(SELECT count(*) FROM raw.look_file f WHERE f.import_id=i.id) AS file_count FROM raw.import i;
CREATE OR REPLACE VIEW raw.v_committed_imports WITH (security_invoker=true) AS SELECT * FROM raw.v_look_imports WHERE state='committed';
CREATE OR REPLACE VIEW raw.v_look_files WITH (security_invoker=true) AS SELECT import_id,rel_path,sha256,size_bytes,kind,read_status,file_mtime,taken_at,place_status,read_reason FROM raw.look_file;
CREATE OR REPLACE VIEW raw.v_look_tables WITH (security_invoker=true) AS SELECT import_id,rel_path,sheet_name,row_count,header_row_count,columns,likely_keys,truncated,is_hidden FROM raw.look_table;
CREATE OR REPLACE VIEW raw.v_look_findings WITH (security_invoker=true) AS SELECT id,import_id,kind,is_guess,summary,detail FROM raw.look_finding;
CREATE OR REPLACE FUNCTION raw._val_kind(v text, isf boolean) RETURNS text LANGUAGE sql IMMUTABLE AS $$ SELECT CASE WHEN isf THEN 'formula' WHEN length(v)>64 THEN 'text' WHEN btrim(v,E' \t\r\n')~'^01[016789][-\s]?\d{3,4}[-\s]?\d{4}$' THEN 'phone' WHEN btrim(v,E' \t\r\n')~'^([₩￦]?\s*-?\d{1,3}(,\d{3})*(\s*원)?|-?\d+\s*원)$' THEN 'money' WHEN btrim(v,E' \t\r\n')~'^\d{4}[-./]\d{1,2}[-./]\d{1,2}' THEN 'date' WHEN btrim(v,E' \t\r\n')~'^-?\d+(\.\d+)?$' THEN 'number' ELSE 'text' END; $$;
CREATE OR REPLACE FUNCTION raw._norm_val(v text, k text) RETURNS text LANGUAGE sql IMMUTABLE AS $$ SELECT CASE WHEN length(v)>256 THEN '__h:'||md5(lower(regexp_replace(btrim(v,E' \t\r\n'),'\s+',' ','g'))) WHEN k='phone' OR (length(v)<=20 AND btrim(v,E' \t\r\n')~'^01[016789][-\s]?\d{3,4}[-\s]?\d{4}$') THEN regexp_replace(btrim(v,E' \t\r\n'),'[-\s]','','g') WHEN k IN ('money','number') OR (length(v)<=32 AND btrim(v,E' \t\r\n')~'^([₩￦]?\s*-?\d{1,3}(,\d{3})*(\s*원)?|-?\d+\s*원)$') THEN regexp_replace(btrim(v,E' \t\r\n'),'[₩￦원,\s]','','g') ELSE lower(regexp_replace(btrim(v,E' \t\r\n'),'\s+',' ','g')) END; $$;
CREATE OR REPLACE FUNCTION raw._kind_ko(k text) RETURNS text LANGUAGE sql IMMUTABLE AS $$ SELECT CASE k WHEN 'contradiction' THEN '값 충돌' WHEN 'not_read' THEN '읽지 않음' WHEN 'safety_skip' THEN '안전 건너뜀' WHEN 'duplicate_row' THEN '중복 행' WHEN 'duplicate_file' THEN '중복 파일' WHEN 'empty' THEN '빈 곳' WHEN 'similar_row' THEN '비슷한 행' WHEN 'analysis_incomplete' THEN '비교 미완료' ELSE k END; $$;
CREATE OR REPLACE FUNCTION raw._need_open(p_imp uuid) RETURNS void LANGUAGE plpgsql AS $$ BEGIN IF NOT EXISTS (SELECT 1 FROM raw.import WHERE id=p_imp AND state='open') THEN RAISE EXCEPTION 'import_not_open' USING ERRCODE='P0002'; END IF; END $$;
CREATE OR REPLACE FUNCTION raw.open_import(p_source text, p_actor text, p_purpose text DEFAULT 'unknown') RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,raw AS $$ DECLARE v_id uuid; BEGIN INSERT INTO raw.import(source,actor,purpose,state) VALUES (p_source,COALESCE(NULLIF(trim(p_actor),''),'unknown'),COALESCE(NULLIF(trim(p_purpose),''),'unknown'),'open') RETURNING id INTO v_id; RETURN v_id; END $$;
CREATE OR REPLACE FUNCTION raw.add_file(p_imp uuid, p_rel text, p_sha text, p_sz bigint, p_kind text, p_rs text, p_mt timestamptz, p_tk text, p_pl text, p_txt text, p_meta jsonb) RETURNS bigint LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,raw AS $$ DECLARE v_id bigint; v_rsn text; BEGIN PERFORM raw._need_open(p_imp);
  v_rsn := NULLIF(btrim(COALESCE(p_meta->>'reason',''), E' \t\r\n'), '');
  INSERT INTO raw.file(import_id,rel_path,sha256,size_bytes,kind,read_status,file_mtime,taken_at,place_status,extracted_text,meta) VALUES (p_imp,p_rel,p_sha,p_sz,p_kind,p_rs,p_mt,p_tk,p_pl,p_txt,COALESCE(p_meta,'{}'::jsonb)) RETURNING id INTO v_id;
  INSERT INTO raw.look_file(import_id,file_id,rel_path,sha256,size_bytes,kind,read_status,file_mtime,taken_at,place_status,read_reason) VALUES (p_imp,v_id,p_rel,p_sha,p_sz,p_kind,p_rs,p_mt,p_tk,p_pl,v_rsn); RETURN v_id; END $$;
CREATE OR REPLACE FUNCTION raw.finish_file(p_imp uuid, p_fid bigint, p_kind text, p_rs text, p_tk text, p_pl text, p_txt text, p_meta jsonb) RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,raw AS $$ DECLARE v_rsn text; BEGIN PERFORM raw._need_open(p_imp);
  v_rsn := NULLIF(btrim(COALESCE(p_meta->>'reason',''), E' \t\r\n'), '');
  UPDATE raw.file SET kind=p_kind,read_status=p_rs,taken_at=p_tk,place_status=p_pl,extracted_text=p_txt,meta=COALESCE(p_meta,'{}'::jsonb) WHERE id=p_fid AND import_id=p_imp; IF NOT FOUND THEN RAISE EXCEPTION 'file_not_in_import' USING ERRCODE='P0002'; END IF;
  UPDATE raw.look_file SET kind=p_kind,read_status=p_rs,taken_at=p_tk,place_status=p_pl,read_reason=v_rsn WHERE file_id=p_fid AND import_id=p_imp; END $$;
DROP FUNCTION IF EXISTS raw.add_sheet(uuid,bigint,int,text,int,jsonb,boolean);
CREATE OR REPLACE FUNCTION raw.add_sheet(p_imp uuid, p_fid bigint, p_idx int, p_name text, p_hdr int, p_cols jsonb, p_trunc boolean DEFAULT false, p_hidden boolean DEFAULT false) RETURNS bigint LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,raw AS $$ DECLARE v_sid bigint; BEGIN PERFORM raw._need_open(p_imp);
  IF NOT EXISTS (SELECT 1 FROM raw.file WHERE id=p_fid AND import_id=p_imp) THEN RAISE EXCEPTION 'file_not_in_import' USING ERRCODE='P0002'; END IF;
  INSERT INTO raw.sheet(import_id,file_id,sheet_index,sheet_name,header_row_count,truncated,is_hidden) VALUES (p_imp,p_fid,p_idx,p_name,p_hdr,COALESCE(p_trunc,false),COALESCE(p_hidden,false)) RETURNING id INTO v_sid;
  INSERT INTO raw.sheet_col(import_id,sheet_id,col_num,col_name) SELECT p_imp,v_sid,x.c,x.name FROM jsonb_to_recordset(COALESCE(p_cols,'[]'::jsonb)) AS x(c int,name text) ON CONFLICT DO NOTHING; RETURN v_sid; END $$;
CREATE OR REPLACE FUNCTION raw.add_cells(p_imp uuid, p_sid bigint, p_cells jsonb) RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,raw AS $$ BEGIN PERFORM raw._need_open(p_imp);
  IF NOT EXISTS (SELECT 1 FROM raw.sheet WHERE id=p_sid AND import_id=p_imp) THEN RAISE EXCEPTION 'sheet_not_in_import' USING ERRCODE='P0002'; END IF;
  INSERT INTO raw.cell(import_id,sheet_id,row_num,col_num,col_ref,raw_value,formula,is_formula,is_merged,merge_range,is_header) SELECT p_imp,p_sid,x.r,x.c,x.ref,x.v,x.f,COALESCE(x.isf,false),COALESCE(x.ism,false),x.mr,COALESCE(x.ish,false) FROM jsonb_to_recordset(p_cells) AS x(r int,c int,ref text,v text,f text,isf boolean,ism boolean,mr text,ish boolean); END $$;
CREATE OR REPLACE FUNCTION raw.mark_sheet_truncated(p_imp uuid, p_sid bigint) RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,raw AS $$ BEGIN PERFORM raw._need_open(p_imp); UPDATE raw.sheet SET truncated=true WHERE id=p_sid AND import_id=p_imp; END $$;
CREATE OR REPLACE FUNCTION raw.add_messages(p_imp uuid, p_fid bigint, p_msgs jsonb) RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,raw AS $$ BEGIN PERFORM raw._need_open(p_imp);
  IF NOT EXISTS (SELECT 1 FROM raw.file WHERE id=p_fid AND import_id=p_imp) THEN RAISE EXCEPTION 'file_not_in_import' USING ERRCODE='P0002'; END IF;
  INSERT INTO raw.chat_message(import_id,file_id,seq,sent_at_text,sender,body) SELECT p_imp,p_fid,x.seq,x.t,x.s,x.b FROM jsonb_to_recordset(p_msgs) AS x(seq int,t text,s text,b text); END $$;
CREATE OR REPLACE FUNCTION raw.add_finding(p_imp uuid, p_kind text, p_guess boolean, p_sum text, p_det jsonb DEFAULT '{}'::jsonb, p_cnt int DEFAULT 1) RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,raw AS $$
DECLARE v_lim int := 200; v_em int; BEGIN PERFORM raw._need_open(p_imp);
  INSERT INTO raw.look_stat(import_id,kind,emitted,omitted) VALUES (p_imp,p_kind,0,0) ON CONFLICT DO NOTHING;
  SELECT emitted INTO v_em FROM raw.look_stat WHERE import_id=p_imp AND kind=p_kind FOR UPDATE;
  IF p_cnt=1 AND v_em<v_lim THEN UPDATE raw.look_stat SET emitted=emitted+1 WHERE import_id=p_imp AND kind=p_kind; INSERT INTO raw.look_finding(import_id,kind,is_guess,summary,detail) VALUES (p_imp,p_kind,COALESCE(p_guess,false),CASE WHEN length(p_sum)>500 THEN left(p_sum,499)||'…' ELSE p_sum END,COALESCE(p_det,'{}'::jsonb)); RETURN true; END IF;
  UPDATE raw.look_stat SET omitted=omitted+GREATEST(1,p_cnt) WHERE import_id=p_imp AND kind=p_kind; RETURN false; END $$;
CREATE OR REPLACE FUNCTION raw.analyze_import(p_imp uuid) RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,raw AS $$
DECLARE r record; s record; v_rc int; v_cols jsonb; v_keys jsonb; v_kcol int; v_kname text; v_sim boolean := true; v_more int; v_phase text; v_old_lt text; t text; BEGIN PERFORM raw._need_open(p_imp);
  v_phase := COALESCE(NULLIF(current_setting('studio.analyze_phase', true), ''), 'all');
  IF v_phase IN ('all','tables') THEN
    v_old_lt := current_setting('lock_timeout');
    FOREACH t IN ARRAY ARRAY['file','sheet','sheet_col','cell','chat_message'] LOOP
      BEGIN
        PERFORM set_config('lock_timeout', '1s', true);
        EXECUTE format('ANALYZE raw.%I', t);
      EXCEPTION WHEN lock_not_available THEN NULL;
      END;
      PERFORM set_config('lock_timeout', v_old_lt, true);
    END LOOP;
    FOR r IN SELECT sha256,count(*) AS cnt,(array_agg(rel_path ORDER BY rel_path))[1:5] AS ps FROM raw.file WHERE import_id=p_imp GROUP BY sha256 HAVING count(*)>1 LOOP
      PERFORM raw.add_finding(p_imp,'duplicate_file',false,'내용이 같은 파일: '||array_to_string(r.ps,', ')||CASE WHEN r.cnt>array_length(r.ps,1) THEN format(' 외 %s개',r.cnt-array_length(r.ps,1)) ELSE '' END,jsonb_build_object('files',to_jsonb(r.ps),'count',r.cnt,'sha256',r.sha256)); END LOOP;
    FOR r IN SELECT rel_path,kind,read_status,meta FROM raw.file WHERE import_id=p_imp AND (read_status<>'read' OR jsonb_array_length(COALESCE(meta->'unread_parts','[]'::jsonb))>0) ORDER BY rel_path LOOP
      IF r.read_status<>'read' THEN PERFORM raw.add_finding(p_imp,'not_read',false,'읽지 않음/일부 읽음('||r.rel_path||'): '||r.read_status,jsonb_build_object('file',r.rel_path,'kind',r.kind,'status',r.read_status,'meta',r.meta)); END IF;
      IF jsonb_array_length(COALESCE(r.meta->'unread_parts','[]'::jsonb))>0 THEN PERFORM raw.add_finding(p_imp,'not_read',false,'미읽음 요소('||r.rel_path||'): '||array_to_string((ARRAY(SELECT jsonb_array_elements_text(r.meta->'unread_parts')))[1:10],', ')||CASE WHEN jsonb_array_length(r.meta->'unread_parts')>10 THEN format(' 외 %s개',jsonb_array_length(r.meta->'unread_parts')-10) ELSE '' END,jsonb_build_object('file',r.rel_path,'unread_parts',r.meta->'unread_parts')); END IF;
    END LOOP;
    DROP TABLE IF EXISTS pg_temp._tk;
    CREATE TEMP TABLE _tk(sheet_id bigint PRIMARY KEY, rel_path text, sheet_name text, key_col_num int, key_col_name text) ON COMMIT DROP;
    FOR s IN SELECT sh.id,f.rel_path,sh.sheet_name,sh.header_row_count,sh.truncated,sh.is_hidden FROM raw.sheet sh JOIN raw.file f ON f.id=sh.file_id WHERE sh.import_id=p_imp ORDER BY f.rel_path,sh.sheet_index LOOP
      INSERT INTO raw.sheet_col(import_id,sheet_id,col_num,col_name) SELECT DISTINCT p_imp,s.id,c.col_num,'col_'||c.col_num FROM raw.cell c WHERE c.sheet_id=s.id ON CONFLICT DO NOTHING;
      SELECT count(DISTINCT row_num) INTO v_rc FROM raw.cell WHERE sheet_id=s.id AND NOT is_header AND raw_value~'\S';
      IF v_rc=0 THEN IF NOT s.truncated THEN PERFORM raw.add_finding(p_imp,'empty',s.header_row_count>0,'빈 표: '||s.rel_path||' / '||s.sheet_name||CASE WHEN s.is_hidden THEN ' (숨김)' ELSE '' END,jsonb_build_object('file',s.rel_path,'sheet',s.sheet_name,'is_hidden',s.is_hidden)); END IF; CONTINUE; END IF;
      WITH cv AS (SELECT col_num,raw_value,raw._val_kind(raw_value,is_formula) AS k FROM raw.cell WHERE sheet_id=s.id AND NOT is_header AND raw_value~'\S'),
        cs AS (SELECT sc.col_num,sc.col_name,count(cv.raw_value) AS fn,CASE WHEN count(DISTINCT cv.k)=1 THEN min(cv.k) WHEN count(cv.raw_value)=0 THEN 'empty' ELSE 'mixed' END AS kg,count(DISTINCT raw._norm_val(cv.raw_value,cv.k)) AS un,COALESCE(max(length(cv.raw_value)),0) AS ml FROM raw.sheet_col sc LEFT JOIN cv ON cv.col_num=sc.col_num WHERE sc.sheet_id=s.id GROUP BY sc.col_num,sc.col_name),
        ks AS (SELECT col_num,col_name FROM cs WHERE fn>0 AND fn::numeric/v_rc>=0.7 AND un::numeric/fn>=0.6 AND kg IN ('text','phone') AND un>=2 AND ml<=200 ORDER BY col_num)
      SELECT COALESCE((SELECT jsonb_agg(CASE WHEN fn=0 THEN jsonb_build_object('name',col_name,'filled',0,'blanks',v_rc,'kind','empty') ELSE jsonb_build_object('name',col_name,'filled',CASE WHEN fn=v_rc THEN 1 ELSE GREATEST(0.01,LEAST(0.99,round(fn::numeric/v_rc,2))) END,'blanks',v_rc-fn,'kind',kg,'unique',round(un::numeric/fn,2)) END ORDER BY col_num) FROM cs),'[]'::jsonb),
        COALESCE((SELECT jsonb_agg(to_jsonb(col_name) ORDER BY col_num) FROM ks),'[]'::jsonb),(SELECT col_num FROM ks LIMIT 1),(SELECT col_name FROM ks LIMIT 1) INTO v_cols,v_keys,v_kcol,v_kname;
      v_more := 0;
      FOR r IN SELECT sc.col_name,row_number() OVER (ORDER BY sc.col_num) AS rn,count(*) OVER () AS tot FROM raw.sheet_col sc WHERE sc.sheet_id=s.id AND NOT EXISTS (SELECT 1 FROM raw.cell c WHERE c.sheet_id=s.id AND c.col_num=sc.col_num AND NOT c.is_header AND c.raw_value~'\S') ORDER BY sc.col_num LIMIT 201 LOOP
        IF r.rn<=200 THEN PERFORM raw.add_finding(p_imp,'empty',false,'빈 열: '||s.rel_path||' / '||s.sheet_name||' / '||r.col_name,jsonb_build_object('file',s.rel_path,'sheet',s.sheet_name,'column',r.col_name)); ELSE v_more := r.tot-200; END IF;
      END LOOP;
      IF v_more>0 THEN PERFORM raw.add_finding(p_imp,'empty',false,'','{}'::jsonb,v_more); END IF;
      INSERT INTO raw.look_table(import_id,sheet_id,rel_path,sheet_name,row_count,header_row_count,columns,likely_keys,truncated,is_hidden) VALUES (p_imp,s.id,s.rel_path,s.sheet_name,v_rc,s.header_row_count,v_cols,v_keys,s.truncated,s.is_hidden);
      IF v_kcol IS NOT NULL THEN INSERT INTO _tk VALUES (s.id,s.rel_path,s.sheet_name,v_kcol,v_kname); END IF;
    END LOOP;
    ANALYZE _tk;
    FOR r IN WITH rs AS (SELECT sh.id AS sid,f.rel_path,sh.sheet_name,c.row_num,md5(string_agg(c.col_num::text||':'||COALESCE(btrim(c.raw_value,E' \t\r\n'),'')||':'||COALESCE(c.formula,''),E'\x1f' ORDER BY c.col_num)) AS sig FROM raw.cell c JOIN raw.sheet sh ON sh.id=c.sheet_id JOIN raw.file f ON f.id=sh.file_id WHERE c.import_id=p_imp AND NOT c.is_header AND c.raw_value~'\S' GROUP BY sh.id,f.rel_path,sh.sheet_name,c.row_num)
      SELECT rel_path,sheet_name,count(*) AS cnt,(array_agg(row_num ORDER BY row_num))[1:5] AS rlist FROM rs GROUP BY sid,rel_path,sheet_name,sig HAVING count(*)>1 ORDER BY rel_path,sheet_name,min(row_num) LOOP
      PERFORM raw.add_finding(p_imp,'duplicate_row',false,format('중복 행: %s / %s (%s%s)',r.rel_path,r.sheet_name,array_to_string(ARRAY(SELECT x||'행' FROM unnest(r.rlist) x),', '),CASE WHEN r.cnt>array_length(r.rlist,1) THEN format(' 외 %s행',r.cnt-array_length(r.rlist,1)) ELSE '' END),jsonb_build_object('file',r.rel_path,'sheet',r.sheet_name,'rows',to_jsonb(r.rlist),'count',r.cnt));
    END LOOP;
  END IF;
  IF v_phase IN ('all','compare') THEN
    DROP TABLE IF EXISTS pg_temp._kr;
    CREATE TEMP TABLE _kr ON COMMIT DROP AS SELECT tk.sheet_id,tk.rel_path,tk.sheet_name,tk.key_col_num,tk.key_col_name,c.row_num,raw._norm_val(c.raw_value,'text') AS kn,left(btrim(c.raw_value,E' \t\r\n'),200) AS kd FROM _tk tk JOIN raw.cell c ON c.sheet_id=tk.sheet_id AND c.col_num=tk.key_col_num AND NOT c.is_header WHERE c.raw_value~'\S';
    CREATE INDEX ON _kr(sheet_id,row_num);
    ANALYZE _kr;
    FOR r IN WITH vals AS (SELECT DISTINCT ON (kr.key_col_name,kr.kn,sc.col_name,raw._norm_val(c.raw_value,'text')) kr.key_col_name,kr.kn,kr.kd,sc.col_name,raw._norm_val(c.raw_value,'text') AS vn,left(btrim(c.raw_value,E' \t\r\n'),200) AS vd,kr.sheet_id,kr.rel_path,kr.sheet_name,kr.row_num FROM _kr kr JOIN raw.cell c ON c.sheet_id=kr.sheet_id AND c.row_num=kr.row_num AND c.col_num<>kr.key_col_num JOIN raw.sheet_col sc ON sc.sheet_id=c.sheet_id AND sc.col_num=c.col_num WHERE c.raw_value~'\S' ORDER BY kr.key_col_name,kr.kn,sc.col_name,raw._norm_val(c.raw_value,'text'),kr.sheet_id,kr.row_num),
      rk AS (SELECT *,first_value(sheet_id) OVER (PARTITION BY key_col_name,kn,col_name ORDER BY sheet_id,row_num) AS fs,row_number() OVER (PARTITION BY key_col_name,kn,col_name ORDER BY sheet_id,row_num) AS rn,count(*) OVER (PARTITION BY key_col_name,kn,col_name) AS nv FROM vals),
      second AS (SELECT DISTINCT ON (key_col_name,kn,col_name) * FROM rk WHERE rn>1 ORDER BY key_col_name,kn,col_name,(sheet_id=fs),sheet_id,row_num)
      SELECT a.key_col_name,a.kd,a.col_name,a.nv,a.rel_path AS lf,a.sheet_name AS ls,a.row_num AS lr,a.vd AS lv,b.rel_path AS rf,b.sheet_name AS rs,b.row_num AS rr,b.vd AS rv FROM rk a JOIN second b ON a.key_col_name=b.key_col_name AND a.kn=b.kn AND a.col_name=b.col_name WHERE a.rn=1 ORDER BY a.rel_path,a.row_num,a.col_name LOOP
      PERFORM raw.add_finding(p_imp,'contradiction',true,format('값 충돌(추정, %s=%s, %s): %s %s행(%s) vs %s %s행(%s)%s',r.key_col_name,r.kd,r.col_name,r.lf,r.lr,r.lv,r.rf,r.rr,r.rv,CASE WHEN r.nv>2 THEN format(' 외 %s개 값',r.nv-2) ELSE '' END),jsonb_build_object('key',r.key_col_name,'key_value',r.kd,'column',r.col_name,'distinct_values',r.nv,'left',jsonb_build_object('file',r.lf,'sheet',r.ls,'row',r.lr,'value',r.lv),'right',jsonb_build_object('file',r.rf,'sheet',r.rs,'row',r.rr,'value',r.rv)));
    END LOOP;
    DROP TABLE IF EXISTS pg_temp._kd;
    CREATE TEMP TABLE _kd ON COMMIT DROP AS SELECT DISTINCT ON (sheet_id,key_col_name,kn) sheet_id,rel_path,sheet_name,key_col_name,kn,row_num AS fr,kd FROM _kr ORDER BY sheet_id,key_col_name,kn,row_num;
    CREATE INDEX ON _kd(key_col_name,kn,sheet_id); CREATE INDEX ON _kd(sheet_id);
    ANALYZE _kd;
    FOR s IN SELECT DISTINCT sheet_id,rel_path,sheet_name,key_col_name FROM _kd ORDER BY sheet_id LOOP
      IF v_sim THEN FOR r IN WITH m AS (SELECT b.sheet_id,b.rel_path,b.sheet_name,a.kd,a.fr AS lr,b.fr AS rr,count(*) OVER (PARTITION BY b.sheet_id) AS cnt,row_number() OVER (PARTITION BY b.sheet_id ORDER BY a.fr,b.fr,a.kn) AS rn FROM _kd a JOIN _kd b ON b.key_col_name=a.key_col_name AND b.kn=a.kn AND b.sheet_id>a.sheet_id WHERE a.sheet_id=s.sheet_id) SELECT rel_path,sheet_name,cnt,kd AS sk,lr,rr FROM m WHERE rn=1 ORDER BY sheet_id LOOP
        IF NOT raw.add_finding(p_imp,'similar_row',true,format('비슷한 행(추정, %s 기준 %s건): %s ↔ %s (%s %s행↔%s행)',s.key_col_name,r.cnt,s.rel_path,r.rel_path,r.sk,r.lr,r.rr),jsonb_build_object('key',s.key_col_name,'count',r.cnt,'left',jsonb_build_object('file',s.rel_path,'sheet',s.sheet_name),'right',jsonb_build_object('file',r.rel_path,'sheet',r.sheet_name))) THEN v_sim := false; END IF; END LOOP;
      ELSE SELECT count(*) INTO v_more FROM (SELECT DISTINCT b.sheet_id FROM (SELECT key_col_name,kn FROM _kd WHERE sheet_id=s.sheet_id LIMIT 50) a JOIN _kd b ON b.key_col_name=a.key_col_name AND b.kn=a.kn AND b.sheet_id>s.sheet_id) q;
        IF v_more>0 THEN PERFORM raw.add_finding(p_imp,'similar_row',true,'','{}'::jsonb,v_more); END IF; END IF;
    END LOOP;
  END IF;
  IF v_phase IN ('all','compare','finish') THEN
    INSERT INTO raw.look_finding(import_id,kind,is_guess,summary,detail) SELECT p_imp,kind,kind IN ('contradiction','similar_row'),format('%s 추가 %s건 생략 (상한 200건)',raw._kind_ko(kind),omitted),jsonb_build_object('omitted',omitted,'limit',200) FROM raw.look_stat WHERE import_id=p_imp AND omitted>0 ORDER BY kind;
  END IF;
END $$;
CREATE OR REPLACE FUNCTION raw.orphan_blobs(p_shas jsonb) RETURNS jsonb LANGUAGE sql SECURITY DEFINER SET search_path=pg_catalog,raw AS $$ SELECT COALESCE(jsonb_agg(s ORDER BY s),'[]'::jsonb) FROM jsonb_array_elements_text(COALESCE(p_shas,'[]'::jsonb)) AS s WHERE NOT EXISTS (SELECT 1 FROM raw.file f WHERE f.sha256=s); $$;
CREATE OR REPLACE FUNCTION raw.confirm_import(p_imp uuid) RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,raw AS $$ BEGIN UPDATE raw.import SET state='committed',committed_at=now() WHERE id=p_imp AND state='open'; IF NOT FOUND THEN RAISE EXCEPTION 'import_not_open' USING ERRCODE='P0002'; END IF; RETURN true; END $$;
CREATE OR REPLACE FUNCTION raw._refresh_table_stats() RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,raw AS $$
DECLARE t text; v_empty boolean; v_empty_ts text[] := ARRAY[]::text[]; v_imp uuid; v_fid bigint; v_sid bigint; BEGIN
  FOREACH t IN ARRAY ARRAY['import','file','sheet','sheet_col','cell','chat_message','look_file','look_table','look_finding','look_stat'] LOOP
    EXECUTE format('SELECT NOT EXISTS (SELECT 1 FROM raw.%I)', t) INTO v_empty;
    IF NOT v_empty THEN
      EXECUTE format('ANALYZE raw.%I', t);
    ELSE
      BEGIN
        DELETE FROM pg_catalog.pg_statistic WHERE starelid = format('raw.%I', t)::regclass;
      EXCEPTION WHEN insufficient_privilege THEN
        v_empty_ts := array_append(v_empty_ts, t);
      END;
    END IF;
  END LOOP;
  IF COALESCE(array_length(v_empty_ts, 1), 0) > 0 THEN
    INSERT INTO raw.import(source,actor,purpose,state) VALUES ('','','','open') RETURNING id INTO v_imp;
    INSERT INTO raw.file(import_id,rel_path,sha256,size_bytes,kind,read_status,place_status,meta) VALUES (v_imp,'','',0,'other','read','absent','{}'::jsonb) RETURNING id INTO v_fid;
    INSERT INTO raw.sheet(import_id,file_id,sheet_index,sheet_name,header_row_count,truncated,is_hidden) VALUES (v_imp,v_fid,0,'',0,false,false) RETURNING id INTO v_sid;
    INSERT INTO raw.sheet_col(import_id,sheet_id,col_num,col_name) VALUES (v_imp,v_sid,0,'');
    INSERT INTO raw.cell(import_id,sheet_id,row_num,col_num,col_ref) VALUES (v_imp,v_sid,0,0,'');
    INSERT INTO raw.chat_message(import_id,file_id,seq,sent_at_text,sender,body) VALUES (v_imp,v_fid,0,'','','');
    INSERT INTO raw.look_file(import_id,file_id,rel_path,sha256,size_bytes,kind,read_status,place_status) VALUES (v_imp,v_fid,'','',0,'other','read','absent');
    INSERT INTO raw.look_table(import_id,sheet_id,rel_path,sheet_name,row_count,header_row_count,columns,likely_keys,truncated,is_hidden) VALUES (v_imp,v_sid,'','',0,0,'[]'::jsonb,'[]'::jsonb,false,false);
    INSERT INTO raw.look_finding(import_id,kind,is_guess,summary,detail) VALUES (v_imp,'empty',false,'','{}'::jsonb);
    INSERT INTO raw.look_stat(import_id,kind,emitted,omitted) VALUES (v_imp,'empty',0,0);
    FOREACH t IN ARRAY v_empty_ts LOOP EXECUTE format('ANALYZE raw.%I', t); END LOOP;
    DELETE FROM raw.import WHERE id=v_imp;
  END IF;
END $$;
CREATE OR REPLACE FUNCTION raw._purge_import(p_imp uuid, p_open boolean) RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,raw AS $$
DECLARE v_shas text[]; v_unreg text[]; v_f int; v_s int; v_c int; v_m int; v_st text; BEGIN
  SELECT state INTO v_st FROM raw.import WHERE id=p_imp FOR UPDATE; IF v_st IS NULL THEN RAISE EXCEPTION 'import_not_found' USING ERRCODE='P0002'; END IF;
  IF p_open AND v_st<>'open' THEN RAISE EXCEPTION 'import_not_open' USING ERRCODE='P0002'; END IF;
  SELECT COALESCE(array_agg(DISTINCT sha256),ARRAY[]::text[]),count(*) INTO v_shas,v_f FROM raw.file WHERE import_id=p_imp;
  SELECT count(*) INTO v_s FROM raw.sheet WHERE import_id=p_imp; SELECT count(*) INTO v_c FROM raw.cell WHERE import_id=p_imp; SELECT count(*) INTO v_m FROM raw.chat_message WHERE import_id=p_imp; DELETE FROM raw.import WHERE id=p_imp;
  SELECT COALESCE(array_agg(s ORDER BY s),ARRAY[]::text[]) INTO v_unreg FROM unnest(v_shas) AS s WHERE NOT EXISTS (SELECT 1 FROM raw.file f WHERE f.sha256=s);
  PERFORM raw._refresh_table_stats();
  RETURN jsonb_build_object('import_id',p_imp::text,'prior_state',v_st,'deleted_files',v_f,'deleted_sheets',v_s,'deleted_cells',v_c,'deleted_messages',v_m,'unreferenced_sha256s',to_jsonb(v_unreg),'unreferenced_count',COALESCE(array_length(v_unreg,1),0),'kept_shared_blobs',COALESCE(array_length(v_shas,1),0)-COALESCE(array_length(v_unreg,1),0)); END $$;
CREATE OR REPLACE FUNCTION raw.abort_import(p_imp uuid) RETURNS jsonb LANGUAGE sql SECURITY DEFINER SET search_path=pg_catalog,raw AS $$ SELECT raw._purge_import(p_imp,true); $$;
CREATE OR REPLACE FUNCTION raw.destroy_import(p_imp uuid) RETURNS jsonb LANGUAGE sql SECURITY DEFINER SET search_path=pg_catalog,raw AS $$ SELECT raw._purge_import(p_imp,false); $$;
REVOKE ALL ON ALL TABLES IN SCHEMA raw FROM PUBLIC; REVOKE ALL ON ALL FUNCTIONS IN SCHEMA raw FROM PUBLIC;
GRANT USAGE ON SCHEMA raw TO studio_intake_writer,studio_raw_reader,studio_look_reader;
GRANT SELECT ON raw.import,raw.file,raw.sheet,raw.sheet_col,raw.cell,raw.chat_message,raw.look_file,raw.look_table,raw.look_finding,raw.look_stat,raw.v_look_imports,raw.v_committed_imports,raw.v_look_files,raw.v_look_tables,raw.v_look_findings TO studio_raw_reader;
GRANT SELECT ON raw.import,raw.look_file,raw.look_table,raw.look_finding,raw.v_look_imports,raw.v_committed_imports,raw.v_look_files,raw.v_look_tables,raw.v_look_findings TO studio_look_reader;
GRANT EXECUTE ON FUNCTION raw.orphan_blobs(jsonb) TO studio_intake_writer,studio_raw_reader,studio_look_reader;
GRANT EXECUTE ON FUNCTION raw.open_import(text,text,text),raw.add_file(uuid,text,text,bigint,text,text,timestamptz,text,text,text,jsonb),raw.finish_file(uuid,bigint,text,text,text,text,text,jsonb),raw.add_sheet(uuid,bigint,int,text,int,jsonb,boolean,boolean),raw.add_cells(uuid,bigint,jsonb),raw.mark_sheet_truncated(uuid,bigint),raw.add_messages(uuid,bigint,jsonb),raw.add_finding(uuid,text,boolean,text,jsonb,int),raw.analyze_import(uuid),raw.confirm_import(uuid),raw.abort_import(uuid),raw.destroy_import(uuid) TO studio_intake_writer;
COMMIT;
