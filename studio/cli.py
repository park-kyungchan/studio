import argparse, functools, json, os, shutil, signal, sys, uuid
from contextlib import contextmanager, suppress
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from studio.db import PGError, connect
from studio.look import _STATE_KO, _load_rows_inner, find_orphans, find_text, finding_summary_ko, kind_ko, list_imports, load_look, render_look_html
from studio.parse import IMAGE_EXTS, fit_seg, mkdir_private, read_file_isolated, release_reader_tmp, safe_mtime, safe_text, sha256_file, stream_store_file, walk_safe_folder, write_private_text
MIGRATION, _LOCK, _SEP_WORDS = Path(__file__).resolve().parent.parent / "db" / "migrations" / "001_intake.sql", 8374619201, {"comma": ",", "semicolon": ";", "tab": "\t", "pipe": "|"}
_RAW_TABLES = ("import", "not_kept", "file", "sheet", "sheet_col", "cell", "look_file", "look_table", "look_finding", "look_stat")
_env = lambda k: os.environ.get(k, "").strip() or (_ for _ in ()).throw(SystemExit(f"{k} is required"))
init_schema = lambda conn: conn.exec_script(MIGRATION.read_text(encoding="utf-8"))
_kind_g = lambda ext: "spreadsheet" if ext in (".xlsx", ".csv") else "text" if ext == ".txt" else "image" if ext in IMAGE_EXTS else "pdf" if ext == ".pdf" else "other"
@contextmanager
def _tx(role: str):
    with connect(_env("DATABASE_URL")) as conn, conn.tx(): conn.execute(f"SET LOCAL ROLE {role}"); yield conn
def _error_ko(exc: Exception, imp_id: str = "", label: str = "") -> str:
    clean = lambda s: s.replace("\r", " ").replace("\n", " ").strip()
    if isinstance(exc, PGError):
        if exc.code == "22P02" or (exc.code == "P0002" and "import_not_found" in exc.message): return clean(f"가져오기 기록을 찾을 수 없습니다: {imp_id}")
        if exc.code == "P0002" and "import_not_open" in exc.message: return clean(f"이미 확정되었거나 취소된 가져오기 기록입니다: {imp_id}")
        if exc.code == "P0002" and exc.message == "sheet_not_found": return clean(f"시트를 찾을 수 없습니다: {label or imp_id}")
        if exc.code == "P0002" and exc.message == "file_not_found": return clean(f"파일을 찾을 수 없습니다: {label or imp_id}")
        if exc.code == "P0002" and exc.message.startswith("ambiguous_file:"):
            parts = exc.message.split(":", 2); n = parts[1]; nums = f"({', '.join(parts[2].split(','))})" if len(parts) > 2 and parts[2] else ""
            return clean(f"표기는 다르지만 같은 이름의 파일이 {n}개 있습니다{nums}. 파일 번호(#번호)로 지정해 주세요: {label or imp_id}")
        if exc.code == "P0002" and exc.message.startswith("ambiguous_sheet:"):
            n = exc.message.split(":", 1)[1]
            return clean(f"표기는 다르지만 같은 이름의 시트가 {n}개 있습니다. 정확한 이름으로 지정해 주세요: {label or imp_id}")
        if exc.code == "P0002" and "row_not_found:" in exc.message: return clean(f"시트에 없는 줄입니다: {exc.message.split('row_not_found:', 1)[1]}")
        if exc.code[:2] == "08": return "데이터베이스 연결이 끊겼습니다"
        return clean(f"데이터베이스 오류({exc.code}): {exc.message.splitlines()[0] if exc.message else ''}")
    if isinstance(exc, FileNotFoundError): return clean(f"파일이나 폴더를 찾을 수 없습니다: {exc.filename or label or exc}")
    if isinstance(exc, NotADirectoryError): return clean(f"폴더가 아닙니다: {exc.filename or label or exc}")
    if isinstance(exc, PermissionError): return clean(f"접근 권한이 없습니다: {exc.filename or label or exc}")
    if isinstance(exc, OSError): return clean(f"파일 처리 오류: {exc.strerror or (str(exc).splitlines()[0] if str(exc) else '')}")
    msg = clean(str(exc).splitlines()[0] if str(exc) else type(exc).__name__)
    return msg if any("가" <= ch <= "힣" for ch in msg) else ("폴더 크기가 남은 디스크의 절반을 넘습니다" if "exceeds half of free disk" in msg else f"잘못된 값입니다: {msg}")
_is_conn_err = lambda exc: isinstance(exc, OSError) or (isinstance(exc, PGError) and exc.code[:2] in ("08", "57"))
def _vacuum_raw(conn, stop=None) -> list[str]:
    if stop and stop(): return [f"raw.{t}" for t in _RAW_TABLES]
    try: conn.execute("SET lock_timeout = '3s'")
    except (PGError, OSError): return [f"raw.{t}" for t in _RAW_TABLES]
    skipped: list[str] = []
    for i, t in enumerate(_RAW_TABLES):
        if stop and stop():
            skipped.extend(f"raw.{x}" for x in _RAW_TABLES[i:])
            break
        try:
            conn.execute(f"VACUUM raw.{t}")
            if any((n.get("V") or n.get("S") or "").upper() == "WARNING" for n in getattr(conn, "notices", ())):
                skipped.append(f"raw.{t}")
        except (PGError, OSError) as exc:
            if _is_conn_err(exc):
                skipped.extend(f"raw.{x}" for x in _RAW_TABLES[i:])
                break
            skipped.append(f"raw.{t}")
    return skipped
def _orphan_state(conn, sha: str) -> str:
    role_set = False
    try:
        conn.execute("SET ROLE studio_look_reader")
        role_set = True
        row = conn.one("SELECT raw.orphan_blobs($1::jsonb)", [[sha]])
        role_set = False
        conn.execute("RESET ROLE")
    except Exception as exc:
        if role_set and not _is_conn_err(exc):
            try: conn.execute("RESET ROLE")
            except Exception as r_exc:
                if _is_conn_err(r_exc): raise r_exc
        raise
    if not row or not isinstance(row[0], list): return "lost"
    return "orphan" if sha in row[0] else "referenced"
def _parse_sep_specs(specs: list[str], items: list[tuple[str, Path, os.stat_result]], root: Path) -> dict[str, str]:
    if not specs: return {}
    rr, raw_to_sr, out = root.resolve(), {}, {}
    for sr, path, _ in items:
        with suppress(ValueError): raw_to_sr[path.relative_to(rr).as_posix()] = sr
        raw_to_sr.setdefault(sr, sr)
    for spec in specs:
        if "=" not in spec: raise ValueError(f"구분 기호 지정 형식이 올바르지 않습니다: {spec} (파일명=comma|semicolon|tab|pipe)")
        name, word = spec.rsplit("=", 1)
        if word not in _SEP_WORDS: raise ValueError(f"구분 기호는 comma, semicolon, tab, pipe 중 하나여야 합니다: {spec}")
        if name not in raw_to_sr: raise ValueError(f"폴더에 없는 파일입니다(--sep): {name}")
        if Path(name).suffix.lower() != ".csv": raise ValueError(f"CSV 파일이 아닙니다(--sep): {name}")
        out[raw_to_sr[name]] = _SEP_WORDS[word]
    return out
def _parse_header_spec(spec: str) -> list[int]:
    if (s := (spec or "").strip()).lower() in ("none", "없음"): return []
    rows: set[int] = set()
    for p in (x.strip() for x in s.split(",")) if s else ():
        if "-" in p:
            a, b = p.split("-", 1)
            if not (a.isdigit() and b.isdigit()) or (ia := int(a)) < 1 or (ib := int(b)) < ia or ib - ia > 20: raise SystemExit(f"제목줄 지정이 올바르지 않습니다: {spec}")
            rows.update(range(ia, ib + 1))
        elif p.isdigit() and int(p) >= 1: rows.add(int(p))
        else: raise SystemExit(f"제목줄 지정이 올바르지 않습니다: {spec}")
    if not rows or len(rows) > 20: raise SystemExit(f"제목줄 지정이 올바르지 않습니다: {spec}")
    return sorted(rows)
def _ingest_ndjson(conn, imp_id: str, fid: int, ext: str, nd_path: str, kill_err: str | None):
    kind_g, done, err_r, sheets, done_s, slist, pre_u, cbuf, cur_i, cur_sid, cur_sn, last_r = _kind_g(ext), None, None, {}, set(), [], [], [], 0, None, "", 0
    flush_c = lambda: (conn.execute("SELECT raw.add_cells($1::uuid,$2::bigint,$3::jsonb)", [imp_id, cur_sid, cbuf]), cbuf.clear()) if (cbuf and cur_sid is not None) else None
    try:
        with open(nd_path, "r", encoding="utf-8", errors="replace") as fp:
            for line in fp:
                try: obj = json.loads(line)
                except json.JSONDecodeError: break
                t = obj.get("t")
                if t == "sheet_list": slist, pre_u = obj.get("names", []), list(obj.get("unread", []))
                elif t == "sheet": flush_c(); cur_i = int(obj["idx"]); cur_sid = conn.one("SELECT raw.add_sheet($1::uuid,$2::bigint,$3::int,$4,0,'[]'::jsonb,false,$5::boolean)", [imp_id, fid, cur_i, obj["name"], bool(obj.get("hidden", False))])[0]; sheets[cur_i] = cur_sid; cur_sn, last_r = obj["name"], 0
                elif t == "row": cur_sid = sheets.get(obj["idx"], cur_sid); last_r = max(last_r, int(obj.get("r", 0))); cbuf.extend(obj["cells"]); (flush_c() if len(cbuf) >= 500 else None)
                elif t == "sheet_done": flush_c(); done_s.add(int(obj["idx"]))
                elif t == "sheet_trunc": flush_c(); (conn.execute("SELECT raw.mark_sheet_truncated($1::uuid,$2::bigint)", [imp_id, sid]) if (sid := sheets.get(obj["idx"])) else None)
                elif t == "done": done = obj
                elif t == "err": err_r = obj.get("reason")
        flush_c()
    finally: release_reader_tmp(nd_path)
    if done and not kill_err: return done["kind"], done["read_status"], done.get("taken_at"), done.get("place_status", "unchecked" if done["kind"] == "image" else "absent"), done.get("extracted_text"), done.get("meta", {})
    if (inc := cur_sid is not None and cur_i not in done_s): conn.execute("SELECT raw.mark_sheet_truncated($1::uuid,$2::bigint)", [imp_id, cur_sid])
    un = pre_u + [f"sheet:{nm}(interrupted)" for i, nm in enumerate(slist, 1) if i not in done_s and not (inc and i == cur_i and last_r > 0)]
    return kind_g, (f"read up to row {last_r}" + (f" ({cur_sn})" if max(len(sheets), len(slist)) > 1 and cur_sn else "")) if (last_r > 0 and (inc or not sheets)) else ("partial (interrupted)" if sheets else "kept, not read"), None, ("unchecked" if kind_g == "image" else "absent"), None, {"reason": err_r or kill_err or "reader interrupted", **({"unread_parts": un} if un else {})}
def cmd_intake(a) -> int:
    fdir, folder = Path(_env("STUDIO_FILES")), Path(a.folder)
    items, notes, total_b = walk_safe_folder(folder)
    sep_map = _parse_sep_specs(a.sep, items, folder)
    mkdir_private(fdir)
    if total_b * 2 > (free_b := shutil.disk_usage(fdir).free): raise ValueError(f"folder size ({total_b}B) exceeds half of free disk ({free_b}B)")
    src_l, who, purp = safe_text(str(folder.resolve())), safe_text(a.who) or "unknown", safe_text(a.purpose) or "unknown"
    renamed_meta = {det["stored_path"]: {k: det[k] for k in ("original_path", "original_path_hex") if k in det} for k, _, _, det in notes if k == "renamed" and "stored_path" in det}
    unkept_items = [(det.get("file", ""), det.get("reason") or det.get("error") or "") for k, _, _, det in notes if k == "safety_skip" or (k == "not_read" and "stored_path" not in det)]
    not_kept = len(unkept_items)
    with _tx("studio_intake_writer") as conn:
        conn.execute(f"SELECT pg_advisory_xact_lock_shared({_LOCK})"); imp_id = conn.one("SELECT raw.open_import($1,$2,$3)::text", [src_l, who, purp])[0]
        for uk_rel, uk_rsn in unkept_items: conn.execute("SELECT raw.add_not_kept($1::uuid,$2,$3)", [imp_id, uk_rel, uk_rsn])
        for kind, ig, sm, det in notes: conn.execute("SELECT raw.add_finding($1::uuid,$2,$3,$4,$5::jsonb,1)", [imp_id, kind, ig, sm, det])
        n_files, kept_shas, unkept_created = 0, set(), set()
        for rel, path, st in items:
            try: stored = stream_store_file(path, fdir); sha, size, dst = stored
            except OSError as exc:
                not_kept += 1; rsn = safe_text(exc.strerror or str(exc)) or ""
                conn.execute("SELECT raw.add_not_kept($1::uuid,$2,$3)", [imp_id, rel, rsn])
                conn.execute("SELECT raw.add_finding($1::uuid,'not_read',false,$2,$3::jsonb,1)", [imp_id, f"파일 읽기 실패 건너뜀: {rel}", {"file": rel, "error": rsn}]); continue
            if getattr(stored, "replaced", False): conn.execute("SELECT raw.add_finding($1::uuid,'blob_replaced',false,$2,$3::jsonb,1)", [imp_id, f"손상된 원본 파일 교체({rel}): 저장소 사본의 해시가 달라 새 사본으로 바꿈", {"file": rel, "sha256": sha, "reason": "corrupt_blob_replaced"}])
            n_files += 1; mtime, ext = safe_mtime(st.st_mtime), Path(rel).suffix.lower(); fast, nd_path, kill_err = read_file_isolated(dst, rel, fdir, sep=sep_map.get(rel))
            extra_meta = renamed_meta.get(rel, {})
            try:
                conn.execute("SAVEPOINT f_sp")
                try:
                    if fast is not None: conn.execute("SELECT raw.add_file($1::uuid,$2,$3,$4::bigint,$5,$6,$7::timestamptz,NULL,'absent',NULL,$8::jsonb)", [imp_id, rel, sha, size, fast["kind"], fast["read_status"], mtime, {**fast["meta"], **extra_meta}])
                    else:
                        fid = conn.one("SELECT raw.add_file($1::uuid,$2,$3,$4::bigint,'other','kept, not read',$5::timestamptz,NULL,'absent',NULL,$6::jsonb)", [imp_id, rel, sha, size, mtime, extra_meta])[0]
                        k, rs, tk, pl, et, mt = _ingest_ndjson(conn, imp_id, fid, ext, nd_path, kill_err)
                        if rs == "kept, not read": conn.execute("ROLLBACK TO SAVEPOINT f_sp"); conn.execute("SELECT raw.add_file($1::uuid,$2,$3,$4::bigint,$5,$6,$7::timestamptz,$8,$9,NULL,$10::jsonb)", [imp_id, rel, sha, size, k, rs, mtime, tk, pl, {**mt, **extra_meta}])
                        else: conn.execute("SELECT raw.finish_file($1::uuid,$2::bigint,$3,$4,$5,$6,$7,$8::jsonb)", [imp_id, fid, k, rs, tk, pl, et, {**mt, **extra_meta}])
                    conn.execute("RELEASE SAVEPOINT f_sp"); kept_shas.add(sha)
                except PGError as exc:
                    if exc.code[:2] in ("08", "57"): raise
                    conn.execute("ROLLBACK TO SAVEPOINT f_sp; RELEASE SAVEPOINT f_sp"); kg = _kind_g(ext); conn.execute("SAVEPOINT f_fb")
                    try: conn.execute("SELECT raw.add_file($1::uuid,$2,$3,$4::bigint,$5,'kept, not read',$6::timestamptz,NULL,$7,NULL,$8::jsonb)", [imp_id, rel, sha, size, kg, mtime, "unchecked" if kg == "image" else "absent", {"reason": safe_text(str(exc)), **extra_meta}]); conn.execute("RELEASE SAVEPOINT f_fb"); kept_shas.add(sha)
                    except PGError as exc2:
                        if exc2.code[:2] in ("08", "57"): raise
                        conn.execute("ROLLBACK TO SAVEPOINT f_fb; RELEASE SAVEPOINT f_fb"); n_files -= 1; not_kept += 1; rsn = safe_text(str(exc)) or ""
                        if getattr(stored, "created", False): unkept_created.add(sha)
                        conn.execute("SELECT raw.add_not_kept($1::uuid,$2,$3)", [imp_id, rel, rsn])
                        conn.execute("SELECT raw.add_finding($1::uuid,'not_read',false,$2,$3::jsonb,1)", [imp_id, f"파일 기록 실패 건너뜀: {rel}", {"file": rel, "error": rsn}])
            finally: release_reader_tmp(nd_path)
        if not_kept: conn.execute("SELECT raw.set_not_kept($1::uuid,$2::int)", [imp_id, not_kept])
        conn.execute("SELECT raw.analyze_import($1::uuid)", [imp_id])
    pending_unlink = sorted(unkept_created - kept_shas)
    if pending_unlink:
        try:
            with _tx("studio_look_reader") as conn:
                got = conn.one(f"SELECT pg_try_advisory_xact_lock({_LOCK})")
                if got and got[0] is True:
                    orph = conn.one("SELECT raw.orphan_blobs($1::jsonb)", [pending_unlink])
                    if orph and isinstance(orph[0], list):
                        for sha in orph[0]:
                            p = fdir / sha[:2] / sha
                            with suppress(OSError): p.unlink(missing_ok=True)
                            with suppress(OSError): p.parent.rmdir()
        except (PGError, OSError): pass
    nt: int | None = None
    nf: int | None = None
    try:
        with _tx("studio_look_reader") as conn: nt, nf = conn.one("SELECT (SELECT count(*) FROM raw.v_look_tables WHERE import_id=$1),(SELECT count(*) FROM raw.v_look_findings WHERE import_id=$1)", [imp_id])
    except (PGError, OSError):
        print(f"가져오기는 끝났지만 개수를 확인하지 못했습니다. studio look {imp_id}로 확인해 주세요.", file=sys.stderr)
    if not_kept: print(f"보관하지 못한 파일 {not_kept}개가 있습니다", file=sys.stderr)
    print(json.dumps({"import_id": imp_id, "state": "open", "files": n_files, "tables": nt, "findings": nf, "not_kept": not_kept}, ensure_ascii=False) if a.json else f"{imp_id} (open, files={n_files}, findings={nf})"); return 0
def cmd_header(a) -> int:
    rows, who, tmo_ms = _parse_header_spec(a.rows), safe_text(a.who) or "unknown", max(1, int(os.environ.get("STUDIO_ANALYZE_TIMEOUT_MS", "30000")))
    with _tx("studio_intake_writer") as conn:
        rep = conn.one("SELECT raw.set_header($1::uuid,$2,$3,$4::jsonb,$5)", [a.import_id, a.file, a.sheet, rows, who])[0]
        conn.execute("SAVEPOINT cmp_sp")
        try: conn.execute("SELECT set_config('statement_timeout',$1,true)", [f"{tmo_ms}ms"]); conn.execute("SELECT raw.recompare_import($1::uuid,NULL)", [a.import_id]); conn.execute("SELECT set_config('statement_timeout','0',true)"); conn.execute("RELEASE SAVEPOINT cmp_sp")
        except PGError as exc:
            if exc.code != "57014": raise
            conn.execute("ROLLBACK TO SAVEPOINT cmp_sp; RELEASE SAVEPOINT cmp_sp"); conn.execute("SELECT set_config('statement_timeout','0',true)"); conn.execute("SELECT raw.recompare_import($1::uuid,$2::int)", [a.import_id, tmo_ms])
    print(json.dumps(rep, ensure_ascii=False)); return 0
def cmd_look(a) -> int:
    with _tx("studio_look_reader") as conn:
        look = load_look(conn, a.import_id, Path(os.environ["STUDIO_FILES"]) if os.environ.get("STUDIO_FILES", "").strip() else None)
    (write_private_text(Path(a.html), render_look_html(look)) if a.html else None)
    print(json.dumps(look, ensure_ascii=False) if a.json else "\n".join([f"import={look['import']['id']} state={look['import']['state']} files={len(look['files'])} tables={len(look['tables'])} orphans={look['orphans']['count']}", *[f" - [{kind_ko(f['kind'])}]{' (추정)' if f['is_guess'] else ''} {finding_summary_ko(f)}" for f in look["findings"]]])); return 0
def cmd_destroy(a) -> int:
    fdir, removed, missing, left = Path(_env("STUDIO_FILES")), [], [], []
    interrupted: int | None = None
    conn_broken = False
    prev_sigs: list[tuple[int, object]] = []
    def _on_sig(_s, _f, code):
        nonlocal interrupted
        if interrupted is None: interrupted = code
    try:
        with connect(_env("DATABASE_URL")) as conn:
            conn.execute(f"SELECT pg_advisory_lock({_LOCK})")
            try:
                with conn.tx():
                    conn.execute("SET LOCAL ROLE studio_intake_writer")
                    rep = conn.one("SELECT raw.destroy_import($1::uuid)", [a.import_id])[0]
                for sig, code in ((signal.SIGTERM, 143), (getattr(signal, "SIGHUP", None), 129), (signal.SIGINT, 130)):
                    if sig is not None:
                        prev_sigs.append((sig, signal.getsignal(sig)))
                        signal.signal(sig, lambda s, f, c=code: _on_sig(s, f, c))
                unrefs = list(rep.get("unreferenced_sha256s", []))
                for idx, sha in enumerate(unrefs):
                    if interrupted is not None:
                        left.extend(unrefs[idx:]); break
                    p = fdir / sha[:2] / sha
                    try: exists = p.exists()
                    except OSError:
                        left.append(sha); continue
                    if not exists:
                        missing.append(sha); continue
                    try:
                        state = _orphan_state(conn, sha)
                    except (PGError, OSError) as exc:
                        if _is_conn_err(exc): conn_broken = True
                        left.extend(unrefs[idx:]); break
                    if state == "lost":
                        left.extend(unrefs[idx:]); break
                    if state == "referenced":
                        continue
                    if interrupted is not None:
                        left.extend(unrefs[idx:]); break
                    try:
                        p.unlink(); removed.append(sha)
                        with suppress(OSError): p.parent.rmdir()
                    except FileNotFoundError:
                        missing.append(sha)
                    except OSError:
                        left.append(sha)
            except (PGError, OSError) as exc:
                if _is_conn_err(exc): conn_broken = True
                raise
            finally:
                if not conn_broken:
                    try: conn.execute(f"SELECT pg_advisory_unlock({_LOCK})")
                    except Exception as exc:
                        if _is_conn_err(exc): conn_broken = True
            if interrupted is not None or conn_broken:
                not_vac = [f"raw.{t}" for t in _RAW_TABLES]
            else:
                not_vac = _vacuum_raw(conn, lambda: interrupted is not None)
        if not_vac: print(f"지운 값의 흔적이 표에 남아 있을 수 있습니다. 잠시 뒤 다시 VACUUM을 실행하세요: {', '.join(not_vac)}", file=sys.stderr)
        if missing: print(f"지우려던 원본 파일 {len(missing)}개를 찾지 못했습니다: {', '.join(missing[:5])}" + (f" 외 {len(missing) - 5}개" if len(missing) > 5 else ""), file=sys.stderr)
        if interrupted is not None: print(f"삭제가 중간에 끊겼습니다. 표의 자료는 지웠지만 원본 파일 {len(left)}개가 남았습니다. studio orphans로 확인한 뒤 지워 주세요.", file=sys.stderr)
        elif left: print(f"표의 자료는 지웠지만 원본 파일 {len(left)}개가 남았습니다. studio orphans로 확인한 뒤 지워 주세요.", file=sys.stderr)
        rep["removed_sha256s"], rep["removed_blobs"], rep["missing_blobs"], rep["left_sha256s"], rep["left_blobs"], rep["not_vacuumed"] = removed, len(removed), missing, left, len(left), not_vac
        print(json.dumps(rep, ensure_ascii=False))
        if interrupted is not None: raise SystemExit(interrupted)
        return 1 if (missing or left) else 0
    finally:
        for sig, prev in prev_sigs: signal.signal(sig, prev)
def cmd_export(a) -> int:
    fdir, out = Path(_env("STUDIO_FILES")), Path(a.dest).resolve()
    if out.exists() or out.is_symlink(): raise ValueError(f"대상 경로가 이미 있습니다: {out}")
    with _tx("studio_raw_reader") as conn:
        if not conn.one("SELECT 1 FROM raw.import WHERE id=$1::uuid", [a.import_id]): raise PGError("P0002", "import_not_found")
        rows = conn.query("SELECT rel_path,sha256 FROM raw.file WHERE import_id=$1 ORDER BY rel_path", [a.import_id])
        skips = [r[0] for r in conn.query("SELECT rel_path FROM raw.not_kept WHERE import_id=$1 ORDER BY id", [a.import_id]) if r[0]]
    out.mkdir(parents=True, exist_ok=False)
    exported, missing, damaged = 0, [], []
    for rel, sha in rows:
        src = fdir / sha[:2] / sha
        if not src.is_file():
            missing.append(rel); continue
        dst = (out / "/".join(fit_seg(seg, seg.encode("utf-8"), 255) for seg in rel.split("/"))).resolve(); dst.relative_to(out)
        if dst.exists() or dst.is_symlink(): raise ValueError(f"대상 파일이 이미 있습니다: {dst}")
        dst.parent.mkdir(parents=True, exist_ok=True)
        tmp = dst.parent / f".tmp.{os.getpid()}.{uuid.uuid4().hex[:8]}"
        try:
            try: dfd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            except FileExistsError: raise ValueError(f"대상 파일이 이미 있습니다: {tmp}")
            try: os.fchmod(dfd, 0o600); wf = os.fdopen(dfd, "wb")
            except BaseException:
                with suppress(OSError): os.close(dfd)
                raise
            try:
                with src.open("rb") as rf, wf: shutil.copyfileobj(rf, wf)
            except FileNotFoundError:
                missing.append(rel); continue
            if sha256_file(tmp) != sha:
                damaged.append(rel); continue
            try: os.link(tmp, dst)
            except FileExistsError: raise ValueError(f"대상 파일이 이미 있습니다: {dst}")
            except OSError:
                if dst.exists() or dst.is_symlink(): raise ValueError(f"대상 파일이 이미 있습니다: {dst}")
                os.replace(tmp, dst)
            exported += 1
        finally:
            tmp.unlink(missing_ok=True)
            if not dst.exists() and dst.parent != out:
                with suppress(OSError): dst.parent.rmdir()
    if missing: print(f"내보내려던 원본 파일 {len(missing)}개를 찾지 못했습니다: {', '.join(missing[:5])}" + (f" 외 {len(missing) - 5}개" if len(missing) > 5 else ""), file=sys.stderr)
    if damaged: print(f"원본 파일 {len(damaged)}개가 손상되어 내보내지 않았습니다: {', '.join(damaged[:5])}" + (f" 외 {len(damaged) - 5}개" if len(damaged) > 5 else ""), file=sys.stderr)
    print(json.dumps({"import_id": a.import_id, "exported_files": exported, "skipped_at_intake": skips, "missing_files": missing, "damaged_files": damaged}, ensure_ascii=False))
    return 1 if (missing or damaged) else 0
def _make_serve_server(host: str, port: int, import_id: str, fdir: Path | None) -> ThreadingHTTPServer:
    class _Srv(ThreadingHTTPServer):
        daemon_threads, allow_reuse_address = True, True
    class H(BaseHTTPRequestHandler):
        def setup(self): self.request.settimeout(10); super().setup()
        def _send_404(self): self.send_response(404); self.send_header("Content-Length", "0"); self.send_header("Cache-Control", "no-store"); self.end_headers()
        def do_GET(self):
            try:
                with _tx("studio_look_reader") as conn: body = render_look_html(load_look(conn, import_id, fdir)).encode("utf-8")
            except SystemExit: self._send_404(); return
            except PGError as exc:
                if exc.code in ("22P02", "P0002"): self._send_404(); return
                raise
            self.send_response(200); self.send_header("Content-Type", "text/html; charset=utf-8"); self.send_header("Content-Length", str(len(body))); self.send_header("Cache-Control", "no-store"); self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'"); self.end_headers(); self.wfile.write(body)
    return _Srv((host, port), H)
def cmd_serve(a) -> int:
    srv = _make_serve_server(a.host, a.port, a.import_id, Path(os.environ["STUDIO_FILES"]) if os.environ.get("STUDIO_FILES", "").strip() else None)
    try: srv.serve_forever()
    finally: srv.server_close()
    return 0
def main(argv: list[str] | None = None) -> int:
    strict = functools.partial(argparse.ArgumentParser, allow_abbrev=False)  # the wrapper reads the options as typed
    p = strict(prog="studio"); s = p.add_subparsers(dest="cmd", required=True, parser_class=strict); s.add_parser("init")
    x = s.add_parser("intake"); x.add_argument("folder"); x.add_argument("--purpose", default="unknown"); x.add_argument("--who", default=os.environ.get("USER", "unknown")); x.add_argument("--sep", action="append", default=[]); x.add_argument("--json", action="store_true")
    x = s.add_parser("header"); x.add_argument("import_id"); x.add_argument("file"); x.add_argument("sheet"); x.add_argument("rows"); x.add_argument("--who", default=os.environ.get("USER", "unknown")); x.add_argument("--json", action="store_true")
    x = s.add_parser("look"); x.add_argument("import_id"); x.add_argument("--html"); x.add_argument("--json", action="store_true")
    x = s.add_parser("find"); x.add_argument("import_id"); x.add_argument("text"); x.add_argument("--limit", type=int, default=500)
    x = s.add_parser("rows"); x.add_argument("import_id"); x.add_argument("file"); x.add_argument("sheet", nargs="?"); x.add_argument("--from", dest="from_row", type=int); x.add_argument("--to", dest="to_row", type=int)
    for n in ("confirm", "abort", "destroy"): s.add_parser(n).add_argument("import_id")
    x = s.add_parser("export"); x.add_argument("import_id"); x.add_argument("dest"); s.add_parser("list").add_argument("--json", action="store_true"); s.add_parser("orphans").add_argument("--json", action="store_true")
    x = s.add_parser("serve"); x.add_argument("import_id"); x.add_argument("--host", default="127.0.0.1"); x.add_argument("--port", type=int, default=8080); a = p.parse_args(argv)
    sigs = [(sig, signal.getsignal(sig)) for sig, code in ((signal.SIGTERM, 143), (getattr(signal, "SIGHUP", None), 129)) if sig is not None]
    for sig, code in ((signal.SIGTERM, 143), (getattr(signal, "SIGHUP", None), 129)):
        if sig is not None: signal.signal(sig, lambda _s, _f, c=code: (_ for _ in ()).throw(SystemExit(c)))
    mask = os.umask(0o077)  # every folder and file made here is the owner's alone
    try:
        if "import_id" in a:  # anything else typed there would reach the database's log
            try: a.import_id = str(uuid.UUID(a.import_id))
            except ValueError: raise ValueError(f"가져오기 기록을 찾을 수 없습니다: {a.import_id}") from None
        if a.cmd == "init":
            with connect(_env("DATABASE_URL")) as conn: init_schema(conn); print(json.dumps({"schema": "raw", "status": "ok"})); return 0
        if a.cmd in ("list", "orphans", "find", "rows", "confirm", "abort"):
            with _tx("studio_look_reader" if a.cmd in ("list", "orphans") else "studio_raw_reader" if a.cmd in ("find", "rows") else "studio_intake_writer") as conn:
                if a.cmd == "list":
                    items = list_imports(conn)
                    print(json.dumps(items, ensure_ascii=False) if a.json else ("\n".join(f"{it['id']}  {it['imported_at']}  {_STATE_KO.get(it['state'], it['state'])}  {it['file_count']}개  {it['source']}" for it in items) if items else "가져오기 기록이 없습니다"))
                elif a.cmd == "orphans":
                    got = conn.one(f"SELECT pg_try_advisory_xact_lock({_LOCK})")
                    if not got or not got[0]:
                        print("가져오기가 실행 중입니다. 끝난 뒤 다시 실행해 주세요", file=sys.stderr)
                        return 1
                    orph = find_orphans(conn, Path(_env("STUDIO_FILES")))
                    print(json.dumps(orph, ensure_ascii=False) if a.json else "\n".join([f"orphans={orph['count']}", *orph["sha256s"], *orph["temp_files"]]))
                elif a.cmd == "find":
                    rep = find_text(conn, a.import_id, a.text, a.limit)
                    if rep["shown"] < rep["matched"]: print(f"전체 {rep['matched']}건 중 {rep['shown']}건만 표시", file=sys.stderr)
                    if len(rep["files"]) < rep["files_matched"]: print(f"이름에 검색어가 있는 파일 {rep['files_matched']}개 중 {len(rep['files'])}개만 표시", file=sys.stderr)
                    if (nk := rep.get("not_kept", 0)): print(f"가져올 때 보관하지 못한 파일 {nk}개는 찾지 못했을 수 있습니다", file=sys.stderr)
                    if (nfr := rep["not_fully_read"]): print(f"다 읽지 못한 파일 {len(nfr)}개는 찾지 못했을 수 있습니다: {', '.join(x['file'] for x in nfr[:5])}" + (f" 외 {len(nfr) - 5}개" if len(nfr) > 5 else ""), file=sys.stderr)
                    print(json.dumps(rep, ensure_ascii=False))
                elif a.cmd == "rows":
                    rep, cut = _load_rows_inner(conn, a.import_id, a.file, a.sheet, a.from_row, a.to_row)
                    if cut: print(f"전체 {rep['total']}건 중 {rep['shown']}건만 표시", file=sys.stderr)
                    if rep["read_status"] != "읽음": print(f"다 읽지 못한 파일입니다: {rep['file']} ({rep['read_status']})", file=sys.stderr)
                    print(json.dumps(rep, ensure_ascii=False))
                elif a.cmd == "confirm": conn.execute("SELECT raw.confirm_import($1::uuid)", [a.import_id]); print(json.dumps({"import_id": a.import_id, "state": "committed"}))
                else:
                    rep = conn.one("SELECT raw.abort_import($1::uuid)", [a.import_id])[0]; rep["deleted_blobs"] = 0; print(json.dumps(rep, ensure_ascii=False))
            return 0
        return {"intake": cmd_intake, "header": cmd_header, "look": cmd_look, "destroy": cmd_destroy, "export": cmd_export, "serve": cmd_serve}[a.cmd](a)
    except KeyboardInterrupt:
        print("작업을 중단했습니다", file=sys.stderr)
        return 130
    except (PGError, OSError, ValueError) as exc:
        label = " / ".join(x for x in (getattr(a, "file", ""), getattr(a, "sheet", "")) if x) or getattr(a, "folder", "")
        print(_error_ko(exc, getattr(a, "import_id", ""), label), file=sys.stderr)
        return 1
    finally:
        os.umask(mask)
        for sig, prev in sigs: signal.signal(sig, prev)
