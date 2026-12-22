import html, json, re
from pathlib import Path
_ORDER, _HEX = {"contradiction": 0, "not_read": 1, "safety_skip": 2, "duplicate_row": 3, "duplicate_file": 4, "empty": 5, "similar_row": 6}, set("0123456789abcdef")
def find_orphans(conn, fdir: Path | None) -> dict:
    shas = sorted(p.name for s in fdir.iterdir() if s.is_dir() and len(s.name) == 2 and set(s.name) <= _HEX for p in s.iterdir() if p.is_file() and len(p.name) == 64 and set(p.name) <= _HEX) if (fdir and fdir.is_dir()) else []
    tmps = sorted(p.name for p in fdir.iterdir() if p.is_file() and p.name.startswith(".tmp.")) if (fdir and fdir.is_dir()) else []
    orph = (conn.one("SELECT raw.orphan_blobs($1::jsonb)", [shas])[0] or []) if shas else []
    return {"count": len(orph) + len(tmps), "sha256s": orph, "temp_files": tmps}
def load_look(conn, imp_id: str, fdir: Path | None = None) -> dict:
    imp = conn.one("SELECT id::text,source,imported_at::text,actor,purpose,state,file_count FROM raw.v_look_imports WHERE id=$1", [imp_id])
    if not imp: raise SystemExit(f"import not found: {imp_id}")
    files = [dict(zip(["rel_path", "sha256", "size_bytes", "kind", "read_status", "file_mtime", "taken_at", "place_status"], r)) for r in conn.query("SELECT rel_path,sha256,size_bytes,kind,read_status,file_mtime::text,taken_at,place_status FROM raw.v_look_files WHERE import_id=$1 ORDER BY rel_path", [imp_id])]
    tables = [dict(zip(["rel_path", "sheet_name", "row_count", "header_row_count", "columns", "likely_keys", "truncated"], r)) for r in conn.query("SELECT rel_path,sheet_name,row_count,header_row_count,columns,likely_keys,truncated FROM raw.v_look_tables WHERE import_id=$1 ORDER BY rel_path,sheet_name", [imp_id])]
    finds = sorted((dict(zip(["kind", "is_guess", "summary", "detail"], r)) for r in conn.query("SELECT kind,is_guess,summary,detail FROM raw.v_look_findings WHERE import_id=$1 ORDER BY id", [imp_id])), key=lambda f: _ORDER.get(f["kind"], 99))
    return {"import": dict(zip(["id", "source", "imported_at", "actor", "purpose", "state", "file_count"], imp)), "files": files, "tables": tables, "findings": finds, "orphans": find_orphans(conn, fdir)}
def ask_import(conn, import_id: str, question: str, max_chars: int = 16000) -> dict:
    toks, cands = [t.lower() for t in re.findall(r"[0-9A-Za-z가-힣]{2,}", question)], []
    clip = lambda s, lim: ((s[:lim] + "…(잘림)", True) if len(s) > lim else (s, False))
    for rel, sh, rn, txt in conn.query("SELECT f.rel_path,s.sheet_name,c.row_num,string_agg(CASE WHEN c.is_formula AND c.formula IS NOT NULL AND COALESCE(c.raw_value,'')<>'' AND c.raw_value<>c.formula THEN c.raw_value||' ('||c.formula||')' ELSE COALESCE(c.raw_value,c.formula,'') END,' | ' ORDER BY c.col_num) FROM raw.cell c JOIN raw.sheet s ON s.id=c.sheet_id JOIN raw.file f ON f.id=s.file_id WHERE c.import_id=$1 GROUP BY f.rel_path,s.sheet_name,c.row_num ORDER BY f.rel_path,s.sheet_name,c.row_num", [import_id]):
        full = txt or ""; t, cut = clip(full, 2000); cands.append((sum(2 for tk in toks if tk in full.lower()) + sum(1 for tk in toks if tk in rel.lower()), {"file": rel, "sheet": sh, "row": rn, "text": t}, cut))
    for rel, seq, tm, snd, body in conn.query("SELECT f.rel_path,m.seq,m.sent_at_text,m.sender,m.body FROM raw.chat_message m JOIN raw.file f ON f.id=m.file_id WHERE m.import_id=$1 ORDER BY f.rel_path,m.seq", [import_id]):
        full = f"[{tm}] {snd}: {body}"; t, cut = clip(full, 2000); cands.append((sum(2 for tk in toks if tk in full.lower()), {"file": rel, "sheet": "chat", "row": seq, "text": t}, cut))
    for rel, kind, ext in conn.query("SELECT rel_path,kind,extracted_text FROM raw.file WHERE import_id=$1 AND extracted_text IS NOT NULL ORDER BY rel_path", [import_id]):
        for lno, ln in enumerate(ext.splitlines(), 1):
            if not (s := ln.strip()) or (kind == "chat" and not (m := re.match(r"^L(\d+):\s*(.*)$", s))): continue
            sh, rn, tx = ("unmatched", int(m.group(1)), m.group(2) or s) if kind == "chat" else (kind, lno, s); t, cut = clip(tx, 1000); cands.append((sum(2 for tk in toks if tk in tx.lower()) + sum(1 for tk in toks if tk in rel.lower()), {"file": rel, "sheet": sh, "row": rn, "text": t}, cut))
    cands.sort(key=lambda x: (-x[0], x[1]["file"], x[1]["row"]))
    rf = conn.query("SELECT kind,is_guess,summary FROM raw.v_look_findings WHERE import_id=$1 ORDER BY id LIMIT 16", [import_id])
    res, budget = {"import_id": import_id, "question": question, "mode": "raw_unmodeled", "model_called": False, "evidence": [], "findings": [], "truncated": len(rf) > 15}, max(256, max_chars)
    for sc, item, cut in cands:
        if sc == 0 and len(cands) > 40: continue
        res["evidence"].append(item)
        if len(json.dumps(res, ensure_ascii=False)) > budget: res["evidence"].pop(); res["truncated"] = True; break
        res["truncated"] = res["truncated"] or cut
    for kind, ig, sm in rf[:15]:
        res["findings"].append({"kind": kind, "is_guess": ig, "summary": sm})
        if len(json.dumps(res, ensure_ascii=False)) > budget: res["findings"].pop(); res["truncated"] = True; break
    res["truncated"] = res["truncated"] or len(res["evidence"]) < len(cands); return res
def render_look_html(look: dict) -> str:
    e, imp, orph = lambda x, lim=400: html.escape((s[:lim] + "…") if len(s := str("" if x is None else x)) > lim else s, quote=True), look["import"], look.get("orphans", {"count": 0, "sha256s": [], "temp_files": []})
    pl = lambda s: "있음" if s == "present" else ("미확인" if s == "unchecked" else "-")
    frows = "".join(f"<tr><td>{e(f['rel_path'])}</td><td>{e(f['kind'])}</td><td>{e(f['size_bytes'])}B</td><td>{e(f['read_status'])}</td><td>{pl(f['place_status'])}</td></tr>" for f in look["files"][:500]) + (f'<tr><td colspan="5">외 {len(look["files"])-500}개 파일</td></tr>' if len(look["files"]) > 500 else "")
    col_li = lambda c: f"<li>{e(c['name'])}: 채움 {round(c['filled']*100)}%{f'(빈칸 {b})' if (b := c.get('blanks', 0)) > 0 else ''}, 종류 추정({e(c['kind'])})</li>"
    keys_s = lambda ks: (", ".join(ks[:10]) + (f" 외 {len(ks)-10}개" if len(ks) > 10 else "")) if ks else "없음"
    tcards = "".join(f'<div class="c"><b>{e(t["rel_path"])}</b> / {e(t["sheet_name"])} (행 {e(t["row_count"])}{" 이상(일부만 읽음)" if t.get("truncated") else ""}, 머리글 {e(t["header_row_count"])}행 추정)<br>예상 기준열(추정): {e(keys_s(t["likely_keys"]))}<ul>' + "".join(col_li(c) for c in t["columns"][:30]) + (f"<li>외 {len(t['columns'])-30}개 열</li>" if len(t["columns"]) > 30 else "") + "</ul></div>" for t in look["tables"][:200]) + (f"<p>표 외 {len(look['tables'])-200}개</p>" if len(look["tables"]) > 200 else "")
    fitems, oall = "".join(f"<li><b>[{e(f['kind'])}]{' [추정]' if f['is_guess'] else ''}</b> {e(f['summary'])}</li>" for f in look["findings"]), list(orph.get("sha256s", [])) + list(orph.get("temp_files", []))
    olist = "".join(f"<li><code>{e(s)}</code></li>" for s in oall[:50]) + (f"<li>외 {len(oall)-50}개</li>" if len(oall) > 50 else "")
    return ('<!doctype html><html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>자료 미리보기</title><style>body{font-family:sans-serif;max-width:720px;margin:0 auto;padding:12px;line-height:1.5}table{width:100%;border-collapse:collapse;font-size:14px}th,td{border:1px solid #ddd;padding:6px;word-break:break-all}.c{border:1px solid #ccc;border-radius:8px;padding:10px;margin:8px 0}</style></head><body>'
            f'<h1>들어온 자료 확인</h1><p>상태: <b>{e(imp["state"])}</b> | 목적: {e(imp["purpose"])} | 올린 사람: {e(imp["actor"])}</p><h2>1. 발견 사항 (빈 곳 · 중복 · 충돌 · 못 읽은 파일)</h2><ul>{fitems or "<li>특이 사항 없음</li>"}</ul><h2>2. 표 구조 (추정 포함)</h2>{tcards or "<p>표 없음</p>"}<h2>3. 들어온 파일 ({len(look["files"])}개)</h2><table><tr><th>파일</th><th>종류</th><th>크기</th><th>읽기</th><th>위치</th></tr>{frows}</table><h2>4. 참조 없는 원본 파일 ({e(orph["count"])}개)</h2><ul>{olist or "<li>없음</li>"}</ul></body></html>')
