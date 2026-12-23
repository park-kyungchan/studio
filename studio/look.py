import html, json, re
from pathlib import Path
_ORDER = {"contradiction": 0, "analysis_incomplete": 1, "not_read": 2, "safety_skip": 3, "duplicate_row": 4, "duplicate_file": 5, "empty": 6, "similar_row": 7}
_HEX = set("0123456789abcdef")
_KIND_KO = {
    "contradiction": "값 충돌", "analysis_incomplete": "비교 미완료", "not_read": "읽지 않음",
    "safety_skip": "안전 건너뜀", "duplicate_row": "중복 행", "duplicate_file": "중복 파일",
    "empty": "빈 곳", "similar_row": "비슷한 행",
}
_REASON_KO = {
    "archive not unpacked": "압축 파일은 풀지 않고 보관만 함",
    "macro not run": "매크로 파일은 실행하지 않고 보관만 함",
    "zip entry count exceeded": "압축 항목 수 상한 초과",
    "unsafe zip entry": "안전하지 않은 압축 경로 포함",
    "xlsx uncompressed size exceeded": "압축 해제 크기 상한 초과",
    "xml entity/doctype rejected": "안전하지 않은 XML 선언 거부",
    "invalid zip": "손상되었거나 올바르지 않은 압축(xlsx) 파일",
    "openpyxl not installed": "엑셀 읽기 도구(openpyxl) 미설치",
    "cell coordinate out of range": "셀 좌표 범위 초과",
    "nul byte in text": "텍스트에 NUL 바이트 포함(이진 파일)",
    "damaged or unsupported text encoding": "손상되었거나 지원하지 않는 문자 인코딩",
    "ocr timeout": "사진 글자 인식(OCR) 시간 초과",
    "pdf timeout": "PDF 텍스트 추출 시간 초과",
    "memory limit": "메모리 상한 초과",
    "reader interrupted": "읽기 도중 중단됨",
    "legacy xls not supported": "구형 엑셀(.xls) 형식 미지원",
    "unsupported file format": "지원하지 않는 파일 형식",
    "no worksheets": "워크시트가 없음",
    "cell or text limit reached": "셀 또는 글자 수 상한 도달",
    "unclosed csv quote": "CSV 따옴표가 닫히지 않음",
    "unread workbook elements": "읽지 못한 문서 요소 포함",
    "unread parts": "일부 요소를 읽지 못함",
    "not a recognized chat format": "인식 가능한 대화 형식이 아님",
    "message or text limit reached": "대화 수 또는 글자 수 상한 도달",
    "unmatched chat lines": "대화 형식이 아닌 줄 포함",
    "no ocr text": "사진에서 인식된 글자 없음",
    "tesseract not installed": "사진 글자 인식 도구(tesseract) 미설치",
    "no extractable text in pdf": "PDF에서 추출할 텍스트 없음",
    "pdftotext not installed": "PDF 텍스트 추출 도구(pdftotext) 미설치",
    "extracted text truncated": "추출한 글자가 길어 일부만 보관함",
    "some pdf pages have no text": "텍스트가 없는 PDF 페이지 포함",
}
_JOSA = (
    "에서는", "에게는", "한테는", "까지는", "부터는", "으로는",
    "에서도", "에게도", "한테도", "까지도", "부터도", "으로도",
    "에게서", "한테서", "께서는", "으로서", "으로써", "이라도",
    "에게", "한테", "에서", "까지", "부터", "으로", "께서",
    "이랑", "하고", "보다", "처럼", "만큼", "마다", "밖에", "조차", "마저", "이나", "라도",
    "은", "는", "이", "가", "을", "를", "의", "에", "도", "만", "로", "와", "과", "랑", "께", "야", "아",
)
_JOSA_PAT = "|".join(_JOSA + ("님",))
_ASK_CELLS_SQL = (
    "WITH rows AS ("
    "SELECT s.id AS sheet_id,f.rel_path,s.sheet_name,c.row_num,bool_and(c.is_header) AS is_hdr "
    "FROM raw.cell c JOIN raw.sheet s ON s.id=c.sheet_id JOIN raw.file f ON f.id=s.file_id "
    "WHERE c.import_id=$1 GROUP BY s.id,f.rel_path,s.sheet_name,c.row_num"
    ") SELECT r.rel_path,r.sheet_name,r.row_num,"
    "CASE WHEN r.is_hdr THEN ("
    "SELECT string_agg("
    "CASE WHEN c.is_formula AND c.formula IS NOT NULL AND COALESCE(btrim(c.raw_value,E' \\t\\r\\n'),'')<>'' AND c.raw_value<>c.formula THEN c.raw_value||' ('||c.formula||')' "
    "WHEN c.is_formula AND COALESCE(btrim(c.raw_value,E' \\t\\r\\n'),'')='' THEN COALESCE(NULLIF(btrim(c.formula,E' \\t\\r\\n'),''),'(읽지 못함)') "
    "ELSE COALESCE(c.raw_value,c.formula,'') END,' | ' ORDER BY c.col_num) "
    "FROM raw.cell c WHERE c.sheet_id=r.sheet_id AND c.row_num=r.row_num AND (COALESCE(btrim(c.raw_value,E' \\t\\r\\n'),'')<>'' OR c.formula IS NOT NULL)"
    ") ELSE ("
    "SELECT string_agg(sc.col_name||': '||"
    "CASE WHEN c.id IS NULL THEN '(빈칸)' "
    "WHEN c.is_formula AND c.formula IS NOT NULL AND COALESCE(btrim(c.raw_value,E' \\t\\r\\n'),'')<>'' AND c.raw_value<>c.formula THEN c.raw_value||' ('||c.formula||')' "
    "WHEN c.is_formula THEN COALESCE(NULLIF(btrim(c.raw_value,E' \\t\\r\\n'),''),NULLIF(btrim(c.formula,E' \\t\\r\\n'),''),'(읽지 못함)') "
    "WHEN COALESCE(btrim(c.raw_value,E' \\t\\r\\n'),'')<>'' THEN c.raw_value "
    "WHEN c.raw_value IS NULL AND c.is_merged THEN COALESCE('(병합 '||c.merge_range||')','(병합)') "
    "WHEN c.raw_value IS NULL THEN '(읽지 못함)' "
    "ELSE '(빈칸)' END,' | ' ORDER BY sc.col_num) "
    "FROM raw.sheet_col sc LEFT JOIN raw.cell c ON c.sheet_id=r.sheet_id AND c.row_num=r.row_num AND c.col_num=sc.col_num WHERE sc.sheet_id=r.sheet_id"
    ") END FROM rows r ORDER BY r.rel_path,r.sheet_name,r.row_num"
)

def kind_ko(k: str) -> str: return _KIND_KO.get(k, k)
def reason_ko(reason: str | None) -> str:
    if not reason or not (r := str(reason).strip()): return ""
    if r in _REASON_KO: return _REASON_KO[r]
    if r.startswith("time limit"): return f"읽기 시간 상한 초과 ({r[len('time limit'):].strip(' ()')})" if r[len("time limit"):].strip(" ()") else "읽기 시간 상한 초과"
    if r.startswith("child exit"): return f"읽기 프로세스 비정상 종료 ({r})"
    if "field larger than field limit" in r: return "CSV 셀 크기 상한 초과"
    return f"읽기 오류: {r}"
def _status_ko(rs: str, reason: str | None = None) -> str:
    if rs == "read": return "읽음"
    if rs == "kept, not read": base = "보관(읽지 않음)"
    elif rs == "not read": base = "읽지 않음"
    elif rs.startswith("read up to row "): base = f"일부만 읽음({rs[len('read up to row '):]}행까지)"
    elif rs.startswith("partial"): base = "일부만 읽음"
    else: base = rs
    rko = reason_ko(reason)
    return f"{base}: {rko}" if rko else base
def _query_terms(question: str) -> list[tuple[str, list[tuple[str, re.Pattern | None]]]]:
    out = []
    for tk in (t.lower() for t in re.findall(r"[0-9A-Za-z가-힣]{2,}", question)):
        stems: list[tuple[str, re.Pattern | None]] = []
        if re.search(r"[가-힣]$", tk):
            seen: set[str] = set()
            for j in _JOSA:
                if tk.endswith(j) and len(st := tk[:-len(j)]) >= 2 and st not in seen:
                    seen.add(st)
                    pat = None if len(st) >= 3 else re.compile(rf"(?<![가-힣]){re.escape(st)}(?:$|[^가-힣]|(?:{_JOSA_PAT})(?:$|[^가-힣]))")
                    stems.append((st, pat))
        out.append((tk, stems))
    return out
def _score_match(terms: list, text_l: str, rel_l: str = "") -> int:
    sc = 0
    for tk, stems in terms:
        if tk in text_l: sc += 3
        elif any((st in text_l if pat is None else bool(pat.search(text_l))) for st, pat in stems): sc += 2
        if rel_l and (tk in rel_l or any(pat is None and st in rel_l for st, pat in stems)): sc += 1
    return sc
def find_orphans(conn, fdir: Path | None) -> dict:
    shas = sorted(p.name for s in fdir.iterdir() if s.is_dir() and len(s.name) == 2 and set(s.name) <= _HEX for p in s.iterdir() if p.is_file() and len(p.name) == 64 and set(p.name) <= _HEX) if (fdir and fdir.is_dir()) else []
    tmps = sorted(p.name for p in fdir.iterdir() if p.is_file() and p.name.startswith(".tmp.")) if (fdir and fdir.is_dir()) else []
    orph = (conn.one("SELECT raw.orphan_blobs($1::jsonb)", [shas])[0] or []) if shas else []
    return {"count": len(orph) + len(tmps), "sha256s": orph, "temp_files": tmps}
def load_look(conn, imp_id: str, fdir: Path | None = None) -> dict:
    imp = conn.one("SELECT id::text,source,imported_at::text,actor,purpose,state,file_count FROM raw.v_look_imports WHERE id=$1", [imp_id])
    if not imp: raise SystemExit(f"import not found: {imp_id}")
    files = [dict(zip(["rel_path", "sha256", "size_bytes", "kind", "read_status", "file_mtime", "taken_at", "place_status", "read_reason"], r)) for r in conn.query("SELECT rel_path,sha256,size_bytes,kind,read_status,file_mtime::text,taken_at,place_status,read_reason FROM raw.v_look_files WHERE import_id=$1 ORDER BY rel_path", [imp_id])]
    tables = [dict(zip(["rel_path", "sheet_name", "row_count", "header_row_count", "columns", "likely_keys", "truncated", "is_hidden"], r)) for r in conn.query("SELECT rel_path,sheet_name,row_count,header_row_count,columns,likely_keys,truncated,is_hidden FROM raw.v_look_tables WHERE import_id=$1 ORDER BY rel_path,sheet_name", [imp_id])]
    finds = sorted((dict(zip(["kind", "is_guess", "summary", "detail"], r)) for r in conn.query("SELECT kind,is_guess,summary,detail FROM raw.v_look_findings WHERE import_id=$1 ORDER BY id", [imp_id])), key=lambda f: _ORDER.get(f["kind"], 99))
    return {"import": dict(zip(["id", "source", "imported_at", "actor", "purpose", "state", "file_count"], imp)), "files": files, "tables": tables, "findings": finds, "orphans": find_orphans(conn, fdir)}
def ask_import(conn, import_id: str, question: str, max_chars: int = 16000) -> dict:
    terms, cands = _query_terms(question), []
    clip = lambda s, lim: ((s[:lim] + "…(잘림)", True) if len(s) > lim else (s, False))
    for rel, sh, rn, txt in conn.query(_ASK_CELLS_SQL, [import_id]):
        full = txt or ""; t, cut = clip(full, 2000); cands.append((_score_match(terms, full.lower(), rel.lower()), {"file": rel, "sheet": sh, "row": rn, "text": t}, cut))
    for rel, seq, tm, snd, body in conn.query("SELECT f.rel_path,m.seq,m.sent_at_text,m.sender,m.body FROM raw.chat_message m JOIN raw.file f ON f.id=m.file_id WHERE m.import_id=$1 ORDER BY f.rel_path,m.seq", [import_id]):
        full = f"[{tm}] {snd}: {body}"; t, cut = clip(full, 2000); cands.append((_score_match(terms, full.lower()), {"file": rel, "sheet": "chat", "row": seq, "text": t}, cut))
    for rel, kind, ext in conn.query("SELECT rel_path,kind,extracted_text FROM raw.file WHERE import_id=$1 AND extracted_text IS NOT NULL ORDER BY rel_path", [import_id]):
        for lno, ln in enumerate(ext.splitlines(), 1):
            if not (s := ln.strip()) or (kind == "chat" and not (m := re.match(r"^L(\d+):\s*(.*)$", s))): continue
            sh, rn, tx = ("unmatched", int(m.group(1)), m.group(2) or s) if kind == "chat" else (kind, lno, s); t, cut = clip(tx, 1000); cands.append((_score_match(terms, tx.lower(), rel.lower()), {"file": rel, "sheet": sh, "row": rn, "text": t}, cut))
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
    f_rsn = {f["detail"]["file"]: f["detail"]["meta"]["reason"] for f in look.get("findings", []) if f.get("kind") == "not_read" and isinstance(f.get("detail"), dict) and f["detail"].get("file") and isinstance(f["detail"].get("meta"), dict) and f["detail"]["meta"].get("reason")}
    frows = "".join(f"<tr><td>{e(f['rel_path'])}</td><td>{e(f['kind'])}</td><td>{e(f['size_bytes'])}B</td><td>{e(_status_ko(f['read_status'], f.get('read_reason') or f_rsn.get(f['rel_path'])))}</td><td>{pl(f['place_status'])}</td></tr>" for f in look["files"][:500]) + (f'<tr><td colspan="5">외 {len(look["files"])-500}개 파일</td></tr>' if len(look["files"]) > 500 else "")
    col_li = lambda c: f"<li>{e(c['name'])}: 채움 {round(c['filled']*100)}%{f'(빈칸 {b})' if (b := c.get('blanks', 0)) > 0 else ''}, 종류 추정({e(c['kind'])})</li>"
    keys_s = lambda ks: (", ".join(ks[:10]) + (f" 외 {len(ks)-10}개" if len(ks) > 10 else "")) if ks else "없음"
    def tbl_hdr(t: dict) -> str:
        hc = t.get("header_row_count", 0)
        rc = f"행 {e(t['row_count'])}{' 이상(일부만 읽음)' if t.get('truncated') else ''}{' 추정' if hc >= 1 else ''}"
        hs = f"머리글 {e(hc)}행 추정" if hc >= 1 else "머리글 없음(추정)"
        return f"{rc}, {hs}"
    tcards = "".join(f'<div class="c"><b>{e(t["rel_path"])}</b> / {e(t["sheet_name"])}{" [숨김]" if t.get("is_hidden") else ""} ({tbl_hdr(t)})<br>예상 기준열(추정): {e(keys_s(t["likely_keys"]))}<ul>' + "".join(col_li(c) for c in t["columns"][:30]) + (f"<li>외 {len(t['columns'])-30}개 열</li>" if len(t["columns"]) > 30 else "") + "</ul></div>" for t in look["tables"][:200]) + (f"<p>표 외 {len(look['tables'])-200}개</p>" if len(look["tables"]) > 200 else "")
    fitems, oall = "".join(f"<li><b>[{e(kind_ko(f['kind']))}]{' [추정]' if f['is_guess'] else ''}</b> {e(f['summary'])}</li>" for f in look["findings"]), list(orph.get("sha256s", [])) + list(orph.get("temp_files", []))
    olist = "".join(f"<li><code>{e(s)}</code></li>" for s in oall[:50]) + (f"<li>외 {len(oall)-50}개</li>" if len(oall) > 50 else "")
    return ('<!doctype html><html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>자료 미리보기</title><style>body{font-family:sans-serif;max-width:720px;margin:0 auto;padding:12px;line-height:1.5}table{width:100%;border-collapse:collapse;font-size:14px}th,td{border:1px solid #ddd;padding:6px;word-break:break-all}.c{border:1px solid #ccc;border-radius:8px;padding:10px;margin:8px 0}</style></head><body>'
            f'<h1>들어온 자료 확인</h1><p>상태: <b>{e(imp["state"])}</b> | 목적: {e(imp["purpose"])} | 올린 사람: {e(imp["actor"])}</p><h2>1. 발견 사항 (빈 곳 · 중복 · 충돌 · 못 읽은 파일)</h2><ul>{fitems or "<li>특이 사항 없음</li>"}</ul><h2>2. 표 구조 (추정 포함)</h2>{tcards or "<p>표 없음</p>"}<h2>3. 들어온 파일 ({len(look["files"])}개)</h2><table><tr><th>파일</th><th>종류</th><th>크기</th><th>읽기</th><th>위치</th></tr>{frows}</table><h2>4. 참조 없는 원본 파일 ({e(orph["count"])}개)</h2><ul>{olist or "<li>없음</li>"}</ul></body></html>')
