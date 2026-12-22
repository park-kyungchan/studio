import argparse, fcntl, json, os, shutil, signal, sys, uuid
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from studio.db import PGError, connect
from studio.look import analyze_import, ask_import, render_look_html
from studio.parse import _clean, _fit_segment_bytes, new_import_budget, parse_any_file, safe_os_text, sha256_file, walk_safe_folder

MIGRATION = Path(__file__).resolve().parent.parent / "db" / "migrations" / "001_intake.sql"
_STORE_ID_FILE = ".store-identity"
_env = lambda k: os.environ.get(k, "").strip() or (_ for _ in ()).throw(SystemExit(f"{k} is required"))
_bpath = lambda root, sha: root / sha[:2] / sha
init_schema = lambda conn: conn.exec_script(MIGRATION.read_text(encoding="utf-8"))

def _unlink_blob(root: Path, sha: str):
    p = _bpath(root, sha)
    if p.exists(): p.unlink()
    try: p.parent.rmdir()
    except OSError: pass

def _pid_alive(pid: int) -> bool:
    try: os.kill(pid, 0); return True
    except ProcessLookupError: return False
    except PermissionError: return True

@contextmanager
def _files_lock(root: Path):
    root.mkdir(parents=True, exist_ok=True)
    with open(root / ".intake.lock", "a+") as lf:
        fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
        try: yield
        finally: fcntl.flock(lf.fileno(), fcntl.LOCK_UN)

def _disk_blob_shas(root: Path) -> list[str]:
    if not root.is_dir(): return []
    return [p.name for sub in root.iterdir() if sub.is_dir() and len(sub.name) == 2 and all(c in "0123456789abcdef" for c in sub.name)
            for p in sub.iterdir() if p.is_file() and len(p.name) == 64]

def _write_store_identity(root: Path, store_id: str, generation: int, state_token: str):
    root.mkdir(parents=True, exist_ok=True)
    tmp = root / f"{_STORE_ID_FILE}.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp"
    tmp.write_text(json.dumps({"store_id": store_id, "generation": generation, "state_token": state_token}), encoding="utf-8")
    os.replace(tmp, root / _STORE_ID_FILE)

def _verify_store(conn, root: Path, allow_bind: bool) -> tuple[str, int, str]:
    row = conn.one("SELECT store_id::text, generation, state_token::text, prev_token::text FROM raw.store_identity()")
    if not row or not row[0] or not row[2]: raise RuntimeError("cannot verify database store identity")
    db_id, db_gen, db_tok, db_prev = str(row[0]), int(row[1]), str(row[2]), (None if row[3] is None else str(row[3]))
    id_file = root / _STORE_ID_FILE
    if id_file.exists():
        try:
            data = json.loads(id_file.read_text(encoding="utf-8"))
            file_id, file_gen, file_tok = str(data["store_id"]), int(data["generation"]), str(data["state_token"])
            if not file_tok: raise ValueError("missing state_token")
        except Exception as exc:
            raise RuntimeError(f"corrupt STUDIO_FILES store identity: {exc}") from exc
        if file_id != db_id:
            raise RuntimeError("STUDIO_FILES belongs to a different database (store_id mismatch)")
        if db_gen == file_gen and db_tok == file_tok:
            return db_id, db_gen, db_tok
        if db_gen == file_gen + 1 and db_prev is not None and db_prev == file_tok:
            if allow_bind: _write_store_identity(root, db_id, db_gen, db_tok)
            return db_id, db_gen, db_tok
        raise RuntimeError(f"database store state does not match STUDIO_FILES (db gen={db_gen}, folder gen={file_gen}); refusing to modify blobs or state")
    disk_shas = _disk_blob_shas(root)
    if disk_shas:
        if not allow_bind:
            raise RuntimeError("STUDIO_FILES contains blobs without a store identity; refusing to reap")
        orphans = conn.one("SELECT raw.orphan_blobs($1::jsonb)", [disk_shas])[0] or []
        if orphans:
            raise RuntimeError("STUDIO_FILES contains blobs unknown to this database; refusing to adopt")
    if allow_bind:
        _write_store_identity(root, db_id, db_gen, db_tok)
    return db_id, db_gen, db_tok

def _sync_store_identity(conn, root: Path):
    db_id, gen, tok = _verify_store(conn, root, allow_bind=True)
    _write_store_identity(root, db_id, gen, tok)

def _reap_orphans(conn, root: Path):
    _verify_store(conn, root, allow_bind=False)
    stg = root / ".staging"
    if stg.is_dir():
        for child in list(stg.iterdir()):
            head = child.name.split("-", 1)[0]
            if not (head.isdigit() and _pid_alive(int(head))):
                shutil.rmtree(child, ignore_errors=True)
        try: stg.rmdir()
        except OSError: pass
    disk_shas = _disk_blob_shas(root)
    if disk_shas:
        orphans = conn.one("SELECT raw.orphan_blobs($1::jsonb)", [disk_shas])[0] or []
        for sha in orphans: _unlink_blob(root, sha)

def load_look(conn, imp_id: str) -> dict:
    imp = conn.one("SELECT id::text,source,imported_at::text,actor,purpose,state,file_count FROM raw.v_look_imports WHERE id=$1", [imp_id])
    if not imp: raise SystemExit(f"import not found: {imp_id}")
    files = [dict(zip(["rel_path","sha256","size_bytes","kind","read_status","file_mtime","taken_at","place_status"], r)) for r in conn.query("SELECT rel_path,sha256,size_bytes,kind,read_status,file_mtime::text,taken_at,place_status FROM raw.v_look_files WHERE import_id=$1 ORDER BY rel_path", [imp_id])]
    tables = [dict(zip(["rel_path","sheet_name","row_count","header_row_count","columns","likely_keys","truncated"], r)) for r in conn.query("SELECT rel_path,sheet_name,row_count,header_row_count,columns,likely_keys,truncated FROM raw.v_look_tables WHERE import_id=$1 ORDER BY rel_path,sheet_name", [imp_id])]
    finds = [dict(zip(["kind","is_guess","summary","detail"], r)) for r in conn.query("SELECT kind,is_guess,summary,detail FROM raw.v_look_findings WHERE import_id=$1 ORDER BY id", [imp_id])]
    return {"import": dict(zip(["id","source","imported_at","actor","purpose","state","file_count"], imp)), "files": files, "tables": tables, "findings": finds}

def cmd_intake(a) -> int:
    db_url, fdir, folder = _env("DATABASE_URL"), Path(_env("STUDIO_FILES")), Path(a.folder)
    items, notes = walk_safe_folder(folder)
    parsed, src_by_sha, budget = [], {}, new_import_budget()
    for rel, path, st in items:
        try: pf = parse_any_file(rel, path, st, budget=budget)
        except OSError as exc:
            notes.append({"kind": "not_read", "is_guess": False, "summary": f"파일 읽기 실패 건너뜀: {rel}", "detail": {"file": rel, "error": _clean(exc.strerror or str(exc))}}); continue
        parsed.append(pf); src_by_sha.setdefault(pf["sha256"], path)
    tables, finds = analyze_import(parsed, notes)
    prev_term = signal.getsignal(signal.SIGTERM)
    def _on_term(*_): raise SystemExit(143)
    signal.signal(signal.SIGTERM, _on_term)
    stage_dir, new_shas, commit_attempted, committed, post_warn = None, [], False, False, None
    src_label = safe_os_text(str(folder.resolve()))
    who_clean, purp_clean = _clean(a.who) or "unknown", _clean(a.purpose) or "unknown"
    try:
        with _files_lock(fdir):
            stage_dir = fdir / ".staging" / f"{os.getpid()}-{uuid.uuid4().hex[:8]}"
            with connect(db_url) as conn:
                with conn.tx():
                    conn.execute("SET LOCAL ROLE studio_intake_writer")
                    _verify_store(conn, fdir, allow_bind=True)
                    imp_id = conn.one("SELECT raw.open_import($1,$2,$3)::text", [src_label, who_clean, purp_clean])[0]
                    for pf in parsed:
                        fid = conn.one("SELECT raw.add_file($1::uuid,$2,$3,$4::bigint,$5,$6,$7::timestamptz,$8,$9,$10,$11::jsonb)",
                                       [imp_id, pf["rel_path"], pf["sha256"], pf["size"], pf["kind"], pf["read_status"], pf["mtime"], pf["taken_at"], pf["place_status"], pf["extracted_text"], pf["meta"]])[0]
                        for sh in pf["sheets"]: conn.execute("SELECT raw.add_sheet_cells($1::uuid,$2::bigint,$3::int,$4,$5::int,$6::jsonb)", [imp_id, fid, sh["idx"], sh["name"], sh["hdr"], sh["cells"]])
                        if pf["messages"]: conn.execute("SELECT raw.add_messages($1::uuid,$2::bigint,$3::jsonb)", [imp_id, fid, pf["messages"]])
                    conn.execute("SELECT raw.save_look($1::uuid,$2::jsonb,$3::jsonb)", [imp_id, tables, finds])
                    for sha, src in src_by_sha.items():
                        dst = _bpath(fdir, sha)
                        if dst.exists(): continue
                        stage_dir.mkdir(parents=True, exist_ok=True)
                        tmp = stage_dir / sha
                        shutil.copy2(src, tmp)
                        if sha256_file(tmp) != sha: raise ValueError(f"source file changed during intake: {safe_os_text(src.name)}")
                        dst.parent.mkdir(parents=True, exist_ok=True)
                        os.replace(tmp, dst); new_shas.append(sha)
                    commit_attempted = True
                committed = True
                if stage_dir.exists(): shutil.rmtree(stage_dir, ignore_errors=True)
                try: (fdir / ".staging").rmdir()
                except OSError: pass
                try:
                    with conn.tx():
                        conn.execute("SET LOCAL ROLE studio_intake_writer")
                        _sync_store_identity(conn, fdir)
                        _reap_orphans(conn, fdir)
                except Exception as post_exc:
                    post_warn = f"import {imp_id} committed, but post-commit sync/cleanup failed: {post_exc}"
                    print(f"warning: {post_warn}", file=sys.stderr)
    except BaseException as exc:
        definitely_rolled_back = (not commit_attempted) or (isinstance(exc, PGError) and exc.code != "08006")
        if not committed and definitely_rolled_back:
            for sha in new_shas: _unlink_blob(fdir, sha)
        if stage_dir and stage_dir.exists(): shutil.rmtree(stage_dir, ignore_errors=True)
        try: (fdir / ".staging").rmdir()
        except OSError: pass
        raise
    finally:
        signal.signal(signal.SIGTERM, prev_term)
    res = {"import_id": imp_id, "state": "open", "files": len(parsed), "tables": len(tables), "findings": len(finds)}
    if post_warn: res["warning"] = post_warn
    print(json.dumps(res, ensure_ascii=False) if a.json else f"{imp_id} (open, files={len(parsed)}, findings={len(finds)})"); return 0

def cmd_look(a) -> int:
    with connect(_env("DATABASE_URL")) as conn, conn.tx():
        conn.execute("SET LOCAL ROLE studio_look_reader"); look = load_look(conn, a.import_id)
    if a.html: Path(a.html).write_text(render_look_html(look), encoding="utf-8")
    if a.json: print(json.dumps(look, ensure_ascii=False))
    else:
        print(f"import={look['import']['id']} state={look['import']['state']} files={len(look['files'])} tables={len(look['tables'])}")
        for f in look["findings"]: print(f" - [{f['kind']}]{' (추정)' if f['is_guess'] else ''} {f['summary']}")
    return 0

def cmd_ask(a) -> int:
    with connect(_env("DATABASE_URL")) as conn, conn.tx():
        conn.execute("SET LOCAL ROLE studio_raw_reader"); print(json.dumps(ask_import(conn, a.import_id, a.question, a.max_chars), ensure_ascii=False))
    return 0

def cmd_confirm(a) -> int:
    fdir = Path(_env("STUDIO_FILES"))
    with _files_lock(fdir), connect(_env("DATABASE_URL")) as conn, conn.tx():
        conn.execute("SET LOCAL ROLE studio_intake_writer")
        _verify_store(conn, fdir, allow_bind=True)
        conn.execute("SELECT raw.confirm_import($1::uuid)", [a.import_id])
    print(json.dumps({"import_id": a.import_id, "state": "committed"})); return 0

def _purge(imp_id: str, fn: str) -> int:
    fdir = Path(_env("STUDIO_FILES"))
    with _files_lock(fdir), connect(_env("DATABASE_URL")) as conn:
        with conn.tx():
            conn.execute("SET LOCAL ROLE studio_intake_writer")
            _verify_store(conn, fdir, allow_bind=True)
            rep = conn.one(f"SELECT raw.{fn}($1::uuid)", [imp_id])[0]
        try:
            with conn.tx():
                conn.execute("SET LOCAL ROLE studio_intake_writer")
                _sync_store_identity(conn, fdir)
            for sha in rep.get("removed_sha256s", []): _unlink_blob(fdir, sha)
            with conn.tx():
                conn.execute("SET LOCAL ROLE studio_intake_writer")
                _reap_orphans(conn, fdir)
        except Exception as post_exc:
            rep["warning"] = f"purge committed, but post-commit sync/cleanup failed: {post_exc}"
            print(f"warning: {rep['warning']}", file=sys.stderr)
    print(json.dumps(rep, ensure_ascii=False)); return 0

def cmd_export(a) -> int:
    fdir, out = Path(_env("STUDIO_FILES")), Path(a.dest).resolve(); out.mkdir(parents=True, exist_ok=True)
    with connect(_env("DATABASE_URL")) as conn, conn.tx():
        conn.execute("SET LOCAL ROLE studio_raw_reader")
        rows = conn.query("SELECT rel_path, sha256 FROM raw.file WHERE import_id=$1 ORDER BY rel_path", [a.import_id])
        skips = [r[0] for r in conn.query(
            "SELECT lf.detail->>'file' FROM raw.look_finding lf WHERE lf.import_id=$1 AND lf.detail->>'file' IS NOT NULL AND ("
            "lf.kind='safety_skip' OR (lf.kind='not_read' AND NOT EXISTS (SELECT 1 FROM raw.file f WHERE f.import_id=lf.import_id AND f.rel_path=lf.detail->>'file'))) "
            "ORDER BY lf.id", [a.import_id]
        ) if r[0]]
    for rel, sha in rows:
        safe_rel = "/".join(_fit_segment_bytes(seg, seg.encode("utf-8"), 255) for seg in rel.split("/"))
        dst = (out / safe_rel).resolve(); dst.relative_to(out); dst.parent.mkdir(parents=True, exist_ok=True); shutil.copy2(_bpath(fdir, sha), dst)
        if sha256_file(dst) != sha: raise SystemExit(f"hash mismatch: {rel}")
    print(json.dumps({"import_id": a.import_id, "exported_files": len(rows), "skipped_at_intake": skips}, ensure_ascii=False)); return 0

def cmd_serve(a) -> int:
    with connect(_env("DATABASE_URL")) as conn, conn.tx():
        conn.execute("SET LOCAL ROLE studio_look_reader"); body = render_look_html(load_look(conn, a.import_id)).encode("utf-8")
    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200); self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'"); self.end_headers(); self.wfile.write(body)
    HTTPServer((a.host, a.port), H).serve_forever(); return 0

def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="studio"); s = p.add_subparsers(dest="cmd", required=True)
    x = s.add_parser("intake"); x.add_argument("folder"); x.add_argument("--purpose", default="unknown"); x.add_argument("--who", default=os.environ.get("USER", "unknown")); x.add_argument("--json", action="store_true")
    x = s.add_parser("look"); x.add_argument("import_id"); x.add_argument("--html"); x.add_argument("--json", action="store_true")
    x = s.add_parser("ask"); x.add_argument("import_id"); x.add_argument("question"); x.add_argument("--max-chars", type=int, default=16000)
    s.add_parser("confirm").add_argument("import_id"); s.add_parser("abort").add_argument("import_id"); s.add_parser("destroy").add_argument("import_id")
    x = s.add_parser("export"); x.add_argument("import_id"); x.add_argument("dest")
    x = s.add_parser("serve"); x.add_argument("import_id"); x.add_argument("--host", default="127.0.0.1"); x.add_argument("--port", type=int, default=8080)
    a = p.parse_args(argv)
    return {"intake": cmd_intake, "look": cmd_look, "ask": cmd_ask, "confirm": cmd_confirm,
            "abort": lambda o: _purge(o.import_id, "abort_import"), "destroy": lambda o: _purge(o.import_id, "destroy_import"),
            "export": cmd_export, "serve": cmd_serve}[a.cmd](a)
