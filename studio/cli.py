import argparse, json, os, shutil
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from studio.db import connect
from studio.look import analyze_import, ask_import, render_look_html
from studio.parse import parse_any_file, sha256_file, walk_safe_folder

MIGRATION = Path(__file__).resolve().parent.parent / "db" / "migrations" / "001_intake.sql"
_env = lambda k: os.environ.get(k, "").strip() or (_ for _ in ()).throw(SystemExit(f"{k} is required"))
_bpath = lambda root, sha: root / sha[:2] / sha
init_schema = lambda conn: conn.exec_script(MIGRATION.read_text(encoding="utf-8"))

def _store_blob(root: Path, src: Path, sha: str) -> bool:
    dst = _bpath(root, sha)
    if dst.exists(): return False
    dst.parent.mkdir(parents=True, exist_ok=True); tmp = dst.with_suffix(".tmp"); shutil.copy2(src, tmp); os.replace(tmp, dst); return True

def load_look(conn, imp_id: str) -> dict:
    imp = conn.one("SELECT id::text,source,imported_at::text,actor,purpose,state,file_count FROM raw.v_look_imports WHERE id=$1", [imp_id])
    if not imp: raise SystemExit(f"import not found: {imp_id}")
    files = [dict(zip(["rel_path","sha256","size_bytes","kind","read_status","file_mtime","taken_at","place_status"], r)) for r in conn.query("SELECT rel_path,sha256,size_bytes,kind,read_status,file_mtime::text,taken_at,place_status FROM raw.v_look_files WHERE import_id=$1 ORDER BY rel_path", [imp_id])]
    tables = [dict(zip(["rel_path","sheet_name","row_count","header_row_count","columns","likely_keys"], r)) for r in conn.query("SELECT rel_path,sheet_name,row_count,header_row_count,columns,likely_keys FROM raw.v_look_tables WHERE import_id=$1 ORDER BY rel_path,sheet_name", [imp_id])]
    finds = [dict(zip(["kind","is_guess","summary","detail"], r)) for r in conn.query("SELECT kind,is_guess,summary,detail FROM raw.v_look_findings WHERE import_id=$1 ORDER BY id", [imp_id])]
    return {"import": dict(zip(["id","source","imported_at","actor","purpose","state","file_count"], imp)), "files": files, "tables": tables, "findings": finds}

def cmd_intake(a) -> int:
    db_url, fdir, folder = _env("DATABASE_URL"), Path(_env("STUDIO_FILES")), Path(a.folder)
    items, notes = walk_safe_folder(folder); parsed, new_shas = [], []
    try:
        for rel, path, st in items:
            pf = parse_any_file(rel, path, st)
            if _store_blob(fdir, path, pf["sha256"]): new_shas.append(pf["sha256"])
            parsed.append(pf)
        tables, finds = analyze_import(parsed, notes)
        with connect(db_url) as conn, conn.tx():
            conn.execute("SET LOCAL ROLE studio_intake_writer")
            imp_id = conn.one("SELECT raw.open_import($1,$2,$3)::text", [str(folder.resolve()), a.who, a.purpose])[0]
            for pf in parsed:
                fid = conn.one("SELECT raw.add_file($1::uuid,$2,$3,$4::bigint,$5,$6,$7::timestamptz,$8,$9,$10,$11::jsonb)",
                               [imp_id, pf["rel_path"], pf["sha256"], pf["size"], pf["kind"], pf["read_status"], pf["mtime"], pf["taken_at"], pf["place_status"], pf["extracted_text"], pf["meta"]])[0]
                for sh in pf["sheets"]: conn.execute("SELECT raw.add_sheet_cells($1::uuid,$2::bigint,$3::int,$4,$5::int,$6::jsonb)", [imp_id, fid, sh["idx"], sh["name"], sh["hdr"], sh["cells"]])
                if pf["messages"]: conn.execute("SELECT raw.add_messages($1::uuid,$2::bigint,$3::jsonb)", [imp_id, fid, pf["messages"]])
            conn.execute("SELECT raw.save_look($1::uuid,$2::jsonb,$3::jsonb)", [imp_id, tables, finds])
    except Exception:
        for sha in new_shas:
            if (p := _bpath(fdir, sha)).exists(): p.unlink()
        raise
    res = {"import_id": imp_id, "state": "open", "files": len(parsed), "tables": len(tables), "findings": len(finds)}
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
    with connect(_env("DATABASE_URL")) as conn, conn.tx():
        conn.execute("SET LOCAL ROLE studio_intake_writer"); conn.execute("SELECT raw.confirm_import($1::uuid)", [a.import_id])
    print(json.dumps({"import_id": a.import_id, "state": "committed"})); return 0

def _purge(imp_id: str, fn: str) -> int:
    fdir = Path(_env("STUDIO_FILES"))
    with connect(_env("DATABASE_URL")) as conn, conn.tx():
        conn.execute("SET LOCAL ROLE studio_intake_writer"); rep = conn.one(f"SELECT raw.{fn}($1::uuid)", [imp_id])[0]
    for sha in rep.get("removed_sha256s", []):
        if (p := _bpath(fdir, sha)).exists(): p.unlink()
    print(json.dumps(rep, ensure_ascii=False)); return 0

def cmd_export(a) -> int:
    fdir, out = Path(_env("STUDIO_FILES")), Path(a.dest).resolve(); out.mkdir(parents=True, exist_ok=True)
    with connect(_env("DATABASE_URL")) as conn, conn.tx():
        conn.execute("SET LOCAL ROLE studio_raw_reader"); rows = conn.query("SELECT rel_path, sha256 FROM raw.file WHERE import_id=$1 ORDER BY rel_path", [a.import_id])
    for rel, sha in rows:
        dst = (out / rel).resolve(); dst.relative_to(out); dst.parent.mkdir(parents=True, exist_ok=True); shutil.copy2(_bpath(fdir, sha), dst)
        if sha256_file(dst) != sha: raise SystemExit(f"hash mismatch: {rel}")
    print(json.dumps({"import_id": a.import_id, "exported_files": len(rows)})); return 0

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
